import uuid

from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from workspace.calls.models import Call
from workspace.calls.services.presence import FIRST_MEDIA_STATE
from workspace.core.sse_registry import log_head

from .base import CallTestCase, new_conversation, summary, told, types

CALLS = "/api/v1/calls"


class CallApiTestCase(CallTestCase):
    def setUp(self):
        self.as_alice, self.as_bob, self.as_carol = (
            self.api(user) for user in (self.alice, self.bob, self.carol)
        )

    def post(self, client, path, data=None):
        return self.committed(client.post, f"{CALLS}{path}", data, format="json")

    def come_in(self, client, call=None):
        """The uuid of whoever comes in, as their page knows itself."""
        answer = self.post(client, f"/{(call or self.call).pk}/participants")
        self.assertEqual(answer.status_code, 201, answer.content)
        return answer.data["uuid"]

    def assertSameAnswer(self, ask, *identifiers):
        """*ask* cannot tell these apart, and refuses them."""
        answers = {
            (answer.status_code, answer.content) for answer in map(ask, identifiers)
        }
        self.assertEqual(len(answers), 1, answers)
        ((status, _body),) = answers
        self.assertIn(status, (400, 404))


class ReadingCallsTests(CallApiTestCase):
    def test_a_call_says_who_is_in_it_and_what_it_belongs_to(self):
        mine = self.come_in(self.as_alice)

        call = self.as_bob.get(f"{CALLS}/{self.call.pk}").json()

        self.assertTrue(call["live_since"].endswith("Z"))
        (participant,) = call["participants"]
        self.assertTrue(participant["joined_at"].endswith("Z"))
        self.assertEqual(
            call,
            {
                "uuid": str(self.call.pk),
                "source": {
                    "type": "conversation",
                    "uuid": str(self.conversation.pk),
                    "name": "Launch",
                    "url": f"/chat/{self.conversation.pk}",
                },
                "live_since": call["live_since"],
                "participants": [
                    {
                        "uuid": mine,
                        "user": summary(self.alice),
                        "media_state": FIRST_MEDIA_STATE,
                        "joined_at": participant["joined_at"],
                    }
                ],
            },
        )

    def test_a_call_nobody_answers_in_is_not_live(self):
        """A little before the sweep says that it ended."""
        self.fall_silent(self.enter(self.alice))

        call = self.as_bob.get(f"{CALLS}/{self.call.pk}").json()

        self.assertIsNone(call["live_since"])
        self.assertEqual(call["participants"], [])

    def test_a_list_holds_the_calls_the_caller_may_be_in(self):
        theirs = new_conversation(self.bob, self.carol)
        self.post(
            self.as_bob, "", {"source": {"type": "conversation", "uuid": theirs.pk}}
        )

        def sources(client, **query):
            return {call["source"]["uuid"] for call in client.get(CALLS, query).json()}

        self.assertEqual(sources(self.as_alice), {str(self.conversation.pk)})
        self.assertEqual(
            sources(self.as_bob), {str(self.conversation.pk), str(theirs.pk)}
        )
        self.assertEqual(sources(self.as_bob, source=theirs.pk), {str(theirs.pk)})
        self.assertEqual(sources(self.as_alice, source=theirs.pk), set())

    def test_the_call_of_a_conversation_is_made_once(self):
        conversation = new_conversation(self.alice, self.bob)
        body = {"source": {"type": "conversation", "uuid": conversation.pk}}

        first, second = (
            self.post(client, "", body) for client in (self.as_alice, self.as_bob)
        )

        self.assertEqual((first.status_code, second.status_code), (201, 200))
        self.assertEqual(first.json(), second.json())
        self.assertEqual(first.json()["participants"], [])


