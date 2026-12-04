"""Tests for the global SSE stream: what a connection reads, and its body.

``UserStream`` is the reading - the user's log from where the page stood, and
what each provider adds. The body around it honours the connection budget
(``_MAX_CONNECTION_SECONDS``): it must return cleanly so the browser can
reconnect, and its ``finally`` block must run (the subscription closed, the
Prometheus gauge decremented). It also ends once the access it was opened
with is gone (``_access_stands``).
"""

from unittest.mock import MagicMock, patch

import orjson
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone, translation
from prometheus_client import REGISTRY

from workspace.core.event_log import START
from workspace.core.sse_registry import log_head, push_user_event
from workspace.core.views import sse
from workspace.core.views.sse import UserStream
from workspace.imports.sse_provider import ImportsSSEProvider
from workspace.users.services import presence_stream
from workspace.users.services.settings import set_setting

User = get_user_model()


def _event(event_type, data=None):
    """What the stream reads of an event: its type and its data."""
    return {"type": event_type, "data": data or {}}


def _sample(name, labels=None):
    """Return the current value of a Prometheus sample, or 0 if missing."""
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


def _fake_hub(*notifications):
    """A hub whose subscription hands out *notifications*, then nothing."""
    hub = MagicMock()
    hub.transport = "pubsub"
    remaining = iter(notifications)
    hub.subscribe.return_value.wait.side_effect = lambda timeout: next(remaining, {})
    return hub


def _provider(initial=(), polled=()):
    """A provider that says *initial* on connect and *polled* at each poll."""
    provider = MagicMock()
    provider.get_initial_events.return_value = list(initial)
    provider.poll.return_value = list(polled)
    provider.relay.return_value = True
    return provider


def _types(events):
    return [event["type"] for _slug, event, _position in events]


