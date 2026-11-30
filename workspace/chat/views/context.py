"""What the views of the module start from: the conversation or the message a
request is about, for a caller who is in that conversation."""

from django.http import Http404
from django.utils.translation import gettext_lazy
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from ..models import Conversation, ConversationMember, Message
from ..services.conversations import (
    get_active_membership,
    get_conversation_role,
    lock_conversation,
    user_conversation_ids,
)

GROUP_ADMINS_ONLY = gettext_lazy("Only group admins can do this.")


def wrong_kind(reason):
    """The refusal of what the kind of a conversation, or the author of a
    message, rules out. Neither ever changes, so the request is at fault: a
    400, where a 409 says to try again once the state has moved."""
    return ValidationError({"detail": reason})


def require_group_admin(user, conversation_uuid, not_a_group):
    """Refuse *user* unless they are an admin of this group.

    Read under ``lock_conversation``, so an admin demoted or removed meanwhile
    cannot act; the caller holds a transaction. *not_a_group* is what a
    conversation of another kind answers.
    """
    is_group = Conversation.objects.filter(
        pk=conversation_uuid, kind=Conversation.Kind.GROUP
    ).exists()
    if not is_group:
        raise wrong_kind(not_a_group)
    lock_conversation(conversation_uuid)
    role = get_conversation_role(user, conversation_uuid)
    if role != ConversationMember.Role.ADMIN:
        raise PermissionDenied(GROUP_ADMINS_ONLY)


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