class TakingPartTests(CallApiTestCase):
    def test_someone_comes_in(self):
        answer = self.post(self.as_alice, f"/{self.call.pk}/participants")

        self.assertEqual(answer.status_code, 201)
        self.assertEqual(answer.data["uuid"], str(self.call.participants.get().pk))
        self.assertEqual(answer.data["user"], summary(self.alice))
        self.assertEqual(answer.data["media_state"], FIRST_MEDIA_STATE)

    @override_settings(CHAT_CALL_MAX_PARTICIPANTS=1)
    def test_a_full_call_is_a_conflict(self):
        self.come_in(self.as_alice)

        answer = self.post(self.as_bob, f"/{self.call.pk}/participants")

        self.assertEqual(answer.status_code, 409)
        self.assertEqual(answer.json(), {"detail": "Call is full."})

    def test_someone_leaves(self):
        mine = self.come_in(self.as_alice)

        answer = self.committed(self.as_alice.delete, f"{CALLS}/participants/{mine}")

        self.assertEqual((answer.status_code, answer.content), (204, b""))
        self.assertFalse(self.call.participants.exists())

    def test_a_heartbeat_says_what_one_sends(self):
        mine = self.come_in(self.as_alice)
        before = log_head(self.bob.pk)
        path = f"/participants/{mine}/heartbeat"

        # A key left out reads as false, one that is not known is not kept.
        body = {"media_state": {"video": True, "note": "x"}}
        answer = self.post(self.as_alice, path, body)

        self.assertEqual((answer.status_code, answer.content), (204, b""))
        ((event_type, data),) = told(self.bob, after=before)
        self.assertEqual(event_type, "calls.participant.updated")
        self.assertEqual(
            data["media_state"], {"audio": False, "video": True, "screen": False}
        )
        refused = self.post(self.as_alice, path, {"media_state": {"audio": "loud"}})
        self.assertEqual(refused.status_code, 400)

    def test_a_signal_goes_to_another_participant(self):
        mine, theirs = self.come_in(self.as_alice), self.come_in(self.as_bob)
        before = log_head(self.bob.pk)

        answer = self.post(
            self.as_alice,
            f"/participants/{mine}/signal",
            {"recipient": theirs, "signal": {"type": "offer"}},
        )

        self.assertEqual((answer.status_code, answer.content), (204, b""))
        self.assertEqual(types(told(self.bob, after=before)), ["calls.signal.sent"])

    def test_a_message_reaches_the_others(self):
        mine = self.come_in(self.as_alice)
        self.come_in(self.as_bob)
        before = log_head(self.bob.pk)
        path = f"/participants/{mine}/say"

        answer = self.post(self.as_alice, path, {"text": "  <b>hello</b>  "})

        self.assertEqual((answer.status_code, answer.content), (204, b""))
        ((_event_type, data),) = told(self.bob, after=before)
        self.assertEqual(data["text"], "<b>hello</b>")
        for text in ("", "   ", "x" * 2001):
            refused = self.post(self.as_alice, path, {"text": text})
            self.assertEqual(refused.status_code, 400)
            self.assertEqual(list(refused.data), ["text"])


class OutOfReachTests(CallApiTestCase):
    """A call the caller may not be in answers like one that does not exist."""

    def test_a_call(self):
        for ask in (
            lambda pk: self.as_carol.get(f"{CALLS}/{pk}"),
            lambda pk: self.post(self.as_carol, f"/{pk}/participants"),
        ):
            self.assertSameAnswer(ask, self.call.pk, uuid.uuid4())
        self.assertFalse(self.call.participants.exists())

    def test_the_call_of_a_conversation(self):
        def ask(conversation_uuid, source_type="conversation"):
            source = {"type": source_type, "uuid": conversation_uuid}
            return self.post(self.as_carol, "", {"source": source})

        self.assertSameAnswer(ask, self.conversation.pk, uuid.uuid4())
        self.assertEqual(
            ask(self.conversation.pk).content, ask(uuid.uuid4(), "nothing").content
        )

    def test_another_participant(self):
        """Everyone in a call reads the others' uuids: they open nothing."""
        mine, theirs = self.come_in(self.as_alice), self.come_in(self.as_bob)
        for path, body in (
            ("heartbeat", {"media_state": {"audio": False}}),
            ("signal", {"recipient": mine, "signal": {"type": "offer"}}),
            ("say", {"text": "It was Bob"}),
        ):
            with self.subTest(path):
                self.assertSameAnswer(
                    lambda pk, path=path, body=body: self.post(
                        self.as_alice, f"/participants/{pk}/{path}", body
                    ),
                    theirs,
                    uuid.uuid4(),
                )
        self.assertSameAnswer(
            lambda pk: self.as_alice.delete(f"{CALLS}/participants/{pk}"),
            theirs,
            uuid.uuid4(),
        )
        self.assertEqual(self.call.participants.count(), 2)

    def test_the_recipient_of_a_signal(self):
        mine = self.come_in(self.as_alice)
        elsewhere = new_conversation(self.bob, self.carol)
        body = {"source": {"type": "conversation", "uuid": elsewhere.pk}}
        call = Call.objects.get(pk=self.post(self.as_carol, "", body).json()["uuid"])
        theirs = self.come_in(self.as_carol, call)
        before = log_head(self.carol.pk)

        self.assertSameAnswer(
            lambda pk: self.post(
                self.as_alice,
                f"/participants/{mine}/signal",
                {"recipient": pk, "signal": {"type": "offer"}},
            ),
            theirs,
            uuid.uuid4(),
        )
        self.assertEqual(told(self.carol, after=before), [])

    def test_anything_without_an_account(self):
        nobody = APIClient()
        for path in ("", f"/{self.call.pk}", "/ice-servers"):
            self.assertIn(nobody.get(f"{CALLS}{path}").status_code, (401, 403))
        answer = self.post(nobody, f"/{self.call.pk}/participants")
        self.assertIn(answer.status_code, (401, 403))


