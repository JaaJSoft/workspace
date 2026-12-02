from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from workspace.chat.tests.call_events import call_events
from workspace.chat.tests.stream import sent

User = get_user_model()


class CallDiagnosticSignalTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.user = User.objects.create_user(username="alice", password="pw")
        self.other = User.objects.create_user(username="bob", password="pw")
        self.client = APIClient()
        self.url = reverse("chat-call-diagnostic-signal")

    def test_requires_authentication(self):
        resp = self.client.post(
            self.url, {"lane": "to_callee", "signal": {}, "run_id": "r1"}, format="json"
        )
        self.assertIn(resp.status_code, (401, 403))

    def test_valid_signal_echoes_to_sender_only(self):
        self.client.force_authenticate(self.user)
        signal = {"type": "offer", "sdp": "v=0..."}
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                self.url,
                {"lane": "to_callee", "signal": signal, "run_id": "run-123"},
                format="json",
            )
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")

        # Echo lands in the sender's own mailbox...
        self.assertEqual(
            call_events(self.user.id),
            [
                (
                    "chat.call_diagnostic_signal.sent",
                    {"lane": "to_callee", "signal": signal, "run_id": "run-123"},
                )
            ],
        )

        # ...and never leaks to another user.
        self.assertEqual(call_events(self.other.id), [])

    def test_signal_delivered_through_chat_sse_poll(self):
        # Evidence: the echo enqueued by the endpoint must be re-emitted by the
        # same user's ChatSSEProvider.poll() as a diagnostic signal event.
        from workspace.chat.sse_provider import ChatSSEProvider

        self.client.force_authenticate(self.user)
        provider = ChatSSEProvider(self.user, None)
        signal = {"type": "offer", "sdp": "v=0..."}
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                self.url,
                {"lane": "to_callee", "signal": signal, "run_id": "run-xyz"},
                format="json",
            )
        self.assertEqual(resp.status_code, 204)

        events = sent(provider.poll(None))
        names = [name for name, _data in events]
        self.assertIn("chat.call_diagnostic_signal.sent", names)
        env = next(d for n, d in events if n == "chat.call_diagnostic_signal.sent")
        self.assertEqual(env["run_id"], "run-xyz")
        self.assertEqual(env["lane"], "to_callee")

    def test_invalid_lane_rejected(self):
        self.client.force_authenticate(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                self.url,
                {"lane": "sideways", "signal": {}, "run_id": "r1"},
                format="json",
            )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["lane"])
        self.assertEqual(call_events(self.user.id), [])

    def test_invalid_signal_type_rejected(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            {"lane": "to_caller", "signal": "not-an-object", "run_id": "r1"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["signal"])

    def test_missing_run_id_rejected(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            {"lane": "to_caller", "signal": {}},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["run_id"])

    def tearDown(self):
        from django.core.cache import cache

        cache.clear()
