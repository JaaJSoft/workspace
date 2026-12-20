"""The search box's language, read apart from any database."""

from datetime import date

from django.test import SimpleTestCase

from workspace.mail.services.search_query import MailQuery, QueryError, parse_query


class ParseQueryTests(SimpleTestCase):
    def test_words_alone_are_the_text(self):
        self.assertEqual(
            parse_query("quarterly invoice"), MailQuery(text="quarterly invoice")
        )

    def test_operators_are_taken_out_of_the_words(self):
        query = parse_query("invoice from:alice to:bob@example.com march")

        self.assertEqual(query.text, "invoice march")
        self.assertEqual(query.senders, ("alice",))
        self.assertEqual(query.recipients, ("bob@example.com",))

    def test_a_quoted_value_keeps_its_spaces(self):
        query = parse_query('from:"Alice Martin" in:"Archives/2024" label:"To do"')

        self.assertEqual(query.senders, ("Alice Martin",))
        self.assertEqual(query.folders, ("Archives/2024",))
        self.assertEqual(query.labels, ("To do",))
        self.assertEqual(query.text, "")

    def test_an_operator_twice_keeps_both_values(self):
        self.assertEqual(parse_query("from:alice from:bob").senders, ("alice", "bob"))

    def test_a_second_day_replaces_the_first(self):
        query = parse_query("after:2026-01-01 after:2026-02-01")
        self.assertEqual(query.after, date(2026, 2, 1))

    def test_every_flag_given_is_kept(self):
        self.assertEqual(
            parse_query("is:unread is:starred").flags, {"unread", "starred"}
        )

    def test_operator_names_ignore_case(self):
        query = parse_query("FROM:alice Has:Attachment IS:UNREAD")

        self.assertEqual(query.senders, ("alice",))
        self.assertEqual(query.flags, {"attachment", "unread"})

    def test_flags(self):
        self.assertEqual(
            parse_query("has:attachment is:unread is:starred").flags,
            {"attachment", "unread", "starred"},
        )
        self.assertEqual(parse_query("has:attachments").flags, {"attachment"})

    def test_days_in_either_form(self):
        query = parse_query("after:2026-03-01 before:2026/03/31")

        self.assertEqual(query.after, date(2026, 3, 1))
        self.assertEqual(query.before, date(2026, 3, 31))

    def test_an_unknown_operator_stays_words(self):
        self.assertEqual(parse_query("meeting at 10:30").text, "meeting at 10:30")
        self.assertEqual(
            parse_query("see https://example.com").text, "see https://example.com"
        )

    def test_place_operators_name_a_place(self):
        self.assertTrue(parse_query("in:sent").names_a_place)
        self.assertTrue(parse_query("label:work").names_a_place)
        self.assertFalse(parse_query("from:alice is:unread").names_a_place)

    def test_a_value_it_cannot_take_is_refused(self):
        for query in ("before:yesterday", "after:2026-13-01", "has:link", "is:spam"):
            with self.subTest(query=query), self.assertRaises(QueryError):
                parse_query(query)

    def test_a_day_past_what_a_datetime_holds_is_refused(self):
        # The bounds of 9999-12-31, or of 0001-01-01 east of UTC, overflow.
        for query in ("before:9999-12-31", "after:9999-12-31", "after:0001-01-01"):
            with self.subTest(query=query), self.assertRaises(QueryError):
                parse_query(query)

    def test_the_refusal_names_the_operator(self):
        with self.assertRaisesMessage(QueryError, "before:"):
            parse_query("before:soon")
