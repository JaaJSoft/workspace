"""What the views of the module start from: the conversation or the message a
request is about, for a caller who is in that conversation."""

from django.http import Http404
from rest_framework.permissions import IsAuthenticated

from ..models import Message
from ..services.conversations import get_active_membership, user_conversation_ids


class ConversationMixin:
    """The conversation the path names, and the caller's membership of it.

    A conversation that does not exist and one the caller is not in answer the
    same 404, so nobody learns which uuids are conversations.
    """

    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.conversation_uuid = kwargs.get("conversation_uuid") or kwargs["uuid"]
        self.membership = get_active_membership(request.user, self.conversation_uuid)
        if self.membership is None:
            raise Http404


class MessageMixin:
    """The message the path names, in a conversation the caller is in.

    Unknown, or in a conversation they are not in: the same 404. A deleted
    message is found too - what may be done to it is each view's to say.
    """

    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.message = (
            Message.objects.select_related("conversation", "author__bot_profile")
            .filter(
                pk=kwargs["uuid"],
                conversation_id__in=user_conversation_ids(request.user),
            )
            .first()
        )
        if self.message is None:
            raise Http404

    def live_message(self):
        """The message, refused as missing once it has been deleted."""
        if self.message.deleted_at is not None:
            raise Http404
        return self.message
