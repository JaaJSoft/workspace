from unittest import mock

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from workspace.calls.models import Call, Participant
from workspace.calls.services.participants import (
    CallFull,
    drop_silent,
    enter,
    leave,
    report,
)
from workspace.calls.services.presence import FIRST_MEDIA_STATE
from workspace.calls.tasks import drop_silent as drop_silent_task
from workspace.chat.services.call_source import ConversationCalls
from workspace.core.sse_registry import log_head

from .base import CallTestCase, User, new_conversation, summary, told, types


class EnteringTests(CallTestCase):
    def test_the_first_one_in_starts_the_call(self):
        mine = self.enter(self.alice)

        self.call.refresh_from_db()
        self.assertIsNotNone(self.call.live_since)
        # Whoever starts it is told too: their other pages show it.
        for user in (self.alice, self.bob):
            started, joined = told(user)
            self.assertEqual(
                started,
                (
                    "calls.call.started",
                    {
                        "uuid": str(self.call.pk),
                        "source": {
                            "type": "conversation",
                            "uuid": str(self.conversation.pk),
                        },
                        "started_by": summary(self.alice),
                    },
                ),
            )
            self.assertEqual(joined[0], "calls.participant.joined")
            self.assertEqual(joined[1]["uuid"], str(mine.pk))
        self.assertEqual(told(self.carol), [])

    def test_the_next_one_joins_it(self):
        self.enter(self.alice)
        before = log_head(self.alice.pk)

        theirs = self.enter(self.bob)

        ((event_type, data),) = told(self.alice, after=before)
        self.assertEqual(event_type, "calls.participant.joined")
        self.assertTrue(data.pop("joined_at").endswith("Z"))
        self.assertEqual(
            data,
            {
                "uuid": str(theirs.pk),
                "call": str(self.call.pk),
                "user": summary(self.bob),
                "media_state": FIRST_MEDIA_STATE,
            },
        )
        self.assertEqual(self.call.participants.count(), 2)

    def test_a_second_page_takes_the_place_of_the_first(self):
        first = self.enter(self.alice)
        before = log_head(self.alice.pk)

        second = self.enter(self.alice)

        self.assertEqual(self.call.participants.get(), second)
        self.assertNotEqual(first.pk, second.pk)
        # The first page learns that it is out by its own uuid, and the call
        # it was alone in goes on.
        left, joined = told(self.alice, after=before)
        self.assertEqual(
            (left[0], left[1]["uuid"]), ("calls.participant.left", str(first.pk))
        )
        self.assertEqual(
            (joined[0], joined[1]["uuid"]),
            ("calls.participant.joined", str(second.pk)),
        )

    @override_settings(CHAT_CALL_MAX_PARTICIPANTS=1)
    def test_a_full_call_takes_nobody_more(self):
        mine = self.enter(self.alice)

        with self.assertRaises(CallFull):
            self.enter(self.bob)
        self.assertEqual(self.call.participants.get(), mine)

        # Coming in again is not one more, and a place somebody stopped
        # answering in is free.
        again = self.enter(self.alice)
        self.fall_silent(again)
        theirs = self.enter(self.bob)
        self.assertEqual(self.call.participants.get(), theirs)

    @override_settings(CHAT_CALL_MAX_PARTICIPANTS=1)
    def test_a_refusal_changes_nothing(self):
        self.enter(self.alice)
        before = log_head(self.alice.pk)

        with self.assertRaises(CallFull):
            self.enter(self.bob)

        self.assertEqual(told(self.alice, after=before), [])


class StayingTests(CallTestCase):
    def test_what_someone_sends_is_told_when_it_changes(self):
        mine = self.enter(self.alice)
        before = log_head(self.bob.pk)
        muted = {**FIRST_MEDIA_STATE, "audio": False}

        for media_state in (FIRST_MEDIA_STATE, muted, muted):
            self.committed(report, mine, media_state)

        self.assertEqual(
            told(self.bob, after=before),
            [
                (
                    "calls.participant.updated",
                    {
                        "uuid": str(mine.pk),
                        "call": str(self.call.pk),
                        "user": summary(self.alice),
                        "media_state": muted,
                    },
                )
            ],
        )

    @override_settings(CHAT_CALL_PRESENCE_TTL=60)
    def test_staying_keeps_someone_in(self):
        mine = self.enter(self.alice)
        self.fall_silent(mine)
        self.committed(report, mine, FIRST_MEDIA_STATE)

        self.committed(drop_silent)

        self.assertEqual(self.call.participants.get(), mine)


