"""The event stream as an endpoint of the API: who may open it, which events
it sends, and what the schema says of it."""

from base64 import b64encode
from datetime import timedelta
from unittest.mock import MagicMock, patch

import orjson
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from drf_spectacular.generators import SchemaGenerator
from knox.models import AuthToken
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from workspace.chat.sse_provider import ChatSSEProvider
from workspace.core.event_log import START
from workspace.core.services.stream_access import access_stands
from workspace.core.sse_registry import push_user_event
from workspace.core.views import sse
from workspace.users.authentication import BasicAuthentication, TokenAuthentication
from workspace.users.services.api_tokens import create_token, revoke_token

User = get_user_model()

URL = "/api/v1/stream"
PASSWORD = "first-pass"


def _event(event_type, data=None):
    return {"type": event_type, "data": data or {}}


def _basic(username, password):
    return "Basic " + b64encode(f"{username}:{password}".encode()).decode()


class StreamApiTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="reader", password=PASSWORD)
        self.label, self.token = create_token(self.user)
        self.as_token = {"HTTP_AUTHORIZATION": f"Token {self.token}"}
        self.as_password = {"HTTP_AUTHORIZATION": _basic("reader", PASSWORD)}

    def _queue(self, slug, event_type, data=None):
        push_user_event(slug, self.user.id, _event(event_type, data))

    def _open(self, query=None, **headers):
        """The answer of a stream that sends what it opens with, then ends."""
        hub = MagicMock()
        hub.transport = "pubsub"
        with (
            patch.object(sse, "_MAX_CONNECTION_SECONDS", -1),
            patch.object(sse, "get_hub", return_value=hub),
        ):
            response = self.client.get(URL, query or {}, **headers)
            if response.status_code == 200:
                response.body = b"".join(response.streaming_content).decode()
        return response

    def _types(self, query=None, **headers):
        """The types of the events a stream opened from the start of the log
        sends, in turn."""
        response = self._open({"cursor": START, **(query or {})}, **headers)
        self.assertEqual(response.status_code, 200, response)
        return [
            orjson.loads(line[len("data: ") :])["type"]
            for line in response.body.split("\n")
            if line.startswith("data: ")
        ]


class WhoMayOpenItTests(StreamApiTestCase):
    def test_a_token_opens_the_stream(self):
        response = self._open(**self.as_token)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/event-stream")

    def test_a_password_opens_the_stream(self):
        self.assertEqual(self._open(**self.as_password).status_code, 200)

    def test_a_session_still_opens_the_stream(self):
        self.client.force_login(self.user)

        self.assertEqual(self._open().status_code, 200)

    def test_a_client_that_asks_for_an_event_stream_is_answered_one(self):
        response = self._open(HTTP_ACCEPT="text/event-stream", **self.as_token)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/event-stream")

    def test_nobody_is_refused_in_json_whatever_was_asked_for(self):
        for accept in ("text/event-stream", "*/*"):
            with self.subTest(accept=accept):
                response = self._open(HTTP_ACCEPT=accept)

                self.assertEqual(response.status_code, 403)
                self.assertEqual(response["Content-Type"], "application/json")
                self.assertIn("detail", response.json())

    def test_a_token_that_was_revoked_is_refused(self):
        revoke_token(self.label)

        self.assertIn(self._open(**self.as_token).status_code, (401, 403))

    def test_a_stream_is_nobodys_activity_whoever_opens_it(self):
        with patch("workspace.users.services.presence.touch") as touch:
            self._open(**self.as_token)
            self._open()

        touch.assert_not_called()


class WhichEventsTests(StreamApiTestCase):
    def setUp(self):
        super().setUp()
        self._queue("chat", "chat.message.deleted", {"uuid": "m-1"})
        self._queue("chat", "chat.reaction.added", {"message": "m-1"})
        self._queue("files", "files.lock.released", {"file": "f-1"})

    def _queued(self, **query):
        """The queued events a token is sent, without what providers add."""
        return [
            event_type
            for event_type in self._types(query, **self.as_token)
            if not event_type.endswith(".changed")
        ]

    def test_every_type_by_default(self):
        self.assertEqual(
            self._queued(),
            ["chat.message.deleted", "chat.reaction.added", "files.lock.released"],
        )

    def test_one_type(self):
        self.assertEqual(
            self._queued(type="files.lock.released"), ["files.lock.released"]
        )

    def test_every_type_under_a_prefix(self):
        self.assertEqual(
            self._queued(type="chat.*"), ["chat.message.deleted", "chat.reaction.added"]
        )
        self.assertEqual(self._queued(type="chat.message.*"), ["chat.message.deleted"])

    def test_several_types_repeated_or_separated_by_commas(self):
        both = ["chat.reaction.added", "files.lock.released"]

        self.assertEqual(self._queued(type="chat.reaction.added,files.*"), both)
        self.assertEqual(
            self._queued(type=["chat.reaction.added", "files.lock.released"]), both
        )

    def test_a_type_nothing_declares_is_refused(self):
        for asked in ("chat.mesage.created", "nothing.*", "*"):
            with self.subTest(type=asked):
                response = self._open({"type": asked}, **self.as_token)

                self.assertEqual(response.status_code, 400)
                self.assertIn("type", response.json())

    def test_what_a_provider_adds_is_sent_by_its_type_too(self):
        self.assertIn("chat.unread.changed", self._types(**self.as_token))
        self.assertNotIn(
            "chat.unread.changed", self._types({"type": "files.*"}, **self.as_token)
        )

    def test_a_provider_none_of_whose_types_is_asked_for_does_no_work(self):
        with patch.object(ChatSSEProvider, "get_initial_events") as counted:
            self._types({"type": "files.*"}, **self.as_token)

        counted.assert_not_called()

    def test_a_page_may_ask_for_some_types_too(self):
        self.client.force_login(self.user)

        self.assertEqual(
            self._types({"type": "files.lock.released"}), ["files.lock.released"]
        )