class PutOutTests(CallApiTestCase):
    """Bob is in the call when he is put out of the conversation."""

    def setUp(self):
        super().setUp()
        self.mine = self.come_in(self.as_alice)
        self.theirs = self.come_in(self.as_bob)
        self.put_out(self.bob)

    def test_they_act_no_more(self):
        for path, body in (
            ("heartbeat", {"media_state": {"audio": True}}),
            ("signal", {"recipient": self.mine, "signal": {"type": "offer"}}),
            ("say", {"text": "Still here"}),
        ):
            answer = self.post(self.as_bob, f"/participants/{self.theirs}/{path}", body)
            self.assertEqual(answer.status_code, 404, path)

    def test_nobody_signals_them_any_more(self):
        answer = self.post(
            self.as_alice,
            f"/participants/{self.mine}/signal",
            {"recipient": self.theirs, "signal": {"type": "offer"}},
        )

        self.assertEqual(answer.status_code, 400)

    def test_they_may_leave(self):
        answer = self.committed(
            self.as_bob.delete, f"{CALLS}/participants/{self.theirs}"
        )

        self.assertEqual(answer.status_code, 204)
        self.assertEqual(self.call.participants.count(), 1)


class ConnectionTests(CallApiTestCase):
    @override_settings(
        CHAT_CALL_ICE_SERVERS=[
            {"urls": "stun:s:1"},
            {"urls": "turn:t:2", "username": "u", "credential": "p"},
        ]
    )
    def test_the_servers_a_call_connects_through(self):
        self.assertEqual(
            self.as_alice.get(f"{CALLS}/ice-servers").json(),
            [
                {"urls": "stun:s:1", "username": "", "credential": ""},
                {"urls": "turn:t:2", "username": "u", "credential": "p"},
            ],
        )

    def test_a_diagnostic_signal_comes_back(self):
        path = reverse("call-diagnostic-signal").removeprefix(CALLS)
        signal = {"lane": "to_callee", "signal": {"type": "offer"}, "run_id": "r"}

        answer = self.post(self.as_alice, path, signal)

        self.assertEqual((answer.status_code, answer.content), (204, b""))
        self.assertEqual(told(self.alice), [("calls.diagnostic_signal.sent", signal)])

    def test_a_diagnostic_signal_that_makes_no_sense_is_refused(self):
        whole = {"lane": "to_caller", "signal": {}, "run_id": "r"}
        path = "/diagnostic-signal"
        for field, value in (
            ("lane", "sideways"),
            ("signal", "text"),
            ("run_id", None),
        ):
            with self.subTest(field):
                answer = self.post(self.as_alice, path, {**whole, field: value})
                self.assertEqual(answer.status_code, 400)
                self.assertEqual(list(answer.data), [field])
        self.assertEqual(told(self.alice), [])
