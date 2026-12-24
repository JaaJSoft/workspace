"""Service helpers for file/folder sharing operations.

These wrap the FileShare / FileShareLink ORM mutations so callers
(viewsets, REST endpoints, tasks) get consistent event recording for
free. Notification dispatch stays in the calling layer because the
'who to notify' decision depends on context (a sync-time mutation
might want to skip notifications, a user request always sends them).
"""

from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from rest_framework.exceptions import APIException

from ..models import File, FileEvent, FileShare, FileShareLink
from ..queries import owned_share_links
from .events import record_event

# Ceilings of the columns the caps land in. Above them PostgreSQL raises a
# DataError and SQLite silently stores an oversized row, so refuse the value
# here rather than at the database.
MAX_FILE_BYTES_CEILING = 9223372036854775807  # PositiveBigIntegerField
MAX_FILE_COUNT_CEILING = 2147483647  # PositiveIntegerField


class ShareLinkRuleError(APIException):
    """Share link parameters refused before anything was created.

    A DRF exception so the endpoint answers 400 through the default handler.
    The view must not catch a broad ValueError and echo its text: that is how
    an internal message reaches a response.
    """

    status_code = 400
    default_code = "invalid_share_link"
    default_detail = gettext_lazy("Invalid share link parameters.")


def _share_target(target_user, target_group, target_project):
    """Validate that exactly one target was given; return its row filter and
    the event payload naming it."""
    given = [t for t in (target_user, target_group, target_project) if t is not None]
    if len(given) != 1:
        raise ValueError(
            "share_file needs exactly one of target_user, target_group, target_project"
        )
    if target_user is not None:
        return (
            {"shared_with": target_user},
            {
                "shared_with_id": target_user.pk,
                "shared_with_username": target_user.username,
            },
        )
    if target_group is not None:
        return (
            {"shared_with_group": target_group},
            {
                "shared_with_group_id": target_group.pk,
                "shared_with_group_name": target_group.name,
            },
        )
    return (
        {"shared_with_project": target_project},
        {
            "shared_with_project_id": str(target_project.pk),
            "shared_with_project_name": target_project.name,
        },
    )


def _target_of(share):
    return _share_target(
        share.shared_with, share.shared_with_group, share.shared_with_project
    )


def share_file(
    file_obj,
    *,
    target_user=None,
    target_group=None,
    target_project=None,
    permission,
    acting_user,
):
    """Share a file with a user, a group or a project, or update an existing
    share's permission.

    Returns ``(share, created, permission_changed)``:
      - ``share`` is the FileShare row (created or updated).
      - ``created`` is True only when a brand-new share was inserted.
      - ``permission_changed`` is True when an existing share's permission
        was updated; False otherwise (including when ``created`` is True).
    """
    if file_obj.node_type == File.NodeType.SHORTCUT:
        raise ValueError("A shortcut cannot be shared, only what it opens.")
    target, payload = _share_target(target_user, target_group, target_project)
    share, created = FileShare.objects.get_or_create(
        file=file_obj,
        **target,
        defaults={"shared_by": acting_user, "permission": permission},
    )
    if created:
        record_event(
            file_obj,
            acting_user,
            FileEvent.Action.SHARED,
            {**payload, "permission": permission},
        )
        return share, True, False

    changed = change_share_permission(
        share, permission=permission, acting_user=acting_user
    )
    return share, False, changed


def change_share_permission(share, *, permission, acting_user):
    """Change what *share* allows; returns whether that changed anything.

    Raises ``FileShare.DoesNotExist`` when the share was removed since it was
    read: whoever gave it up or lost it is never granted the file again.
    """
    old_permission = share.permission
    if permission == old_permission:
        return False
    if not FileShare.objects.filter(pk=share.pk).update(permission=permission):
        raise FileShare.DoesNotExist
    share.permission = permission
    _, payload = _target_of(share)
    record_event(
        share.file,
        acting_user,
        FileEvent.Action.SHARE_PERMISSION_CHANGED,
        {**payload, "old_permission": old_permission, "new_permission": permission},
    )
    return True


def unshare_file(
    file_obj, *, target_user=None, target_group=None, target_project=None, acting_user
):
    """Remove a user, group or project share. Returns the number of rows
    deleted (0 or 1)."""
    target, payload = _share_target(target_user, target_group, target_project)
    deleted, _ = FileShare.objects.filter(file=file_obj, **target).delete()
    if deleted:
        record_event(file_obj, acting_user, FileEvent.Action.UNSHARED, payload)
    return deleted


def remove_share(share, *, acting_user):
    """Remove *share* itself, not one made since for the same target. Returns
    whether it was still there."""
    deleted, _ = FileShare.objects.filter(pk=share.pk).delete()
    if not deleted:
        return False
    _, payload = _target_of(share)
    record_event(share.file, acting_user, FileEvent.Action.UNSHARED, payload)
    return True


