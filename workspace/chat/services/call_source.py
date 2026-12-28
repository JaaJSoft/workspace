"""A conversation as what a call belongs to: who may be in it, the name it
goes by, and the line the conversation keeps of it."""

from django.conf import settings
from django.urls import reverse
from django.utils import timezone, translation

from workspace.calls.sources import CallSource
from workspace.core.events import emit

from ..events import MessageUpdated
from ..models import Conversation, Message
from .call_labels import system_call_label
from .conversations import (
    callable_conversations,
    display_name_for,
    dm_partners,
    member_user_ids,
)
from .posting import post_message
from .system_messages import CALL


class ConversationCalls(CallSource):
    slug = "conversation"

    def rows(self, user):
        return callable_conversations(user)

    def audience(self, uuid):
        return member_user_ids(uuid)

    def names(self, uuids, user):
        partners = dm_partners(user, uuids)
        return {
            conversation.pk: display_name_for(
                conversation.kind, conversation.title, partners.get(conversation.pk)
            )
            for conversation in Conversation.objects.filter(pk__in=uuids)
        }

    def url(self, uuid):
        return reverse("chat_ui:conversation", args=[uuid])

    def started(self, call, actor):
        facts = {"type": CALL, "call": str(call.uuid), "state": "active"}
        # A call moves no unread counter and rings no bell.
        post_message(
            Conversation.objects.get(pk=call.source_uuid),
            actor,
            _stored_text(facts),
            deliver=False,
            kind=Message.Kind.SYSTEM,
            tool_data=facts,
        )

    def ended(self, call, seconds):
        line = (
            Message.objects.filter(
                conversation_id=call.source_uuid,
                created_at__gte=call.live_since,
                kind=Message.Kind.SYSTEM,
                tool_data__call=str(call.uuid),
            )
            .order_by("-created_at")
            .first()
        )
        # Cleared with the rest of the conversation meanwhile.
        if line is None:
            return
        line.tool_data = {
            **line.tool_data,
            "state": "ended",
            "duration_seconds": seconds,
        }
        line.body = _stored_text(line.tool_data)
        line.edited_at = timezone.now()
        line.save(update_fields=["tool_data", "body", "edited_at"])
        emit(MessageUpdated, line)


def _stored_text(facts):
    """The line as the row keeps it: once for every member, so in the source
    language. What each of them reads is made from the facts."""
    with translation.override(settings.LANGUAGE_CODE):
        return system_call_label(facts)
