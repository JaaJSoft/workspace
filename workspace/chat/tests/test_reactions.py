import json
import re
from datetime import timedelta
from html import unescape
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    Reaction,
)
from workspace.chat.services.reactions import (
    DEFAULT_QUICK_REACTIONS,
    QUICK_REACTIONS_LIMIT,
    invalidate_quick_reactions,
    quick_reactions_for,
)

User = get_user_model()


class QuickReactionsServiceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(
            username="alice", email="a@test.com", password="pw"
        )
        self.bob = User.objects.create_user(
            username="bob", email="b@test.com", password="pw"
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.alice)
        ConversationMember.objects.create(conversation=self.conv, user=self.bob)

    def tearDown(self):
        cache.clear()

    def _msg(self):
        return Message.objects.create(
            conversation=self.conv, author=self.alice, body="x"
        )

    def _react(self, user, emoji, *, days_ago=0):
        # created_at is auto_now_add, so override it with a direct UPDATE.
        r = Reaction.objects.create(message=self._msg(), user=user, emoji=emoji)
        if days_ago:
            Reaction.objects.filter(pk=r.pk).update(
                created_at=timezone.now() - timedelta(days=days_ago)
            )
        return r

    def test_no_history_returns_defaults(self):
        self.assertEqual(quick_reactions_for(self.alice), DEFAULT_QUICK_REACTIONS)

    def test_most_used_emoji_ranks_first(self):
        for _ in range(3):
            self._react(self.alice, "🔥")
        self._react(self.alice, "🎯")
        result = quick_reactions_for(self.alice)
        self.assertEqual(result[0], "🔥")
        self.assertEqual(result[1], "🎯")
        self.assertEqual(len(result), QUICK_REACTIONS_LIMIT)

    def test_defaults_pad_without_duplicates(self):
        # 👍 is also a default; it must appear once, ranked by usage.
        for _ in range(2):
            self._react(self.alice, "👍")
        self._react(self.alice, "🔥")
        result = quick_reactions_for(self.alice)
        self.assertEqual(result[0], "👍")
        self.assertIn("🔥", result)
        self.assertEqual(len(result), QUICK_REACTIONS_LIMIT)
        self.assertEqual(len(set(result)), QUICK_REACTIONS_LIMIT)

    def test_reaction_outside_window_is_ignored(self):
        self._react(self.alice, "🔥", days_ago=40)
        self.assertEqual(quick_reactions_for(self.alice), DEFAULT_QUICK_REACTIONS)

    def test_other_users_history_does_not_count(self):
        for _ in range(3):
            self._react(self.bob, "🔥")
        self.assertEqual(quick_reactions_for(self.alice), DEFAULT_QUICK_REACTIONS)

    def test_result_is_cached_until_invalidated(self):
        with patch(
            "workspace.chat.services.reactions._compute_quick_reactions",
            wraps=lambda user: list(DEFAULT_QUICK_REACTIONS),
        ) as mock_compute:
            quick_reactions_for(self.alice)
            quick_reactions_for(self.alice)
            self.assertEqual(mock_compute.call_count, 1)  # second call hit cache
            invalidate_quick_reactions(self.alice.id)
            quick_reactions_for(self.alice)
            self.assertEqual(
                mock_compute.call_count, 2
            )  # recomputed after invalidation

    def test_reacting_through_the_api_invalidates_cache(self):
        self.client.force_login(self.alice)
        msg = self._msg()
        # Prime the cache (no history yet -> defaults).
        self.assertEqual(quick_reactions_for(self.alice), DEFAULT_QUICK_REACTIONS)
        resp = self.client.put(_reaction_url(msg, "🔥"))
        self.assertEqual(resp.status_code, 204)
        # Cache was invalidated, so the freshly-used emoji now leads the list.
        self.assertEqual(quick_reactions_for(self.alice)[0], "🔥")


def _reaction_url(message, emoji):
    return reverse(
        "chat-message-reaction", kwargs={"uuid": message.uuid, "emoji": emoji}
    )


