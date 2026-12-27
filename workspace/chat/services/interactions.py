"""Answering the question an assistant put to a conversation."""

from django.db import transaction
from django.utils import timezone

from workspace.common.html_text import html_to_text
from workspace.core.events import emit

from ..events import InteractionUpdated
from ..models import MessageInteraction
from .posting import post_message
from .rendering import render_message_body


class AlreadyAnswered(Exception):
    """Someone else answered the question, or the same person another way."""


def question_to_show(interaction):
    """The question to write above the options of *interaction*, or an empty
    string when its message reads as that question already.

    The message is compared as it is displayed, not as it was written:
    Markdown can drop characters of an address or a file name, and the reader
    then has not seen what they are asked to approve.
    """
    question = (interaction.payload or {}).get("question") or ""
    displayed = html_to_text(interaction.message.body_html)
    return "" if displayed.split() == question.split() else question


def answer_question(question, interaction, user, option_index):
    """Answer *interaction*, the question *question* carries, with its option
    *option_index* in *user*'s name: ``(answer uuid, posted)``.

    The option is posted as a message replying to the question, and the
    question is said to be answered. The same person repeating the same
    choice is handed the answer they already posted, and nothing is written.
    Any other second answer raises ``AlreadyAnswered``.
    """
    option = interaction.payload["options"][option_index]
    with transaction.atomic():
        locked = MessageInteraction.objects.select_for_update().get(pk=interaction.pk)
        if locked.interacted_at is not None:
            same_user = locked.interacted_by_id == user.id
            same_choice = (locked.state or {}).get("selected_index") == option_index
            if not (same_user and same_choice):
                raise AlreadyAnswered
            return locked.state["answer_message_id"], False
        answer = post_message(
            question.conversation,
            user,
            option,
            body_html=render_message_body(option),
            reply_to=question,
        )
        locked.interacted_at = timezone.now()
        locked.interacted_by = user
        locked.state = {
            "selected_index": option_index,
            "answer_message_id": str(answer.uuid),
        }
        locked.save(update_fields=["interacted_at", "interacted_by", "state"])
        emit(InteractionUpdated, locked, actor=user)
    return answer.pk, True
