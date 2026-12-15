import uuid
from datetime import UTC, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.db.models.signals import post_init
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.settings import api_settings
from rest_framework.test import APITestCase

from workspace.calendar.models import (
    Calendar,
    Event,
    EventMember,
    Poll,
    PollInvitee,
    PollSlot,
    PollVote,
)
from workspace.calendar.models_external import ExternalCalendar
from workspace.calendar.serializers_polls import (
    GuestVoteSubmitSerializer,
    PollFinalizeSerializer,
    PollWriteSerializer,
    VoteSubmitSerializer,
)
from workspace.mail.models import MailAccount
from workspace.notifications.models import Notification

User = get_user_model()


def _closed_while_validating(serializer_class, poll):
    """Patch *serializer_class* so *poll* closes once the view has read it as
    open - what a concurrent finalize committing at that moment looks like."""
    real_is_valid = serializer_class.is_valid

    def is_valid(serializer, *args, **kwargs):
        Poll.objects.filter(pk=poll.pk).update(status=Poll.Status.CLOSED)
        return real_is_valid(serializer, *args, **kwargs)

    return patch.object(serializer_class, "is_valid", is_valid)


def _slot_removed_before_lock(slot):
    """Delete *slot* as the vote takes the poll lock - what the owner's edit
    removing it looks like when it commits after the view read the request."""
    from workspace.calendar.services import polls as poll_service

    real_lock = poll_service._lock_open_poll

    def lock(poll):
        PollSlot.objects.filter(pk=slot.pk).delete()
        return real_lock(poll)

    return patch.object(poll_service, "_lock_open_poll", lock)


class PollTestMixin:
    def setUp(self):
        self.owner = User.objects.create_user(
            username="pollowner",
            email="pollowner@test.com",
            password="pass123",
        )
        self.voter = User.objects.create_user(
            username="voter",
            email="voter@test.com",
            password="pass123",
        )
        self.calendar = Calendar.objects.create(
            name="Work",
            owner=self.owner,
        )

    def _make_poll_with_slots(self, **kwargs):
        poll = Poll.objects.create(
            title=kwargs.get("title", "Test poll"),
            created_by=kwargs.get("created_by", self.owner),
        )
        slot1 = PollSlot.objects.create(
            poll=poll,
            start=timezone.now() + timedelta(days=1),
            position=0,
        )
        slot2 = PollSlot.objects.create(
            poll=poll,
            start=timezone.now() + timedelta(days=2),
            position=1,
        )
        return poll, slot1, slot2


# ── CRUD ──────────────────────────────────────────────────────────


