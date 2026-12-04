from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.chat.events import CallStarted
from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services import call_signaling as sig
from workspace.chat.sse_provider import SLUG
from workspace.chat.tests.call_events import queue_call_event
from workspace.core.tests.streams import OpenStream


def _names(events):
    return [name for name, _data in events]


class CallSseDeliveryTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="u", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        self.peer = User.objects.create_user(username="peer", password="x")

    def _stream(self, cursor=None):
        return OpenStream(self.user, SLUG, cursor=cursor)

    def _signal(self, signal_type):
        with self.captureOnCommitCallbacks(execute=True):
            sig.send_signal("s1", self.user.id, self.peer, {"type": signal_type})

    def _call_started(self):
        queue_call_event(self.user.id, CallStarted, {"uuid": "s1"})

    def test_a_wake_up_sends_the_queued_call_events(self):
        stream = self._stream()
        self._call_started()
        self.assertIn("chat.call.started", _names(stream.wake()))

    def test_call_events_are_sent_even_when_not_dirty(self):
        # Signaling latency matters: deliver on a timer tick too.
        stream = self._stream()
        self._signal("offer")
        self.assertEqual(_names(stream.tick()), ["chat.call_signal.sent"])

    def test_an_event_is_sent_once_per_stream(self):
        stream = self._stream()
        self._call_started()
        self.assertEqual(_names(stream.tick()), ["chat.call.started"])
        self.assertEqual(stream.tick(), [])

    def test_every_stream_of_a_user_gets_the_signal(self):
        """The voice room and any other page of the user each run a stream:
        whichever looks first must not take the signal from the other."""
        other_page = self._stream()
        voice_room = self._stream()
        self._signal("offer")

        self.assertEqual(_names(other_page.tick()), ["chat.call_signal.sent"])
        self.assertEqual(_names(voice_room.tick()), ["chat.call_signal.sent"])

    def test_a_page_that_just_loaded_is_not_sent_what_came_before(self):
        self._call_started()
        stream = self._stream()
        self.assertEqual(_names(stream.open()), ["chat.unread.changed"])
        self.assertEqual(stream.tick(), [])

    def test_a_stream_opened_again_gets_what_was_queued_while_it_was_closed(self):
        first = self._stream()
        self._signal("offer")
        first.tick()
        # The stream drops here, and the peer goes on signaling.
        self._signal("ice")

        reopened = self._stream(cursor=first.cursor)
        queued = [
            data["signal"]["type"]
            for name, data in reopened.open()
            if name == "chat.call_signal.sent"
        ]

        self.assertEqual(queued, ["ice"])
        self.assertEqual(reopened.tick(), [])

    def test_a_stream_that_sent_nothing_of_the_log_still_names_where_it_stands(self):
        """Its unread count carries a position: the stream reopened from it
        must not start at the end of the log, past the call queued since."""
        first = self._stream()
        first.open()
        ((_slug, _count, position),) = first.sent
        self._call_started()

        reopened = self._stream(cursor=position)

        self.assertIn("chat.call.started", _names(reopened.open()))
