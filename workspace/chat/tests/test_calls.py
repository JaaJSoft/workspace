from unittest import mock
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from workspace.chat.models import (
    CallParticipant,
    CallSession,
    Conversation,
    ConversationMember,
    Message,
)
from workspace.chat.services import calls
from workspace.chat.tests.call_events import call_events
from workspace.chat.tests.stream import queue_position, told
from workspace.users.serializers import UserSummarySerializer


def _summary(user):
    return dict(UserSummarySerializer(user).data)


class DurationFormatTests(SimpleTestCase):
    def test_seconds(self):
        self.assertEqual(calls.format_duration(0), "0s")
        self.assertEqual(calls.format_duration(45), "45s")

    def test_minutes(self):
        self.assertEqual(calls.format_duration(60), "1 min")
        self.assertEqual(calls.format_duration(12 * 60 + 5), "12 min")

    def test_hours(self):
        self.assertEqual(calls.format_duration(3600), "1 h 00")
        self.assertEqual(calls.format_duration(3665), "1 h 01")


@override_settings(CHAT_CALL_PRESENCE_TTL=12)
class PresenceTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.session_id = uuid4()

    def tearDown(self):
        cache.clear()

    def test_touch_then_get(self):
        changed = calls.touch_presence(self.session_id, 1, {"audio": True})
        self.assertTrue(changed)
        self.assertEqual(calls.get_presence(self.session_id), {"1": {"audio": True}})

    def test_touch_same_state_reports_unchanged(self):
        calls.touch_presence(self.session_id, 1, {"audio": True})
        self.assertFalse(calls.touch_presence(self.session_id, 1, {"audio": True}))

    def test_touch_changed_state_reports_changed(self):
        calls.touch_presence(self.session_id, 1, {"audio": True})
        self.assertTrue(calls.touch_presence(self.session_id, 1, {"audio": False}))


class LifecycleTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.a = User.objects.create_user(username="a", password="x")
        self.b = User.objects.create_user(username="b", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.a
        )
        for u in (self.a, self.b):
            ConversationMember.objects.create(conversation=self.conv, user=u)

    def tearDown(self):
        cache.clear()

    def test_start_creates_session_participant_and_system_message(self):
        session, participant, created = calls.start_or_join_call(self.a, self.conv.uuid)
        self.assertTrue(created)
        self.assertEqual(session.state, CallSession.State.ACTIVE)
        self.assertIsNone(participant.left_at)
        msg = session.system_message
        self.assertIsNotNone(msg)
        self.assertEqual(msg.kind, Message.Kind.SYSTEM)
        self.assertEqual(msg.tool_data["type"], "call")
        self.assertEqual(msg.tool_data["state"], "active")

    def test_second_caller_joins_same_session(self):
        s1, _, c1 = calls.start_or_join_call(self.a, self.conv.uuid)
        s2, _, c2 = calls.start_or_join_call(self.b, self.conv.uuid)
        self.assertTrue(c1)
        self.assertFalse(c2)
        self.assertEqual(s1.uuid, s2.uuid)
        self.assertEqual(len(calls.list_active_participants(s2)), 2)

    def _committed(self, action, *args):
        with self.captureOnCommitCallbacks(execute=True):
            return action(*args)

    def test_start_broadcasts_the_call_to_members(self):
        session, _, _ = self._committed(
            calls.start_or_join_call, self.a, self.conv.uuid
        )
        started = (
            "chat.call.started",
            {
                "uuid": str(session.uuid),
                "conversation": str(self.conv.uuid),
                "started_by": _summary(self.a),
                "media_kind": session.media_kind,
            },
        )
        # Whoever started it is told too: their other pages show the call.
        for user in (self.a, self.b):
            self.assertEqual(call_events(user.id), [started])

    def test_start_shows_its_message_in_the_conversation(self):
        """Told like any message, so the pages open on the conversation show
        it, and unread for nobody."""
        session, _, _ = self._committed(
            calls.start_or_join_call, self.a, self.conv.uuid
        )

        for user in (self.a, self.b):
            shown = [
                data["uuid"]
                for name, data in told(user.id)
                if name == "chat.message.created"
            ]
            self.assertEqual(shown, [str(session.system_message_id)])
        self.assertEqual(
            ConversationMember.objects.get(
                conversation=self.conv, user=self.b
            ).unread_count,
            0,
        )

    def test_join_broadcasts_participant_joined_to_members(self):
        session, _, _ = self._committed(
            calls.start_or_join_call, self.a, self.conv.uuid
        )
        before = {user.id: queue_position(user.id) for user in (self.a, self.b)}
        self._committed(calls.start_or_join_call, self.b, self.conv.uuid)
        joined = (
            "chat.call_participant.joined",
            {
                "call": str(session.uuid),
                "user": _summary(self.b),
                "media_state": calls.DEFAULT_MEDIA_STATE,
            },
        )
        for user in (self.a, self.b):
            self.assertEqual(call_events(user.id, after=before[user.id]), [joined])

    def test_leave_broadcasts_participant_left_while_others_remain(self):
        session, _, _ = self._committed(
            calls.start_or_join_call, self.a, self.conv.uuid
        )
        self._committed(calls.start_or_join_call, self.b, self.conv.uuid)
        before = queue_position(self.a.id)
        self._committed(calls.leave_call, self.b, self.conv.uuid)
        self.assertEqual(
            call_events(self.a.id, after=before),
            [
                (
                    "chat.call_participant.left",
                    {"call": str(session.uuid), "user": _summary(self.b)},
                )
            ],
        )

    def test_last_leaver_broadcasts_the_end_and_the_final_message(self):
        session, _, _ = self._committed(
            calls.start_or_join_call, self.a, self.conv.uuid
        )
        before = queue_position(self.b.id)
        ended = self._committed(calls.leave_call, self.a, self.conv.uuid)
        ended.system_message.refresh_from_db()
        tool_data = ended.system_message.tool_data
        news = dict(told(self.b.id, after=before))
        self.assertEqual(
            news["chat.call.ended"],
            {
                "uuid": str(session.uuid),
                "duration": tool_data["duration_seconds"],
                "duration_label": tool_data["duration_label"],
            },
        )
        updated = news["chat.message.updated"]
        self.assertEqual(updated["uuid"], str(ended.system_message.pk))
        self.assertEqual(updated["conversation"], str(self.conv.uuid))
        self.assertEqual(updated["body"], ended.system_message.body)

    def test_rejoin_reactivates_left_participant(self):
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        calls.start_or_join_call(self.b, self.conv.uuid)
        calls.leave_call(self.b, self.conv.uuid)
        _, p, created = calls.start_or_join_call(self.b, self.conv.uuid)
        self.assertFalse(created)
        self.assertIsNone(p.left_at)
        self.assertEqual(
            CallParticipant.objects.filter(session=session, user=self.b).count(), 1
        )

    def test_last_leaver_ends_session_and_finalizes_message(self):
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        ended = calls.leave_call(self.a, self.conv.uuid)
        self.assertEqual(ended.state, CallSession.State.ENDED)
        self.assertIsNotNone(ended.ended_at)
        ended.system_message.refresh_from_db()
        self.assertEqual(ended.system_message.tool_data["state"], "ended")
        self.assertIn("duration_label", ended.system_message.tool_data)
        self.assertIsNotNone(ended.system_message.edited_at)

    def test_full_room_raises(self):
        from django.test import override_settings

        with override_settings(CHAT_CALL_MAX_PARTICIPANTS=1):
            calls.start_or_join_call(self.a, self.conv.uuid)
            with self.assertRaises(calls.CallFull):
                calls.start_or_join_call(self.b, self.conv.uuid)


