"""What the stream tells someone about their notifications."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.chat.models import Conversation
from workspace.core.sse_registry import read_user_events
from workspace.core.tests.streams import OpenStream
from workspace.notifications.models import Notification
from workspace.notifications.services.notifications import (
    notify,
    notify_many,
    notify_stream,
)
from workspace.notifications.sse_provider import SLUG
from workspace.users.serializers import UserSummarySerializer

User = get_user_model()

CREATED = "notifications.notification.created"
UNREAD = "notifications.unread.changed"


def told(user):
    entries, _position = read_user_events(SLUG, user.pk)
    return [event for _position, event in entries]


class StreamTestCase(TestCase):
    def setUp(self):
        cache.clear()
        patcher = patch(
            "workspace.notifications.services.notifications.send_push_notification"
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.carol = User.objects.create_user(username="carol", password="pass")

    def tearDown(self):
        cache.clear()

    def _committed(self, action, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return action(**kwargs)

    def _created(self, user):
        return [event["data"] for event in told(user) if event["type"] == CREATED]


class NotificationCreatedTests(StreamTestCase):
    def test_a_notification_is_told_to_its_recipient(self):
        notif = self._committed(
            notify, recipient=self.alice, origin="files", title="Shared", actor=self.bob
        )

        (event,) = told(self.alice)
        self.assertEqual(event["type"], CREATED)
        self.assertEqual(event["data"], {"uuid": str(notif.pk)})
        self.assertEqual(event["subject"], str(notif.pk))
        # Whoever caused it is its actor, and is told nothing of it.
        self.assertEqual(event["actor"], dict(UserSummarySerializer(self.bob).data))
        self.assertEqual(told(self.bob), [])

    def test_a_notification_nobody_caused_has_no_actor(self):
        self._committed(notify, recipient=self.alice, origin="files", title="Done")

        (event,) = told(self.alice)
        self.assertIsNone(event["actor"])

    def test_someone_notified_of_their_own_action_is_told_too(self):
        notif = self._committed(
            notify,
            recipient=self.alice,
            origin="files",
            title="Your export is ready",
            actor=self.alice,
        )

        self.assertEqual(self._created(self.alice), [{"uuid": str(notif.pk)}])

    def test_each_recipient_is_told_of_their_own_row(self):
        notifs = self._committed(
            notify_many,
            recipients=[self.alice, self.bob],
            origin="files",
            title="Shared",
        )

        by_recipient = {notif.recipient_id: str(notif.pk) for notif in notifs}
        for user in (self.alice, self.bob):
            self.assertEqual(self._created(user), [{"uuid": by_recipient[user.pk]}])
        self.assertEqual(told(self.carol), [])

    def test_a_merged_notification_is_no_new_one(self):
        conversation = Conversation.objects.create(created_by=self.alice)

        def send(title):
            return self._committed(
                notify_stream,
                recipient_ids=[self.alice.pk],
                source=conversation,
                origin="chat",
                title=title,
            )

        send("first")
        send("second")

        notif = Notification.objects.get(recipient=self.alice)
        self.assertEqual(notif.title, "second")
        self.assertEqual(self._created(self.alice), [{"uuid": str(notif.pk)}])

    def test_nothing_is_told_before_the_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            notify(recipient=self.alice, origin="files", title="Shared")
            self.assertEqual(told(self.alice), [])
        self.assertEqual(len(told(self.alice)), 1)


class NotificationsSSEProviderTests(StreamTestCase):
    def _notify(self, user, title="Shared"):
        return self._committed(notify, recipient=user, origin="files", title=title)

    def _open(self, user, cursor=None):
        stream = OpenStream(user, SLUG, cursor=cursor)
        return stream, stream.open()

    def test_a_stream_opens_on_the_unread_count(self):
        self._notify(self.alice)
        self._notify(self.alice)
        self._notify(self.bob)

        stream, events = self._open(self.alice)

        self.assertEqual(events, [(UNREAD, {"count": 2})])
        ((_slug, event, _position),) = stream.sent
        self.assertIsNone(event["actor"])

    def test_a_dirty_wake_up_tells_the_notification_then_recounts(self):
        stream, _opening = self._open(self.alice)
        notif = self._notify(self.alice)

        events = stream.wake()

        self.assertEqual(
            events, [(CREATED, {"uuid": str(notif.pk)}), (UNREAD, {"count": 1})]
        )

    def test_a_clean_wake_up_tells_it_without_recounting(self):
        stream, _opening = self._open(self.alice)
        notif = self._notify(self.alice)

        with self.assertNumQueries(0):
            events = stream.wake(dirty=False)

        self.assertEqual(events, [(CREATED, {"uuid": str(notif.pk)})])
        self.assertEqual(stream.tick(), [])

    def test_a_stream_opened_again_replays_what_it_missed(self):
        self._notify(self.alice, "seen")
        seen_at = OpenStream(self.alice, SLUG).cursor
        missed = self._notify(self.alice, "missed")

        _stream, events = self._open(self.alice, cursor=seen_at)

        self.assertEqual(
            events, [(UNREAD, {"count": 2}), (CREATED, {"uuid": str(missed.pk)})]
        )

    def test_a_recount_that_fails_keeps_what_was_told(self):
        stream, _opening = self._open(self.alice)
        notif = self._notify(self.alice)

        with (
            patch(
                "workspace.notifications.sse_provider.get_unread_count",
                side_effect=RuntimeError("database is locked"),
            ),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            events = stream.wake()

        self.assertEqual(events, [(CREATED, {"uuid": str(notif.pk)})])
        # The count is owed: it follows as soon as it can be read.
        self.assertEqual(stream.tick(), [(UNREAD, {"count": 1})])
        self.assertEqual(stream.tick(), [])

    def test_a_count_that_could_not_be_read_on_opening_follows_by_itself(self):
        self._notify(self.alice)
        stream = OpenStream(self.alice, SLUG)
        with (
            patch(
                "workspace.notifications.sse_provider.get_unread_count",
                side_effect=RuntimeError("database is locked"),
            ),
            self.assertLogs("workspace.core.views.sse", level="ERROR"),
        ):
            self.assertEqual(stream.open(), [])

        self.assertEqual(stream.tick(), [(UNREAD, {"count": 1})])
