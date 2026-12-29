"""The events the chat module announces."""

from rest_framework import serializers

from workspace.common.serializers import InstantField
from workspace.core.events import ActorField, Event, user_summary

from .services.conversations import member_user_ids


class _AboutAMessage(Event):
    """Told to the people of the message's conversation."""

    uuid = serializers.UUIDField()
    conversation = serializers.UUIDField(source="conversation_id")

    @staticmethod
    def recipients(message, context):
        return member_user_ids(message.conversation_id)


class MessageCreated(_AboutAMessage):
    """What tells a reader where the message goes and whose it is. Its
    content is read through the API."""

    type = "chat.message.created"

    # ``system`` for a line the conversation keeps of what happened to it.
    kind = serializers.CharField()
    author = serializers.SerializerMethodField()
    # The message a thread hangs from, null outside one.
    thread_root = serializers.UUIDField(source="thread_root_id", allow_null=True)

    def get_author(self, message) -> dict:
        return user_summary(message.author)


class MessageUpdated(_AboutAMessage):
    """The message was edited: what it now says is read through the API."""

    type = "chat.message.updated"

    edited_at = InstantField()


class MessageDeleted(_AboutAMessage):
    type = "chat.message.deleted"

    # The thread whose count of replies it leaves, null outside one.
    thread_root = serializers.UUIDField(source="thread_root_id", allow_null=True)


class MessagePinned(_AboutAMessage):
    type = "chat.message.pinned"

    pinned_by = ActorField()


class MessageUnpinned(_AboutAMessage):
    type = "chat.message.unpinned"

    unpinned_by = ActorField()


class LinkPreviewGenerated(Event):
    """A message of the conversation got its link previews."""

    type = "chat.link_preview.generated"

    message = serializers.UUIDField(source="pk")
    conversation = serializers.UUIDField(source="conversation_id")

    @staticmethod
    def recipients(message, context):
        return member_user_ids(message.conversation_id)


class _AboutAReaction(Event):
    message = serializers.UUIDField(source="message_id")
    conversation = serializers.UUIDField(source="message.conversation_id")
    emoji = serializers.CharField()
    user = ActorField()

    @staticmethod
    def recipients(reaction, context):
        return member_user_ids(reaction.message.conversation_id)


class ReactionAdded(_AboutAReaction):
    type = "chat.reaction.added"


class ReactionRemoved(_AboutAReaction):
    type = "chat.reaction.removed"


class InteractionUpdated(Event):
    """Someone answered the question a message asks."""

    type = "chat.interaction.updated"

    uuid = serializers.UUIDField()
    conversation = serializers.UUIDField(source="message.conversation_id")
    message = serializers.UUIDField(source="message_id")
    interaction = serializers.SerializerMethodField()

    def get_interaction(self, interaction) -> dict:
        from .serializers import MessageInteractionSerializer

        return MessageInteractionSerializer(interaction).data

    @staticmethod
    def recipients(interaction, context):
        return member_user_ids(interaction.message.conversation_id)


class _AboutAConversation(Event):
    uuid = serializers.UUIDField(source="pk")

    @staticmethod
    def recipients(conversation, context):
        return member_user_ids(conversation.pk)


class ConversationCreated(_AboutAConversation):
    """A group or a direct message was made: its people find it in their
    list before anyone writes in it."""

    type = "chat.conversation.created"


class ConversationKept(_AboutAConversation):
    """A temporary conversation became one like any other, and joins the list
    of its person."""

    type = "chat.conversation.kept"


class ConversationDeleted(Event):
    """Gone with everything in it: with its last group, with the account of
    whoever made it, or purged once abandoned. Told to those who were in it,
    read before its rows went."""

    type = "chat.conversation.deleted"

    uuid = serializers.UUIDField()


class ConversationUpdated(_AboutAConversation):
    type = "chat.conversation.updated"

    title = serializers.CharField()
    description = serializers.CharField()


class ConversationRead(_AboutAConversation):
    """Its actor has read everything in the conversation."""

    type = "chat.conversation.read"


class ConversationCleared(_AboutAConversation):
    """Every message of the conversation is gone."""

    type = "chat.conversation.cleared"


class _AboutAMember(Event):
    """Told to the people of the conversation and to the member concerned,
    who is no longer one of them once taken out."""

    conversation = serializers.UUIDField(source="conversation_id")
    user = serializers.SerializerMethodField()

    def get_user(self, membership) -> dict:
        return user_summary(membership.user)

    @staticmethod
    def recipients(membership, context):
        return {*member_user_ids(membership.conversation_id), membership.user_id}


class MemberAdded(_AboutAMember):
    type = "chat.member.added"


class MemberRemoved(_AboutAMember):
    """Taken out by someone else, or by the groups the conversation follows."""

    type = "chat.member.removed"


class MemberLeft(_AboutAMember):
    type = "chat.member.left"


class MemberUpdated(_AboutAMember):
    """The member's role changed."""

    type = "chat.member.updated"

    role = serializers.CharField()


class TypingStarted(Event):
    """Its actor is typing: true for a few seconds, and nobody says when it ends."""

    type = "chat.typing.started"
    ephemeral = True
    skip_actor = True
    # A page shows a typist for 5 seconds; a stream without Redis reads every 5.
    lifetime = 10

    conversation = serializers.UUIDField(source="pk")
    user = ActorField()

    @staticmethod
    def recipients(conversation, context):
        return member_user_ids(conversation.pk)


class UnreadChanged(Event):
    """What the reader has not read: recounted by the stream, emitted by nobody."""

    type = "chat.unread.changed"

    total = serializers.IntegerField()
    conversations = serializers.DictField(child=serializers.IntegerField())