class FirstJoinRaceTests(TestCase):
    """Two members starting a call in the same tiny window both pass the
    "no active call" check. The partial unique constraint lets only one
    CallSession be created; the loser must recover by joining the winner's
    freshly created session instead of surfacing the IntegrityError as a 500.
    """

    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.a = User.objects.create_user(username="a", password="x")
        self.b = User.objects.create_user(username="b", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.a
        )
        for u in (self.a, self.b):
            ConversationMember.objects.create(conversation=self.conv, user=u)

    def tearDown(self):
        cache.clear()

    def test_loser_of_first_join_race_joins_winner_session(self):
        # a wins the race and commits the only active session.
        winner, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)

        # b is the loser: its first locked read still sees "no active call"
        # (the winner's row was created in a concurrent, not-yet-visible txn),
        # so it takes the create path and trips one_active_call_per_conversation.
        real_lookup = calls._active_session_for_update
        first_read = {"done": False}

        def stale_then_real(conversation_id):
            if not first_read["done"]:
                first_read["done"] = True
                return None
            return real_lookup(conversation_id)

        with mock.patch.object(
            calls, "_active_session_for_update", side_effect=stale_then_real
        ):
            session, participant, created = calls.start_or_join_call(
                self.b, self.conv.uuid
            )

        # Loser recovers into the winner's session, no error, not a new session.
        self.assertFalse(created)
        self.assertEqual(session.uuid, winner.uuid)
        self.assertIsNone(participant.left_at)
        self.assertEqual(participant.user_id, self.b.id)

        # Invariant intact: still exactly one active session, both members in it.
        self.assertEqual(
            CallSession.objects.filter(
                conversation=self.conv, state=CallSession.State.ACTIVE
            ).count(),
            1,
        )
        self.assertEqual(len(calls.list_active_participants(winner)), 2)

    def test_compound_race_retries_more_than_once_until_join(self):
        # A single retry only closes the two-party race. In a compound race the
        # second attempt can trip the constraint again (the winner ended its call
        # and a third member started a fresh one in the gap). As long as an active
        # session keeps existing, the recovery must keep retrying instead of
        # surfacing the second IntegrityError as a 500.
        from django.db import IntegrityError

        # A real active session so the race-winner guard passes on every attempt.
        winner, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        sentinel = (winner, object(), False)

        with mock.patch.object(
            calls,
            "_start_or_join_once",
            side_effect=[IntegrityError("x"), IntegrityError("y"), sentinel],
        ) as once:
            result = calls.start_or_join_call(self.b, self.conv.uuid)

        self.assertIs(result, sentinel)
        self.assertEqual(once.call_count, 3)

    def test_unrelated_integrity_error_propagates_without_retry(self):
        # The recovery is only for the first-join race, identified by an active
        # session now existing. An IntegrityError with no active session present
        # is some other failure and must propagate, not be retried/swallowed.
        from django.db import IntegrityError

        with mock.patch.object(
            calls, "_start_or_join_once", side_effect=IntegrityError("boom")
        ) as once:
            with self.assertRaises(IntegrityError):
                calls.start_or_join_call(self.b, self.conv.uuid)

        self.assertEqual(once.call_count, 1)


class CleanupTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.a = User.objects.create_user(username="a", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.a
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.a)

    def tearDown(self):
        cache.clear()

    def test_cleanup_ends_session_when_no_fresh_presence(self):
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        cache.clear()  # wipe heartbeats -> everyone looks stale
        with self.captureOnCommitCallbacks(execute=True):
            ended = calls.cleanup_stale_participants(session)
        self.assertTrue(ended)
        session.refresh_from_db()
        self.assertEqual(session.state, CallSession.State.ENDED)
        # Dropped by the server: the one concerned is named, nobody did it.
        self.assertEqual(
            [
                (event_type, data.get("user"))
                for event_type, data in call_events(self.a.id)
            ],
            [
                ("chat.call_participant.left", _summary(self.a)),
                ("chat.call.ended", None),
            ],
        )

    def test_a_sweep_rolled_back_announces_nothing(self):
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        cache.clear()  # every heartbeat expired, the mailbox emptied
        # Ending the call fails after the stale participant's left event.
        with (
            self.captureOnCommitCallbacks(execute=True),
            mock.patch.object(calls, "format_duration", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            calls.cleanup_stale_participants(session)
        session.refresh_from_db()
        self.assertEqual(session.state, CallSession.State.ACTIVE)
        self.assertEqual(call_events(self.a.id), [])

    def test_cleanup_keeps_session_with_fresh_presence(self):
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        ended = calls.cleanup_stale_participants(session)
        self.assertFalse(ended)
        session.refresh_from_db()
        self.assertEqual(session.state, CallSession.State.ACTIVE)

    def test_reaping_stale_participants_costs_the_same_for_more_of_them(self):
        def reap_cost(size):
            users = [
                get_user_model().objects.create_user(username=f"p{size}-{i}")
                for i in range(size)
            ]
            conv = Conversation.objects.create(
                kind=Conversation.Kind.GROUP, created_by=users[0]
            )
            for user in users:
                ConversationMember.objects.create(conversation=conv, user=user)
                session, _, _ = calls.start_or_join_call(user, conv.uuid)
            cache.clear()  # every heartbeat expired
            with CaptureQueriesContext(connection) as ctx:
                calls.cleanup_stale_participants(session)
            return len(ctx.captured_queries)

        self.assertEqual(reap_cost(2), reap_cost(4))

    def test_end_stale_calls_counts_ended(self):
        calls.start_or_join_call(self.a, self.conv.uuid)
        cache.clear()
        self.assertEqual(calls.end_stale_calls(), 1)

    def test_get_active_call_reaps_phantom_call_on_read(self):
        # A call whose heartbeats all expired (tab crash, lost network, server
        # or cache restart) leaves an ACTIVE row in the DB with no live
        # presence. The read path must self-heal so the banner stops advertising
        # a phantom call, without depending on the Celery beat sweep running.
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        cache.clear()  # wipe heartbeats: nobody is live anymore
        self.assertIsNone(calls.get_active_call(self.conv.uuid))
        session.refresh_from_db()
        self.assertEqual(session.state, CallSession.State.ENDED)

    def test_get_active_call_keeps_live_call(self):
        # A call with a fresh heartbeat must survive the self-heal read path.
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        self.assertIsNotNone(calls.get_active_call(self.conv.uuid))
        session.refresh_from_db()
        self.assertEqual(session.state, CallSession.State.ACTIVE)

    def test_call_state(self):
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        state = calls.call_state(session)
        self.assertTrue(state["is_active"])
        self.assertEqual(state["uuid"], session.uuid)
        self.assertEqual(state["started_by"], self.a)
        self.assertEqual(state["started_at"], session.started_at)
        self.assertEqual(state["media_kind"], session.media_kind)
        self.assertEqual(len(state["participants"]), 1)
        self.assertEqual(state["participants"][0]["user"], self.a)
        self.assertEqual(state["participants"][0]["media_state"], {"audio": True})

    def test_call_state_without_a_call_carries_the_same_keys(self):
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        absent = calls.call_state(None)
        self.assertEqual(sorted(absent), sorted(calls.call_state(session)))
        self.assertFalse(absent["is_active"])
        self.assertEqual(absent["participants"], [])
        self.assertEqual(
            {absent[key] for key in ("uuid", "started_by", "started_at", "media_kind")},
            {None},
        )

    def test_media_state_video_and_screen_flags_roundtrip(self):
        # Contract: arbitrary media_state keys (video, screen) must survive
        # heartbeat -> presence cache -> call_state unchanged.
        # Pins the passthrough the frontend video feature depends on.
        session, _, _ = calls.start_or_join_call(self.a, self.conv.uuid)
        calls.touch_presence(
            session.uuid,
            self.a.id,
            {"audio": True, "video": True, "screen": False},
        )

        state = calls.call_state(session)
        me = next(p for p in state["participants"] if p["user"] == self.a)
        self.assertEqual(
            me["media_state"], {"audio": True, "video": True, "screen": False}
        )


class EndStaleCallsTaskTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.a = User.objects.create_user(username="a", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.a
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.a)

    def tearDown(self):
        cache.clear()

    def test_task_ends_stale_call(self):
        from workspace.chat.tasks import end_stale_calls

        calls.start_or_join_call(self.a, self.conv.uuid)
        cache.clear()
        self.assertEqual(end_stale_calls(), 1)
        self.assertIsNone(calls.get_active_call(self.conv.uuid))