def with_own_share(nodes, user):
    """*nodes* annotated with ``has_own_share``: whether *user* is named by a
    share of the node, theirs to give up (the `remove_own_share` action)."""
    return nodes.annotate(
        has_own_share=Exists(
            FileShare.objects.filter(shared_with=user, file_id=OuterRef("pk"))
        )
    )


def create_share_link(
    file_obj,
    *,
    acting_user,
    password="",
    expires_at=None,
    mode=FileShareLink.Mode.READ,
    max_file_bytes=None,
    max_file_count=None,
):
    """Create a public share link, optionally password-protected and time-limited.

    A file target is read-only by construction: there is nowhere to upload to.
    Only a folder can carry a mode that accepts anonymous writes.
    """
    if file_obj.node_type == File.NodeType.SHORTCUT:
        raise ShareLinkRuleError(
            gettext("A shortcut cannot be shared, only what it opens.")
        )
    mode = mode or FileShareLink.Mode.READ
    if mode not in FileShareLink.Mode.values:
        raise ShareLinkRuleError("Unknown share link mode.")
    if mode != FileShareLink.Mode.READ and file_obj.node_type != File.NodeType.FOLDER:
        raise ShareLinkRuleError(
            gettext("Only a folder can accept uploads through a share link.")
        )
    for cap, ceiling in (
        (max_file_bytes, MAX_FILE_BYTES_CEILING),
        (max_file_count, MAX_FILE_COUNT_CEILING),
    ):
        if cap is None:
            continue
        if cap < 1:
            raise ShareLinkRuleError(gettext("A cap must be a positive number."))
        if cap > ceiling:
            raise ShareLinkRuleError(
                gettext("A cap is larger than this server can store.")
            )

    link = FileShareLink.objects.create(
        file=file_obj,
        created_by=acting_user,
        password=make_password(password) if password else "",
        expires_at=expires_at,
        mode=mode,
        max_file_bytes=max_file_bytes,
        max_file_count=max_file_count,
    )
    record_event(
        file_obj,
        acting_user,
        FileEvent.Action.LINK_CREATED,
        {
            "link_uuid": str(link.uuid),
            "mode": link.mode,
            "has_password": link.has_password,
            "has_expiry": link.expires_at is not None,
        },
    )
    return link


def share_link_url(request, link):
    """The address *link* opens at, on the host *request* came through."""
    return request.build_absolute_uri(
        reverse("files_ui:shared_file", kwargs={"token": link.token})
    )


def revoke_share_link(file_obj, *, link_uuid, acting_user):
    """Revoke a public share link by uuid. Returns the number of rows deleted (0 or 1)."""
    deleted, _ = FileShareLink.objects.filter(
        uuid=link_uuid,
        file=file_obj,
    ).delete()
    if deleted:
        record_event(
            file_obj,
            acting_user,
            FileEvent.Action.LINK_REVOKED,
            {
                "link_uuid": str(link_uuid),
            },
        )
    return deleted


def _revoke_links(links, *, acting_user):
    """Delete *links*, their file loaded, each with its line in the file's
    history. Returns how many went: one revoked since they were read already
    has its line."""
    if not links:
        return 0
    with transaction.atomic():
        held = set(
            FileShareLink.objects.select_for_update()
            .filter(pk__in=[link.pk for link in links])
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        FileShareLink.objects.filter(pk__in=held).delete()
        for link in links:
            if link.pk not in held:
                continue
            record_event(
                link.file,
                acting_user,
                FileEvent.Action.LINK_REVOKED,
                {"link_uuid": str(link.uuid)},
            )
    return len(held)


def revoke_expired_share_links(user):
    """Delete the public links *user* manages that are past their expiry.
    Returns how many went."""
    expired = owned_share_links(user).filter(expires_at__lte=timezone.now())
    return _revoke_links(list(expired.select_related("file")), acting_user=user)


def revoke_group_share_links(*, user_ids, group_ids):
    """Delete the public links *user_ids* created on nodes of *group_ids*.

    For members leaving those groups: they lose their rights on the group's
    nodes, the nodes they created included, so a link they made there must
    stop handing the nodes out. Returns the number of links deleted.
    """
    links = list(
        FileShareLink.objects.filter(
            created_by_id__in=user_ids, file__group_id__in=group_ids
        ).select_related("file")
    )
    return _revoke_links(links, acting_user=None)


def revoke_group_shares(*, user_ids, group_ids):
    """Delete the shares *user_ids* made on nodes of *group_ids*.

    For members leaving those groups, like ``revoke_group_share_links``: a
    share they made there would keep handing the node to its target. Returns
    the deleted shares, their file and target loaded, for the caller to notify.
    """
    shares = list(
        FileShare.objects.filter(
            shared_by_id__in=user_ids, file__group_id__in=group_ids
        ).select_related(
            "file",
            "shared_by",
            "shared_with",
            "shared_with_group",
            "shared_with_project",
        )
    )
    if not shares:
        return []
    FileShare.objects.filter(pk__in=[share.pk for share in shares]).delete()
    for share in shares:
        _, payload = _target_of(share)
        record_event(share.file, None, FileEvent.Action.UNSHARED, payload)
    return shares
