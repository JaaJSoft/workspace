"""Drafts: a message being written, kept in the Drafts folder of its account.

A save answers at once: the request side (`start_draft`, `take_over`,
`save_draft`, `discard_draft`) writes rows only and queues `mail.flush_draft`,
whose `flush_draft` brings the server in line with the newest version. Two
invariants of every draft live here and nowhere else: a draft carries its Bcc
in the header (the only place it survives the IMAP round-trip), and its
threading headers come from a stored parent rather than from the caller.
"""

import logging
from uuid import UUID

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from imapclient.exceptions import IMAPClientError

from workspace.common.closing import close_all
from workspace.common.logging import scrub

from ..models import MailDraft, MailFolder, MailMessage
from ..queries import special_folder

logger = logging.getLogger(__name__)

# What a version of a draft holds, as the API takes it.
CONTENT_FIELDS = (
    "to",
    "cc",
    "bcc",
    "subject",
    "body_text",
    "body_html",
    "reply_to",
    "in_reply_to",
    "attachments",
)


def content_of(fields):
    """The content fields among `fields`, as the row stores them."""
    content = {key: fields[key] for key in CONTENT_FIELDS if key in fields}
    if content.get("in_reply_to") is not None:
        content["in_reply_to"] = str(content["in_reply_to"])
    if "attachments" in content:
        content["attachments"] = [str(uuid) for uuid in content["attachments"]]
    return content


def drafts_folder(account):
    return special_folder(account, MailFolder.FolderType.DRAFTS)


def stored_draft(account, message_uuid):
    """The live message of the account's Drafts folder carrying this uuid, or
    None. Only that folder: the UID of a message filed elsewhere is another
    draft's number in Drafts."""
    folder = drafts_folder(account)
    if folder is None or message_uuid is None:
        return None
    return MailMessage.objects.filter(
        uuid=message_uuid, account=account, folder=folder, deleted_at__isnull=True
    ).first()


def start_draft(account):
    """A new draft of `account`, with nothing saved yet."""
    from .smtp import mint_message_id

    return MailDraft.objects.create(
        account=account, message_id=mint_message_id(account)
    )


def take_over(message):
    """The draft that goes on with `message`, a stored draft of the Drafts
    folder: the one already doing so, or a new one.

    Every copy of a draft carries its Message-ID, so the stored one's is kept
    when it can be searched for. Without it, the stored copy is removed by
    its UID once the first save lands.
    """
    from .imap_messages import searchable_message_id
    from .smtp import mint_message_id

    existing = MailDraft.objects.filter(copy=message, discarded=False).first()
    if existing is not None:
        return existing
    message_id = message.message_id.strip()
    if not message_id or not searchable_message_id(message_id):
        message_id = mint_message_id(message.account)
    return MailDraft.objects.create(
        account=message.account, message_id=message_id, copy=message
    )


def save_draft(draft, content):
    """Make `content` the newest version of `draft` and queue its save.

    Returns the draft as it stands once the version is recorded. The save
    itself runs in `mail.flush_draft`, which a burst of saves shares: it
    stores the newest version and skips the ones it superseded.
    """
    MailDraft.objects.filter(pk=draft.pk).update(
        content=content,
        revision=F("revision") + 1,
        status=MailDraft.Status.PENDING,
        failure="",
        updated_at=timezone.now(),
    )
    _queue_flush(draft)
    draft.refresh_from_db()
    return draft


def discard_draft(draft):
    """Drop `draft` and every copy of it.

    The copies leave the folder's listing at once. On the server they go in
    `mail.flush_draft`, after whatever save of the draft is still running,
    which would otherwise put a copy back.
    """
    from .counts import refresh_folder_counts

    with transaction.atomic():
        MailDraft.objects.filter(pk=draft.pk).update(
            discarded=True,
            content=None,
            revision=F("revision") + 1,
            status=MailDraft.Status.PENDING,
            failure="",
            updated_at=timezone.now(),
        )
        folder = drafts_folder(draft.account)
        if folder is not None and _retire_copies(draft, folder):
            refresh_folder_counts(folder)
    _queue_flush(draft)


def _queue_flush(draft):
    from ..tasks import flush_draft as flush_draft_task

    draft_uuid = str(draft.pk)
    transaction.on_commit(lambda: flush_draft_task.delay(draft_uuid))


def has_unflushed(draft_uuid, handled_revision):
    """Whether `draft_uuid` got a version past `handled_revision`, the last
    one a run of `flush_draft` looked at."""
    return MailDraft.objects.filter(
        pk=draft_uuid, revision__gt=handled_revision
    ).exists()


