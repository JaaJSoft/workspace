from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.chat.events import CallStarted
from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services import call_signaling as sig
from workspace.chat.sse_provider import ChatSSEProvider
from workspace.chat.tests.call_events import queue_call_event


def _names(events):
    return [event["type"] for event, _resume_point in events]


class CallSseDeliveryTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.user = User.objects.create_user(username="u", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        self.peer = User.objects.create_user(username="peer", password="x")

    def tearDown(self):
        cache.clear()

    def _signal(self, signal_type):
        with self.captureOnCommitCallbacks(execute=True):
            sig.send_signal("s1", self.user.id, self.peer, {"type": signal_type})

    def _call_started(self):
        queue_call_event(self.user.id, CallStarted, {"uuid": "s1"})

    def test_poll_emits_queued_call_events(self):
        provider = ChatSSEProvider(self.user, None)
        self._call_started()
        self.assertIn("chat.call.started", _names(provider.poll("dirty")))

    def test_call_events_emitted_even_when_not_dirty(self):
        # Signaling latency matters: deliver on the None (timeout) poll too.
        provider = ChatSSEProvider(self.user, None)
        self._signal("offer")
        self.assertEqual(_names(provider.poll(None)), ["chat.call_signal.sent"])

    def test_an_event_is_sent_once_per_stream(self):
        provider = ChatSSEProvider(self.user, None)
        self._call_started()
        self.assertEqual(_names(provider.poll(None)), ["chat.call.started"])
        self.assertEqual(provider.poll(None), [])

    def test_every_stream_of_a_user_gets_the_signal(self):
        """The voice room and any other page of the user each run a stream:
        whichever polls first must not take the signal from the other."""
        other_page = ChatSSEProvider(self.user, None)
        voice_room = ChatSSEProvider(self.user, None)
        self._signal("offer")

        self.assertEqual(_names(other_page.poll(None)), ["chat.call_signal.sent"])
        self.assertEqual(_names(voice_room.poll(None)), ["chat.call_signal.sent"])

    def test_a_page_that_just_loaded_is_not_sent_what_came_before(self):
        self._call_started()
        provider = ChatSSEProvider(self.user, None)
        self.assertEqual(_names(provider.get_initial_events()), ["chat.unread.changed"])
        self.assertEqual(provider.poll(None), [])

    def test_a_stream_opened_again_gets_what_was_queued_while_it_was_closed(self):
        first = ChatSSEProvider(self.user, None)
        self._signal("offer")
        ((_event, resume_point),) = first.poll(None)
        # The stream drops here, and the peer goes on signaling.
        self._signal("ice")

        reopened = ChatSSEProvider(self.user, resume_point)
        queued = [
            event["data"]["signal"]["type"]
            for event, _resume_point in reopened.get_initial_events()
            if event["type"] == "chat.call_signal.sent"
        ]

        self.assertEqual(queued, ["ice"])
        self.assertEqual(reopened.poll(None), [])

    def test_a_stream_that_sent_nothing_yet_still_names_where_it_stands(self):
        """The id of another provider's event carries this resume point: the
        stream reopened from it must not start the mailbox over."""
        first = ChatSSEProvider(self.user, None)
        self._call_started()

        reopened = ChatSSEProvider(self.user, first.resume_point())

        self.assertIn("chat.call.started", _names(reopened.get_initial_events()))