class ReactionEndpointTests(APITestCase):
    """PUT and DELETE /api/v1/chat/messages/<uuid>/reactions/<emoji>"""

    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.alice)
        ConversationMember.objects.create(conversation=self.conv, user=self.bob)
        self.message = Message.objects.create(
            conversation=self.conv, author=self.bob, body="x"
        )
        self.client.force_authenticate(self.alice)

    def tearDown(self):
        cache.clear()

    def _emojis(self, user):
        return list(
            Reaction.objects.filter(message=self.message, user=user).values_list(
                "emoji", flat=True
            )
        )

    def test_put_sets_the_reaction_and_answers_nothing(self):
        resp = self.client.put(_reaction_url(self.message, "👍"))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        self.assertEqual(self._emojis(self.alice), ["👍"])

    def test_spaces_around_the_emoji_are_not_stored(self):
        # 32 characters once trimmed: the column holds it, the padding never does.
        emoji = "x" * 32
        resp = self.client.put(_reaction_url(self.message, f" {emoji} "))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self._emojis(self.alice), [emoji])

    def test_putting_the_same_reaction_twice_keeps_one(self):
        self.client.put(_reaction_url(self.message, "👍"))
        resp = self.client.put(_reaction_url(self.message, "👍"))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self._emojis(self.alice), ["👍"])

    def test_delete_takes_the_caller_s_own_reaction_off(self):
        Reaction.objects.create(message=self.message, user=self.alice, emoji="👍")
        Reaction.objects.create(message=self.message, user=self.bob, emoji="👍")
        resp = self.client.delete(_reaction_url(self.message, "👍"))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        self.assertEqual(self._emojis(self.alice), [])
        self.assertEqual(self._emojis(self.bob), ["👍"])

    def test_deleting_a_reaction_that_is_not_there_is_still_204(self):
        for _ in range(2):
            resp = self.client.delete(_reaction_url(self.message, "👍"))
            self.assertEqual(resp.status_code, 204)

    def test_one_person_holds_several_emojis_on_a_message(self):
        self.client.put(_reaction_url(self.message, "👍"))
        self.client.put(_reaction_url(self.message, "🔥"))
        self.assertEqual(sorted(self._emojis(self.alice)), sorted(["👍", "🔥"]))

    def test_the_message_then_lists_the_reaction_with_its_user(self):
        self.client.put(_reaction_url(self.message, "👍"))
        message = self.client.get(f"/api/v1/chat/messages/{self.message.uuid}").json()
        [reaction] = message["reactions"]
        self.assertEqual(reaction["emoji"], "👍")
        self.assertEqual(reaction["user"]["id"], self.alice.id)
        self.assertTrue(reaction["created_at"].endswith("Z"))

    def test_an_emoji_longer_than_the_column_is_refused_by_name(self):
        for method in ("put", "delete"):
            with self.subTest(method=method):
                resp = getattr(self.client, method)(
                    _reaction_url(self.message, "x" * 33)
                )
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.data), ["emoji"])
        self.assertEqual(self._emojis(self.alice), [])
        resp = self.client.put(_reaction_url(self.message, "x" * 32))
        self.assertEqual(resp.status_code, 204)

    def test_a_deleted_message_takes_no_reaction(self):
        Message.objects.filter(pk=self.message.pk).update(deleted_at=timezone.now())
        resp = self.client.put(_reaction_url(self.message, "👍"))
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(self._emojis(self.alice), [])

    def test_a_message_deleted_while_the_request_ran_takes_no_reaction(self):
        from workspace.chat.services.deletion import soft_delete_message
        from workspace.chat.views import messages as message_views

        validate = message_views.EMOJI.run_validation

        def deleted_meanwhile(value):
            soft_delete_message(Message.objects.get(pk=self.message.pk))
            return validate(value)

        with patch.object(
            message_views.EMOJI, "run_validation", side_effect=deleted_meanwhile
        ):
            resp = self.client.put(_reaction_url(self.message, "👍"))
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(self._emojis(self.alice), [])


class ReactionBadgeEscapingTests(TestCase):
    """A reaction's emoji is free text and lands inside the badge's JS handler."""

    # The browser decodes HTML entities before Alpine evaluates the attribute,
    # so the handler must still be a single call once &#x27; is a quote again.
    HANDLER = re.compile(r"toggleReaction\('((?:[^'\\]|\\.)*)', '((?:[^'\\]|\\.)*)'\)")

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        self.msg = Message.objects.create(conversation=conv, author=self.bob, body="x")

    def _handler(self):
        html = Template("{% load chat_tags %}{% render_reactions msg user %}").render(
            Context({"msg": self.msg, "user": self.bob})
        )
        return unescape(re.search(r'@click="([^"]*)"', html).group(1))

    def test_emoji_cannot_break_out_of_the_handler(self):
        payload = "');alert(1);//"
        Reaction.objects.create(message=self.msg, user=self.alice, emoji=payload)
        match = self.HANDLER.fullmatch(self._handler())
        self.assertIsNotNone(match, self._handler())
        self.assertEqual(json.loads(f'"{match.group(1)}"'), str(self.msg.uuid))
        self.assertEqual(json.loads(f'"{match.group(2)}"'), payload)

    def test_plain_emoji_round_trips(self):
        Reaction.objects.create(message=self.msg, user=self.alice, emoji="👍")
        match = self.HANDLER.fullmatch(self._handler())
        self.assertEqual(json.loads(f'"{match.group(2)}"'), "👍")
