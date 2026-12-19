"""What a soft-deleted message leaves behind, and how it is cleaned up.

Deleting a message only stamps ``deleted_at``: the row stays so the tombstone,
the reply quotes and the thread structure keep resolving, which also means no
``on_delete=CASCADE`` ever fires. Everything a member could still reach through
that row has to be erased by hand - that is what this module does.
"""

import logging
from types import SimpleNamespace

from django.core.files.storage import default_storage
from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.utils import timezone

from workspace.common.cache import invalidate_tags
from workspace.common.logging import scrub
from workspace.core.events import emit

from ..events import ConversationCleared, MessageDeleted
from ..models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
    MessageInteraction,
    MessageLinkPreview,
    PinnedMessage,
    Reaction,
)
from .conversations import lock_conversation
from .reactions import invalidate_quick_reactions
from .threads import recount_thread, retract_thread_reply

logger = logging.getLogger(__name__)


def lock_live_message(message):
    """Lock *message* until the transaction ends; False once it is deleted.

    A row hung off a message takes it first: a delete then purges that row or
    has already stamped the message, and the row is refused.
    """
    return (
        Message.objects.select_for_update()
        .filter(pk=message.pk, deleted_at__isnull=True)
        .exists()
    )


def can_delete_message(user, message, role):
    """Whether *user*, whose role in the message's conversation is *role*, may
    delete *message*.

    Its author may, anyone may take down a message of an assistant, and an
    admin of a group may remove any message of it. A direct message has no
    admin: there only the author decides. *message* needs ``author__bot_profile``
    and ``conversation`` selected.
    """
    if message.author_id == user.id or hasattr(message.author, "bot_profile"):
        return True
    return (
        role == ConversationMember.Role.ADMIN
        and message.conversation.kind == Conversation.Kind.GROUP
    )


@transaction.atomic
def soft_delete_message(message, *, actor=None):
    """Soft-delete *message*, retract what it counted for and say so; False
    if it already was."""
    if not _soft_delete(message):
        return False
    emit(MessageDeleted, message, actor=actor)
    return True


def _soft_delete(message):
    """The soft delete itself, announcing nothing: the service that asked for
    it does. False if the message already was deleted.

    The stamp is a conditional write: of two deletes racing on one message only
    the first runs the accounting below, which a second run would apply twice.
    """
    deleted_at = timezone.now()
    stamped = Message.objects.filter(pk=message.pk, deleted_at__isnull=True).update(
        deleted_at=deleted_at
    )
    if not stamped:
        return False
    message.deleted_at = deleted_at

    if message.thread_root_id:
        # A deleted reply must stop counting, or the parent advertises
        # replies the panel no longer shows. Deleting a root leaves its own
        # counters alone: its replies still exist and still belong to it.
        #
        # Its unread accounting is retracted for thread participants only,
        # mirroring delivery: the conversation-wide decrement below would
        # rob non-participants of unread they never gained for this reply.
        retract_thread_reply(message)
        recount_thread(message.thread_root)
    else:
        # Decrement unread_count for members who hadn't read this message
        ConversationMember.objects.filter(
            conversation_id=message.conversation_id,
            left_at__isnull=True,
            unread_count__gt=0,
        ).filter(
            Q(last_read_at__isnull=True) | Q(last_read_at__lt=message.created_at),
        ).exclude(user_id=message.author_id).update(
            unread_count=Greatest(F("unread_count") - 1, 0),
        )

    purge_message_content(message)
    return True


@transaction.atomic
def remove_message(message, *, actor=None):
    """Delete *message* for good, leaving no tombstone (a retried bot error),
    and say so.

    It goes through the soft delete first: a hard delete cascades the rows but
    would leave the unread and thread counters counting it, and its attachment
    blobs on storage.
    """
    # Deleting empties the instance: the event is told from what named it.
    removed = SimpleNamespace(
        uuid=message.pk,
        conversation_id=message.conversation_id,
        thread_root_id=message.thread_root_id,
    )
    _soft_delete(message)
    message.delete()
    emit(MessageDeleted, removed, actor=actor)