class PollCRUDTests(PollTestMixin, APITestCase):
    def test_create_poll(self):
        self.client.force_authenticate(user=self.owner)
        tomorrow = (timezone.now() + timedelta(days=1)).isoformat()
        day_after = (timezone.now() + timedelta(days=2)).isoformat()
        resp = self.client.post(
            "/api/v1/calendar/polls",
            {
                "title": "Team lunch",
                "slots": [
                    {"start": tomorrow},
                    {"start": day_after},
                ],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["title"], "Team lunch")
        self.assertEqual(len(resp.data["slots"]), 2)
        poll = Poll.objects.get(uuid=resp.data["uuid"])
        self.assertTrue(
            resp.data["share_url"].endswith(
                f"/calendar/polls/shared/{poll.share_token}"
            )
        )
        # The answer of a create is the object a read answers.
        read = self.client.get(f"/api/v1/calendar/polls/{poll.uuid}")
        self.assertEqual(read.data, resp.data)

    def test_create_poll_with_invitees(self):
        self.client.force_authenticate(user=self.owner)
        tomorrow = (timezone.now() + timedelta(days=1)).isoformat()
        day_after = (timezone.now() + timedelta(days=2)).isoformat()
        resp = self.client.post(
            "/api/v1/calendar/polls",
            {
                "title": "Team lunch",
                "slots": [{"start": tomorrow}, {"start": day_after}],
                "invitees": [self.voter.id, self.owner.id],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            [user["username"] for user in resp.data["invitees"]], ["voter"]
        )
        self.assertTrue(Notification.objects.filter(recipient=self.voter).exists())

    def test_create_poll_with_description_and_end_times(self):
        self.client.force_authenticate(user=self.owner)
        start1 = (timezone.now() + timedelta(days=1)).isoformat()
        end1 = (timezone.now() + timedelta(days=1, hours=2)).isoformat()
        start2 = (timezone.now() + timedelta(days=2)).isoformat()
        resp = self.client.post(
            "/api/v1/calendar/polls",
            {
                "title": "Meeting",
                "description": "Weekly sync",
                "slots": [
                    {"start": start1, "end": end1},
                    {"start": start2},
                ],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["description"], "Weekly sync")
        slots = resp.data["slots"]
        self.assertIsNotNone(slots[0]["end"])
        self.assertIsNone(slots[1]["end"])

    def test_a_slot_whose_start_is_not_a_date_is_refused(self):
        self.client.force_authenticate(self.owner)
        for start in ("soon", "", 12, None, "2026-02-30T10:00:00Z"):
            with self.subTest(start=start):
                resp = self.client.post(
                    "/api/v1/calendar/polls",
                    {
                        "title": "When?",
                        "slots": [
                            {"start": start},
                            {"start": timezone.now().isoformat()},
                        ],
                    },
                    format="json",
                )
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("slots", resp.data)
        self.assertFalse(Poll.objects.exists())

    def test_slots_are_ordered_by_instant_not_by_spelling(self):
        self.client.force_authenticate(self.owner)
        # 08:00 UTC written with an offset sorts after 09:00 UTC as text.
        earlier = "2026-06-01T10:00:00+02:00"
        later = "2026-06-01T09:00:00Z"
        resp = self.client.post(
            "/api/v1/calendar/polls",
            {"title": "When?", "slots": [{"start": later}, {"start": earlier}]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        poll = Poll.objects.get(uuid=resp.data["uuid"])
        hours = [slot.start.astimezone(UTC).hour for slot in poll.slots.all()]
        self.assertEqual(hours, [8, 9])

    def test_create_poll_requires_min_2_slots(self):
        self.client.force_authenticate(user=self.owner)
        resp = self.client.post(
            "/api/v1/calendar/polls",
            {
                "title": "Bad poll",
                "slots": [{"start": timezone.now().isoformat()}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_create_poll_requires_auth(self):
        resp = self.client.post(
            "/api/v1/calendar/polls",
            {
                "title": "Nope",
                "slots": [
                    {"start": timezone.now().isoformat()},
                    {"start": (timezone.now() + timedelta(days=1)).isoformat()},
                ],
            },
            format="json",
        )
        self.assertIn(
            resp.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN]
        )

    def _titles(self, user, **params):
        self.client.force_authenticate(user=user)
        resp = self.client.get("/api/v1/calendar/polls", params)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        return [poll["title"] for poll in resp.data]

    def test_list_polls(self):
        Poll.objects.create(title="P1", created_by=self.owner)
        Poll.objects.create(title="P2", created_by=self.voter)
        self.assertEqual(self._titles(self.owner), ["P1"])

    def test_a_listed_poll_is_the_object_a_read_answers(self):
        poll, slot1, _ = self._make_poll_with_slots()
        PollVote.objects.create(slot=slot1, user=self.voter, choice="yes")
        PollInvitee.objects.create(poll=poll, user=self.voter)
        self.client.force_authenticate(user=self.owner)
        listed = self.client.get("/api/v1/calendar/polls").data
        read = self.client.get(f"/api/v1/calendar/polls/{poll.uuid}").data
        self.assertEqual(listed, [read])
        self.assertEqual(read["participant_count"], 1)

    def test_listing_polls_takes_a_fixed_number_of_queries(self):
        for number in range(3):
            poll, slot1, _ = self._make_poll_with_slots(title=f"P{number}")
            PollVote.objects.create(slot=slot1, user=self.voter, choice="yes")
            PollInvitee.objects.create(poll=poll, user=self.voter)
        self.client.force_authenticate(user=self.owner)
        # Fills the per-user caches (the presence throttle), which a cold request reads.
        self.client.get("/api/v1/calendar/polls")
        # The polls, their slots, their invitees, their votes.
        with self.assertNumQueries(4):
            resp = self.client.get("/api/v1/calendar/polls")
        self.assertEqual(len(resp.data), 3)

    def test_the_list_is_paged_newest_first(self):
        for number in range(3):
            Poll.objects.create(title=f"P{number}", created_by=self.owner)
        self.client.force_authenticate(user=self.owner)
        first = self.client.get("/api/v1/calendar/polls", {"limit": 2})
        self.assertEqual([poll["title"] for poll in first.data], ["P2", "P1"])
        self.assertEqual(first["X-Has-More"], "true")
        rest = self.client.get("/api/v1/calendar/polls", {"limit": 2, "offset": 2})
        self.assertEqual([poll["title"] for poll in rest.data], ["P0"])
        self.assertEqual(rest["X-Has-More"], "false")

    def test_list_polls_filter_status(self):
        Poll.objects.create(title="Open", created_by=self.owner, status="open")
        Poll.objects.create(title="Closed", created_by=self.owner, status="closed")
        self.assertEqual(self._titles(self.owner, status="closed"), ["Closed"])
        self.assertEqual(self._titles(self.owner, status="open"), ["Open"])
        self.assertEqual(
            sorted(self._titles(self.owner, status="open,closed")), ["Closed", "Open"]
        )
        # No status asked for is no filter on it.
        self.assertEqual(sorted(self._titles(self.owner)), ["Closed", "Open"])

    def test_a_filter_value_that_cannot_be_read_is_refused(self):
        self.client.force_authenticate(user=self.owner)
        for params in ({"status": "all"}, {"scope": "theirs"}):
            with self.subTest(params=params):
                resp = self.client.get("/api/v1/calendar/polls", params)
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(list(resp.data), list(params))

    def test_list_polls_scope_shared(self):
        """Polls where user voted or is invited but didn't create."""
        poll, slot1, _ = self._make_poll_with_slots()
        PollVote.objects.create(slot=slot1, user=self.voter, choice="yes")
        Poll.objects.create(title="Mine", created_by=self.voter)
        self.assertEqual(self._titles(self.voter, scope="shared"), ["Test poll"])
        self.assertEqual(self._titles(self.voter, scope="mine"), ["Mine"])
        self.assertEqual(
            sorted(self._titles(self.voter, scope="all")), ["Mine", "Test poll"]
        )
        self.assertEqual(sorted(self._titles(self.voter)), ["Mine", "Test poll"])

    def test_list_polls_scope_shared_via_invite(self):
        """Polls where user is invited (no vote yet) appear in the shared scope."""
        poll, _, _ = self._make_poll_with_slots()
        PollInvitee.objects.create(poll=poll, user=self.voter)
        self.assertEqual(self._titles(self.voter, scope="shared"), ["Test poll"])

    def test_list_polls_scope_shared_excludes_own(self):
        """Own polls don't appear in the shared scope even if voted."""
        poll, slot1, _ = self._make_poll_with_slots()
        PollVote.objects.create(slot=slot1, user=self.owner, choice="yes")
        self.assertEqual(self._titles(self.owner, scope="shared"), [])

    def test_get_poll_detail(self):
        self.client.force_authenticate(user=self.voter)
        poll, _, _ = self._make_poll_with_slots()
        resp = self.client.get(f"/api/v1/calendar/polls/{poll.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["title"], "Test poll")
        self.assertEqual(len(resp.data["slots"]), 2)

    def test_get_poll_detail_marks_notification_read(self):
        poll, _, _ = self._make_poll_with_slots()
        notif = Notification.objects.create(
            recipient=self.owner,
            origin="calendar",
            icon="",
            title="t",
            poll=poll,
        )
        self.client.force_authenticate(user=self.owner)
        resp = self.client.get(f"/api/v1/calendar/polls/{poll.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        notif.refresh_from_db()
        self.assertIsNotNone(notif.read_at)

    def test_update_poll(self):
        self.client.force_authenticate(user=self.owner)
        poll = Poll.objects.create(title="Old title", created_by=self.owner)
        resp = self.client.patch(
            f"/api/v1/calendar/polls/{poll.uuid}",
            {"title": "New title"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        poll.refresh_from_db()
        self.assertEqual(poll.title, "New title")

    def test_update_poll_add_slot_preserves_votes(self):
        """Adding a new slot keeps existing slots and their votes."""
        self.client.force_authenticate(user=self.owner)
        poll, slot1, slot2 = self._make_poll_with_slots()
        # Voter votes on both slots
        PollVote.objects.create(slot=slot1, user=self.voter, choice="yes")
        PollVote.objects.create(slot=slot2, user=self.voter, choice="maybe")

        new_start = (timezone.now() + timedelta(days=3)).isoformat()
        resp = self.client.patch(
            f"/api/v1/calendar/polls/{poll.uuid}",
            {
                "slots": [
                    {"uuid": str(slot1.uuid), "start": slot1.start.isoformat()},
                    {"uuid": str(slot2.uuid), "start": slot2.start.isoformat()},
                    {"start": new_start},  # new slot, no uuid
                ],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        # Existing votes preserved
        self.assertEqual(
            PollVote.objects.filter(slot=slot1, user=self.voter).count(), 1
        )
        self.assertEqual(
            PollVote.objects.filter(slot=slot2, user=self.voter).count(), 1
        )
        # New slot was created
        self.assertEqual(poll.slots.count(), 3)

    def test_update_poll_remove_slot_deletes_its_votes(self):
        """Removing a slot deletes votes on that slot but keeps others."""
        self.client.force_authenticate(user=self.owner)
        poll, slot1, slot2 = self._make_poll_with_slots()
        slot3 = PollSlot.objects.create(
            poll=poll,
            start=timezone.now() + timedelta(days=3),
            position=2,
        )
        PollVote.objects.create(slot=slot1, user=self.voter, choice="yes")
        PollVote.objects.create(slot=slot2, user=self.voter, choice="maybe")
        PollVote.objects.create(slot=slot3, user=self.voter, choice="no")

        # Remove slot3, keep slot1 and slot2
        resp = self.client.patch(
            f"/api/v1/calendar/polls/{poll.uuid}",
            {
                "slots": [
                    {"uuid": str(slot1.uuid), "start": slot1.start.isoformat()},
                    {"uuid": str(slot2.uuid), "start": slot2.start.isoformat()},
                ],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        # Votes on kept slots preserved
        self.assertEqual(
            PollVote.objects.filter(slot=slot1, user=self.voter).count(), 1
        )
        self.assertEqual(
            PollVote.objects.filter(slot=slot2, user=self.voter).count(), 1
        )
        # Vote on removed slot gone
        self.assertFalse(PollVote.objects.filter(slot=slot3).exists())
        self.assertEqual(poll.slots.count(), 2)

    def test_removing_a_slot_notifies_the_voters_who_voted_on_it(self):
        self.client.force_authenticate(user=self.owner)
        poll, slot1, slot2 = self._make_poll_with_slots()
        slot3 = PollSlot.objects.create(
            poll=poll, start=timezone.now() + timedelta(days=3), position=2
        )
        bystander = User.objects.create_user(username="bystander", password="x")
        PollVote.objects.create(slot=slot3, user=self.voter, choice="yes")
        PollVote.objects.create(slot=slot1, user=bystander, choice="yes")

        resp = self.client.patch(
            f"/api/v1/calendar/polls/{poll.uuid}",
            {
                "slots": [
                    {"uuid": str(slot1.uuid), "start": slot1.start.isoformat()},
                    {"uuid": str(slot2.uuid), "start": slot2.start.isoformat()},
                ],
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(Notification.objects.filter(recipient=self.voter).exists())
        self.assertFalse(Notification.objects.filter(recipient=bystander).exists())

    def test_cannot_update_others_poll(self):
        self.client.force_authenticate(user=self.voter)
        poll = Poll.objects.create(title="Not yours", created_by=self.owner)
        resp = self.client.patch(
            f"/api/v1/calendar/polls/{poll.uuid}",
            {"title": "Hacked"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        poll.refresh_from_db()
        self.assertEqual(poll.title, "Not yours")

    def test_delete_poll(self):
        self.client.force_authenticate(user=self.owner)
        poll = Poll.objects.create(title="Delete me", created_by=self.owner)
        resp = self.client.delete(f"/api/v1/calendar/polls/{poll.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Poll.objects.filter(uuid=poll.uuid).exists())

    def test_cannot_delete_others_poll(self):
        self.client.force_authenticate(user=self.voter)
        poll = Poll.objects.create(title="Not yours", created_by=self.owner)
        resp = self.client.delete(f"/api/v1/calendar/polls/{poll.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(Poll.objects.filter(pk=poll.pk).exists())


# ── Authenticated Votes ──────────────────────────────────────────


class PollVoteTests(PollTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.poll, self.slot1, self.slot2 = self._make_poll_with_slots()

    def test_authenticated_vote(self):
        self.client.force_authenticate(user=self.voter)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [
                    {"slot": str(self.slot1.uuid), "choice": "yes"},
                    {"slot": str(self.slot2.uuid), "choice": "no"},
                ],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(PollVote.objects.filter(user=self.voter).count(), 2)

    def test_vote_updates_existing(self):
        self.client.force_authenticate(user=self.voter)
        PollVote.objects.create(slot=self.slot1, user=self.voter, choice="no")
        self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
        )
        vote = PollVote.objects.get(slot=self.slot1, user=self.voter)
        self.assertEqual(vote.choice, "yes")

    def test_a_slot_named_twice_keeps_the_last_choice(self):
        self.client.force_authenticate(user=self.voter)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [
                    {"slot": str(self.slot1.uuid), "choice": "no"},
                    {"slot": str(self.slot1.uuid), "choice": "maybe"},
                ],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        vote = PollVote.objects.get(user=self.voter)
        self.assertEqual(vote.choice, "maybe")

    def test_vote_ignores_invalid_slot(self):
        self.client.force_authenticate(user=self.voter)
        other_poll, other_slot, _ = self._make_poll_with_slots(title="Other")
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [{"slot": str(other_slot.uuid), "choice": "yes"}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(PollVote.objects.filter(user=self.voter).count(), 0)

    def test_cannot_vote_on_closed_poll(self):
        self.poll.status = Poll.Status.CLOSED
        self.poll.save()
        self.client.force_authenticate(user=self.voter)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertFalse(PollVote.objects.exists())

    def test_a_vote_racing_the_finalize_is_refused_like_a_late_one(self):
        self.client.force_authenticate(user=self.voter)
        with _closed_while_validating(VoteSubmitSerializer, self.poll):
            resp = self.client.post(
                f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
                {"votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}]},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertFalse(PollVote.objects.filter(user=self.voter).exists())

    def test_a_slot_removed_during_the_vote_is_skipped_and_the_rest_lands(self):
        self.client.force_authenticate(user=self.voter)
        removed_uuid = self.slot2.uuid
        with _slot_removed_before_lock(self.slot2):
            resp = self.client.post(
                f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
                {
                    "votes": [
                        {"slot": str(self.slot1.uuid), "choice": "yes"},
                        {"slot": str(removed_uuid), "choice": "no"},
                    ],
                },
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            list(
                PollVote.objects.filter(user=self.voter).values_list(
                    "slot_id", "choice"
                )
            ),
            [(self.slot1.uuid, "yes")],
        )
        self.assertFalse(PollVote.objects.filter(slot_id=removed_uuid).exists())

    def test_vote_requires_auth(self):
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
        )
        self.assertIn(
            resp.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN]
        )

    def test_voting_marks_poll_notification_read(self):
        notif = Notification.objects.create(
            recipient=self.voter,
            origin="calendar",
            icon="",
            title="t",
            poll=self.poll,
        )
        self.client.force_authenticate(user=self.voter)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        notif.refresh_from_db()
        self.assertIsNotNone(notif.read_at)

    def test_vote_response_includes_counts(self):
        self.client.force_authenticate(user=self.voter)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/vote",
            {
                "votes": [
                    {"slot": str(self.slot1.uuid), "choice": "yes"},
                    {"slot": str(self.slot2.uuid), "choice": "maybe"},
                ],
            },
            format="json",
        )
        slots = {s["uuid"]: s for s in resp.data["slots"]}
        self.assertEqual(slots[str(self.slot1.uuid)]["yes_count"], 1)
        self.assertEqual(slots[str(self.slot2.uuid)]["maybe_count"], 1)


# ── Guest Votes (shared link) ────────────────────────────────────


class GuestVoteTests(PollTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.poll, self.slot1, self.slot2 = self._make_poll_with_slots()

    def test_guest_vote_via_shared_link(self):
        resp = self.client.post(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
            {
                "guest_name": "Alice",
                "guest_email": "alice@ext.com",
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        vote = PollVote.objects.get(guest_name="Alice")
        self.assertEqual(vote.choice, "yes")
        self.assertIsNone(vote.user)

    def _guest_vote(self, client, name, choice, **extra):
        return client.post(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
            {
                "guest_name": name,
                "votes": [{"slot": str(self.slot1.uuid), "choice": choice}],
                **extra,
            },
            format="json",
        )

    def _stored_guest_vote(self, token="11111111-1111-4111-8111-111111111111"):
        return PollVote.objects.create(
            slot=self.slot1,
            user=None,
            voter_token=token,
            guest_name="Grace",
            guest_email="grace@private.example",
            choice="yes",
        )

    def test_guest_vote_sets_cookie_without_echoing_the_token(self):
        resp = self._guest_vote(self.client, "Bob", "yes")
        cookie = resp.cookies[f"poll_voter_{self.poll.share_token}"]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie.value, PollVote.objects.get().voter_token)
        self.assertNotIn(cookie.value, resp.content.decode())

    @override_settings(SESSION_COOKIE_SECURE=True)
    def test_guest_cookie_is_secure_when_session_cookies_are(self):
        resp = self._guest_vote(self.client, "Bob", "yes")
        self.assertTrue(resp.cookies[f"poll_voter_{self.poll.share_token}"]["secure"])

    @override_settings(SESSION_COOKIE_SECURE=False)
    def test_guest_cookie_follows_an_http_deployment(self):
        resp = self._guest_vote(self.client, "Bob", "yes")
        self.assertFalse(resp.cookies[f"poll_voter_{self.poll.share_token}"]["secure"])

    def test_guest_vote_generates_token_when_empty(self):
        resp = self.client.post(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
            {
                "guest_name": "Carol",
                "voter_token": "",
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        vote = PollVote.objects.get(guest_name="Carol")
        self.assertGreater(len(vote.voter_token), 0)

    def test_guest_revote_updates_the_same_votes(self):
        self._guest_vote(self.client, "Dave", "yes")
        self._guest_vote(self.client, "Dave Updated", "no")
        vote = PollVote.objects.get()
        self.assertEqual(vote.choice, "no")
        self.assertEqual(vote.guest_name, "Dave Updated")

    def test_guest_vote_restores_on_get(self):
        """The voter cookie brings a guest's previous votes back."""
        self.client.post(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
            {
                "guest_name": "Eve",
                "guest_email": "eve@test.com",
                "votes": [
                    {"slot": str(self.slot1.uuid), "choice": "yes"},
                    {"slot": str(self.slot2.uuid), "choice": "maybe"},
                ],
            },
            format="json",
        )
        resp = self.client.get(f"/api/v1/calendar/polls/shared/{self.poll.share_token}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {vote["slot"]: vote["choice"] for vote in resp.data["votes"]},
            {str(self.slot1.uuid): "yes", str(self.slot2.uuid): "maybe"},
        )
        self.assertEqual(resp.data["my_guest_name"], "Eve")
        self.assertEqual(resp.data["my_guest_email"], "eve@test.com")
        self.assertTrue(all(v["is_mine"] for v in resp.data["votes"]))

    def test_shared_payload_marks_only_the_callers_votes_as_mine(self):
        self._stored_guest_vote()
        self._guest_vote(self.client, "Eve", "maybe")
        resp = self.client.get(f"/api/v1/calendar/polls/shared/{self.poll.share_token}")
        mine = {v["name"]: v["is_mine"] for v in resp.data["votes"]}
        self.assertEqual(mine, {"Eve": True, "Grace": False})

    def test_poll_payloads_never_expose_guest_tokens_or_emails(self):
        vote = self._stored_guest_vote()
        self.client.force_authenticate(user=self.voter)
        detail = self.client.get(f"/api/v1/calendar/polls/{self.poll.uuid}")
        self.client.force_authenticate(user=None)
        shared = self.client.get(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}"
        )
        for resp in (detail, shared):
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            body = resp.content.decode()
            self.assertNotIn(vote.voter_token, body)
            self.assertNotIn(vote.guest_email, body)
            self.assertTrue(all("voter_token" not in v for v in resp.data["votes"]))

    def _public_payload_fixture(self):
        """Two same-named workspace voters, an invitee and an organizer, all with identities."""
        self.owner.first_name, self.owner.last_name = "Olga", "Organizer"
        self.owner.save()
        self.voter.first_name, self.voter.last_name = "Sam", "Smith"
        self.voter.save()
        namesake = User.objects.create_user(
            username="namesake",
            email="namesake@test.com",
            first_name="Sam",
            last_name="Smith",
        )
        invitee = User.objects.create_user(
            username="quietinvitee",
            email="quiet@test.com",
            first_name="Quinn",
            last_name="Hidden",
        )
        PollInvitee.objects.create(poll=self.poll, user=invitee)
        PollVote.objects.create(slot=self.slot1, user=self.voter, choice="yes")
        PollVote.objects.create(slot=self.slot1, user=namesake, choice="no")
        return [self.owner, self.voter, namesake, invitee]

    def _assert_public_payload(self, resp, users):
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.content.decode()
        self.assertNotIn("invitees", resp.data)
        self.assertNotIn("Quinn", body)
        for user in users:
            self.assertNotIn(f'"{user.username}"', body)
            self.assertNotIn(user.email, body)
        self.assertEqual(resp.data["created_by"], "Olga Organizer")
        for vote in resp.data["votes"]:
            self.assertNotIn("user", vote)
        workspace_votes = [v for v in resp.data["votes"] if v["name"] == "Sam Smith"]
        self.assertEqual(len(workspace_votes), 2)
        self.assertEqual(len({v["participant"] for v in workspace_votes}), 2)

    def test_shared_poll_shows_anonymous_visitors_only_display_names(self):
        users = self._public_payload_fixture()
        resp = self.client.get(f"/api/v1/calendar/polls/shared/{self.poll.share_token}")
        self._assert_public_payload(resp, users)

    def test_guest_vote_response_shows_only_display_names(self):
        users = self._public_payload_fixture()
        resp = self._guest_vote(self.client, "Gina", "maybe")
        self._assert_public_payload(resp, users)
        mine = [v["is_mine"] for v in resp.data["votes"] if v["name"] == "Gina"]
        self.assertEqual(mine, [True])

    def test_shared_get_ignores_a_voter_token_query_parameter(self):
        vote = self._stored_guest_vote()
        resp = self.client.get(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}",
            {"voter_token": vote.voter_token},
        )
        self.assertFalse(any(v["is_mine"] for v in resp.data["votes"]))
        self.assertEqual(resp.data["my_guest_name"], "")
        self.assertEqual(resp.data["my_guest_email"], "")

    def test_guest_cannot_overwrite_another_guests_votes_by_sending_their_token(self):
        vote = self._stored_guest_vote()
        self._guest_vote(self.client, "Mallory", "no", voter_token=vote.voter_token)
        vote.refresh_from_db()
        self.assertEqual(vote.choice, "yes")
        self.assertEqual(vote.guest_name, "Grace")
        self.assertEqual(PollVote.objects.filter(guest_name="Mallory").count(), 1)

    def test_a_visitor_who_never_voted_has_no_vote_of_their_own(self):
        self._stored_guest_vote()
        resp = self.client.get(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([v["is_mine"] for v in resp.data["votes"]], [False])
        self.assertEqual(resp.data["my_guest_name"], "")
        self.assertEqual(resp.data["my_guest_email"], "")

    def test_shared_link_get(self):
        resp = self.client.get(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["title"], "Test poll")

    def test_shared_link_invalid_token(self):
        resp = self.client.get("/api/v1/calendar/polls/shared/nonexistent")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_guest_cannot_vote_on_closed_poll(self):
        self.poll.status = Poll.Status.CLOSED
        self.poll.save()
        resp = self.client.post(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
            {
                "guest_name": "Late",
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertFalse(PollVote.objects.exists())

    def test_a_guest_vote_racing_the_finalize_is_refused_like_a_late_one(self):
        with _closed_while_validating(GuestVoteSubmitSerializer, self.poll):
            resp = self.client.post(
                f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
                {
                    "guest_name": "Late",
                    "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
                },
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertFalse(PollVote.objects.filter(guest_name="Late").exists())

    def test_a_slot_removed_during_a_guest_vote_is_skipped_and_the_rest_lands(self):
        removed_uuid = self.slot2.uuid
        with _slot_removed_before_lock(self.slot2):
            resp = self.client.post(
                f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
                {
                    "guest_name": "Racer",
                    "votes": [
                        {"slot": str(self.slot1.uuid), "choice": "yes"},
                        {"slot": str(removed_uuid), "choice": "no"},
                    ],
                },
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            list(
                PollVote.objects.filter(guest_name="Racer").values_list(
                    "slot_id", "choice"
                )
            ),
            [(self.slot1.uuid, "yes")],
        )
        self.assertFalse(PollVote.objects.filter(slot_id=removed_uuid).exists())

    def test_guest_vote_rate_limit(self):
        cache.clear()
        url = f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote"
        payload = {
            "guest_name": "Spammer",
            "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
        }
        for _ in range(10):
            resp = self.client.post(url, payload, format="json")
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
        # 11th should be rate limited
        resp = self.client.post(url, payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def _vote_from(self, forwarded_for):
        return self.client.post(
            f"/api/v1/calendar/polls/shared/{self.poll.share_token}/vote",
            {
                "guest_name": "Spammer",
                "votes": [{"slot": str(self.slot1.uuid), "choice": "yes"}],
            },
            format="json",
            HTTP_X_FORWARDED_FOR=forwarded_for,
        )

    def test_a_forged_forwarded_for_header_buys_no_new_guest_votes(self):
        cache.clear()
        for attempt in range(10):
            resp = self._vote_from(f"203.0.113.{attempt}")
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
        resp = self._vote_from("203.0.113.99")
        self.assertEqual(resp.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_behind_a_declared_proxy_guests_are_counted_by_the_entry_it_wrote(self):
        cache.clear()
        with patch.object(api_settings, "NUM_PROXIES", 1):
            for attempt in range(10):
                resp = self._vote_from(f"203.0.113.{attempt}, 198.51.100.1")
                self.assertEqual(resp.status_code, status.HTTP_200_OK)
            same_guest = self._vote_from("203.0.113.99, 198.51.100.1")
            another_guest = self._vote_from("203.0.113.99, 198.51.100.2")
        self.assertEqual(same_guest.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(another_guest.status_code, status.HTTP_200_OK)


# ── Finalize ─────────────────────────────────────────────────────


class PollFinalizeTests(PollTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.poll = Poll.objects.create(title="Lunch", created_by=self.owner)
        self.slot = PollSlot.objects.create(
            poll=self.poll,
            start=timezone.now() + timedelta(days=1),
            end=timezone.now() + timedelta(days=1, hours=1),
            position=0,
        )
        PollSlot.objects.create(
            poll=self.poll,
            start=timezone.now() + timedelta(days=2),
            position=1,
        )
        PollVote.objects.create(slot=self.slot, user=self.voter, choice="yes")

    def test_finalize_creates_event(self):
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        self.client.force_authenticate(user=self.owner)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.status, "closed")
        self.assertIsNotNone(self.poll.event)
        event = Event.objects.get(uuid=self.poll.event.uuid)
        self.assertEqual(event.title, "Lunch")
        self.assertEqual(event.start, self.slot.start)
        self.assertEqual(event.end, self.slot.end)
        self.assertTrue(
            EventMember.objects.filter(event=event, user=self.voter).exists()
        )
        # Poll finalized notifies via the event, not the poll: opening the
        # event (not the poll) is what should clear it.
        notif = Notification.objects.get(recipient=self.voter)
        self.assertEqual(notif.event_id, event.pk)

    def test_finalize_skips_external_and_mail_calendars(self):
        """Both sort before "Work": an event in either could not be edited, and
        the external feed's next sync would delete it."""
        external = Calendar.objects.create(name="A feed", owner=self.owner)
        ExternalCalendar.objects.create(
            calendar=external, url="https://example.com/feed.ics"
        )
        account = MailAccount.objects.create(
            owner=self.owner,
            email="pollowner@example.com",
            imap_host="x",
            imap_port=993,
            smtp_host="x",
            smtp_port=587,
        )
        Calendar.objects.create(name="B inbox", owner=self.owner, mail_account=account)
        self.client.force_authenticate(user=self.owner)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.event.calendar_id, self.calendar.pk)

    def test_finalize_notifies_non_attendees_via_poll(self):
        """Invitees who did not become event members cannot open the event;
        their notification is keyed on the poll and clears when they open it."""
        no_voter = User.objects.create_user(username="novote", password="pass")
        PollInvitee.objects.create(poll=self.poll, user=no_voter)
        PollVote.objects.create(slot=self.slot, user=no_voter, choice="no")
        self.client.force_authenticate(user=self.owner)
        self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        notif = Notification.objects.get(recipient=no_voter)
        self.assertEqual(notif.poll_id, self.poll.pk)
        self.assertIsNone(notif.event_id)
        self.assertIn(f"poll={self.poll.pk}", notif.url)
        self.client.force_authenticate(user=no_voter)
        resp = self.client.get(f"/api/v1/calendar/polls/{self.poll.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        notif.refresh_from_db()
        self.assertIsNotNone(notif.read_at)

    def test_finalize_sets_chosen_slot(self):
        self.client.force_authenticate(user=self.owner)
        self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.chosen_slot, self.slot)

    def test_finalize_excludes_no_voters_from_event(self):
        """Users who voted 'no' are not added as event members."""
        no_voter = User.objects.create_user(username="novote", password="pass")
        PollVote.objects.create(slot=self.slot, user=no_voter, choice="no")
        self.client.force_authenticate(user=self.owner)
        self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.poll.refresh_from_db()
        self.assertFalse(
            EventMember.objects.filter(event=self.poll.event, user=no_voter).exists()
        )

    def test_finalize_includes_maybe_voters(self):
        maybe_voter = User.objects.create_user(username="maybe", password="pass")
        PollVote.objects.create(slot=self.slot, user=maybe_voter, choice="maybe")
        self.client.force_authenticate(user=self.owner)
        self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.poll.refresh_from_db()
        self.assertTrue(
            EventMember.objects.filter(event=self.poll.event, user=maybe_voter).exists()
        )

    def test_only_creator_can_finalize(self):
        self.client.force_authenticate(user=self.voter)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.status, Poll.Status.OPEN)

    def test_a_slot_of_another_poll_is_refused_like_one_that_does_not_exist(self):
        _, foreign, _ = self._make_poll_with_slots(title="Other")
        self.client.force_authenticate(user=self.owner)

        def refusal(slot_uuid):
            resp = self.client.post(
                f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
                {"slot": str(slot_uuid)},
                format="json",
            )
            return resp.status_code, resp.content.replace(
                str(slot_uuid).encode(), b"<uuid>"
            )

        absent = refusal(uuid.uuid4())
        self.assertEqual(absent[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(refusal(foreign.uuid), absent)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.status, Poll.Status.OPEN)
        self.assertFalse(Event.objects.exists())

    def test_cannot_finalize_closed_poll(self):
        self.poll.status = Poll.Status.CLOSED
        self.poll.save()
        self.client.force_authenticate(user=self.owner)
        resp = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertFalse(Event.objects.exists())

    def test_a_concurrent_finalize_creates_no_second_event(self):
        """The other finalize closes the poll after this one read it as open;
        this one answers like a poll already closed and creates nothing."""
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        self.client.force_authenticate(user=self.owner)
        with _closed_while_validating(PollFinalizeSerializer, self.poll):
            resp = self.client.post(
                f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
                {"slot": str(self.slot.uuid)},
                format="json",
            )
        already_closed = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )
        self.assertEqual(
            (resp.status_code, resp.content),
            (already_closed.status_code, already_closed.content),
        )
        self.assertFalse(Event.objects.filter(title="Lunch").exists())
        self.assertFalse(Notification.objects.filter(recipient=self.voter).exists())
        self.poll.refresh_from_db()
        self.assertIsNone(self.poll.chosen_slot)

    def test_a_slot_removed_while_validating_is_refused_like_an_unknown_one(self):
        """The owner's edit removes the slot after this request read the poll:
        the finalize answers like a slot that never was, and closes nothing."""
        self.client.force_authenticate(user=self.owner)
        real_is_valid = PollFinalizeSerializer.is_valid

        def is_valid(serializer, *args, **kwargs):
            PollSlot.objects.filter(pk=self.slot.pk).delete()
            return real_is_valid(serializer, *args, **kwargs)

        with patch.object(PollFinalizeSerializer, "is_valid", is_valid):
            resp = self.client.post(
                f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
                {"slot": str(self.slot.uuid)},
                format="json",
            )
        unknown = self.client.post(
            f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
            {"slot": str(self.slot.uuid)},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.content, unknown.content)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.status, Poll.Status.OPEN)
        self.assertFalse(Event.objects.filter(title="Lunch").exists())

    def test_a_slot_removed_as_the_finalize_takes_the_lock_is_refused(self):
        """The owner's edit commits just before the finalize locks the poll:
        the slot is looked up under the lock, so it is found gone."""
        self.client.force_authenticate(self.owner)
        with _slot_removed_before_lock(self.slot):
            resp = self.client.post(
                f"/api/v1/calendar/polls/{self.poll.uuid}/finalize",
                {"slot": str(self.slot.uuid)},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("slot", resp.data)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.status, Poll.Status.OPEN)
        self.assertFalse(Event.objects.filter(title="Lunch").exists())


# ── Invitations ──────────────────────────────────────────────────


class PollInviteTests(PollTestMixin, APITestCase):
    """The invitees of a poll are one field of it: a PATCH names them all."""

    def setUp(self):
        super().setUp()
        self.poll, self.slot1, self.slot2 = self._make_poll_with_slots()

    def _invite(self, *users, by=None):
        self.client.force_authenticate(user=by or self.owner)
        return self.client.patch(
            f"/api/v1/calendar/polls/{self.poll.uuid}",
            {"invitees": [user.id for user in users]},
            format="json",
        )

    def _invited(self):
        return set(
            PollInvitee.objects.filter(poll=self.poll).values_list("user_id", flat=True)
        )

    def test_invite_user(self):
        resp = self._invite(self.voter)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._invited(), {self.voter.id})
        self.assertEqual(
            [user["username"] for user in resp.data["invitees"]], ["voter"]
        )
        notif = Notification.objects.get(recipient=self.voter)
        self.assertEqual(notif.poll_id, self.poll.pk)

    def test_invite_excludes_creator(self):
        resp = self._invite(self.owner)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._invited(), set())

    def test_inviting_again_changes_nothing(self):
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        resp = self._invite(self.voter)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            PollInvitee.objects.filter(poll=self.poll, user=self.voter).count(), 1
        )
        self.assertFalse(Notification.objects.filter(recipient=self.voter).exists())

    def test_reinviting_notifies_only_the_new_invitees(self):
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        newcomer = User.objects.create_user(username="newcomer", password="x")

        resp = self._invite(self.voter, newcomer)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._invited(), {self.voter.id, newcomer.id})
        self.assertFalse(Notification.objects.filter(recipient=self.voter).exists())
        self.assertTrue(Notification.objects.filter(recipient=newcomer).exists())

    def test_a_patch_that_names_no_invitees_leaves_them_alone(self):
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        self.client.force_authenticate(user=self.owner)
        resp = self.client.patch(
            f"/api/v1/calendar/polls/{self.poll.uuid}",
            {"title": "Renamed"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._invited(), {self.voter.id})

    def test_a_failed_notification_leaves_nobody_invited(self):
        # Otherwise a retry skips them as already invited and never tells them.
        self.client.raise_request_exception = False

        with patch(
            "workspace.calendar.services.polls.notify_in_languages",
            side_effect=RuntimeError("push down"),
        ):
            resp = self._invite(self.voter)

        self.assertEqual(resp.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertFalse(PollInvitee.objects.filter(poll=self.poll).exists())

    def test_only_creator_can_invite(self):
        resp = self._invite(self.owner, by=self.voter)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self._invited(), set())

    def test_cannot_invite_to_closed_poll(self):
        self.poll.status = Poll.Status.CLOSED
        self.poll.save()
        resp = self._invite(self.voter)
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(self._invited(), set())

    def test_invitees_sent_while_the_poll_closes_are_refused(self):
        """A finalize commits after the view read the poll as open: nobody is
        invited to vote on a poll that no longer takes votes."""
        with _closed_while_validating(PollWriteSerializer, self.poll):
            resp = self._invite(self.voter)
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(self._invited(), set())
        self.assertFalse(Notification.objects.filter(recipient=self.voter).exists())

    def test_a_closed_poll_can_still_be_renamed(self):
        self.poll.status = Poll.Status.CLOSED
        self.poll.save()
        self.client.force_authenticate(user=self.owner)
        resp = self.client.patch(
            f"/api/v1/calendar/polls/{self.poll.uuid}",
            {"title": "Renamed"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["title"], "Renamed")

    def test_remove_invitee(self):
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        resp = self._invite()
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._invited(), set())
        self.assertEqual(resp.data["invitees"], [])

    def test_remove_invitee_deletes_their_votes(self):
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        PollVote.objects.create(slot=self.slot1, user=self.voter, choice="yes")
        PollVote.objects.create(slot=self.slot2, user=self.voter, choice="maybe")
        self.assertEqual(PollVote.objects.filter(user=self.voter).count(), 2)

        self._invite()
        self.assertEqual(PollVote.objects.filter(user=self.voter).count(), 0)

    def test_remove_invitee_only_deletes_votes_for_that_poll(self):
        """Removing from poll A doesn't delete votes on poll B."""
        PollInvitee.objects.create(poll=self.poll, user=self.voter)
        PollVote.objects.create(slot=self.slot1, user=self.voter, choice="yes")

        other_poll, other_slot, _ = self._make_poll_with_slots(title="Other")
        PollVote.objects.create(slot=other_slot, user=self.voter, choice="yes")

        self._invite()
        # Vote on other poll should still exist
        self.assertTrue(
            PollVote.objects.filter(slot=other_slot, user=self.voter).exists()
        )
        # Vote on this poll should be gone
        self.assertFalse(
            PollVote.objects.filter(slot=self.slot1, user=self.voter).exists()
        )


# ── Query counts ─────────────────────────────────────────────────


class PollWriteQueryCountTests(PollTestMixin, APITestCase):
    """Writing slots or votes costs the same whatever their number."""

    def tearDown(self):
        cache.clear()

    def _starts(self, count, first_day=1):
        now = timezone.now()
        return [now + timedelta(days=first_day + day) for day in range(count)]

    def _poll_with_slots(self, count):
        poll = Poll.objects.create(title="Lunch", created_by=self.owner)
        slots = [
            PollSlot.objects.create(poll=poll, start=start, position=position)
            for position, start in enumerate(self._starts(count))
        ]
        return poll, slots

    def _compare(self, queries):
        # The first request of a run also records the caller's presence and
        # caches the creator's settings.
        queries(2)
        self.assertEqual(queries(6), queries(3))

    def _queries(self, method, url, body, user=None):
        if user is not None:
            self.client.force_authenticate(user=user)
        with CaptureQueriesContext(connection) as captured:
            resp = getattr(self.client, method)(url, body, format="json")
        self.assertIn(resp.status_code, (200, 201), resp.content)
        return len(captured)

    def test_creating_a_poll_costs_the_same_whatever_its_slots(self):
        def queries(count):
            slots = [{"start": start.isoformat()} for start in self._starts(count)]
            return self._queries(
                "post",
                "/api/v1/calendar/polls",
                {"title": f"{count} times", "slots": slots},
                self.owner,
            )

        self._compare(queries)
        poll = Poll.objects.get(title="6 times")
        self.assertEqual(
            list(poll.slots.order_by("start").values_list("position", flat=True)),
            list(range(6)),
        )

    def test_editing_slots_costs_the_same_whatever_their_number(self):
        def queries(count):
            poll, kept = self._poll_with_slots(count)
            for slot in kept:
                PollVote.objects.create(slot=slot, user=self.voter, choice="yes")
            moved = {slot.uuid: slot.start + timedelta(hours=1) for slot in kept}
            proposed = [
                {"uuid": str(slot_uuid), "start": start.isoformat()}
                for slot_uuid, start in moved.items()
            ] + [
                {"start": start.isoformat()}
                for start in self._starts(count, first_day=30)
            ]
            spent = self._queries(
                "patch",
                f"/api/v1/calendar/polls/{poll.uuid}",
                {"slots": proposed},
                self.owner,
            )
            slots = list(poll.slots.order_by("position"))
            self.assertEqual([slot.position for slot in slots], list(range(2 * count)))
            self.assertEqual({slot.uuid: slot.start for slot in slots[:count]}, moved)
            self.assertEqual(PollVote.objects.filter(slot__poll=poll).count(), count)
            return spent

        self._compare(queries)

    def test_a_vote_costs_the_same_whatever_its_slots(self):
        def queries(count):
            poll, slots = self._poll_with_slots(2 * count)
            for slot in slots[:count]:
                PollVote.objects.create(slot=slot, user=self.voter, choice="no")
            spent = self._queries(
                "post",
                f"/api/v1/calendar/polls/{poll.uuid}/vote",
                {"votes": [{"slot": str(s.uuid), "choice": "yes"} for s in slots]},
                self.voter,
            )
            self.assertEqual(
                list(
                    PollVote.objects.filter(slot__poll=poll).values_list(
                        "user", "choice"
                    )
                ),
                [(self.voter.id, "yes")] * 2 * count,
            )
            return spent

        self._compare(queries)

    def test_a_guest_vote_costs_the_same_whatever_its_slots(self):
        def queries(count):
            poll, slots = self._poll_with_slots(2 * count)
            token = str(uuid.uuid4())
            for slot in slots[:count]:
                PollVote.objects.create(
                    slot=slot, voter_token=token, guest_name="Old", choice="no"
                )
            self.client.cookies[f"poll_voter_{poll.share_token}"] = token
            spent = self._queries(
                "post",
                f"/api/v1/calendar/polls/shared/{poll.share_token}/vote",
                {
                    "guest_name": "Grace",
                    "guest_email": "grace@example.com",
                    "votes": [{"slot": str(s.uuid), "choice": "yes"} for s in slots],
                },
            )
            self.assertEqual(
                list(
                    PollVote.objects.filter(slot__poll=poll).values_list(
                        "voter_token", "guest_name", "guest_email", "choice"
                    )
                ),
                [(token, "Grace", "grace@example.com", "yes")] * 2 * count,
            )
            return spent

        self._compare(queries)


class PollWriteVotesTests(PollTestMixin, APITestCase):
    """A write reads the votes of its poll for its answer alone: checking
    the creator, casting a vote or deleting the poll takes none of them."""

    def tearDown(self):
        cache.clear()

    def _poll_with_votes(self, count):
        poll, slot, other = self._make_poll_with_slots()
        first = User.objects.count()
        voters = [
            User.objects.create_user(username=f"voter-{first + number}")
            for number in range(count)
        ]
        PollVote.objects.bulk_create(
            PollVote(slot=slot, user=voter, choice="yes") for voter in voters
        )
        return poll, other

    def _write(self, name, count, user=None):
        """The status of the write *name* on a poll holding *count* votes,
        the queries it ran, the votes it built and the reads of the votes
        table among its queries."""
        poll, slot = self._poll_with_votes(count)
        url = f"/api/v1/calendar/polls/{poll.uuid}"
        method, url, author, body = {
            "edit": ("patch", url, self.owner, {"title": "Renamed"}),
            "vote": (
                "post",
                f"{url}/vote",
                self.voter,
                {"votes": [{"slot": str(slot.uuid), "choice": "maybe"}]},
            ),
            "finalize": (
                "post",
                f"{url}/finalize",
                self.owner,
                {"slot": str(slot.uuid)},
            ),
            "delete": ("delete", url, self.owner, None),
        }[name]
        built = []

        def count_built(sender, **kwargs):
            built.append(sender)

        self.client.force_authenticate(user or author)
        post_init.connect(count_built, sender=PollVote)
        try:
            with CaptureQueriesContext(connection) as captured:
                resp = getattr(self.client, method)(url, body, format="json")
        finally:
            post_init.disconnect(count_built, sender=PollVote)
        votes_read = [
            query["sql"]
            for query in captured
            if query["sql"].startswith("SELECT")
            and '"calendar_pollvote"' in query["sql"]
        ]
        return resp.status_code, len(captured), len(built), votes_read

    def test_a_write_builds_the_votes_of_its_answer_alone(self):
        # The votes the answer lists: a delete answers nothing, and the vote
        # cast is built once to be written, then read back with the others.
        answered = {
            "edit": lambda count: count,
            "vote": lambda count: count + 2,
            "finalize": lambda count: count,
            "delete": lambda count: 0,
        }
        for name, votes in answered.items():
            with self.subTest(name):
                # The first request of a run records the caller's presence
                # and caches the creator's settings.
                self._write(name, 1)
                status_code, queries, built, _ = self._write(name, 3)
                self.assertIn(status_code, (200, 204))
                self.assertEqual(built, votes(3))
                _, twice_the_votes, built, _ = self._write(name, 6)
                self.assertEqual(built, votes(6))
                self.assertEqual(twice_the_votes, queries)

    def test_a_refused_write_reads_no_vote(self):
        for name in ("edit", "finalize", "delete"):
            with self.subTest(name):
                status_code, _, built, votes_read = self._write(name, 3, self.voter)
                self.assertEqual(status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual((built, votes_read), (0, []))
