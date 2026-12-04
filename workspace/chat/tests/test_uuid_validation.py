"""Regression tests: malformed UUID query/header values must not crash with 500.

A non-UUID string passed to ``Model.objects.get(uuid=...)``,
``filter(uuid=...)``, or ``Q(...uuid=...)`` causes Django's
``UUIDField.to_python`` to raise ``ValidationError`` deep in the
cleaning layer. The surrounding ``except Model.DoesNotExist`` does not
catch it, so the exception escapes the view as a bare 500.

These tests pin the fix that routes user-supplied UUIDs through
``parse_uuid_or_none`` at the view boundary.
"""

from django.core.cache import cache
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.tests.test_chat import ChatTestMixin


class MessagesPagingParamsTests(ChatTestMixin, APITestCase):
    """GET /api/v1/chat/conversations/<id>/messages?limit=<bad>&offset=<bad>"""

    def url(self):
        return f"/api/v1/chat/conversations/{self.group.pk}/messages"

    def test_malformed_paging_params_are_refused_by_name(self):
        self.client.force_authenticate(self.creator)
        for param, value in (
            ("limit", "abc"),
            ("limit", "0"),
            ("limit", "1001"),
            ("offset", "-1"),
            ("offset", "abc"),
            ("count", "maybe"),
        ):
            with self.subTest(param=param, value=value):
                resp = self.client.get(self.url(), {param: value})
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(list(resp.data), [param])


class MessagesUIMessageParamTests(ChatTestMixin, APITestCase):
    """GET /chat/<uuid>/messages?message=<bad> (UI partial)"""

    def setUp(self):
        cache.clear()
        super().setUp()

    def tearDown(self):
        cache.clear()

    def url(self):
        return f"/chat/{self.group.pk}/messages"

    def test_malformed_message_opens_the_latest_page(self):
        self.client.force_login(self.creator)
        resp = self.client.get(self.url(), {"message": "not-a-uuid"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)


class SSELastEventIDTests(ChatTestMixin, APITestCase):
    """The stream must not crash on a malformed Last-Event-ID."""

    def test_malformed_last_event_id_does_not_crash(self):
        """A Last-Event-ID that is no place in the log is read as 'no cursor'."""
        self.client.force_login(self.creator)
        fresh = self.client.get("/api/v1/stream/snapshot").json()

        for last_event_id in ("not-a-uuid", "", "1.5", str(self.group.uuid)):
            with self.subTest(last_event_id=last_event_id):
                response = self.client.get(
                    "/api/v1/stream/snapshot", {"last_event_id": last_event_id}
                )
                # Did not fail, and answers what a page that just loaded gets.
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(
                    [event["type"] for event in response.json()["events"]],
                    [event["type"] for event in fresh["events"]],
                )