class UserStreamTests(TestCase):
    """What a connection reads. The providers are stand-ins under slugs
    nobody registered, so the log takes any type for them."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sse-reader", password="p")

    def _stream(self, cursor=None, **providers):
        with patch.object(sse, "_init_providers", return_value=providers):
            return UserStream(self.user, cursor)

    def _push(self, slug, event_type, **options):
        push_user_event(slug, self.user.id, _event(event_type), **options)
        return log_head(self.user.id)

    def test_a_page_that_just_loaded_is_not_sent_what_came_before(self):
        """It rendered from the database: it already reflects it."""
        self._push("x", "old")
        stream = self._stream(x=_provider())

        self.assertEqual(stream.open(), [])
        new = self._push("x", "new")

        self.assertEqual(stream.advance(), [("x", _event("new"), new)])
        self.assertEqual(stream.advance(), [])

    def test_a_stream_opened_again_resumes_from_where_the_page_stood(self):
        first = self._push("x", "a")
        second = self._push("x", "b")

        stream = self._stream(first, x=_provider())

        self.assertEqual(stream.open(), [("x", _event("b"), second)])
        self.assertIs(stream.resumed, True)

    def test_a_provider_is_told_whether_the_page_resumes(self):
        with patch.object(sse, "_init_providers", return_value={}) as start:
            UserStream(self.user)
            UserStream(self.user, START)

        self.assertEqual([call.args[1] for call in start.call_args_list], [False, True])

    def test_what_a_provider_says_on_connect_comes_before_the_replay(self):
        self._push("x", "queued")
        stream = self._stream(START, x=_provider(initial=[_event("state")]))

        self.assertEqual(_types(stream.open()), ["state", "queued"])

    def test_an_event_from_the_log_names_its_own_position(self):
        stream = self._stream(x=_provider())
        first = self._push("x", "a")
        second = self._push("x", "b")

        self.assertEqual(
            [position for _slug, _event, position in stream.advance()],
            [first, second],
        )

    def test_an_event_a_provider_made_names_where_the_stream_has_read_to(self):
        """A page takes the position of the last event it applied for its
        cursor, whoever sent it: a count that named none would leave the page
        on an older one, and one that named the head would skip the log."""
        stream = self._stream(x=_provider(polled=[_event("count")]))
        head = self._push("x", "a")

        events = stream.advance()

        self.assertEqual(events[-1], ("x", _event("count"), head))

    def test_a_stream_that_read_nothing_yet_still_names_where_it_stands(self):
        """Its first events are the state the providers describe. A page that
        loses the stream right after resumes from there, not from wherever the
        log has got to since."""
        at_connect = self._push("x", "before")
        stream = self._stream(x=_provider(initial=[_event("state")]))

        self.assertEqual(stream.open(), [("x", _event("state"), at_connect)])

        missed = self._push("x", "missed")
        reopened = self._stream(at_connect, x=_provider())
        self.assertEqual(reopened.open(), [("x", _event("missed"), missed)])

    def test_the_events_of_a_provider_that_does_not_run_are_passed_over(self):
        """A module hidden from the user: its events stay in the log, and the
        stream goes on past them."""
        stream = self._stream(x=_provider())
        self._push("hidden", "secret")
        shown = self._push("x", "shown")

        self.assertEqual(stream.advance(), [("x", _event("shown"), shown)])

        self._push("hidden", "more")
        self.assertEqual(stream.advance(), [])
        self.assertEqual(stream.cursor, log_head(self.user.id))

    def test_a_provider_sees_each_event_of_its_own_and_may_hold_it_back(self):
        quiet = _provider()
        quiet.relay.return_value = False
        stream = self._stream(x=_provider(), quiet=quiet)
        self._push("quiet", "held")
        self._push("x", "sent")

        self.assertEqual(_types(stream.advance()), ["sent"])
        quiet.relay.assert_called_once_with(_event("held"), replayed=False)

    def test_an_event_queued_before_the_connection_is_said_replayed(self):
        cursor = log_head(self.user.id)
        self._push("x", "during the gap")
        provider = _provider()
        stream = self._stream(cursor, x=provider)

        stream.open()
        self._push("x", "live")
        stream.advance()

        self.assertEqual(
            [call.kwargs["replayed"] for call in provider.relay.call_args_list],
            [True, False],
        )

    def test_an_event_its_provider_fails_to_look_at_still_goes_out(self):
        """Only a provider that says so holds an event back. Dropped on a
        failure, it would be lost for good: the cursor moves past it."""
        broken = _provider()
        broken.relay.side_effect = RuntimeError("down")
        stream = self._stream(x=_provider(), broken=broken)
        self._push("broken", "kept")
        self._push("x", "sent")

        with self.assertLogs("workspace.core.views.sse", level="ERROR"):
            events = stream.advance()

        self.assertEqual(_types(events), ["kept", "sent"])
        self.assertEqual(stream.cursor, log_head(self.user.id))

    def test_a_timer_tick_polls_every_provider_clean(self):
        first, second = _provider(), _provider()
        stream = self._stream(first=first, second=second)

        stream.advance()

        first.poll.assert_called_once_with(False)
        second.poll.assert_called_once_with(False)

    def test_a_notification_polls_the_providers_it_names(self):
        named, clean, other = _provider(), _provider(), _provider()
        stream = self._stream(named=named, clean=clean, other=other)

        stream.advance({"named": True, "clean": False, "gone": True})

        named.poll.assert_called_once_with(True)
        clean.poll.assert_called_once_with(False)
        other.poll.assert_not_called()

    def test_a_tick_polls_the_providers_no_notification_named_too(self):
        named, other = _provider(), _provider()
        stream = self._stream(named=named, other=other)

        stream.advance({"named": True}, tick=True)

        named.poll.assert_called_once_with(True)
        other.poll.assert_called_once_with(False)

    def test_a_notification_for_one_provider_still_reads_the_whole_log(self):
        """One wake-up is all the user's streams get when two events land
        together."""
        stream = self._stream(x=_provider(), y=_provider())
        self._push("x", "a")
        self._push("y", "b")

        self.assertEqual(_types(stream.advance({"x": True})), ["a", "b"])

    def test_a_provider_that_fails_to_poll_costs_the_others_nothing(self):
        broken = _provider()
        broken.poll.side_effect = RuntimeError("down")
        stream = self._stream(broken=broken, x=_provider(polled=[_event("count")]))

        with self.assertLogs("workspace.core.views.sse", level="ERROR"):
            events = stream.advance()

        self.assertEqual(_types(events), ["count"])

    def test_a_log_that_cannot_be_read_is_read_again_from_the_same_place(self):
        stream = self._stream(x=_provider(polled=[_event("count")]))
        missed = self._push("x", "a")

        with (
            patch.object(sse, "read_events", side_effect=ConnectionError("down")),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            # The providers still answer.
            self.assertEqual(_types(stream.advance()), ["count"])

        self.assertEqual(stream.advance()[0], ("x", _event("a"), missed))

    def test_a_log_that_cannot_be_read_leaves_the_opening_short(self):
        stream = self._stream(START, x=_provider(initial=[_event("state")]))

        with (
            patch.object(sse, "read_events", side_effect=ConnectionError("down")),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            events = stream.open()

        self.assertEqual(_types(events), ["state"])
        self.assertEqual(stream.failed, ["log"])


class IncomingCursorTests(TestCase):
    def test_the_browser_replays_the_last_id_in_a_header(self):
        request = RequestFactory().get("/api/v1/stream", HTTP_LAST_EVENT_ID="12-3")
        self.assertEqual(sse._incoming_cursor(request), "12-3")

    def test_a_reopened_stream_may_pass_its_cursor_in_the_query_string(self):
        """A page-driven reconnect is a new EventSource - it sends no header."""
        request = RequestFactory().get("/api/v1/stream", {"last_event_id": "12-3"})
        self.assertEqual(sse._incoming_cursor(request), "12-3")

    def test_the_header_wins_over_the_query_string(self):
        request = RequestFactory().get(
            "/api/v1/stream", {"last_event_id": "1-0"}, HTTP_LAST_EVENT_ID="12-3"
        )
        self.assertEqual(sse._incoming_cursor(request), "12-3")

    def test_the_cursor_is_rebuilt_from_the_position_it_names(self):
        """The stream writes it back in its ``id:`` lines, never the raw text."""
        request = RequestFactory().get("/api/v1/stream", HTTP_LAST_EVENT_ID="0012-03")
        self.assertEqual(sse._incoming_cursor(request), "12-3")

    def test_an_unusable_cursor_starts_the_stream_afresh(self):
        """A truncated header, an id minted before the log, a made-up value."""
        for raw in ["", "12", "not-a-position", "eyJjaGF0IjoiMTIifQ", "*" * 600]:
            with self.subTest(raw=raw):
                request = RequestFactory().get("/api/v1/stream", {"last_event_id": raw})
                self.assertIsNone(sse._incoming_cursor(request))


class StreamBodyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sse-user", password="p")

    def setUp(self):
        self.request = RequestFactory().get("/api/v1/stream")
        self.request.user = self.user

    def _run(self, hub, providers=None, budget=-1, clock=None):
        """The chunks of a stream over *hub*, cut by its connection budget."""
        patches = [
            patch.object(sse, "_MAX_CONNECTION_SECONDS", budget),
            patch.object(sse, "_init_providers", return_value=providers or {}),
            patch.object(sse, "get_hub", return_value=hub),
        ]
        if clock is not None:
            times = iter(clock)
            patches.append(
                patch(
                    "workspace.core.views.sse.time.monotonic",
                    side_effect=lambda: next(times),
                )
            )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        return list(sse._event_stream(self.request))

    def test_returns_and_cleans_up_when_max_duration_reached(self):
        hub = _fake_hub()

        chunks = self._run(hub)

        self.assertEqual(chunks, [])
        # finally block must run: the subscription is closed as it was opened.
        hub.subscribe.assert_called_once_with(self.user.id)
        hub.subscribe.return_value.close.assert_called_once()

    def test_subscribes_before_building_its_initial_events(self):
        """A notification sent while the initial events are built must not
        fall between them and the subscription."""
        order = []
        hub = _fake_hub()
        subscription = hub.subscribe.return_value
        hub.subscribe.side_effect = lambda user_id: (
            order.append("subscribe") or subscription
        )
        provider = _provider()
        provider.get_initial_events.side_effect = lambda: order.append("initial") or []

        self._run(hub, {"chat": provider})

        self.assertEqual(order, ["subscribe", "initial"])

    def test_an_event_goes_out_with_the_position_to_resume_from(self):
        position = log_head(self.user.id)
        provider = _provider(initial=[_event("chat.unread.changed", {"total": 2})])

        (chunk,) = self._run(_fake_hub(), {"chat": provider})

        self.assertEqual(
            chunk,
            "event: sse\n"
            f"id: {position}\n"
            'data: {"type":"chat.unread.changed","data":{"total":2}}\n\n',
        )

    def test_an_event_queued_while_the_stream_waits_goes_out_on_its_wake_up(self):
        hub = _fake_hub({"x": False})
        hub.subscribe.return_value.wait.side_effect = lambda timeout: (
            push_user_event("x", self.user.id, _event("x.thing.happened"))
            or {"x": False}
        )

        chunks = self._run(hub, {"x": _provider()}, budget=1, clock=[0, 0, 0, 999])

        self.assertEqual(
            [event["type"] for event in _payloads(chunks)], ["x.thing.happened"]
        )

    def test_a_tick_comes_due_however_often_notifications_arrive(self):
        """A busy conversation wakes the stream before each wait runs out.
        The providers that follow the clock (presence) must still be looked
        at, on the time a quiet stream would have looked at them."""
        hub = _fake_hub({"chat": True}, {"chat": True})
        chat, presence = _provider(), _provider()

        # Woken at 1 s, then at 6 s: past the tick due at 5 s. Then the budget.
        self._run(
            hub,
            {"chat": chat, "presence": presence},
            budget=100,
            clock=[0.0, 0.0, 1.0, 1.0, 6.0, 999.0],
        )

        self.assertEqual(
            [call.args for call in chat.poll.call_args_list], [(True,), (True,)]
        )
        presence.poll.assert_called_once_with(False)
        waits = hub.subscribe.return_value.wait.call_args_list
        self.assertEqual([call.kwargs["timeout"] for call in waits], [5.0, 4.0])

    def test_a_stream_that_cannot_tell_where_it_starts_ends_at_once(self):
        """The browser opens it again by itself, and the page re-syncs."""
        hub = _fake_hub()

        with (
            patch.object(sse, "log_head", side_effect=ConnectionError("down")),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            chunks = self._run(hub, {"chat": _provider(initial=[_event("state")])})

        self.assertEqual(chunks, [])
        hub.subscribe.assert_not_called()

    def test_releases_the_connection_before_each_wait(self):
        """A stream spends most of its half hour waiting, and must not hold a
        database connection meanwhile: on PostgreSQL the pool gives each
        process four, so a handful of open tabs would leave none for any other
        request. The pool cannot be reproduced on the SQLite test database, so
        the contract is checked where it is kept."""
        calls = []
        hub = _fake_hub()
        hub.subscribe.return_value.wait.side_effect = lambda timeout: (
            calls.append("wait") or {}
        )
        release = patch.object(
            sse, "close_old_connections", side_effect=lambda: calls.append("release")
        )
        release.start()
        self.addCleanup(release.stop)

        # Two rounds, then the budget ends the stream.
        self._run(hub, budget=1, clock=[0.0, 0.0, 0.0, 0.0, 0.0, 999.0])

        self.assertEqual(calls, ["release", "wait", "release", "wait"])


class AccessStandsTests(TestCase):
    """What vouched for a stream when it opened, asked again while it runs."""

    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="first-pass")
        self.client.force_login(self.user)
        self.request = RequestFactory().get("/api/v1/stream")
        self.request.user = self.user
        # The session of the request that opened the stream, as it stood then.
        self.request.session = self.client.session

    def test_a_session_and_an_account_left_alone_still_stand(self):
        self.assertTrue(sse._access_stands(self.request))

    def test_a_sign_out_ends_it(self):
        self.client.logout()

        self.assertFalse(sse._access_stands(self.request))

    def test_a_disabled_account_ends_it(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)

        self.assertFalse(sse._access_stands(self.request))

    def test_a_deleted_account_ends_it(self):
        User.objects.filter(pk=self.user.pk).delete()

        self.assertFalse(sse._access_stands(self.request))

    def test_a_password_changed_from_another_device_ends_it(self):
        elsewhere = User.objects.get(pk=self.user.pk)
        elsewhere.set_password("second-pass")
        elsewhere.save()

        self.assertFalse(sse._access_stands(self.request))

    def test_a_session_that_became_someone_elses_ends_it(self):
        other = User.objects.create_user(username="other", password="p")
        store = self.client.session
        store["_auth_user_id"] = str(other.pk)
        store.save()

        self.assertFalse(sse._access_stands(self.request))

    def test_the_look_changes_nothing(self):
        """A request refuses a session that no longer holds and drops it, with
        a response to say so. A stream has none: it only reads."""
        key = self.request.session.session_key
        elsewhere = User.objects.get(pk=self.user.pk)
        elsewhere.set_password("second-pass")
        elsewhere.save()

        # The account, then the session.
        with self.assertNumQueries(2):
            sse._access_stands(self.request)

        self.assertTrue(Session.objects.filter(session_key=key).exists())
        self.assertEqual(self.request.session.session_key, key)

    def test_a_request_no_session_vouched_for_stands_on_its_account(self):
        del self.request.session

        self.assertTrue(sse._access_stands(self.request))

        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertFalse(sse._access_stands(self.request))


class StreamAccessTests(TestCase):
    """The body of a stream looks again every minute, and ends when the
    answer is no."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sse-access", password="p")

    def setUp(self):
        self.request = RequestFactory().get("/api/v1/stream")
        self.request.user = self.user

    def _run(self, hub, providers, clock, stands):
        """The chunks of a stream whose access answers *stands* in turn."""
        times = iter(clock)
        with (
            patch.object(sse, "_MAX_CONNECTION_SECONDS", 1000),
            patch.object(sse, "_init_providers", return_value=providers),
            patch.object(sse, "get_hub", return_value=hub),
            patch(
                "workspace.core.views.sse.time.monotonic",
                side_effect=lambda: next(times),
            ),
            patch.object(sse, "_access_stands", side_effect=stands) as look,
        ):
            chunks = list(sse._event_stream(self.request))
        return chunks, look

    def test_a_stream_whose_access_is_gone_ends_before_it_sends_anything_more(self):
        hub = _fake_hub({"chat": True})
        chat = _provider(polled=[_event("chat.unread.changed", {"total": 1})])
        ended = "sse_access_ended_total"
        before = _sample(ended)

        # Woken a minute in: the look comes due, and says no.
        chunks, look = self._run(hub, {"chat": chat}, [0.0, 0.0, 60.0], [False])

        self.assertEqual(chunks, [])
        look.assert_called_once_with(self.request)
        chat.poll.assert_not_called()
        hub.subscribe.return_value.close.assert_called_once()
        self.assertEqual(_sample(ended) - before, 1)

    def test_a_stream_is_not_asked_before_a_minute_has_passed(self):
        hub = _fake_hub({"chat": True})
        chat = _provider(polled=[_event("chat.unread.changed", {"total": 1})])

        chunks, look = self._run(hub, {"chat": chat}, [0.0, 0.0, 59.0, 9999.0], [False])

        look.assert_not_called()
        self.assertEqual(len(_payloads(chunks)), 1)

    def test_a_stream_whose_access_stands_goes_on_and_is_asked_again_a_minute_on(
        self,
    ):
        hub = _fake_hub({"chat": True}, {"chat": True}, {"chat": True})
        chat = _provider(polled=[_event("chat.unread.changed", {"total": 1})])

        # Asked at 60 s (yes), not at 90 s, asked at 121 s (no).
        chunks, look = self._run(
            hub,
            {"chat": chat},
            [0.0, 0.0, 60.0, 60.0, 90.0, 90.0, 121.0],
            [True, False],
        )

        self.assertEqual(look.call_count, 2)
        self.assertEqual(len(_payloads(chunks)), 2)

    def test_a_stream_that_cannot_tell_ends(self):
        """The browser opens it again, and that request is judged like any
        other: a store that is down refuses it there."""
        hub = _fake_hub({})

        with self.assertLogs("workspace.core.views.sse", level="ERROR"):
            chunks, _look = self._run(
                hub, {}, [0.0, 0.0, 60.0], ConnectionError("session store down")
            )

        self.assertEqual(chunks, [])
        hub.subscribe.return_value.close.assert_called_once()


