from unittest import mock

from workspace.calls.services.exchange import echo_diagnostic_signal, say, send_signal
from workspace.calls.sse_provider import SLUG
from workspace.core.sse_hub import get_hub
from workspace.core.sse_registry import log_head
from workspace.core.tests.streams import OpenStream

from .base import CallTestCase, summary, told, types


class SignalTests(CallTestCase):
    def setUp(self):
        self.mine, self.theirs = self.enter(self.alice), self.enter(self.bob)

    def signal(self, signal):
        self.committed(send_signal, self.mine, self.theirs, signal)

    def test_a_signal_is_for_its_recipient_alone(self):
        before = {user: log_head(user.pk) for user in (self.alice, self.bob)}

        # It wakes a stream without having it recount anything.
        with mock.patch.object(get_hub(), "publish") as publish:
            self.signal({"type": "offer"})

        publish.assert_called_once_with(SLUG, [self.bob.pk], dirty=False)
        self.assertEqual(
            told(self.bob, after=before[self.bob]),
            [
                (
                    "calls.signal.sent",
                    {
                        "participant": str(self.mine.pk),
                        "recipient": str(self.theirs.pk),
                        "signal": {"type": "offer"},
                    },
                )
            ],
        )
        self.assertEqual(told(self.alice, after=before[self.alice]), [])

    def test_every_page_of_the_recipient_gets_it(self):
        """The call and any other page each read a stream: whichever looks
        first takes nothing from the other."""
        elsewhere, call_page = (OpenStream(self.bob, SLUG) for _ in range(2))
        for page in (elsewhere, call_page):
            page.open()

        self.signal({"type": "offer"})

        self.assertEqual(types(elsewhere.tick()), ["calls.signal.sent"])
        self.assertEqual(types(call_page.tick()), ["calls.signal.sent"])


class MessageTests(CallTestCase):
    def test_a_message_is_read_by_those_who_are_there(self):
        """Its author included: their page shows it once it went through."""
        mine = self.enter(self.alice)
        before = log_head(self.alice.pk)

        self.committed(say, mine, "Can you hear me?")

        self.assertEqual(
            told(self.alice, after=before),
            [
                (
                    "calls.message.sent",
                    {
                        "call": str(self.call.pk),
                        "participant": str(mine.pk),
                        "sender": summary(self.alice),
                        "text": "Can you hear me?",
                    },
                )
            ],
        )
        self.assertNotIn("calls.message.sent", types(told(self.bob)))

    def test_someone_put_out_of_the_conversation_reads_no_more(self):
        mine = self.enter(self.alice)
        self.enter(self.bob)
        self.put_out(self.bob)
        before = log_head(self.bob.pk)

        self.committed(say, mine, "Now that they are gone")

        self.assertEqual(told(self.bob, after=before), [])


class DiagnosticTests(CallTestCase):
    def test_a_signal_comes_back_to_its_sender_alone(self):
        signal = {"lane": "to_callee", "signal": {"type": "offer"}, "run_id": "run-1"}

        self.committed(echo_diagnostic_signal, self.alice, signal)

        self.assertEqual(told(self.alice), [("calls.diagnostic_signal.sent", signal)])
        self.assertEqual(told(self.bob), [])
