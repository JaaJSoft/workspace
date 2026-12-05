"""A notification is announced from its creation to its deletion, whatever
changes it."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import Conversation
from workspace.core.sse_registry import read_user_events
from workspace.notifications.models import Notification
from workspace.notifications.services import notifications
from workspace.notifications.sse_provider import SLUG
from workspace.notifications.tasks import prune_read_notifications

User = get_user_model()

CREATED = "notifications.notification.created"
UPDATED = "notifications.notification.updated"
READ = "notifications.notification.read"
UNREAD = "notifications.notification.unread"
DELETED = "notifications.notification.deleted"


class LifecycleTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        patcher = patch(
            "workspace.notifications.services.notifications.send_push_notification"
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.client.force_authenticate(self.alice)

    def tearDown(self):
        cache.clear()

    def make(self, recipient=None, **fields):
        return Notification.objects.create(
            recipient=recipient or self.alice, origin="chat", title="Test", **fields
        )

    def events(self, user):
        entries, _position = read_user_events(SLUG, getattr(user, "pk", user))
        return [event for _position, event in entries]

    def told(self, user):
        """``[(type, notification, username of who did it)]`` *user* was told."""
        return [
            (
                event["type"],
                event["data"]["uuid"],
                (event["actor"] or {}).get("username"),
            )
            for event in self.events(user)
        ]

    def announced(self):
        return self.captureOnCommitCallbacks(execute=True)

    def url(self, notif):
        return f"/api/v1/notifications/{notif.pk}"


class ReadTests(LifecycleTestCase):
    def test_reading_one_tells_its_recipient_who_read_it(self):
        notif = self.make()
        with self.announced():
            self.client.patch(self.url(notif), {"is_read": True}, format="json")

        self.assertEqual(self.told(self.alice), [(READ, str(notif.pk), "alice")])
        (event,) = self.events(self.alice)
        self.assertEqual(event["data"], {"uuid": str(notif.pk)})
        self.assertEqual(event["subject"], str(notif.pk))
        self.assertEqual(self.told(self.bob), [])

    def test_reading_one_already_read_is_no_news(self):
        notif = self.make(read_at=timezone.now())
        with self.announced():
            self.client.patch(self.url(notif), {"is_read": True}, format="json")

        self.assertEqual(self.told(self.alice), [])

    def test_putting_one_back_among_the_unread(self):
        notif = self.make(read_at=timezone.now())
        with self.announced():
            self.client.patch(self.url(notif), {"is_read": False}, format="json")

        self.assertEqual(self.told(self.alice), [(UNREAD, str(notif.pk), "alice")])

    def test_reading_them_all_says_it_of_each_unread_one(self):
        first, second = self.make(), self.make()
        self.make(read_at=timezone.now())
        self.make(recipient=self.bob)
        with self.announced():
            self.client.post("/api/v1/notifications/mark-all-read")

        self.assertCountEqual(
            self.told(self.alice),
            [(READ, str(first.pk), "alice"), (READ, str(second.pk), "alice")],
        )
        self.assertEqual(self.told(self.bob), [])

    def test_opening_what_it_is_about_reads_it(self):
        opened = Conversation.objects.create(created_by=self.bob)
        other = Conversation.objects.create(created_by=self.bob)
        notif = self.make(conversation=opened)
        self.make(conversation=other)
        with self.announced():
            marked = notifications.mark_sources_read(self.alice, [opened])

        self.assertEqual(marked, 1)
        self.assertEqual(self.told(self.alice), [(READ, str(notif.pk), "alice")])

    def test_what_settles_by_itself_is_read_for_everyone_by_nobody(self):
        settled = Conversation.objects.create(created_by=self.bob)
        hers = self.make(conversation=settled)
        his = self.make(recipient=self.bob, conversation=settled)
        with self.announced():
            notifications.settle_sources([settled])

        self.assertEqual(self.told(self.alice), [(READ, str(hers.pk), None)])
        self.assertEqual(self.told(self.bob), [(READ, str(his.pk), None)])

    def test_one_raised_past_the_ceiling_meanwhile_stays_unread(self):
        """Found under the ceiling a settle was given, then a mention raised
        its priority before the write: a mention is not settled."""
        settled = Conversation.objects.create(created_by=self.bob)
        mentioned = self.make(conversation=settled)
        plain = self.make(recipient=self.bob, conversation=settled)
        now = timezone.now()

        def mention_first():
            Notification.objects.filter(pk=mentioned.pk).update(priority="high")
            return now

        with (
            patch.object(notifications.timezone, "now", mention_first),
            self.announced(),
        ):
            marked = notifications.settle_sources([settled], max_priority="normal")

        self.assertEqual(marked, 1)
        mentioned.refresh_from_db()
        self.assertIsNone(mentioned.read_at)
        self.assertEqual(self.told(self.alice), [])
        self.assertEqual(self.told(self.bob), [(READ, str(plain.pk), None)])

    def test_one_read_by_another_request_meanwhile_is_said_once(self):
        """Found unread, then read from another tab before the write: that
        tab said it, this call says the other one."""
        elsewhere, here = self.make(), self.make()
        now = timezone.now()

        def read_elsewhere_first():
            Notification.objects.filter(pk=elsewhere.pk).update(
                read_at=now - timedelta(seconds=1)
            )
            return now

        with (
            patch.object(notifications.timezone, "now", read_elsewhere_first),
            self.announced(),
        ):
            marked = notifications.mark_all_read(self.alice)

        self.assertEqual(marked, 1)
        self.assertEqual(self.told(self.alice), [(READ, str(here.pk), "alice")])


class UpdatedTests(LifecycleTestCase):
    def _news(self, title, actor):
        with self.announced():
            notifications.notify_stream(
                recipient_ids=[self.alice.pk],
                source=self.conversation,
                origin="chat",
                title=title,
                actor=actor,
            )

    def test_news_of_a_source_still_unread_updates_its_notification(self):
        self.conversation = Conversation.objects.create(created_by=self.bob)
        carol = User.objects.create_user(username="carol", password="pass")
        self._news("First", self.bob)
        self._news("Second", carol)

        notif = Notification.objects.get()
        self.assertEqual(notif.title, "Second")
        self.assertEqual(
            self.told(self.alice),
            [(CREATED, str(notif.pk), "bob"), (UPDATED, str(notif.pk), "carol")],
        )


class DeletedTests(LifecycleTestCase):
    def test_deleting_one_tells_its_recipient_who_deleted_it(self):
        notif = self.make()
        with self.announced():
            response = self.client.delete(self.url(notif))

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self.told(self.alice), [(DELETED, str(notif.pk), "alice")])
        (event,) = self.events(self.alice)
        self.assertEqual(event["data"], {"uuid": str(notif.pk)})
        self.assertEqual(event["subject"], str(notif.pk))

    def test_the_nightly_prune_says_what_it_took(self):
        pruned = self.make(read_at=timezone.now() - timedelta(days=91))
        self.make(read_at=timezone.now())
        with self.announced():
            prune_read_notifications()

        self.assertEqual(self.told(self.alice), [(DELETED, str(pruned.pk), None)])

    def test_one_taken_along_by_what_it_was_about_is_said_too(self):
        conversation = Conversation.objects.create(created_by=self.bob)
        notif = self.make(conversation=conversation)
        with self.announced():
            conversation.delete()

        self.assertEqual(self.told(self.alice), [(DELETED, str(notif.pk), None)])

    def test_one_taken_along_by_what_it_was_about_is_no_longer_counted(self):
        conversation = Conversation.objects.create(created_by=self.bob)
        self.make(conversation=conversation)
        self.assertEqual(notifications.get_unread_count(self.alice), 1)
        with self.announced():
            conversation.delete()

        self.assertEqual(notifications.get_unread_count(self.alice), 0)

    def test_those_going_with_their_recipients_account_are_told_to_nobody(self):
        self.make()
        alice = self.alice.pk
        with self.announced():
            self.alice.delete()

        self.assertEqual(self.events(alice), [])

    def test_so_are_those_of_accounts_deleted_several_at_once(self):
        """The admin deletes a selection of accounts as one queryset."""
        self.make()
        alice = self.alice.pk
        with self.announced():
            User.objects.filter(pk=alice).delete()

        self.assertEqual(self.events(alice), [])

    def test_one_about_what_a_deleted_account_made_is_still_said(self):
        """Bob's account takes his conversation along, and with it what
        Alice was told of it: she is still there to tell."""
        conversation = Conversation.objects.create(created_by=self.bob)
        notif = self.make(conversation=conversation)
        # Read now: deleting the instance takes its identifier off it.
        bob = self.bob.pk
        for said_so_far, delete in enumerate(
            (
                lambda: self.bob.delete(),
                lambda: User.objects.filter(pk=bob).delete(),
            )
        ):
            with self.subTest(delete=delete):
                sid = transaction.savepoint()
                with self.announced():
                    delete()
                # The log is no part of the transaction: it keeps what the
                # case before said.
                self.assertEqual(
                    self.told(self.alice),
                    [(DELETED, str(notif.pk), None)] * (said_so_far + 1),
                )
                transaction.savepoint_rollback(sid)