class StreamOfASignedInPageTests(TestCase):
    """The stream a browser opens, through the view and its session: what is
    queued for its user stops reaching it once it would no longer be let in."""

    def setUp(self):
        self.user = User.objects.create_user(username="left-open", password="p")
        self.client.force_login(self.user)

    def _stream(self, meanwhile):
        """The events of a stream that waits twice, a minute each time. An
        event is queued during each wait, after *meanwhile* ran in the first."""
        clock = {"now": 0.0, "waits": 0}
        hub = _fake_hub()

        def a_minute_passes(timeout):
            if not clock["waits"]:
                meanwhile()
            clock["waits"] += 1
            clock["now"] += 60
            push_user_event("x", self.user.id, _event("x.thing.happened"))
            return {"x": False}

        hub.subscribe.return_value.wait.side_effect = a_minute_passes
        with (
            patch.object(sse, "_MAX_CONNECTION_SECONDS", 100),
            patch.object(sse, "_init_providers", return_value={"x": _provider()}),
            patch.object(sse, "get_hub", return_value=hub),
            patch(
                "workspace.core.views.sse.time.monotonic",
                side_effect=lambda: clock["now"],
            ),
        ):
            response = self.client.get("/api/v1/stream")
            self.assertEqual(response.status_code, 200)
            chunks = [chunk.decode() for chunk in response.streaming_content]
        return [event["type"] for event in _payloads(chunks)]

    def test_a_page_still_signed_in_is_sent_what_happens(self):
        self.assertEqual(
            self._stream(lambda: None), ["x.thing.happened", "x.thing.happened"]
        )

    def test_a_sign_out_from_another_tab_ends_the_stream(self):
        self.assertEqual(self._stream(self.client.logout), [])

    def test_a_disabled_account_ends_the_stream(self):
        def disabled():
            User.objects.filter(pk=self.user.pk).update(is_active=False)

        self.assertEqual(self._stream(disabled), [])


