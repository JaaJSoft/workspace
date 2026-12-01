import logging
import time
from datetime import timedelta

from django.utils import timezone

from workspace.common.uuids import parse_uuid_or_none
from workspace.core.sse_registry import SSEProvider, mailbox_head, read_user_events
from workspace.users.serializers import UserSummarySerializer

from .models import (
    Conversation,
    ConversationMember,
    Message,
    MessageInteraction,
    MessageLinkPreview,
    PinnedMessage,
    Reaction,
)
from .serializers import (
    MessageInteractionSerializer,
    MessageSerializer,
    with_message_relations,
)
from .services.conversations import get_unread_counts, user_conversation_ids
from .services.notifications import SSE_SLUG

logger = logging.getLogger(__name__)


def _split_resume_point(last_event_id):
    """``(mailbox position, last message uuid)`` of a chat resume point.

    Written ``<position>:<uuid>``, either side possibly empty. A side that
    does not parse is None, and its part of the stream starts afresh.
    """
    position, _, message = (last_event_id or "").rpartition(":")
    try:
        position = max(int(position), 0)
    except ValueError:
        position = None
    return position, parse_uuid_or_none(message) if message else None


class ChatSSEProvider(SSEProvider):
    events = frozenset(
        {
            "chat.call.ended",
            "chat.call.started",
            "chat.call_diagnostic_signal.sent",
            "chat.call_participant.joined",
            "chat.call_participant.left",
            "chat.call_participant.updated",
            "chat.call_signal.sent",
            "chat.conversation.read",
            "chat.conversation.updated",
            "chat.interaction.updated",
            "chat.link_preview.created",
            "chat.message.created",
            "chat.message.deleted",
            "chat.message.pinned",
            "chat.message.unpinned",
            "chat.message.updated",
            "chat.reaction.added",
            "chat.reaction.removed",
            "chat.typing.changed",
            "chat.unread.changed",
        }
    )

    def __init__(self, user, last_event_id):
        super().__init__(user, last_event_id)

        self._member_conv_ids = set(user_conversation_ids(user))
        mailbox_position, last_message_uuid = _split_resume_point(last_event_id)

        # Determine "since" timestamp. A malformed Last-Event-ID header
        # (non-UUID) must not crash the SSE stream with a ValidationError
        # -> 500: fall back to "now" just like an unknown UUID does.
        # Scope the lookup to this user's member conversations so a foreign
        # message UUID cannot leak its created_at into self._since (which
        # would suppress replay of the user's own messages older than that
        # timestamp - a cross-conversation timing oracle).
        self._since = timezone.now()
        self._last_message_id = None
        if last_message_uuid is not None:
            msg = (
                Message.objects.filter(
                    uuid=last_message_uuid, conversation_id__in=self._member_conv_ids
                )
                .only("created_at")
                .first()
            )
            if msg is not None:
                self._since = msg.created_at
                self._last_message_id = str(msg.uuid)

        # A stream opened again reads on from where it stood: nothing else
        # brings back a call signal queued while it was closed. A page that
        # just rendered starts at the head, having read the rest from the
        # database.
        self._mailbox_cursor = (
            mailbox_head(SSE_SLUG, user.id)
            if mailbox_position is None
            else mailbox_position
        )
        self._conv_titles = self._current_titles()
        self._seen_message_ids = set()
        self._seen_edit_keys = set()
        self._seen_delete_keys = set()
        self._seen_reaction_ids = set()
        self._seen_pin_ids = set()
        self._seen_link_preview_ids = set()
        self._seen_interaction_keys = set()
        self._last_unread_push = 0
        self._last_read_check = timezone.now()
        self._last_typing_state = {}

    def _current_titles(self):
        return dict(
            Conversation.objects.filter(uuid__in=self._member_conv_ids).values_list(
                "uuid", "title"
            )
        )

    def _resume_id(self, mailbox_position):
        return f"{mailbox_position}:{self._last_message_id or ''}"

    def resume_point(self):
        return self._resume_id(self._mailbox_cursor)

    def _queued_events(self):
        """What the mailbox holds past the cursor: call events, and the
        removals (a reaction taken back, an unpin) that delete their row and
        so leave nothing for a database query to find."""
        entries, self._mailbox_cursor = read_user_events(
            SSE_SLUG, self.user.id, self._mailbox_cursor
        )
        return [
            (event_type, data, self._resume_id(seq))
            for seq, event_type, data in entries
        ]

    def get_initial_events(self):
        # A failure is the caller's to log: it also has to say that its answer
        # is short of these counts.
        unread = get_unread_counts(self.user)
        self._last_unread_push = time.time()
        return [("chat.unread.changed", unread, None), *self._queued_events()]

    def poll(self, cache_value):
        events = []
        user_id = self.user.id

        # Typing - always check (independent of dirty flag)
        from .services.typing import get_typing_users

        typing_data = get_typing_users(self._member_conv_ids, exclude_user_id=user_id)
        if typing_data != self._last_typing_state:
            self._last_typing_state = typing_data
            events.append(("chat.typing.changed", typing_data, None))

        # Always read, like typing, so signaling latency stays low even on
        # idle (None) polls.
        events.extend(self._queued_events())

        # Only query for new events if dirty flag changed
        if cache_value is None:
            return events

        # Push updated unread counts (at most every 5 seconds)
        now = time.time()
        if now - self._last_unread_push >= 5:
            try:
                unread = get_unread_counts(self.user)
                events.append(("chat.unread.changed", unread, None))
            except Exception:
                logger.exception(
                    "Failed to send unread counts for user %s",
                    user_id,
                )
            self._last_unread_push = now

        # Refresh member conversation IDs
        self._member_conv_ids = set(user_conversation_ids(self.user))

        # Conversation title changes (AI regeneration, renames by other
        # members). Conversations entering the snapshot (new membership) don't
        # emit - the first message event already triggers a sidebar refresh.
        current_titles = self._current_titles()
        for conv_id, title in current_titles.items():
            if conv_id in self._conv_titles and self._conv_titles[conv_id] != title:
                data = {"uuid": str(conv_id), "title": title}
                events.append(("chat.conversation.updated", data, None))
        self._conv_titles = current_titles

        # New messages
        new_messages = list(
            with_message_relations(
                Message.objects.filter(
                    conversation_id__in=self._member_conv_ids,
                    created_at__gt=self._since,
                    deleted_at__isnull=True,
                )
                .exclude(author_id=user_id)
                .exclude(uuid__in=self._seen_message_ids)
            ).order_by("created_at")[:50]
        )
        for msg in new_messages:
            self._seen_message_ids.add(msg.uuid)
            data = {
                "uuid": str(msg.uuid),
                "conversation": str(msg.conversation_id),
                "message": MessageSerializer(msg).data,
            }
            self._last_message_id = str(msg.uuid)
            events.append(("chat.message.created", data, self.resume_point()))
            self._since = max(self._since, msg.created_at)

        # Edited messages
        edited_messages = (
            Message.objects.filter(
                conversation_id__in=self._member_conv_ids,
                edited_at__isnull=False,
                edited_at__gt=self._since - timedelta(seconds=5),
            )
            .exclude(author_id=user_id)
            .select_related("author")
            .order_by("edited_at")[:50]
        )
        for msg in edited_messages:
            edit_key = f"{msg.uuid}:{msg.edited_at.isoformat()}"
            if edit_key in self._seen_edit_keys:
                continue
            self._seen_edit_keys.add(edit_key)
            data = {
                "uuid": str(msg.uuid),
                "conversation": str(msg.conversation_id),
                "body": msg.body,
                "body_html": msg.body_html,
                "edited_at": msg.edited_at.isoformat(),
            }
            events.append(("chat.message.updated", data, None))

        # Interaction updates (someone answered an ask_user_question prompt)
        updated_interactions = (
            MessageInteraction.objects.filter(
                message__conversation_id__in=self._member_conv_ids,
                interacted_at__isnull=False,
                interacted_at__gt=self._since - timedelta(seconds=5),
            )
            .exclude(interacted_by_id=user_id)
            .select_related("message", "interacted_by")
            .order_by("interacted_at")[:50]
        )
        for interaction in updated_interactions:
            key = f"{interaction.uuid}:{interaction.interacted_at.isoformat()}"
            if key in self._seen_interaction_keys:
                continue
            self._seen_interaction_keys.add(key)
            data = {
                "uuid": str(interaction.uuid),
                "conversation": str(interaction.message.conversation_id),
                "message": str(interaction.message_id),
                "interaction": MessageInteractionSerializer(interaction).data,
            }
            events.append(("chat.interaction.updated", data, None))

        # Deleted messages
        deleted_messages = (
            Message.objects.filter(
                conversation_id__in=self._member_conv_ids,
                deleted_at__isnull=False,
                deleted_at__gt=self._since - timedelta(seconds=5),
            )
            .exclude(author_id=user_id)
            .order_by("deleted_at")[:50]
        )
        for msg in deleted_messages:
            del_key = str(msg.uuid)
            if del_key in self._seen_delete_keys:
                continue
            self._seen_delete_keys.add(del_key)
            data = {
                "uuid": str(msg.uuid),
                "conversation": str(msg.conversation_id),
            }
            events.append(("chat.message.deleted", data, None))

        # Reactions
        new_reactions = (
            Reaction.objects.filter(
                message__conversation_id__in=self._member_conv_ids,
                created_at__gt=self._since - timedelta(seconds=5),
            )
            .exclude(user_id=user_id)
            .exclude(uuid__in=self._seen_reaction_ids)
            .select_related("user", "message")
            .order_by("created_at")[:50]
        )
        for reaction in new_reactions:
            self._seen_reaction_ids.add(reaction.uuid)
            data = {
                "message": str(reaction.message.uuid),
                "conversation": str(reaction.message.conversation_id),
                "emoji": reaction.emoji,
                "user": dict(UserSummarySerializer(reaction.user).data),
            }
            events.append(("chat.reaction.added", data, None))

        # Pinned messages
        new_pins = (
            PinnedMessage.objects.filter(
                conversation_id__in=self._member_conv_ids,
                created_at__gt=self._since - timedelta(seconds=5),
            )
            .exclude(pinned_by_id=user_id)
            .exclude(uuid__in=self._seen_pin_ids)
            .select_related("pinned_by")
            .order_by("created_at")[:50]
        )
        for pin in new_pins:
            self._seen_pin_ids.add(pin.uuid)
            data = {
                "uuid": str(pin.message_id),
                "conversation": str(pin.conversation_id),
                "pinned_by": dict(UserSummarySerializer(pin.pinned_by).data),
            }
            events.append(("chat.message.pinned", data, None))

        # Link previews
        new_link_previews = (
            MessageLinkPreview.objects.filter(
                message__conversation_id__in=self._member_conv_ids,
                created_at__gt=self._since - timedelta(seconds=5),
            )
            .exclude(uuid__in=self._seen_link_preview_ids)
            .values_list("message__conversation_id", flat=True)
            .distinct()[:50]
        )
        lp_conv_ids = set(new_link_previews)
        if lp_conv_ids:
            recent_lp_ids = set(
                MessageLinkPreview.objects.filter(
                    message__conversation_id__in=lp_conv_ids,
                    created_at__gt=self._since - timedelta(seconds=5),
                ).values_list("uuid", flat=True)
            )
            self._seen_link_preview_ids |= recent_lp_ids
            for conv_id in lp_conv_ids:
                data = {"conversation": str(conv_id)}
                events.append(("chat.link_preview.created", data, None))

        # Read receipts: detect members who read conversations since last poll
        recent_reads = (
            ConversationMember.objects.filter(
                conversation_id__in=self._member_conv_ids,
                last_read_at__gt=self._last_read_check,
                left_at__isnull=True,
            )
            .exclude(user_id=user_id)
            .values_list("conversation_id", flat=True)
            .distinct()
        )
        read_conv_ids = set(recent_reads)
        if read_conv_ids:
            self._last_read_check = timezone.now()
            for conv_id in read_conv_ids:
                events.append(("chat.conversation.read", {"uuid": str(conv_id)}, None))

        return events
