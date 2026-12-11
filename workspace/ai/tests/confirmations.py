"""Answering a confirmation question in a test, the way the chat records it."""

from uuid import uuid4

from django.contrib.auth import get_user_model

from workspace.ai.services.confirmation import APPROVING_OPTION
from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageInteraction,
)
from workspace.chat.services.interactions import answer_question


def answer(context, user, option_index=APPROVING_OPTION):
    """Post the question *context* holds and have *user* pick *option_index*.

    The question is stored under the uuid the confirmation minted, as
    ``post_bot_message`` stores it, and answered through the chat's own
    service. Returns the interaction.
    """
    bot = get_user_model().objects.create_user(username=f"bot-{uuid4().hex[:12]}")
    conversation = Conversation.objects.create(
        kind=Conversation.Kind.DM, created_by=user
    )
    for member in (user, bot):
        ConversationMember.objects.create(conversation=conversation, user=member)
    question = context["question"]
    message = Message.objects.create(
        conversation=conversation, author=bot, body=question["question"]
    )
    interaction = MessageInteraction.objects.create(
        uuid=context["question_uuid"],
        message=message,
        kind=MessageInteraction.Kind.QUESTION,
        payload=question,
    )
    answer_question(message, interaction, user, option_index)
    return interaction