def purge_message_content(message):
    """Erase what a message being soft-deleted still exposes.

    That is its own text and the rows and blobs hanging off it. The Message
    row survives, stripped: the placeholder needs its author and timestamp,
    the quote blocks need its uuid, and the thread structure needs its
    ``reply_to``/``thread_root`` pointers. So do its ThreadParticipant rows -
    a deleted root still owns live replies, whose read state goes with them -
    and the shared ``LinkPreview`` cache, keyed by URL and owned by no message.
    """
    message.body = ""
    message.body_html = ""
    message.tool_data = None
    message.save(update_fields=["body", "body_html", "tool_data"])

    attachments = list(MessageAttachment.objects.filter(message=message))
    reactor_ids = set(
        Reaction.objects.filter(message=message).values_list("user_id", flat=True)
    )

    MessageAttachment.objects.filter(message=message).delete()
    Reaction.objects.filter(message=message).delete()
    MessageLinkPreview.objects.filter(message=message).delete()
    MessageInteraction.objects.filter(message=message).delete()
    PinnedMessage.objects.filter(message=message).delete()

    for user_id in reactor_ids:
        invalidate_quick_reactions(user_id)

    # Storage and cache are not transactional: touch them only once the rows
    # are really gone, or a rollback leaves live rows pointing at nothing.
    transaction.on_commit(lambda: discard_attachment_files(attachments))


def discard_attachment_files(attachments):
    """Drop attachment blobs and their metadata memo, best effort.

    Call from ``transaction.on_commit``: neither storage nor cache rolls back,
    so both must only be touched once the rows are really gone.
    """
    for attachment in attachments:
        # The download view memoises attachment metadata for 60s under this
        # tag. Bumping it is what makes the deleted row authoritative: without
        # it the 404 would only come from the blob having vanished below, so a
        # storage backend that refuses or defers the delete keeps serving it.
        invalidate_tags(f"att:{attachment.uuid}")
        if attachment.file:
            delete_attachment_blob(attachment.file.name)


def delete_attachment_blob(name):
    try:
        default_storage.delete(name)
    except OSError:
        logger.warning("Could not delete chat attachment %s", scrub(name))


def purge_deleted_message_backlog(
    *,
    messages,
    attachments,
    reactions,
    link_previews,
    interactions,
    pins,
    using=DEFAULT_DB_ALIAS,
):
    """Apply the purge to messages deleted before the purge existed.

    Called by migration 0029, which passes the historical models from the app
    registry; the tests pass the real ones. The body must therefore keep
    working against historical model classes: fields and managers only, no
    model methods and no properties.

    It deliberately skips the attachment metadata memo the live purge bumps.
    Reaching the cache would make `migrate` fail whenever Redis is unavailable,
    and a 60s memo self-heals long before anyone notices.
    """
    deleted = {"message__deleted_at__isnull": False}

    blob_names = [
        name
        for name in attachments.objects.using(using)
        .filter(**deleted)
        .values_list("file", flat=True)
        if name
    ]

    attachments.objects.using(using).filter(**deleted).delete()
    reactions.objects.using(using).filter(**deleted).delete()
    link_previews.objects.using(using).filter(**deleted).delete()
    interactions.objects.using(using).filter(**deleted).delete()
    pins.objects.using(using).filter(**deleted).delete()
    messages.objects.using(using).filter(deleted_at__isnull=False).update(
        body="", body_html="", tool_data=None
    )

    transaction.on_commit(lambda: [delete_attachment_blob(name) for name in blob_names])


def clear_conversation(conversation_id, *, actor=None):
    """Hard-delete every message of the conversation, for everyone in it,
    and say so."""
    with transaction.atomic():
        # A message posted meanwhile commits first or after the clear, never
        # between the snapshot and the delete that cascades to its attachments.
        lock_conversation(conversation_id)
        messages = Message.objects.filter(conversation_id=conversation_id)
        # Snapshot the attachments before the delete: their blobs and cached
        # metadata are cleared AFTER the DB transaction commits, or a rollback
        # would leave live rows pointing at missing files.
        attachments = list(MessageAttachment.objects.filter(message__in=messages))
        messages.delete()
        ConversationMember.objects.filter(
            conversation_id=conversation_id, left_at__isnull=True
        ).update(unread_count=0)
        transaction.on_commit(lambda: discard_attachment_files(attachments))
        emit(ConversationCleared, Conversation(pk=conversation_id), actor=actor)