class SignalsOfTheMomentTests(StreamApiTestCase):
    """Someone typing, a call being set up: for whoever has the page open."""

    def setUp(self):
        super().setUp()
        self._queue("chat", "chat.typing.started", {"conversation": "c-1"})
        self._queue("chat", "chat.message.deleted", {"uuid": "m-1"})

    def test_a_page_is_sent_them(self):
        self.client.force_login(self.user)

        self.assertIn("chat.typing.started", self._types())

    def test_a_token_is_not(self):
        types = self._types(**self.as_token)

        self.assertNotIn("chat.typing.started", types)
        self.assertIn("chat.message.deleted", types)

    def test_a_password_is_not(self):
        self.assertNotIn("chat.typing.started", self._types(**self.as_password))

    def test_a_token_cannot_ask_for_them(self):
        self.assertEqual(
            self._types({"type": "chat.typing.started"}, **self.as_token), []
        )


class WhatVouchedForItTests(StreamApiTestCase):
    """A stream opened with a token or a password is asked again of them."""

    def _request(self, authenticator, **headers):
        request = Request(
            APIRequestFactory().get(URL, **headers), authenticators=[authenticator]
        )
        # Authenticated as the view would have it by the time it streams.
        self.assertEqual(request.user, self.user)
        return request

    def test_a_token_left_alone_still_stands(self):
        self.assertTrue(
            access_stands(self._request(TokenAuthentication(), **self.as_token))
        )

    def test_a_revoked_token_ends_it(self):
        request = self._request(TokenAuthentication(), **self.as_token)

        revoke_token(self.label)

        self.assertFalse(access_stands(request))

    def test_a_token_past_its_expiry_ends_it(self):
        request = self._request(TokenAuthentication(), **self.as_token)

        AuthToken.objects.filter(user=self.user).update(
            expiry=timezone.now() - timedelta(seconds=1)
        )

        self.assertFalse(access_stands(request))

    def test_a_token_of_a_disabled_account_ends_it(self):
        request = self._request(TokenAuthentication(), **self.as_token)

        User.objects.filter(pk=self.user.pk).update(is_active=False)

        self.assertFalse(access_stands(request))

    def test_a_password_left_alone_still_stands(self):
        self.assertTrue(
            access_stands(self._request(BasicAuthentication(), **self.as_password))
        )

    def test_a_password_that_changed_ends_it(self):
        request = self._request(BasicAuthentication(), **self.as_password)

        elsewhere = User.objects.get(pk=self.user.pk)
        elsewhere.set_password("second-pass")
        elsewhere.save()

        self.assertFalse(access_stands(request))

    def test_a_token_revoked_while_its_stream_runs_ends_the_stream(self):
        clock = {"now": 0.0}
        hub = MagicMock()
        hub.transport = "pubsub"

        def a_minute_passes(timeout):
            revoke_token(self.label)
            clock["now"] += 60
            self._queue("files", "files.lock.released", {"file": "f-1"})
            return {"files": False}

        hub.subscribe.return_value.wait.side_effect = a_minute_passes
        with (
            patch.object(sse, "_MAX_CONNECTION_SECONDS", 100),
            patch.object(sse, "get_hub", return_value=hub),
            patch(
                "workspace.core.views.sse.time.monotonic",
                side_effect=lambda: clock["now"],
            ),
        ):
            response = self.client.get(URL, {"type": "files.*"}, **self.as_token)
            body = b"".join(response.streaming_content).decode()

        self.assertNotIn("files.lock.released", body)


class SchemaTests(TestCase):
    def test_the_stream_is_in_the_schema_with_what_it_takes_and_answers(self):
        schema = SchemaGenerator().get_schema(request=None, public=True)

        stream = schema["paths"]["/api/v1/stream"]["get"]
        self.assertEqual(
            {parameter["name"] for parameter in stream["parameters"]},
            {"type", "cursor", "user"},
        )
        self.assertIn("text/event-stream", stream["responses"]["200"]["content"])
