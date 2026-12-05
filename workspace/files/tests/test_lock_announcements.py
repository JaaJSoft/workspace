"""Who holds a file is announced at each change of hands, whatever takes the lock."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db.models import Q
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from workspace.core.sse_registry import read_user_events
from workspace.files.models import File
from workspace.files.services import locks
from workspace.files.services.wopi import locks as wopi_locks
from workspace.files.sse_provider import SLUG
from workspace.files.tasks import release_expired_locks
from workspace.files.webdav.locks import _bind

User = get_user_model()

ACQUIRED = "files.lock.acquired"
RELEASED = "files.lock.released"


class LockAnnouncementsTestCase(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.stranger = User.objects.create_user(username="eve", password="p")
        group = Group.objects.create(name="Team")
        self.alice.groups.add(group)
        self.bob.groups.add(group)
        self.file = File.objects.create(
            owner=self.alice, name="doc.md", node_type=File.NodeType.FILE, group=group
        )
        self.url = f"/api/v1/files/{self.file.uuid}/lock"

    def as_user(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def told(self, user):
        """``[(type, username of who holds the file)]`` *user* was told."""
        entries, _position = read_user_events(SLUG, user.pk)
        return [
            (event["type"], (event["data"].get("locked_by") or {}).get("username"))
            for _position, event in entries
        ]

    def announced(self):
        return self.captureOnCommitCallbacks(execute=True)

    def lock_past_its_deadline(self):
        File.objects.filter(pk=self.file.pk).update(
            lock_expires_at=timezone.now() - timedelta(minutes=1)
        )

    def holder(self):
        return File.objects.get(pk=self.file.pk).locked_by


class AppLockTests(LockAnnouncementsTestCase):
    def test_taking_a_free_lock_names_its_holder_to_who_reaches_the_file(self):
        with self.announced():
            response = self.as_user(self.alice).put(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.told(self.bob), [(ACQUIRED, "alice")])
        # Their other pages follow: the lock is the user's, not a page's.
        self.assertEqual(self.told(self.alice), [(ACQUIRED, "alice")])
        self.assertEqual(self.told(self.stranger), [])

    def test_the_event_names_the_file_and_who_took_it(self):
        with self.announced():
            self.as_user(self.alice).put(self.url)

        entries, _position = read_user_events(SLUG, self.bob.pk)
        event = entries[0][1]
        self.assertEqual(event["actor"]["username"], "alice")
        self.assertEqual(sorted(event["data"]), ["file", "locked_by"])
        self.assertEqual(event["data"]["file"], str(self.file.uuid))
        # A lock has no identifier of its own for the event to be about.
        self.assertIsNone(event["subject"])

    def test_keeping_a_lock_is_no_news(self):
        with self.announced():
            self.as_user(self.alice).put(self.url)
            self.as_user(self.alice).put(self.url)

        self.assertEqual(self.told(self.bob), [(ACQUIRED, "alice")])

    def test_a_refused_lock_is_no_news(self):
        self.as_user(self.alice).put(self.url)
        with self.announced():
            response = self.as_user(self.bob).put(self.url)

        self.assertEqual(response.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(self.told(self.bob), [])

    def test_a_lock_past_its_deadline_taken_by_someone_else_names_them(self):
        with self.announced():
            self.as_user(self.alice).put(self.url)
            self.lock_past_its_deadline()
            self.as_user(self.bob).put(self.url)

        self.assertEqual(
            self.told(self.alice), [(ACQUIRED, "alice"), (ACQUIRED, "bob")]
        )

    def test_keeping_ones_lock_past_its_deadline_is_no_news(self):
        """Nothing cleared it meanwhile: to every reader it never stopped
        being theirs."""
        with self.announced():
            self.as_user(self.alice).put(self.url)
            self.lock_past_its_deadline()
            self.as_user(self.alice).put(self.url)

        self.assertEqual(self.told(self.bob), [(ACQUIRED, "alice")])

    def test_handing_back_a_lock_nobody_holds_is_no_news(self):
        with self.announced():
            response = self.as_user(self.alice).delete(self.url)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self.told(self.bob), [])

    def test_clearing_someone_elses_lock_past_its_deadline_tells_them(self):
        self.as_user(self.alice).put(self.url)
        self.lock_past_its_deadline()
        with self.announced():
            response = self.as_user(self.bob).delete(self.url)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self.told(self.alice), [(RELEASED, None)])

    def test_someone_elses_live_lock_stays_and_is_no_news(self):
        self.as_user(self.alice).put(self.url)
        with self.announced():
            response = self.as_user(self.bob).delete(self.url)

        self.assertEqual(response.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(self.holder(), self.alice)
        self.assertEqual(self.told(self.alice), [])


class OfficeEditorLockTests(LockAnnouncementsTestCase):
    def test_locking_a_free_file_names_its_holder(self):
        with self.announced():
            self.assertTrue(wopi_locks.lock(self.file, self.alice, "wopi-1").ok)

        self.assertEqual(self.told(self.bob), [(ACQUIRED, "alice")])

    def test_locking_over_ones_own_app_lock_is_no_news(self):
        """The viewer takes the lock, then the editor it frames takes it over."""
        with self.announced():
            self.as_user(self.alice).put(self.url)
            self.assertTrue(wopi_locks.lock(self.file, self.alice, "wopi-1").ok)
            self.assertTrue(wopi_locks.lock(self.file, self.alice, "wopi-1").ok)

        self.assertEqual(self.told(self.bob), [(ACQUIRED, "alice")])

    def test_a_second_editor_of_the_same_session_is_named_as_the_holder(self):
        with self.announced():
            wopi_locks.lock(self.file, self.alice, "wopi-1")
            self.assertTrue(wopi_locks.lock(self.file, self.bob, "wopi-1").ok)

        self.assertEqual(self.holder(), self.bob)
        self.assertEqual(
            self.told(self.alice), [(ACQUIRED, "alice"), (ACQUIRED, "bob")]
        )

    def test_unlocking_tells_everyone_but_who_let_go(self):
        wopi_locks.lock(self.file, self.alice, "wopi-1")
        with self.announced():
            self.assertTrue(wopi_locks.unlock(self.file, self.alice, "wopi-1").ok)

        self.assertIsNone(self.holder())
        self.assertEqual(self.told(self.bob), [(RELEASED, None)])
        # The page that let go of the lock would take it again on the echo.
        self.assertEqual(self.told(self.alice), [])

    def test_an_unlock_with_the_wrong_token_is_no_news(self):
        wopi_locks.lock(self.file, self.alice, "wopi-1")
        with self.announced():
            self.assertFalse(wopi_locks.unlock(self.file, self.alice, "wopi-2").ok)

        self.assertEqual(self.told(self.bob), [])


class WebDavLockTests(LockAnnouncementsTestCase):
    def _dav_lock(self, token="opaquelocktoken:0x1"):
        return {"token": token, "expire": timezone.now().timestamp() + 600}

    def test_a_lock_taken_from_a_mounted_drive_names_its_holder(self):
        with self.announced():
            self.assertTrue(_bind(self.file, self.alice, self._dav_lock()))

        self.assertEqual(self.told(self.bob), [(ACQUIRED, "alice")])

    def test_a_lock_lost_to_someone_else_is_no_news(self):
        self.as_user(self.bob).put(self.url)
        with self.announced():
            self.assertFalse(_bind(self.file, self.alice, self._dav_lock()))

        self.assertEqual(self.told(self.bob), [])


class LocksPastTheirDeadlineTests(LockAnnouncementsTestCase):
    def test_the_sweep_clears_them_and_tells_everyone(self):
        self.as_user(self.alice).put(self.url)
        self.lock_past_its_deadline()
        with self.announced():
            self.assertEqual(release_expired_locks(), 1)

        self.file.refresh_from_db()
        self.assertIsNone(self.file.locked_by)
        self.assertIsNone(self.file.lock_expires_at)
        self.assertEqual(self.told(self.bob), [(RELEASED, None)])
        # Nobody let go of it: its holder learns it is gone like anyone else.
        self.assertEqual(self.told(self.alice), [(RELEASED, None)])

    def test_the_sweep_clears_the_lock_of_an_account_that_is_gone(self):
        carol = User.objects.create_user(username="carol", password="p")
        carol.groups.add(self.file.group)
        self.as_user(carol).put(self.url)
        carol.delete()
        self.lock_past_its_deadline()
        with self.announced():
            self.assertEqual(release_expired_locks(), 1)
            self.assertEqual(release_expired_locks(), 0)

        self.assertEqual(self.told(self.bob), [(RELEASED, None)])

    def test_the_sweep_leaves_a_live_lock_alone(self):
        self.as_user(self.alice).put(self.url)
        with self.announced():
            self.assertEqual(release_expired_locks(), 0)

        self.assertEqual(self.holder(), self.alice)
        self.assertEqual(self.told(self.bob), [])

    def test_a_lock_kept_while_the_sweep_ran_stays(self):
        """The sweep read it past its deadline, its holder kept it before the
        write: the write asks again."""
        self.as_user(self.alice).put(self.url)
        read_as_past = Q(lock_expires_at__lte=timezone.now())
        with self.announced():
            self.assertFalse(locks.release(self.file, read_as_past))

        self.assertEqual(self.holder(), self.alice)
        self.assertEqual(self.told(self.bob), [])
