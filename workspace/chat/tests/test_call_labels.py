from django.test import SimpleTestCase
from django.utils import translation

from workspace.chat.services.call_labels import (
    call_duration_label,
    format_duration,
    system_call_label,
)


class CallLabelTests(SimpleTestCase):
    def test_a_duration_reads_at_its_own_scale(self):
        for seconds, label in (
            (0, "0s"),
            (45, "45s"),
            (60, "1 min"),
            (12 * 60 + 5, "12 min"),
            (3600, "1 h 00"),
            (3665, "1 h 01"),
        ):
            with self.subTest(seconds=seconds):
                self.assertEqual(format_duration(seconds), label)

    def test_a_line_reads_in_the_language_of_its_reader(self):
        ended = {"state": "ended", "duration_seconds": 45}
        with translation.override("fr"):
            self.assertEqual(system_call_label({"state": "active"}), "Appel démarré")
            self.assertEqual(system_call_label(ended), "Appel terminé - 45 s")
            self.assertEqual(call_duration_label(ended), "45 s")
        with translation.override("en"):
            self.assertEqual(system_call_label(ended), "Call ended - 45s")

    def test_a_call_whose_length_nobody_knows_does_not_say(self):
        ended = {"state": "ended"}
        self.assertEqual(system_call_label(ended), "Call ended")
        self.assertEqual(call_duration_label(ended), "")
