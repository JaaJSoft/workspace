"""Resolution and input sanitising for the public (unauthenticated) link paths.

Everything an anonymous visitor names goes through here before it reaches the
ORM or the storage layer.
"""

from __future__ import annotations

import logging
import posixpath

import regex
from django.core import signing

from workspace.common.link_access import access_cookie_name, set_access_cookie
from workspace.common.uuids import parse_uuid_or_none

from ..models import File, tree_q

logger = logging.getLogger(__name__)

# Anything the filesystem or a log line would rather not carry.
_CONTROL_CHARS = regex.compile(r"[\x00-\x1f\x7f-\x9f]")
MAX_NAME_LENGTH = 255
FALLBACK_NAME = "upload"
# Longer than this and the tail is not an extension worth preserving.
_MAX_EXTENSION_LENGTH = 10
# The longest suffix unique_copy_name can append on a name clash. Reserved so
# a maximum-length upload still fits File.name after being renamed.
_RENAME_SUFFIX_HEADROOM = len(" (Copy 9999)")
MAX_UPLOAD_NAME_LENGTH = MAX_NAME_LENGTH - _RENAME_SUFFIX_HEADROOM

_ACCESS_SIGNER = signing.TimestampSigner(salt="file-share-link")
ACCESS_TOKEN_MAX_AGE = 3600


def _access_cookie(link):
    return access_cookie_name("share_access", link.token)


def grant_access(response, request, link):
    """Remember on *response* that the visitor gave *link*'s password."""
    set_access_cookie(
        response,
        request,
        _access_cookie(link),
        _ACCESS_SIGNER.sign(link.token),
        ACCESS_TOKEN_MAX_AGE,
    )


def presented_access_token(request, link):
    """The access token the visitor's request carries for *link*, or ''."""
    return request.COOKIES.get(_access_cookie(link), "")


def access_token_opens(link, access_token):
    """Whether *access_token* was signed for *link* within the last hour."""
    try:
        value = _ACCESS_SIGNER.unsign(access_token, max_age=ACCESS_TOKEN_MAX_AGE)
    except signing.BadSignature:
        return False
    return value == link.token


def resolve_within(link, node_uuid):
    """The live node *node_uuid* names, if it is *link*'s root or below it.

    ``None`` for anything else, so every caller answers 404 and no response
    distinguishes "outside your subtree" from "does not exist".

    The namespace is narrowed before the path prefix because ``path`` is not
    globally unique: two users can both own ``Shared/report.pdf``, and a bare
    prefix test would hand a visitor the wrong one.
    """
    root = link.file
    parsed = parse_uuid_or_none(node_uuid)
    if parsed is None:
        return None

    # A shortcut opens a node through its viewer's own access, and a visitor
    # has none: inside a share it is a dead end, so it is not there at all.
    node = (
        File.objects.filter(
            tree_q(root.owner_id, root.group_id),
            uuid=parsed,
            deleted_at__isnull=True,
        )
        .exclude(node_type=File.NodeType.SHORTCUT)
        .first()
    )
    if node is None:
        return None
    if node.pk == root.pk:
        return node

    root_path = root.path
    node_path = node.path
    if not root_path or not node_path.startswith(f"{root_path}/"):
        return None
    return node


def sanitize_upload_name(raw):
    """A safe ``File.name`` for an anonymously uploaded blob.

    Never empty, never a path, never long enough to overflow the column once
    a name clash renames it. Django's storage layer would also refuse a
    traversal, but as a SuspiciousFileOperation 500 rather than a clean
    rejection, and the row's own name must not hold a separator either.
    """
    name = _CONTROL_CHARS.sub("", str(raw or "")).replace("\\", "/")
    name = posixpath.basename(name).strip().strip(".").strip()
    if not name:
        return FALLBACK_NAME
    if len(name) > MAX_UPLOAD_NAME_LENGTH:
        stem, dot, extension = name.rpartition(".")
        if dot and 0 < len(extension) <= _MAX_EXTENSION_LENGTH:
            name = f"{stem[: MAX_UPLOAD_NAME_LENGTH - len(extension) - 1]}.{extension}"
        else:
            name = name[:MAX_UPLOAD_NAME_LENGTH]
    return name or FALLBACK_NAME


def upload_notification_cache_key(link_uuid):
    return f"files:drop-notify:{link_uuid}"


def store_upload(link, upload, target, acting_user):
    """Store *upload*, dropped through *link*, in *target*, and keep in the
    file's history which link it came through. The file is its owner's."""
    from ..models import FileEvent
    from . import tree
    from .events import record_event
    from .names import available_file_name

    root = link.file
    name = available_file_name(root.owner, target, sanitize_upload_name(upload.name))
    # acting_user is the anonymous visitor on purpose: record_event
    # normalises it to NULL, so the audit trail never claims the owner
    # uploaded what a stranger dropped.
    node = tree.create_file(
        root.owner,
        name,
        parent=target,
        content=upload,
        group=root.group,
        acting_user=acting_user,
    )
    record_event(
        node,
        acting_user,
        FileEvent.Action.LINK_UPLOAD,
        {"link_uuid": str(link.uuid)},
    )
    return node


def schedule_upload_notification(link):
    """Arrange for one notification per burst of uploads on *link*.

    ``cache.add`` is the election: the first upload of a burst wins it and
    schedules the task, later ones find the key present and do nothing. The
    task deletes the key as its last action, so the window is exactly "first
    upload until the notification is sent". Letting the key expire on its own
    would both double-schedule (an upload between expiry and execution) and
    swallow uploads (one arriving after execution while the key still lived).
    """
    from django.conf import settings
    from django.core.cache import cache

    from ..tasks import notify_share_link_uploads

    window = settings.FILES_DROP_NOTIFY_WINDOW_SECONDS
    if not cache.add(upload_notification_cache_key(link.uuid), 1, timeout=window * 5):
        return None
    try:
        notify_share_link_uploads.apply_async(args=[str(link.uuid)], countdown=window)
    except Exception:
        # The bytes are already stored and the row is committed. A broker that
        # is down costs the owner a notification; it must not turn an accepted
        # upload into a 500.
        cache.delete(upload_notification_cache_key(link.uuid))
        logger.exception("Could not schedule the upload notification")
    return None