class MetricsTests(TestCase):
    """Counters/Histograms exposed on /metrics by sse."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sse-metrics", password="p")

    def setUp(self):
        self.request = RequestFactory().get("/api/v1/stream")
        self.request.user = self.user

    def _run(self, hub, providers, budget=-1, clock=None):
        with (
            patch.object(sse, "_MAX_CONNECTION_SECONDS", budget),
            patch.object(sse, "_init_providers", return_value=providers),
            patch.object(sse, "get_hub", return_value=hub),
        ):
            if clock is None:
                return list(sse._event_stream(self.request))
            times = iter(clock)
            with patch(
                "workspace.core.views.sse.time.monotonic",
                side_effect=lambda: next(times),
            ):
                return list(sse._event_stream(self.request))

    def test_each_event_sent_is_counted_under_its_provider_and_type(self):
        provider = _provider(
            initial=[
                _event("chat.message.created", {"uuid": "m-1"}),
                _event("chat.message.created", {"uuid": "m-2"}),
            ]
        )
        labels = {"provider": "chat", "event": "chat.message.created"}
        before = _sample("sse_events_emitted_total", labels)

        chunks = self._run(_fake_hub(), {"chat": provider})

        self.assertEqual(len(chunks), 2)
        self.assertEqual(_sample("sse_events_emitted_total", labels) - before, 2)

    def test_a_poll_is_timed_under_its_provider(self):
        provider = _provider(polled=[_event("calendar.event.updated")])
        duration = "sse_provider_poll_duration_seconds_count"
        before = _sample(duration, {"provider": "calendar"})
        with patch.object(sse, "_init_providers", return_value={"calendar": provider}):
            stream = UserStream(self.user)

        events = stream.advance()

        self.assertEqual(len(events), 1)
        self.assertEqual(_sample(duration, {"provider": "calendar"}) - before, 1)

    def test_a_stream_cut_by_its_budget_is_counted_under_its_transport(self):
        before = _sample("sse_forced_reconnects_total", {"transport": "pubsub"})

        self._run(_fake_hub(), {})

        after = _sample("sse_forced_reconnects_total", {"transport": "pubsub"})
        self.assertEqual(after - before, 1)

    def test_a_notification_acted_on_is_counted(self):
        # One notification, then the budget cuts the loop on the second round.
        provider = _provider()
        before = _sample("sse_pubsub_messages_total")

        self._run(
            _fake_hub({"chat": True}),
            {"chat": provider},
            budget=1,
            clock=[0.0, 0.0, 0.0, 999.0, 999.0],
        )

        self.assertEqual(_sample("sse_pubsub_messages_total") - before, 1)
        provider.poll.assert_called_once_with(True)

    def test_a_clean_wake_up_polls_like_a_timer_tick(self):
        provider = _provider()

        self._run(
            _fake_hub({"chat": False}),
            {"chat": provider},
            budget=1,
            clock=[0.0, 0.0, 0.0, 999.0, 999.0],
        )

        provider.poll.assert_called_once_with(False)


class StreamConstantTests(TestCase):
    def test_a_stream_ends_well_before_the_presence_watch_list_lapses(self):
        # Each stream that starts pushes the expiry of the list back. One that
        # lasted as long as the list would let it lapse under an open tab.
        self.assertLessEqual(sse._MAX_CONNECTION_SECONDS * 2, presence_stream.WATCH_TTL)

    def test_a_stream_lasts_at_least_a_minute(self):
        # Anything under a minute is sub-calibrated: forces too many reconnects
        # which re-emit all initial snapshots and re-init providers.
        self.assertGreaterEqual(sse._MAX_CONNECTION_SECONDS, 60)


def _payloads(chunks):
    """The JSON payload of each SSE chunk, as the page parses it."""
    return [
        orjson.loads(line[len("data: ") :])
        for chunk in chunks
        for line in chunk.split("\n")
        if line.startswith("data: ")
    ]


class StreamSnapshotTests(TestCase):
    """A browser holds one stream for all its tabs; a tab that joins it later
    asks here for the events a stream starts with."""

    URL = "/api/v1/stream/snapshot"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sse-snapshot", password="p")

    def test_anonymous_is_refused_like_on_the_stream(self):
        self.assertEqual(self.client.get(self.URL).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/stream").status_code, 403)

    def test_answers_a_get_only(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(self.URL).status_code, 405)

    def test_answers_what_a_stream_opens_with(self):
        """Compared on the registered providers: a new one is covered as it comes."""
        opening = [event for _slug, event, _position in UserStream(self.user).open()]
        self.assertTrue(opening)

        self.client.force_login(self.user)
        response = self.client.get(self.URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertIs(response.json()["complete"], True)

        # An event a stream recounts is made when it is sent: its id and its
        # time are its own each time.
        def told(events):
            return [(event["type"], event["data"]) for event in events]

        self.assertEqual(told(response.json()["events"]), told(opening))

    def test_an_event_is_answered_whole(self):
        """The page reads an event the same way wherever it comes from."""
        self.client.force_login(self.user)
        events = self.client.get(self.URL).json()["events"]
        self.assertTrue(events)
        for event in events:
            self.assertEqual(
                set(event),
                {
                    "specversion",
                    "id",
                    "type",
                    "source",
                    "subject",
                    "time",
                    "actor",
                    "data",
                },
            )

    def test_a_failing_provider_costs_the_others_nothing(self):
        broken = MagicMock()
        broken.get_initial_events.side_effect = RuntimeError("down")
        working = MagicMock()
        working.get_initial_events.return_value = [
            _event("notifications.unread.changed", {"count": 4})
        ]
        self.client.force_login(self.user)

        with (
            patch.object(
                sse,
                "_init_providers",
                return_value={"chat": broken, "notifications": working},
            ),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            response = self.client.get(self.URL)

        # Not complete: the page must not take the stream's position for its
        # own, which would skip what the failed provider had for it.
        self.assertEqual(
            response.json(),
            {
                "events": [
                    {"type": "notifications.unread.changed", "data": {"count": 4}}
                ],
                "complete": False,
            },
        )

    def test_a_count_that_cannot_be_read_leaves_the_answer_incomplete(self):
        """A provider that kept the failure to itself would have the answer
        called complete, and the page never ask for its count again."""
        self.client.force_login(self.user)
        for count in (
            "workspace.notifications.sse_provider.get_unread_count",
            "workspace.chat.sse_provider.get_unread_counts",
        ):
            with (
                self.subTest(count=count),
                patch(count, side_effect=RuntimeError("down")),
                self.assertLogs("workspace.core.views.sse", level="ERROR"),
            ):
                self.assertIs(self.client.get(self.URL).json()["complete"], False)

    def test_a_log_that_cannot_be_read_leaves_the_answer_incomplete(self):
        self.client.force_login(self.user)
        with (
            patch.object(sse, "read_events", side_effect=ConnectionError("down")),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            response = self.client.get(self.URL, {"last_event_id": START})

        self.assertIs(response.json()["complete"], False)

    def test_an_end_of_log_that_cannot_be_read_leaves_the_answer_incomplete(self):
        """Where the stream starts is unknown: nothing is answered that the
        page could take for the whole."""
        self.client.force_login(self.user)
        with (
            patch.object(sse, "log_head", side_effect=ConnectionError("down")),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            response = self.client.get(self.URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"events": [], "complete": False})

    def test_a_provider_that_cannot_start_leaves_the_answer_incomplete(self):
        self.client.force_login(self.user)
        with (
            patch.object(
                ImportsSSEProvider, "__init__", side_effect=RuntimeError("down")
            ),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            response = self.client.get(self.URL)

        self.assertIs(response.json()["complete"], False)
        self.assertTrue(response.json()["events"], "the other providers answered")

    def test_a_tab_coming_back_is_given_what_was_queued_since_its_cursor(self):
        """A page restored from the bfcache joins a stream that kept running,
        and the snapshot is all it reads of what it missed: without the replay
        a ``files.lock.released`` sent meanwhile never reaches it, and its
        editor stays read-only."""
        released = {"file": "f-1"}
        push_user_event("files", self.user.id, _event("files.lock.released", released))
        self.client.force_login(self.user)

        def types(response):
            return [event["type"] for event in response.json()["events"]]

        # A page that has just rendered already reflects it.
        self.assertNotIn("files.lock.released", types(self.client.get(self.URL)))

        back = self.client.get(self.URL, {"last_event_id": START})
        self.assertIn(
            {"type": "files.lock.released", "data": released},
            back.json()["events"],
        )

    def test_reading_consumes_nothing(self):
        """The stream must still find what a snapshot read."""
        push_user_event("files", self.user.id, _event("files.lock.released"))
        self.client.force_login(self.user)

        def queued():
            answer = self.client.get(self.URL, {"last_event_id": START}).json()
            return [
                event
                for event in answer["events"]
                if event["type"] == "files.lock.released"
            ]

        self.assertEqual(len(queued()), 1)
        self.assertEqual(queued(), queued())

        opening = UserStream(self.user, START).open()
        self.assertIn("files.lock.released", _types(opening))

    def test_built_in_the_zone_and_language_a_stream_runs_in(self):
        """A stream body runs once the middlewares have left, in UTC and in the
        instance's language. An event built otherwise here would read
        differently in a tab depending on when it joined the stream."""
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        set_setting(self.user, "core", "language", "fr")
        seen = {}

        def initial_events():
            seen["zone"] = timezone.get_current_timezone_name()
            seen["language"] = translation.get_language()
            return []

        provider = MagicMock()
        provider.get_initial_events.side_effect = initial_events
        self.client.force_login(self.user)

        with patch.object(sse, "_init_providers", return_value={"chat": provider}):
            self.client.get(self.URL)

        self.assertEqual(seen, {"zone": "UTC", "language": "en"})

    def test_is_revalidated_on_every_read(self):
        self.client.force_login(self.user)
        response = self.client.get(self.URL)
        self.assertEqual(response["Cache-Control"], "private, no-cache")


class ShownUserTests(TestCase):
    """A tab outlives its session. Its stream then reconnects with the cookie
    of whoever signed in since, and would hand that account's events to a page
    of the first one: the page says who it shows, and is refused anyone else's.
    """

    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="sse-alice", password="p")
        cls.bob = User.objects.create_user(username="sse-bob", password="p")

    def _status(self, url, shown=None):
        query = {} if shown is None else {"user": shown}
        with patch.object(sse, "_event_stream", return_value=iter(())):
            return self.client.get(url, query).status_code

    def test_another_users_page_is_refused(self):
        self.client.force_login(self.bob)
        for url in ("/api/v1/stream", "/api/v1/stream/snapshot"):
            with self.subTest(url=url):
                self.assertEqual(self._status(url, shown=self.alice.pk), 403)
                self.assertEqual(self._status(url, shown="nobody"), 403)

    def test_the_users_own_page_is_answered(self):
        self.client.force_login(self.alice)
        for url in ("/api/v1/stream", "/api/v1/stream/snapshot"):
            with self.subTest(url=url):
                self.assertEqual(self._status(url, shown=self.alice.pk), 200)

    def test_a_page_that_names_nobody_is_answered(self):
        self.client.force_login(self.alice)
        for url in ("/api/v1/stream", "/api/v1/stream/snapshot"):
            with self.subTest(url=url):
                self.assertEqual(self._status(url), 200)

    def test_a_refused_stream_is_nobodys_activity(self):
        """The worker of a tab left open keeps asking, every 20 seconds while
        that tab is on screen. Counted as activity, each refusal would keep
        the account now signed in "online" and hold back its web push."""
        self.client.force_login(self.bob)
        with patch("workspace.users.services.presence.touch") as touch:
            self.assertEqual(self._status("/api/v1/stream", shown=self.alice.pk), 403)
            touch.assert_not_called()
            # Like the stream it stands in for.
            self.assertEqual(self._status("/api/v1/stream", shown=self.bob.pk), 200)
            touch.assert_not_called()


@override_settings(PREVIEW_VISIBILITY="staff")
class StreamModuleVisibilityTests(TestCase):
    """The stream is served by core, so the module guard never sees it: a
    provider of a module the user may not reach is not started at all."""

    def test_a_hidden_module_provides_no_events(self):
        regular = User.objects.create_user(username="regular", password="p")
        self.assertNotIn("imports", sse._init_providers(regular, False))

    def test_the_audience_gets_them(self):
        staff = User.objects.create_user(username="staff", password="p", is_staff=True)
        self.assertIn("imports", sse._init_providers(staff, False))

    def test_a_snapshot_leaves_a_hidden_module_out_too(self):
        regular = User.objects.create_user(username="regular", password="p")
        staff = User.objects.create_user(username="staff", password="p", is_staff=True)
        job = {"uuid": "j-1", "status": "running"}

        def types(user):
            self.client.force_login(user)
            events = self.client.get("/api/v1/stream/snapshot").json()["events"]
            return [event["type"] for event in events]

        with patch.object(
            ImportsSSEProvider,
            "get_initial_events",
            return_value=[_event("imports.job.progressed", job)],
        ):
            self.assertIn("imports.job.progressed", types(staff))
            self.assertNotIn("imports.job.progressed", types(regular))
