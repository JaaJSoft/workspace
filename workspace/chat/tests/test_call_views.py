import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services import calls
from workspace.chat.tests.call_events import call_events
from workspace.chat.tests.stream import queue_position


class CallViewTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.a = User.objects.create_user(username="a", password="x")
        self.b = User.objects.create_user(username="b", password="x")
        self.outsider = User.objects.create_user(username="out", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.a
        )
        for u in (self.a, self.b):
            ConversationMember.objects.create(conversation=self.conv, user=u)
        self.client = APIClient()

    def tearDown(self):
        cache.clear()

    def _url(self, suffix=""):
        return f"/api/v1/chat/conversations/{self.conv.uuid}/call{suffix}"

    def test_join_starts_call_and_returns_ice_servers(self):
        self.client.force_authenticate(self.a)
        resp = self.client.post(self._url("/join"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(sorted(resp.data), ["call", "ice_servers"])
        self.assertTrue(resp.data["call"]["is_active"])
        self.assertEqual(resp.data["call"], self.client.get(self._url()).data)

    def test_a_conversation_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)
        calls_of = "/api/v1/chat/conversations/{}/call{}"
        for method, suffix, body in (
            ("get", "", None),
            ("post", "/join", None),
            ("post", "/heartbeat", {"media_state": {"audio": True}}),
            ("post", "/signal", {"recipient": self.a.id, "signal": {"type": "offer"}}),
        ):
            with self.subTest(suffix=suffix):

                def answer(conversation_uuid, method=method, suffix=suffix, body=body):
                    resp = getattr(self.client, method)(
                        calls_of.format(conversation_uuid, suffix), body, format="json"
                    )
                    return resp.status_code, resp.content

                self.assertEqual(answer(self.conv.uuid), answer(uuid.uuid4()))
                self.assertEqual(answer(self.conv.uuid)[0], 404)
        self.assertIsNone(calls.get_active_call(self.conv.uuid))

    def test_state_reports_inactive_then_active(self):
        self.client.force_authenticate(self.a)
        self.assertEqual(
            self.client.get(self._url()).json(),
            {
                "is_active": False,
                "uuid": None,
                "started_by": None,
                "started_at": None,
                "media_kind": None,
                "participants": [],
            },
        )
        self.client.post(self._url("/join"))
        state = self.client.get(self._url()).json()
        session = calls.get_active_call(self.conv.uuid)
        user = {
            "id": self.a.id,
            "username": "a",
            "first_name": "",
            "last_name": "",
            "avatar_url": state["started_by"]["avatar_url"],
        }
        self.assertEqual(
            state,
            {
                "is_active": True,
                "uuid": str(session.uuid),
                "started_by": user,
                "started_at": state["started_at"],
                "media_kind": session.media_kind,
                "participants": [{"user": user, "media_state": {"audio": True}}],
            },
        )
        self.assertTrue(state["started_at"].endswith("Z"))

    def test_full_room_returns_409(self):
        from django.test import override_settings

        self.client.force_authenticate(self.a)
        with override_settings(CHAT_CALL_MAX_PARTICIPANTS=1):
            self.client.post(self._url("/join"))
            self.client.force_authenticate(self.b)
            resp = self.client.post(self._url("/join"))
        self.assertEqual(resp.status_code, 409)

    def test_signal_is_delivered_to_target(self):
        self.client.force_authenticate(self.a)
        self.client.post(self._url("/join"))
        self.client.force_authenticate(self.b)
        self.client.post(self._url("/join"))
        before = queue_position(self.b.id)
        self.client.force_authenticate(self.a)
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                self._url("/signal"),
                {"recipient": self.b.id, "signal": {"type": "offer", "sdp": "x"}},
                format="json",
            )
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        ((event_type, data),) = call_events(self.b.id, after=before)
        self.assertEqual(event_type, "chat.call_signal.sent")
        self.assertEqual(data["sender"]["id"], self.a.id)
        # The envelope must carry the active call SESSION id (not the
        # conversation id), so clients can scope signals to the right call.
        session = calls.get_active_call(self.conv.uuid)
        self.assertEqual(data["call"], str(session.uuid))

    def test_a_signal_to_a_non_member_answers_like_one_to_nobody(self):
        self.client.force_authenticate(self.a)
        self.client.post(self._url("/join"))

        def answer(user_id):
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(
                    self._url("/signal"),
                    {"recipient": user_id, "signal": {"type": "offer"}},
                    format="json",
                )
            return resp.status_code, resp.content.replace(str(user_id).encode(), b"?")

        self.assertEqual(answer(self.outsider.id), answer(99999))
        self.assertEqual(answer(self.outsider.id)[0], 400)
        self.assertEqual(call_events(self.outsider.id), [])

    def test_a_signal_without_a_call_is_a_conflict(self):
        self.client.force_authenticate(self.a)
        for suffix, body in (
            ("/signal", {"recipient": self.b.id, "signal": {"type": "offer"}}),
            ("/heartbeat", {"media_state": {"audio": True}}),
        ):
            with self.subTest(suffix=suffix):
                resp = self.client.post(self._url(suffix), body, format="json")
                self.assertEqual(resp.status_code, 409)
                self.assertEqual(list(resp.data), ["detail"])

    def test_heartbeat_updates_presence(self):
        self.client.force_authenticate(self.a)
        self.client.post(self._url("/join"))
        resp = self.client.post(
            self._url("/heartbeat"),
            {"media_state": {"audio": False}},
            format="json",
        )
        self.assertEqual(resp.status_code, 204)
        session = calls.get_active_call(self.conv.uuid)
        self.assertEqual(
            calls.get_presence(session.uuid)[str(self.a.id)], {"audio": False}
        )

    def test_a_media_state_only_says_what_is_sent(self):
        """The others are shown it: what they could not be is not kept."""
        self.client.force_authenticate(self.a)
        self.client.post(self._url("/join"))
        resp = self.client.post(
            self._url("/heartbeat"), {"media_state": {"audio": "loud"}}, format="json"
        )
        self.assertEqual(resp.status_code, 400)
        self.client.post(
            self._url("/heartbeat"),
            {"media_state": {"video": True, "note": "x"}},
            format="json",
        )
        session = calls.get_active_call(self.conv.uuid)
        self.assertEqual(
            calls.get_presence(session.uuid)[str(self.a.id)], {"video": True}
        )

    def test_a_changed_media_state_is_told_to_the_others_only(self):
        """The page that muted itself already shows it."""
        self.client.force_authenticate(self.a)
        self.client.post(self._url("/join"))
        session = calls.get_active_call(self.conv.uuid)
        before = {user.id: queue_position(user.id) for user in (self.a, self.b)}

        def beat(media_state):
            with self.captureOnCommitCallbacks(execute=True):
                return self.client.post(
                    self._url("/heartbeat"), {"media_state": media_state}, format="json"
                )

        beat({"audio": False})
        # A beat that changes nothing tells nobody.
        beat({"audio": False})

        (event,) = call_events(self.b.id, after=before[self.b.id])
        self.assertEqual(event[0], "chat.call_participant.updated")
        self.assertEqual(event[1]["call"], str(session.uuid))
        self.assertEqual(event[1]["user"]["id"], self.a.id)
        self.assertEqual(event[1]["media_state"], {"audio": False})
        self.assertEqual(call_events(self.a.id, after=before[self.a.id]), [])

    def test_signal_with_boolean_user_id_rejected(self):
        self.client.force_authenticate(self.a)
        self.client.post(self._url("/join"))
        resp = self.client.post(
            self._url("/signal"),
            {"recipient": True, "signal": {"type": "offer"}},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["recipient"])

    def test_leave_ends_solo_call(self):
        self.client.force_authenticate(self.a)
        self.client.post(self._url("/join"))
        resp = self.client.post(self._url("/leave"))
        self.assertEqual(resp.status_code, 204)
        self.assertIsNone(calls.get_active_call(self.conv.uuid))

    def test_cannot_start_call_in_bot_conversation(self):
        from workspace.ai.models import BotProfile

        User = get_user_model()
        bot = User.objects.create_user(username="callbot", password="x")
        BotProfile.objects.create(user=bot, is_public=True)
        bot_conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.a
        )
        ConversationMember.objects.create(conversation=bot_conv, user=self.a)
        ConversationMember.objects.create(conversation=bot_conv, user=bot)

        self.client.force_authenticate(self.a)
        resp = self.client.post(f"/api/v1/chat/conversations/{bot_conv.uuid}/call/join")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertIsNone(calls.get_active_call(bot_conv.uuid))

    def test_a_group_whose_bot_left_can_call(self):
        """A bot that left must not keep calls disabled for the people who
        remain."""
        from django.utils import timezone

        from workspace.ai.models import BotProfile

        User = get_user_model()
        bot = User.objects.create_user(username="leftbot", password="x")
        BotProfile.objects.create(user=bot, is_public=True)
        ConversationMember.objects.create(
            conversation=self.conv, user=bot, left_at=timezone.now()
        )

        self.client.force_authenticate(self.a)
        resp = self.client.post(self._url("/join"))
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(calls.get_active_call(self.conv.uuid))