def flush_draft(draft_uuid):
    """Bring the server in line with the draft: its newest version stored and
    the copies before it gone, or, once discarded, every copy gone.

    Runs in a task, one at a time per draft. Returns the revision it handled,
    None when the draft is gone or its account is no longer active.
    """
    draft = (
        MailDraft.objects.select_related("account", "account__owner", "copy")
        .filter(pk=draft_uuid, account__is_active=True)
        .first()
    )
    if draft is None:
        return None
    revision = draft.revision
    if draft.discarded:
        _remove(draft)
        return revision
    if draft.saved_revision >= revision:
        return revision

    folder = drafts_folder(draft.account)
    if folder is None:
        _fail(draft, revision, MailDraft.Failure.NO_DRAFTS_FOLDER)
        return revision
    MailDraft.objects.filter(pk=draft.pk, revision=revision).update(
        status=MailDraft.Status.RUNNING
    )
    failure = _store(draft, folder)
    if failure:
        _fail(draft, revision, failure)
        return revision

    copy = (
        MailMessage.objects.filter(
            folder=folder, message_id=draft.message_id, deleted_at__isnull=True
        )
        .order_by("-imap_uid")
        .first()
    )
    landed = MailDraft.objects.filter(pk=draft.pk, revision=revision).update(
        copy=copy,
        saved_revision=revision,
        status=MailDraft.Status.COMPLETED,
        failure="",
    )
    if not landed:
        # A newer version came in meanwhile, and the next run stores it.
        MailDraft.objects.filter(pk=draft.pk).update(copy=copy)
    return revision


def _store(draft, folder):
    """APPEND the draft's newest version and sync the folder. Returns the
    failure that kept it off the server, or "" once it landed."""
    from .imap_messages import store_draft
    from .imap_sync import sync_folder_messages

    account = draft.account
    built = _build(draft)
    if built is None:
        return MailDraft.Failure.ATTACHMENT_GONE
    try:
        store_draft(
            account, folder, built, draft.message_id, _replaced_uid(draft, folder)
        )
    except Exception as error:
        logger.warning(
            "Failed to save draft to %s for %s: %s",
            scrub(folder.name),
            scrub(account.email),
            scrub(str(error)),
        )
        return _failure_of(error)
    try:
        sync_folder_messages(account, folder)
    except Exception as error:
        # The copy is on the server: the next sync of the folder brings it.
        logger.warning(
            "Failed to sync %s after a draft save for %s: %s",
            scrub(folder.name),
            scrub(account.email),
            scrub(str(error)),
        )
    return ""


def _failure_of(error):
    from .imap_connection import ConnectionLost

    if isinstance(error, IMAPClientError) and not isinstance(error, ConnectionLost):
        return MailDraft.Failure.REFUSED
    return MailDraft.Failure.UNREACHABLE


def _build(draft):
    """The draft's newest version as the bytes of a message, or None when one
    of its attachments can no longer be read."""
    from ..queries import resolve_reachable_attachments
    from .smtp import build_draft_message
    from .threads import reply_headers

    account = draft.account
    content = draft.content or {}
    # Checked again here: the request that named them may be minutes old.
    attachments = resolve_reachable_attachments(
        account.owner, [UUID(value) for value in content.get("attachments") or []]
    )
    if attachments is None:
        return None
    in_reply_to, references = reply_headers(account, content.get("in_reply_to"))
    handles = []
    try:
        for attachment in attachments:
            try:
                handle = attachment.content.open("rb")
            except FileNotFoundError, OSError:
                return None
            handle.name = attachment.filename
            handle.content_type = attachment.content_type
            handles.append(handle)
        return build_draft_message(
            account,
            to=content.get("to"),
            subject=content.get("subject", ""),
            body_text=content.get("body_text", ""),
            body_html=content.get("body_html", ""),
            cc=content.get("cc"),
            bcc=content.get("bcc"),
            reply_to=content.get("reply_to", ""),
            attachments=handles,
            # Drafts are re-parsed from IMAP when reopened, and both Drafts
            # and Sent are readable by the account owner alone.
            include_bcc=True,
            in_reply_to=in_reply_to,
            references=references,
            message_id=draft.message_id,
        )
    finally:
        close_all(handles)


def _replaced_uid(draft, folder):
    """The UID of the stored copy the draft knows of, when it is still one of
    `folder`: the draft it took over may carry another Message-ID."""
    copy = draft.copy
    if copy is None or copy.folder_id != folder.pk or copy.deleted_at is not None:
        return None
    return copy.imap_uid


def _fail(draft, revision, failure):
    MailDraft.objects.filter(pk=draft.pk, revision=revision).update(
        status=MailDraft.Status.FAILED, failure=failure
    )


def _remove(draft):
    """Expunge every copy of a discarded draft, then drop its row.

    The row goes even when the server refuses: the user is done with the
    draft, and a copy left behind comes back with the next sync as any
    message of the folder.
    """
    from .counts import refresh_folder_counts
    from .imap_messages import remove_draft

    account = draft.account
    folder = drafts_folder(account)
    if folder is not None:
        copy = draft.copy
        replaced_uid = copy.imap_uid if copy and copy.folder_id == folder.pk else None
        try:
            remove_draft(account, folder, draft.message_id, replaced_uid)
        except Exception as error:
            logger.warning(
                "Failed to remove a discarded draft from %s for %s: %s",
                scrub(folder.name),
                scrub(account.email),
                scrub(str(error)),
            )
        else:
            # A save that was running when the draft was discarded synced
            # its copy in after the discard retired the others.
            if _retire_copies(draft, folder):
                refresh_folder_counts(folder)
    draft.delete()


def _retire_copies(draft, folder):
    """Take the draft's copies out of the folder's listing. Returns how many
    were still in it."""
    copies = Q(message_id=draft.message_id)
    if draft.copy_id is not None:
        copies |= Q(pk=draft.copy_id)
    now = timezone.now()
    return MailMessage.objects.filter(
        copies, folder=folder, deleted_at__isnull=True
    ).update(deleted_at=now, updated_at=now)