class LeavingTests(CallTestCase):
    def test_someone_leaves_and_the_others_go_on(self):
        self.enter(self.alice)
        theirs = self.enter(self.bob)
        before = log_head(self.alice.pk)

        self.committed(leave, theirs)

        self.assertEqual(
            told(self.alice, after=before),
            [
                (
                    "calls.participant.left",
                    {
                        "uuid": str(theirs.pk),
                        "call": str(self.call.pk),
                        "user": summary(self.bob),
                    },
                )
            ],
        )
        self.call.refresh_from_db()
        self.assertIsNotNone(self.call.live_since)

    def test_the_last_one_out_ends_the_call(self):
        mine = self.enter(self.alice)
        before = log_head(self.bob.pk)

        self.committed(leave, mine)

        left, (event_type, data) = told(self.bob, after=before)
        self.assertEqual(left[0], "calls.participant.left")
        self.assertEqual(event_type, "calls.call.ended")
        self.assertEqual(data["uuid"], str(self.call.pk))
        self.assertGreaterEqual(data["duration"], 0)
        self.call.refresh_from_db()
        self.assertIsNone(self.call.live_since)

    def test_leaving_twice_is_leaving_once(self):
        mine = self.enter(self.alice)
        self.committed(leave, mine)
        before = log_head(self.alice.pk)

        self.committed(leave, mine)

        self.assertEqual(told(self.alice, after=before), [])

    def test_the_same_call_starts_again(self):
        self.committed(leave, self.enter(self.alice))
        before = log_head(self.alice.pk)

        self.enter(self.bob)

        ((event_type, data), _joined) = told(self.alice, after=before)
        self.assertEqual(event_type, "calls.call.started")
        self.assertEqual(data["uuid"], str(self.call.pk))
        self.assertEqual(data["started_by"], summary(self.bob))


class SilenceTests(CallTestCase):
    def test_whoever_stops_answering_is_taken_out(self):
        self.enter(self.alice)
        theirs = self.enter(self.bob)
        self.fall_silent(theirs)
        before = log_head(self.alice.pk)

        self.committed(drop_silent)

        ((event_type, data),) = told(self.alice, after=before)
        self.assertEqual(event_type, "calls.participant.left")
        self.assertEqual(data["uuid"], str(theirs.pk))
        self.assertEqual(self.call.participants.count(), 1)

    def test_a_call_of_silent_people_ends(self):
        self.fall_silent(self.enter(self.alice), self.enter(self.bob))
        before = log_head(self.alice.pk)

        self.committed(drop_silent_task)

        self.assertEqual(
            types(told(self.alice, after=before)),
            ["calls.participant.left", "calls.participant.left", "calls.call.ended"],
        )
        self.assertFalse(Call.objects.filter(live_since__isnull=False).exists())

    def test_a_call_whose_last_account_is_gone_ends(self):
        dave = User.objects.create_user(username="dave")
        self.conversation.members.create(user=dave)
        self.enter(dave)
        dave.delete()
        before = log_head(self.alice.pk)

        self.committed(drop_silent)

        self.assertEqual(types(told(self.alice, after=before)), ["calls.call.ended"])

    def test_a_sweep_cut_short_changes_and_announces_nothing(self):
        mine = self.enter(self.alice)
        self.fall_silent(mine)
        before = log_head(self.alice.pk)

        with (
            mock.patch.object(ConversationCalls, "ended", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            self.committed(drop_silent)

        self.assertEqual(self.call.participants.get(), mine)
        self.assertEqual(told(self.alice, after=before), [])

    def test_a_sweep_costs_the_same_for_more_people(self):
        def cost(size):
            people = [
                User.objects.create_user(username=f"p{size}-{n}") for n in range(size)
            ]
            call = Call.objects.create(
                source_type="conversation", source_uuid=new_conversation(*people).pk
            )
            for user in people:
                enter(call, user)
            self.fall_silent(*call.participants.all())
            with CaptureQueriesContext(connection) as queries:
                drop_silent()
            self.assertFalse(Participant.objects.exists())
            return len(queries)

        self.assertEqual(cost(2), cost(5))
