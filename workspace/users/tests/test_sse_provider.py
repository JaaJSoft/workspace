"""Tests for workspace.users.sse_provider.

What a presence stream carries (the viewer's watched users only) and how much
it sends once connected (nothing until a status it follows changes, or until
someone it follows chooses one).
"""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APITestCase

from workspace.core.events import emit
from workspace.core.sse_registry import read_user_events
from workspace.users import sse_provider
from workspace.users.events import PresenceChanged
from workspace.users.serializers import UserSummarySerializer
from workspace.users.services import presence_stream
from workspace.users.sse_provider import POLL_INTERVAL, PresenceSSEProvider
from workspace.users.tests.test_presence_stream import PresenceStreamResetMixin

User = get_user_model()

PRESENCE_CHANGED = PresenceChanged.type


def _sent(events):
    """``(type, data, resume point)`` of each event a provider returned."""
    return [
        (event["type"], event["data"], resume_point) for event, resume_point in events
    ]


class PresenceSSEProviderTests(PresenceStreamResetMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="caller", password="pass")

    def setUp(self):
        super().setUp()
        self.instance = {}
        patcher = mock.patch.object(
            presence_stream, "instance_statuses", side_effect=lambda: self.instance
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _connect(self):
        provider = PresenceSSEProvider(user=self.user, last_event_id=None)
        events = provider.get_initial_events()
        return provider, events

    @staticmethod
    def _elapse(provider):
        provider._last_check -= POLL_INTERVAL + 1

    def test_a_stream_that_starts_keeps_the_watch_list_alive(self):
        """Pages send their ids again only when they re-sync, which a hidden
        one holds back: left to them, the list would lapse under a tab that
        stays in the background."""
        presence_stream.watch(self.user.id, [101])

        with mock.patch.object(
            presence_stream, "cache", wraps=presence_stream.cache
        ) as cache:
            self._connect()

        cache.touch.assert_called_once_with(
            presence_stream._watch_key(self.user.id), presence_stream.WATCH_TTL
        )

    def test_the_first_event_carries_only_watched_users(self):
        presence_stream.watch(self.user.id, [101, 104])
        self.instance = {
            101: "online",
            102: "online",
            103: "busy",
            104: "bot",
            105: "bot",
            self.user.id: "away",
        }

        _, events = self._connect()

        self.assertEqual(
            _sent(events),
            [
                (
                    PRESENCE_CHANGED,
                    {"101": "online", "104": "bot", str(self.user.id): "away"},
                    None,
                )
            ],
        )

    def test_the_first_event_names_the_watched_users_who_are_offline(self):
        """A page only moves the users an event lists: one who went offline
        while the stream was down keeps their dot unless this event says so."""
        presence_stream.watch(self.user.id, [101, 102])
        self.instance = {101: "online"}

        _, [(event, _resume_point)] = self._connect()

        self.assertEqual(
            event["data"],
            {"101": "online", "102": "offline", str(self.user.id): "offline"},
        )

    def test_unchanged_statuses_send_nothing_after_the_first_event(self):
        presence_stream.watch(self.user.id, [101, 102])
        self.instance = {101: "online"}
        provider, _ = self._connect()

        self._elapse(provider)
        self.assertEqual(provider.poll(cache_value=None), [])

    def test_changes_of_unwatched_users_send_nothing(self):
        presence_stream.watch(self.user.id, [101])
        self.instance = {101: "online"}
        provider, _ = self._connect()

        self.instance = {101: "online", 102: "online", 103: "busy"}
        self._elapse(provider)
        self.assertEqual(provider.poll(cache_value=None), [])

    def test_poll_sends_only_what_changed(self):
        presence_stream.watch(self.user.id, [101, 102, 103])
        self.instance = {101: "online", 102: "online"}
        provider, _ = self._connect()

        self.instance = {101: "online", 102: "away", 103: "busy"}
        self._elapse(provider)
        self.assertEqual(
            _sent(provider.poll(cache_value=None)),
            [(PRESENCE_CHANGED, {"102": "away", "103": "busy"}, None)],
        )

        # A user going offline is a change too, sent explicitly.
        self.instance = {102: "away", 103: "busy"}
        self._elapse(provider)
        self.assertEqual(
            _sent(provider.poll(cache_value=None)),
            [(PRESENCE_CHANGED, {"101": "offline"}, None)],
        )

    def test_poll_waits_for_the_interval(self):
        presence_stream.watch(self.user.id, [101])
        provider, _ = self._connect()

        self.instance = {101: "online"}
        self.assertEqual(provider.poll(cache_value=None), [])

    def test_a_watch_notification_answers_for_the_new_ids_at_once(self):
        presence_stream.watch(self.user.id, [101])
        self.instance = {101: "online", 102: "busy"}
        provider, _ = self._connect()

        presence_stream.watch(self.user.id, [102, 103])
        # Notified, so the interval does not hold the answer back.
        self.assertEqual(
            _sent(provider.poll(cache_value="notified")),
            [(PRESENCE_CHANGED, {"102": "busy", "103": "offline"}, None)],
        )

    def _choose(self, user_id, status):
        with self.captureOnCommitCallbacks(execute=True):
            emit(PresenceChanged, {user_id: status})

    def test_a_chosen_status_is_relayed_without_waiting_for_the_interval(self):
        presence_stream.watch(self.user.id, [101])
        self.instance = {101: "online", self.user.id: "online"}
        provider, _ = self._connect()

        self._choose(101, "busy")

        self.assertEqual(
            _sent(provider.poll(cache_value=None)),
            [(PRESENCE_CHANGED, {"101": "busy"}, "1")],
        )

    def test_a_relayed_status_is_not_sent_again_by_the_next_reading(self):
        presence_stream.watch(self.user.id, [101])
        self.instance = {101: "online", self.user.id: "online"}
        provider, _ = self._connect()
        self._choose(101, "busy")
        provider.poll(cache_value=None)

        self.instance = {101: "busy", self.user.id: "online"}
        self._elapse(provider)
        self.assertEqual(provider.poll(cache_value=None), [])

    def _clock(self):
        """A clock the test moves, in place of the provider's."""
        clock = [1000.0]
        patcher = mock.patch.object(
            sse_provider.time, "monotonic", side_effect=lambda: clock[0]
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return clock

    def test_a_chosen_status_holds_over_a_reading_older_than_it(self):
        """What this process last read is a few seconds old: answering from
        it would send the previous status back."""
        clock = self._clock()
        presence_stream.watch(self.user.id, [101])
        self.instance = {101: "online", self.user.id: "online"}
        provider, _ = self._connect()
        clock[0] += POLL_INTERVAL - 1
        self._choose(101, "busy")
        provider.poll(cache_value=None)

        # The table as this process read it before the choice.
        clock[0] += 2
        with mock.patch.object(
            presence_stream, "statuses_of", wraps=presence_stream.statuses_of
        ) as read:
            self.assertEqual(provider.poll(cache_value=None), [])
        read.assert_called_once()

    def test_a_chosen_status_gives_way_once_the_table_was_read_since(self):
        clock = self._clock()
        presence_stream.watch(self.user.id, [101])
        self.instance = {101: "online", self.user.id: "online"}
        provider, _ = self._connect()
        self._choose(101, "busy")
        provider.poll(cache_value=None)

        self.instance = {101: "away", self.user.id: "online"}
        clock[0] += POLL_INTERVAL + 1
        self.assertEqual(
            _sent(provider.poll(cache_value=None)),
            [(PRESENCE_CHANGED, {"101": "away"}, None)],
        )

    def test_a_stream_opened_again_answers_with_the_statuses_of_now(self):
        """A status chosen while it was closed is in what it reads: replayed
        on top, it would bring back one the clock has changed since."""
        presence_stream.watch(self.user.id, [101])
        self.instance = {101: "online", self.user.id: "online"}
        provider, _ = self._connect()
        resume_point = provider.resume_point()
        self._choose(101, "online")
        self.instance = {101: "away", self.user.id: "online"}

        reopened = PresenceSSEProvider(user=self.user, last_event_id=resume_point)

        self.assertEqual(
            _sent(reopened.get_initial_events()),
            [(PRESENCE_CHANGED, {"101": "away", str(self.user.id): "online"}, None)],
        )
        self.assertEqual(reopened.poll(cache_value=None), [])

    def test_a_chosen_status_is_told_to_who_has_its_user_on_screen(self):
        """And to its user, whose other pages follow. Not to everyone around:
        one click would cost a write per person online."""
        watching = User.objects.create_user(username="watching", password="pass")
        elsewhere = User.objects.create_user(username="elsewhere", password="pass")
        gone = User.objects.create_user(username="gone", password="pass")
        bot = User.objects.create_user(username="bot", password="pass")
        for watcher in (watching, gone, bot):
            presence_stream.watch(watcher.id, [self.user.id])
        presence_stream.watch(elsewhere.id, [watching.id])
        self.instance = {watching.id: "online", elsewhere.id: "busy", bot.id: "bot"}

        self._choose(self.user.id, "offline")

        def told(user):
            entries, _cursor = read_user_events(PresenceChanged.stream, user.pk, 0)
            return [(event["type"], event["data"]) for _seq, event in entries]

        news = [(PRESENCE_CHANGED, {str(self.user.id): "offline"})]
        self.assertEqual(told(watching), news)
        self.assertEqual(told(self.user), news)
        for user in (elsewhere, gone, bot):
            self.assertEqual(told(user), [], user.username)


class ChosenStatusApiTests(PresenceStreamResetMixin, APITestCase):
    """Choosing a status tells the open pages at once, the chooser's included."""

    URL = "/api/v1/users/me"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="chooser", password="pass")
        cls.present = User.objects.create_user(username="present", password="pass")

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            presence_stream,
            "instance_statuses",
            return_value={self.present.id: "online"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        presence_stream.watch(self.present.id, [self.user.id])
        self.client.force_authenticate(self.user)

    def _told(self, user):
        entries, _cursor = read_user_events(PresenceChanged.stream, user.pk, 0)
        return [event for _seq, event in entries]

    def _patch(self, body):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(self.URL, body, format="json")
        self.assertEqual(response.status_code, 200)

    def test_a_chosen_status_is_announced_as_others_see_it(self):
        shown = {
            "busy": "busy",
            "away": "away",
            "invisible": "offline",
            "auto": "online",
        }
        for chosen, seen in shown.items():
            with self.subTest(chosen=chosen):
                self._patch({"manual_status": chosen})

                event = self._told(self.present)[-1]
                self.assertEqual(event["type"], PRESENCE_CHANGED)
                self.assertEqual(event["data"], {str(self.user.id): seen})
                self.assertEqual(
                    event["actor"], dict(UserSummarySerializer(self.user).data)
                )
                self.assertEqual(self._told(self.user)[-1]["data"], event["data"])

    def test_a_profile_change_that_leaves_the_status_alone_announces_nothing(self):
        self._patch({"first_name": "Chosen"})

        self.assertEqual(self._told(self.present), [])
        self.assertEqual(self._told(self.user), [])
