"""A chat service says what it wrote, whoever called it.

A request is one caller among others: an assistant's tool, a task or a
script that edits, deletes or clears through the same service is announced
the same. These call the services with no request at all.
"""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageInteraction,
)
from workspace.chat.services.conversations import set_generated_title
from workspace.chat.services.deletion import (
    clear_conversation,
    remove_message,
    soft_delete_message,
)
from workspace.chat.services.editing import edit_message
from workspace.chat.services.interactions import AlreadyAnswered, answer_question
from workspace.chat.services.typing import started_typing
from workspace.chat.tests.stream import told

User = get_user_model()


class ChatServicesAnnounceTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Team", created_by=self.alice
        )
        for user in (self.alice, self.bob):
            ConversationMember.objects.create(conversation=self.conversation, user=user)
        self.message = Message.objects.create(
            conversation=self.conversation, author=self.alice, body="hi"
        )

    def tearDown(self):
        cache.clear()

    def _about_the_message(self):
        return {
            "uuid": str(self.message.uuid),
            "conversation": str(self.conversation.uuid),
        }

    def _types(self, user):
        return [event_type for event_type, _data in told(user.pk)]

    def test_an_edited_message(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(edit_message(self.message, "hello", actor=self.alice))

        [(event_type, data)] = told(self.bob.pk)
        self.assertEqual(event_type, "chat.message.updated")
        self.assertEqual(data["uuid"], str(self.message.uuid))

    def test_an_edit_that_lands_on_a_deleted_message_says_nothing(self):
        soft_delete_message(self.message)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertFalse(edit_message(self.message, "hello", actor=self.alice))

        self.assertEqual(told(self.bob.pk), [])

    def test_a_deleted_message_is_said_once(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(soft_delete_message(self.message, actor=self.alice))
            # A second delete finds it deleted: no news.
            self.assertFalse(soft_delete_message(self.message, actor=self.alice))

        self.assertEqual(
            told(self.bob.pk), [("chat.message.deleted", self._about_the_message())]
        )

    def test_a_message_removed_for_good_is_named_as_it_was(self):
        """The deletion takes the identifier off the instance: the event
        still names the message that went."""
        about = self._about_the_message()
        with self.captureOnCommitCallbacks(execute=True):
            remove_message(self.message, actor=self.alice)

        self.assertFalse(Message.objects.filter(pk=about["uuid"]).exists())
        self.assertEqual(told(self.bob.pk), [("chat.message.deleted", about)])

    def test_a_cleared_conversation(self):
        with self.captureOnCommitCallbacks(execute=True):
            clear_conversation(self.conversation.pk, actor=self.alice)

        self.assertEqual(self._types(self.bob), ["chat.conversation.cleared"])

    def test_someone_typing_is_told_to_the_others_alone(self):
        with self.captureOnCommitCallbacks(execute=True):
            started_typing(self.conversation.pk, self.alice)

        self.assertEqual(self._types(self.bob), ["chat.typing.started"])
        self.assertEqual(told(self.alice.pk), [])

    def test_a_generated_title_is_said_and_leaves_no_line(self):
        with self.captureOnCommitCallbacks(execute=True):
            set_generated_title(self.conversation, "Roadmap")

        self.assertEqual(self._types(self.bob), ["chat.conversation.updated"])
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.title, "Roadmap")
        # Nobody renamed anything: the conversation keeps no line of it.
        self.assertFalse(
            Message.objects.filter(
                conversation=self.conversation, kind=Message.Kind.SYSTEM
            ).exists()
        )


class AnsweredQuestionTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Team", created_by=self.alice
        )
        for user in (self.alice, self.bob):
            ConversationMember.objects.create(conversation=self.conversation, user=user)
        self.question = Message.objects.create(
            conversation=self.conversation, author=self.bob, body="Which one?"
        )
        self.interaction = MessageInteraction.objects.create(
            message=self.question,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"options": ["Tea", "Coffee"]},
        )

    def tearDown(self):
        cache.clear()

    def _types(self, user):
        return [event_type for event_type, _data in told(user.pk)]

    def test_an_answer_is_posted_and_the_question_said_answered(self):
        with self.captureOnCommitCallbacks(execute=True):
            answer_uuid, posted = answer_question(
                self.question, self.interaction, self.alice, 1
            )

        self.assertTrue(posted)
        answer = Message.objects.get(pk=answer_uuid)
        self.assertEqual(
            (answer.body, answer.reply_to_id), ("Coffee", self.question.pk)
        )
        self.assertEqual(
            self._types(self.bob),
            ["chat.message.created", "chat.interaction.updated"],
        )

    def test_the_same_choice_again_writes_and_says_nothing(self):
        first, _posted = answer_question(self.question, self.interaction, self.alice, 1)
        with self.captureOnCommitCallbacks(execute=True):
            again, posted = answer_question(
                self.question, self.interaction, self.alice, 1
            )

        self.assertFalse(posted)
        self.assertEqual(str(again), str(first))
        self.assertEqual(told(self.bob.pk), [])

    def test_another_answer_is_refused(self):
        answer_question(self.question, self.interaction, self.alice, 1)
        with self.assertRaises(AlreadyAnswered):
            answer_question(self.question, self.interaction, self.bob, 0)
