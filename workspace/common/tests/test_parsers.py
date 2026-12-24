import io

from django.test import SimpleTestCase
from rest_framework.exceptions import ParseError

from workspace.common.parsers import StrictJSONParser


def parse(body):
    return StrictJSONParser().parse(io.BytesIO(body))


class StrictJSONParserTests(SimpleTestCase):
    def test_reads_a_body(self):
        self.assertEqual(
            parse('{"name": "Réunion", "size": 3}'.encode()),
            {"name": "Réunion", "size": 3},
        )

    def test_a_whole_surrogate_pair_is_a_character(self):
        self.assertEqual(parse(rb'["\ud83d\ude00"]'), ["\U0001f600"])

    def test_an_escaped_backslash_is_not_a_surrogate(self):
        self.assertEqual(parse(rb'["\\ud800"]'), ["\\ud800"])

    def test_half_a_surrogate_pair_is_refused(self):
        for body in (rb'"\ud800"', rb'{"a": [{"b": "x\uDC00"}]}', rb'{"\ud800": 1}'):
            with self.subTest(body=body), self.assertRaises(ParseError):
                parse(body)

    def test_not_a_number_is_refused(self):
        for body in (b"NaN", b"[Infinity]", b"[-Infinity]"):
            with self.subTest(body=body), self.assertRaises(ParseError):
                parse(body)

    def test_a_body_nested_past_the_stack_is_refused(self):
        depth = 1_000_000
        with self.assertRaises(ParseError):
            parse(b"[" * depth + b"]" * depth)
