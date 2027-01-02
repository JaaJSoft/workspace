from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from workspace.ai.models import AITask
from workspace.ai.services.confirmation import (
    CONFIRM_OPTIONS,
    _pending_key,
    consume_bound_confirmation,
    request_bound_confirmation,
    request_confirmation,
)
from workspace.ai.services.responses import post_bot_message
from workspace.ai.tool_registry import ToolError
from workspace.chat.models import Conversation, ConversationMember, MessageInteraction
from workspace.chat.services.interactions import answer_question

from .agents import asked_text, reply
from .confirmations import answer
from .test_responses import _run

User = get_user_model()
CONVERSATION = "11111111-1111-1111-1111-111111111111"


class RequestConfirmationTests(SimpleTestCase):
    def test_asks_the_question_and_halts_the_loop(self):
        context = {}
        result = asked_text(request_confirmation(context, "Cancel the standup?"))

        self.assertEqual(context["question"]["question"], "Cancel the standup?")
        self.assertEqual(context["question"]["options"], CONFIRM_OPTIONS)
        self.assertTrue(context["stop_after_round"])
        self.assertIn("confirm=true", result)

    def test_first_question_of_a_round_wins(self):
        context = {}
        request_confirmation(context, "First?")
        result = asked_text(request_confirmation(context, "Second?"))

        self.assertEqual(context["question"]["question"], "First?")
        self.assertTrue(context["stop_after_round"])
        # The result must name the prompt the user can actually see, or the
        # model treats their answer to "First?" as approval of "Second?".
        self.assertIn("First?", result)
        self.assertNotIn("Second?", result)


