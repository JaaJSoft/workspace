from django.test import SimpleTestCase

from workspace.ai.services.reasoning import REASONING_TOKENS, ReasoningEffort


class ReasoningEffortTests(SimpleTestCase):
    def test_every_level_has_its_room_and_a_higher_one_has_more(self):
        room = [REASONING_TOKENS[level] for level in ReasoningEffort]

        self.assertEqual(room, sorted(set(room)))
