import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from django.test import SimpleTestCase

from workspace.common.compact_json import dump_compact


class DumpCompactTests(SimpleTestCase):
    def test_no_whitespace_and_accents_left_as_they_are(self):
        self.assertEqual(
            dump_compact({"title": "Réunion", "tags": [1, 2]}),
            '{"title":"Réunion","tags":[1,2]}',
        )

    def test_what_a_serializer_returns_is_written_as_text(self):
        identifier = uuid.uuid4()
        written = dump_compact(
            {
                "uuid": identifier,
                "at": datetime(2026, 12, 1, 10, 2, 11, tzinfo=UTC),
                "estimate": Decimal("1.5"),
            }
        )

        self.assertEqual(
            json.loads(written),
            {
                "uuid": str(identifier),
                "at": "2026-12-01T10:02:11Z",
                "estimate": "1.5",
            },
        )

    def test_a_number_no_browser_reads_is_refused(self):
        for value in (float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                dump_compact({"value": value})

    def test_a_value_json_cannot_carry_is_refused(self):
        with self.assertRaises(TypeError):
            dump_compact({"value": {1, 2}})