class BoundConfirmationTests(TestCase):
    """The action-bound variant: the payload is pinned server-side.

    ``request_confirmation`` trusts the model to repeat the same call. Where
    a changed argument on the confirming call would be worse than no
    confirmation at all, the payload is stored instead and the model only
    ever holds an opaque token.
    """

    def setUp(self):
        self.user = User.objects.create_user(username="confirmer", password="pw")

    def tearDown(self):
        cache.clear()

    def _pin(self, context=None, user=None, conversation_id=CONVERSATION, **payload):
        return request_bound_confirmation(
            context if context is not None else {},
            "Send this?",
            action="test.write",
            user=user or self.user,
            conversation_id=conversation_id,
            payload=payload or {"to": "alice@example.test"},
        )

    def _approved(self, **payload):
        """A token whose question the user answered with its approving option."""
        context = {}
        token = self._pin(context, **payload)
        answer(context, self.user)
        return token

    def _redeem(self, token):
        return consume_bound_confirmation("test.write", self.user, CONVERSATION, token)

    def test_pinning_halts_the_loop_and_returns_the_payload_once_approved(self):
        context = {}
        token = self._pin(context, to="alice@example.test")

        self.assertTrue(context["stop_after_round"])
        self.assertEqual(context["question"]["question"], "Send this?")
        answer(context, self.user)
        self.assertEqual(self._redeem(token), {"to": "alice@example.test"})

    def test_an_unanswered_question_redeems_nothing_and_spends_the_token(self):
        # The user ignored the question and wrote something else: the token
        # is in the model's tool history, and nothing said yes.
        context = {}
        token = self._pin(context)

        self.assertIsNone(self._redeem(token))
        answer(context, self.user)
        self.assertIsNone(self._redeem(token), "a later yes must not revive it")

    def test_a_declined_question_redeems_nothing(self):
        context = {}
        token = self._pin(context)
        answer(context, self.user, option_index=1)

        self.assertIsNone(self._redeem(token))

    def test_only_the_user_the_token_was_minted_for_can_approve_it(self):
        context = {}
        token = self._pin(context)
        someone_else = User.objects.create_user(username="member", password="pw")
        answer(context, someone_else)

        self.assertIsNone(self._redeem(token))

    def test_a_token_is_single_use(self):
        token = self._approved()
        consume_bound_confirmation("test.write", self.user, CONVERSATION, token)
        self.assertIsNone(
            consume_bound_confirmation("test.write", self.user, CONVERSATION, token)
        )

    def test_only_one_of_two_racing_callers_gets_the_payload(self):
        # Two responses can redeem the same token at once - the user clicking
        # the confirm option twice starts two generations, on two workers.
        # Reading the pin is not the claim; deleting it is, and exactly one
        # caller wins that.
        token = self._approved()
        pinned = cache.get(_pending_key("test.write", token))

        with patch("workspace.ai.services.confirmation.cache.get", return_value=pinned):
            first = consume_bound_confirmation(
                "test.write", self.user, CONVERSATION, token
            )
            second = consume_bound_confirmation(
                "test.write", self.user, CONVERSATION, token
            )

        self.assertIsNotNone(first)
        self.assertIsNone(second, "the loser of the race must not send anything")

    def test_a_token_is_bound_to_its_action(self):
        token = self._approved()
        self.assertIsNone(
            consume_bound_confirmation("other.write", self.user, CONVERSATION, token)
        )

    def test_a_token_is_bound_to_its_user(self):
        stranger = User.objects.create_user(username="stranger", password="pw")
        token = self._approved()
        self.assertIsNone(
            consume_bound_confirmation("test.write", stranger, CONVERSATION, token)
        )

    def test_a_token_is_bound_to_its_conversation(self):
        token = self._approved()
        self.assertIsNone(
            consume_bound_confirmation(
                "test.write", self.user, "22222222-2222-2222-2222-222222222222", token
            )
        )

    def test_a_pin_bound_to_no_question_redeems_nothing(self):
        # Pinned before tokens recorded their question: nothing can prove the
        # user approved it, and it must be refused rather than raise.
        cache.set(
            _pending_key("test.write", "legacy"),
            {"user_id": self.user.pk, "conversation_id": CONVERSATION, "payload": {}},
        )
        self.assertIsNone(self._redeem("legacy"))

    def test_an_unknown_token_is_simply_absent(self):
        self.assertIsNone(
            consume_bound_confirmation("test.write", self.user, CONVERSATION, "nope")
        )
        self.assertIsNone(
            consume_bound_confirmation("test.write", self.user, CONVERSATION, "")
        )

    def test_nothing_is_pinned_when_another_question_holds_the_round(self):
        context = {"question": {"question": "First?", "options": ["a", "b"]}}
        with self.assertRaises(ToolError) as caught:
            self._pin(context)

        self.assertIn("First?", caught.exception.reason)
        self.assertNotIn("question_uuid", context)
        # The round still halts - the other question is the one the user sees.
        self.assertTrue(context["stop_after_round"])
        self.assertEqual(context["question"]["question"], "First?")

    def test_custom_options_replace_the_default_pair(self):
        context = {}
        request_bound_confirmation(
            context,
            "Send this?",
            action="test.write",
            user=self.user,
            conversation_id=CONVERSATION,
            payload={},
            options=["Yes, send it", "No, keep it as a draft"],
        )
        self.assertEqual(
            context["question"]["options"], ["Yes, send it", "No, keep it as a draft"]
        )
        self.assertNotEqual(context["question"]["options"], CONFIRM_OPTIONS)

    def test_the_question_carries_the_preview_of_what_it_approves(self):
        preview = {"details": [{"label": "To", "value": "a@x.test"}], "text": "Hi"}
        context = {}
        request_bound_confirmation(
            context,
            "Send this?",
            action="test.write",
            user=self.user,
            conversation_id=CONVERSATION,
            payload={},
            preview=preview,
        )
        self.assertEqual(context["question"]["preview"], preview)


class ConfirmationThroughTheChatTests(TestCase):
    """The question a token was minted for, posted and answered for real."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.bot = User.objects.create_user(username="bot", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.bot)

    def tearDown(self):
        cache.clear()

    def _ask(self):
        context = {}
        token = request_bound_confirmation(
            context,
            "Send this?",
            action="test.write",
            user=self.user,
            conversation_id=self.conv.uuid,
            payload={"to": "alice@example.test"},
        )
        ai_task = AITask.objects.create(owner=self.user, task_type=AITask.TaskType.CHAT)
        _, message = post_bot_message(
            self.conv, self.bot, _run(reply("Send this?"), context=context), ai_task
        )
        return token, message, MessageInteraction.objects.get(message=message)

    def _redeem(self, token):
        return consume_bound_confirmation(
            "test.write", self.user, self.conv.uuid, token
        )

    def test_the_approving_option_redeems_the_token(self):
        token, message, interaction = self._ask()
        answer_question(message, interaction, self.user, 0)

        self.assertEqual(self._redeem(token), {"to": "alice@example.test"})

    def test_no_cancel_redeems_nothing(self):
        token, message, interaction = self._ask()
        answer_question(message, interaction, self.user, 1)

        self.assertIsNone(self._redeem(token))
