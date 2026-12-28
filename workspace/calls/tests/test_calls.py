import uuid

from django.db import connection
from django.test.utils import CaptureQueriesContext

from workspace.calls.models import Call
from workspace.calls.services.calls import call_of, discard, with_people
from workspace.calls.services.presence import FIRST_MEDIA_STATE
from workspace.core.sse_registry import log_head

from .base import CallTestCase, new_conversation, told


class CallOfTests(CallTestCase):
    def test_a_conversation_has_one_call(self):
        conversation = new_conversation(self.alice, self.bob)

        call, created = call_of(self.alice, "conversation", conversation.pk)
        again, created_again = call_of(self.bob, "conversation", conversation.pk)

        self.assertEqual((created, created_again), (True, False))
        self.assertEqual(call, again)

    def test_a_row_out_of_reach_has_none(self):
        elsewhere = new_conversation(self.carol)
        before = Call.objects.count()

        for source_type, source_uuid in (
            ("conversation", elsewhere.pk),
            ("conversation", uuid.uuid4()),
            ("elsewhere", self.conversation.pk),
        ):
            with self.subTest(source_type=source_type):
                self.assertEqual(
                    call_of(self.alice, source_type, source_uuid), (None, False)
                )
        self.assertEqual(Call.objects.count(), before)


class WithPeopleTests(CallTestCase):
    def test_a_call_carries_who_answers_in_it(self):
        mine = self.enter(self.alice)
        self.fall_silent(self.enter(self.bob))

        (call,) = with_people(self.alice, [self.call])

        self.assertEqual(call.people, [mine])
        self.assertEqual(call.people[0].media_state, FIRST_MEDIA_STATE)

    def test_a_call_carries_what_it_belongs_to(self):
        standup = new_conversation(self.alice, self.bob, title="Standup")
        other, _ = call_of(self.alice, "conversation", standup.pk)

        calls = with_people(self.alice, [self.call, other])

        self.assertEqual(
            [(call.source_name, call.source_url) for call in calls],
            [
                ("Launch", f"/chat/{self.conversation.pk}"),
                ("Standup", f"/chat/{standup.pk}"),
            ],
        )

    def test_more_calls_cost_no_more_queries(self):
        def cost(calls):
            for call in calls:
                self.enter(self.alice, call)
            with CaptureQueriesContext(connection) as queries:
                with_people(self.alice, calls)
            return len(queries)

        others = [
            call_of(self.alice, "conversation", new_conversation(self.alice).pk)[0]
            for _ in range(3)
        ]

        self.assertEqual(cost([self.call]), cost(others))


class DiscardTests(CallTestCase):
    def discard(self):
        self.committed(discard, "conversation", self.conversation.pk)

    def test_the_call_under_way_ends_for_everyone(self):
        self.enter(self.alice)
        before = log_head(self.bob.pk)

        self.discard()

        ((event_type, data),) = told(self.bob, after=before)
        self.assertEqual(event_type, "calls.call.ended")
        self.assertEqual(data["uuid"], str(self.call.pk))
        self.assertFalse(Call.objects.filter(pk=self.call.pk).exists())

    def test_an_empty_call_goes_without_a_word(self):
        self.discard()

        self.assertEqual(told(self.bob), [])
        self.assertFalse(Call.objects.filter(pk=self.call.pk).exists())

    def test_a_conversation_nobody_called_from_has_nothing_to_end(self):
        Call.objects.all().delete()

        self.discard()

        self.assertEqual(told(self.alice), [])
