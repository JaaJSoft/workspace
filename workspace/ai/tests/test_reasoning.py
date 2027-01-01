from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from workspace.ai.services.reasoning import (
    AUTO,
    REASONING_TOKENS,
    ReasoningEffort,
    effort_for,
)
from workspace.users.services.settings import set_setting

User = get_user_model()


class ReasoningEffortTests(SimpleTestCase):
    def test_every_level_has_its_room_and_a_higher_one_has_more(self):
        room = [REASONING_TOKENS[level] for level in ReasoningEffort]

        self.assertEqual(room, sorted(set(room)))


class EffortForTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="thinker")

    def _keeps(self, preferences):
        set_setting(self.user, "chat", "preferences", preferences)

    def test_somebody_who_picked_nothing_gets_medium(self):
        self.assertEqual(effort_for(self.user), "medium")

        # Another preference, a level that no longer exists, a broken row.
        for kept in ({"compactMessageView": True}, {"reasoningEffort": "max"}, "x"):
            with self.subTest(kept=kept):
                self._keeps(kept)
                self.assertEqual(effort_for(self.user), "medium")

    def test_the_level_kept_in_chat_holds(self):
        self._keeps({"reasoningEffort": "none"})

        self.assertEqual(effort_for(self.user), "none")

    def test_what_the_request_says_comes_first(self):
        self._keeps({"reasoningEffort": "low"})

        self.assertEqual(effort_for(self.user, "high"), "high")
        self.assertIsNone(effort_for(self.user, AUTO))

    def test_auto_leaves_it_to_the_model(self):
        self._keeps({"reasoningEffort": "auto"})

        self.assertIsNone(effort_for(self.user))
        self.assertEqual(effort_for(self.user, "high"), "high")
