from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory, APITestCase

from workspace.core.events import emit
from workspace.core.sse_registry import read_user_events
from workspace.files.events import LockReleased
from workspace.files.models import File, FileShare
from workspace.files.queries import annotate_for_serializer
from workspace.files.serializers import FileLocked, FileSerializer
from workspace.files.services import trash, tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.locking import LockConflict
from workspace.files.sse_provider import SLUG

User = get_user_model()


class FileLockAPITests(APITestCase):
    """Tests for file locking API endpoints."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@test.com",
            password="pass123",
        )
        # ``other`` is a collaborator: alice's file is shared with him r/w,
        # so he can hit the lock endpoint - just like in the real flow
        # where two co-authors race to acquire on the same shared file.
        self.other = User.objects.create_user(
            username="bob",
            email="bob@test.com",
            password="pass123",
        )
        # ``outsider`` has no access to alice's file - used to assert that
        # a UUID alone doesn't grant lock visibility / mutation rights.
        self.outsider = User.objects.create_user(
            username="eve",
            email="eve@test.com",
            password="pass123",
        )
        self.file = File.objects.create(
            owner=self.user,
            name="doc.md",
            node_type=File.NodeType.FILE,
        )
        FileShare.objects.create(
            file=self.file,
            shared_by=self.user,
            shared_with=self.other,
            permission=FileShare.Permission.READ_WRITE,
        )

    def _url(self, uuid=None):
        return f"/api/v1/files/{uuid or self.file.uuid}/lock"

    # ── PUT (acquire / renew) ────────────────────────────

    def test_acquire_lock(self):
        self.client.force_authenticate(self.user)
        resp = self.client.put(self._url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by, self.user)
        self.assertIsNotNone(self.file.lock_expires_at)

    def test_renew_own_lock(self):
        self.client.force_authenticate(self.user)
        self.client.put(self._url())
        self.file.refresh_from_db()
        old_expires = self.file.lock_expires_at

        resp = self.client.put(self._url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.file.refresh_from_db()
        self.assertGreaterEqual(self.file.lock_expires_at, old_expires)

    def test_acquire_conflict(self):
        """Another user cannot acquire a lock held by someone else."""
        self.client.force_authenticate(self.user)
        self.client.put(self._url())

        self.client.force_authenticate(self.other)
        resp = self.client.put(self._url())
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(resp.data["locked_by"]["username"], "alice")

    def test_acquire_expired_lock(self):
        """Can acquire a lock that has expired."""
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.user,
            locked_at=timezone.now() - timedelta(minutes=10),
            lock_expires_at=timezone.now() - timedelta(minutes=5),
        )
        self.client.force_authenticate(self.other)
        resp = self.client.put(self._url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by, self.other)

    # ── DELETE (release) ─────────────────────────────────

    def test_release_own_lock(self):
        self.client.force_authenticate(self.user)
        self.client.put(self._url())
        resp = self.client.delete(self._url())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.file.refresh_from_db()
        self.assertIsNone(self.file.locked_by_id)

    def test_other_user_cannot_force_release_active_lock(self):
        """A collaborator can't clear an active lock held by someone else.

        Otherwise the 423 an acquire answers against an active lock would
        be trivially bypassed by issuing DELETE then PUT.
        """
        self.client.force_authenticate(self.user)
        self.client.put(self._url())

        self.client.force_authenticate(self.other)
        resp = self.client.delete(self._url())
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(resp.data["locked_by"]["username"], "alice")
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by, self.user)

    def test_other_user_can_clear_expired_lock(self):
        """An expired lock is cleanup-only, anyone with access can clear it."""
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.user,
            locked_at=timezone.now() - timedelta(minutes=10),
            lock_expires_at=timezone.now() - timedelta(minutes=5),
        )
        self.client.force_authenticate(self.other)
        resp = self.client.delete(self._url())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.file.refresh_from_db()
        self.assertIsNone(self.file.locked_by_id)

    # ── GET (info) ───────────────────────────────────────

    def test_get_lock_info_unlocked(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self._url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resp.data, {"locked_by": None, "locked_at": None, "expires_at": None}
        )

    def test_get_lock_info_locked(self):
        self.client.force_authenticate(self.user)
        self.client.put(self._url())
        resp = self.client.get(self._url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["locked_by"]["username"], "alice")
        self.assertIsNotNone(resp.data["expires_at"])

    # ── Save protection ──────────────────────────────────

    def test_save_blocked_when_locked_by_other(self):
        """A content write answers 423 while another user holds the lock."""
        self.client.force_authenticate(self.user)
        self.client.put(self._url())

        self.client.force_authenticate(self.other)
        resp = self.client.put(
            f"/api/v1/files/{self.file.uuid}/content",
            data=b"clobbered",
            content_type="text/markdown",
        )
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(resp.data["locked_by"]["username"], "alice")

    def test_save_allowed_for_lock_owner(self):
        """PATCH succeeds for the user who holds the lock."""
        self.client.force_authenticate(self.user)
        self.client.put(self._url())

        resp = self.client.patch(
            f"/api/v1/files/{self.file.uuid}",
            {"name": "renamed.md"},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_save_allowed_when_unlocked(self):
        """PATCH succeeds when no lock exists."""
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            f"/api/v1/files/{self.file.uuid}",
            {"name": "renamed.md"},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    # ── Edge cases ───────────────────────────────────────

    def test_lock_nonexistent_file(self):
        self.client.force_authenticate(self.user)
        resp = self.client.put(self._url("00000000-0000-0000-0000-000000000000"))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_lock_requires_authentication(self):
        resp = self.client.put(self._url())
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    # ── Access control ───────────────────────────────────

    def test_get_lock_404_for_user_without_access(self):
        """Knowing a file UUID doesn't grant lock visibility."""
        self.client.force_authenticate(self.outsider)
        resp = self.client.get(self._url())
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_acquire_lock_404_for_user_without_access(self):
        """Outsiders can't acquire on a file they have no rights to."""
        self.client.force_authenticate(self.outsider)
        resp = self.client.put(self._url())
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.file.refresh_from_db()
        self.assertIsNone(self.file.locked_by_id)

    # ── Expiry boundary ──────────────────────────────────

    def test_a_lock_at_its_deadline_reads_as_none(self):
        """At ``lock_expires_at == now`` GET reads no lock, matching the
        acquire predicate ``lock_expires_at <= now``: a client never sees a
        holder at an instant where it could take the lock itself.
        """
        boundary = timezone.now() + timedelta(minutes=1)
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.user,
            locked_at=boundary - timedelta(minutes=5),
            lock_expires_at=boundary,
        )
        self.client.force_authenticate(self.user)
        with patch("workspace.files.views.locks.timezone.now", return_value=boundary):
            resp = self.client.get(self._url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIsNone(resp.data["locked_by"])
        self.assertIsNone(resp.data["expires_at"])

    def test_release_lock_404_for_user_without_access(self):
        """Outsiders can't release someone else's lock either."""
        self.client.force_authenticate(self.user)
        self.client.put(self._url())

        self.client.force_authenticate(self.outsider)
        resp = self.client.delete(self._url())
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by, self.user)

    # ── Concurrent acquire (atomicity) ───────────────────

    def test_acquire_under_race_does_not_overwrite_holder(self):
        """If the lock gets taken between the view's read and its update,
        the conditional UPDATE matches 0 rows and the view returns 423 -
        the original holder's lock survives unchanged.

        Simulates the race window by hooking ``QuerySet.first`` to inject
        alice's acquire just after bob's view reads the file as free.
        """
        from django.db.models.query import QuerySet

        real_first = QuerySet.first
        file_pk = self.file.pk
        injector_user = self.user

        def first_then_inject(qs_self):
            result = real_first(qs_self)
            if (
                isinstance(result, File)
                and result.pk == file_pk
                and result.locked_by_id is None
            ):
                now = timezone.now()
                File.objects.filter(pk=file_pk).update(
                    locked_by=injector_user,
                    locked_at=now,
                    lock_expires_at=now + timedelta(minutes=5),
                )
            return result

        self.client.force_authenticate(self.other)
        with patch.object(QuerySet, "first", first_then_inject):
            resp = self.client.put(self._url())

        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by, self.user)


class LockedContentWriteTests(APITestCase):
    """Every content write path answers 423 to a writer who isn't the holder.

    A write that skipped the lock would replace the blob of a file someone
    else has open in the editor - no warning, nothing to restore from. The
    owner can always write, and a collaborator editing their file is exactly
    who the lock is there to protect.
    """

    def setUp(self):
        self.owner = User.objects.create_user(
            username="owner",
            email="owner@test.com",
            password="pass123",
        )
        self.holder = User.objects.create_user(
            username="holder",
            email="holder@test.com",
            password="pass123",
        )
        self.file = tree.create_file(
            self.owner,
            "doc.md",
            content=ContentFile(b"original", name="doc.md"),
            mime_type="text/markdown",
        )
        FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with=self.holder,
            permission=FileShare.Permission.READ_WRITE,
        )
        self._lock(self.holder)
        self.client.force_authenticate(self.owner)

    def _lock(self, user, *, expires_in=timedelta(minutes=5)):
        now = timezone.now()
        File.objects.filter(pk=self.file.pk).update(
            locked_by=user,
            locked_at=now,
            lock_expires_at=now + expires_in,
        )

    def _url(self):
        return f"/api/v1/files/{self.file.uuid}"

    def _content(self):
        self.file.refresh_from_db()
        with self.file.content.open("rb") as handle:
            return handle.read()

    def _put(self):
        return self.client.put(
            f"{self._url()}/content", data=b"clobbered", content_type="text/markdown"
        )

    def test_put_with_content_blocked_when_locked_by_other(self):
        resp = self._put()
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(resp.data["locked_by"]["username"], "holder")
        self.assertEqual(self._content(), b"original")

    def test_rename_blocked_when_locked_by_other(self):
        resp = self.client.patch(self._url(), {"name": "renamed.md"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.file.refresh_from_db()
        self.assertEqual(self.file.name, "doc.md")

    def test_put_allowed_for_lock_holder(self):
        self._lock(self.owner)
        self.assertEqual(self._put().status_code, status.HTTP_200_OK)
        self.assertEqual(self._content(), b"clobbered")

    def test_put_allowed_once_the_lock_expired(self):
        self._lock(self.holder, expires_in=-timedelta(seconds=1))
        self.assertEqual(self._put().status_code, status.HTTP_200_OK)
        self.assertEqual(self._content(), b"clobbered")

    def test_serializer_refuses_a_locked_file_on_its_own(self):
        """The rule holds for callers that never go through the view."""
        factory = APIRequestFactory()
        request = Request(factory.patch(self._url()))
        request.user = self.owner
        instance = annotate_for_serializer(
            File.objects.filter(pk=self.file.pk), self.owner
        ).first()
        serializer = FileSerializer(
            instance,
            data={"name": "renamed.md"},
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        with self.assertRaises(FileLocked):
            serializer.save()
        self.file.refresh_from_db()
        self.assertEqual(self.file.name, "doc.md")


class StaleWriteTests(APITestCase):
    """A save carrying the hash it started from is refused once the blob moved.

    The lock covers writers who still hold it; a tab that slept past the
    5-minute TTL wakes up with a buffer loaded before somebody else's edits
    and nothing in its save says so.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="stale",
            email="stale@test.com",
            password="pass123",
        )
        self.file = tree.create_file(
            self.user,
            "note.md",
            content=ContentFile(b"first", name="note.md"),
            mime_type="text/markdown",
        )
        self.loaded_hash = self.file.content_hash
        self.client.force_authenticate(self.user)

    def _url(self):
        return f"/api/v1/files/{self.file.uuid}"

    def _content(self):
        self.file.refresh_from_db()
        with self.file.content.open("rb") as handle:
            return handle.read()

    def _save(self, body, if_match=None):
        headers = {} if if_match is None else {"If-Match": f'"{if_match}"'}
        return self.client.put(
            f"{self._url()}/content",
            data=body,
            content_type="text/markdown",
            headers=headers,
        )

    def _move_the_blob(self):
        update_content(
            self.file,
            ContentFile(b"somebody else's paragraphs", name="note.md"),
            name="note.md",
        )

    def test_matching_precondition_saves(self):
        resp = self._save(b"second", if_match=self.loaded_hash)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._content(), b"second")

    def test_a_bare_if_match_is_read_like_a_quoted_one(self):
        resp = self.client.put(
            f"{self._url()}/content",
            data=b"second",
            content_type="text/markdown",
            headers={"If-Match": self.loaded_hash},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._content(), b"second")

    def test_stale_if_match_header_is_refused(self):
        self._move_the_blob()
        resp = self._save(b"clobbered", if_match=self.loaded_hash)
        self.assertEqual(resp.status_code, status.HTTP_412_PRECONDITION_FAILED)
        self.assertEqual(resp.data["content_hash"], self.file.content_hash)
        self.assertEqual(self._content(), b"somebody else's paragraphs")

    def test_a_stale_rename_is_refused_too(self):
        """The only check a write without content gets against a stale page."""
        self._move_the_blob()
        resp = self.client.patch(
            self._url(),
            {"name": "renamed.md"},
            format="json",
            headers={"If-Match": f'"{self.loaded_hash}"'},
        )
        self.assertEqual(resp.status_code, status.HTTP_412_PRECONDITION_FAILED)
        self.assertEqual(resp.data["content_hash"], self.file.content_hash)
        self.file.refresh_from_db()
        self.assertEqual(self.file.name, "note.md")

    def test_a_save_without_a_precondition_is_unaffected(self):
        """Uploads, WebDAV and API scripts send no hash and keep working."""
        self._move_the_blob()
        resp = self._save(b"last write wins")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._content(), b"last write wins")


class GroupFileEventTests(TestCase):
    """A file in a group folder reaches its group members through the group.

    They hold no ``FileShare`` row, so a fan-out built from shares alone never
    told them the lock was released and their editor stayed read-only.
    """

    def setUp(self):
        self.owner = User.objects.create_user(
            username="grpowner",
            email="grpowner@test.com",
            password="pass123",
        )
        self.member = User.objects.create_user(
            username="grpmember",
            email="grpmember@test.com",
            password="pass123",
        )
        self.stranger = User.objects.create_user(
            username="grpstranger",
            email="grpstranger@test.com",
            password="pass123",
        )
        self.group = Group.objects.create(name="Team")
        self.owner.groups.add(self.group)
        self.member.groups.add(self.group)
        self.file = File.objects.create(
            owner=self.owner,
            name="shared.md",
            node_type=File.NodeType.FILE,
            group=self.group,
        )
        # LocMemCache is process-global and user pks repeat across rolled-back
        # test cases, so a mailbox filled by an earlier test can land in this
        # one's assertions.
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _event_types(self, user):
        """Event types queued in *user*'s ``files`` mailbox, read from the start.

        The read is non-destructive, so asserting on one user's mailbox leaves
        the others intact and the order of the assertions carries no meaning.
        """
        entries, _position = read_user_events(SLUG, user.pk)
        return [event["type"] for _position, event in entries]

    def test_group_members_receive_the_event(self):
        with self.captureOnCommitCallbacks(execute=True):
            emit(LockReleased, self.file, actor=self.owner)
        self.assertEqual(self._event_types(self.member), ["files.lock.released"])
        self.assertEqual(self._event_types(self.stranger), [])
        self.assertEqual(self._event_types(self.owner), [])

    def test_a_lock_dropped_over_webdav_tells_its_holder_too(self):
        """Taken from another program, it is theirs to see go in the app."""
        from wsgidav.lock_man.lock_storage import LockStorageDict

        from workspace.files.webdav.locks import AppLockManager

        token = "opaquelocktoken:0x1"
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.owner,
            locked_at=timezone.now(),
            lock_expires_at=timezone.now() + timedelta(minutes=5),
            lock_token=token,
        )
        with self.captureOnCommitCallbacks(execute=True):
            AppLockManager(LockStorageDict()).release(token)

        self.file.refresh_from_db()
        self.assertIsNone(self.file.locked_by)
        self.assertEqual(self._event_types(self.member), ["files.lock.released"])
        self.assertEqual(self._event_types(self.owner), ["files.lock.released"])
        self.assertEqual(self._event_types(self.stranger), [])

    def test_release_notifies_group_members(self):
        """End to end: the DELETE on the lock endpoint reaches the group."""
        client = APIClient()
        client.force_authenticate(self.owner)
        client.put(f"/api/v1/files/{self.file.uuid}/lock")
        with self.captureOnCommitCallbacks(execute=True):
            resp = client.delete(f"/api/v1/files/{self.file.uuid}/lock")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self._event_types(self.member), ["files.lock.released"])
        # The page that let go of the lock would take it again on the echo.
        self.assertEqual(self._event_types(self.owner), [])


class WriteGuardScopeTests(APITestCase):
    """The write guards must not answer for a file the caller cannot reach.

    Both answers are built from the row itself - the holder's username on a
    423, the stored hash on a 412 - so an unscoped lookup turns a write
    endpoint into a probe: knowing a UUID would be enough to learn who is
    editing a stranger's file, or how its content has changed over time.
    """

    def setUp(self):
        self.owner = User.objects.create_user(
            username="scopeowner",
            email="scopeowner@test.com",
            password="pass123",
        )
        self.holder = User.objects.create_user(
            username="scopeholder",
            email="scopeholder@test.com",
            password="pass123",
        )
        self.outsider = User.objects.create_user(
            username="scopeoutsider",
            email="scopeoutsider@test.com",
            password="pass123",
        )
        self.file = tree.create_file(
            self.owner,
            "secret.md",
            content=ContentFile(b"private", name="secret.md"),
            mime_type="text/markdown",
        )
        self.client.force_authenticate(self.outsider)

    def _url(self):
        return f"/api/v1/files/{self.file.uuid}"

    def test_outsider_cannot_probe_the_lock_holder(self):
        now = timezone.now()
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.holder,
            locked_at=now,
            lock_expires_at=now + timedelta(minutes=5),
        )
        resp = self.client.patch(self._url(), {"name": "renamed.md"})
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertNotIn("scopeholder", str(resp.data))

    def test_outsider_cannot_probe_the_content_hash(self):
        resp = self.client.put(
            f"{self._url()}/content",
            data=b"clobbered",
            content_type="text/markdown",
            headers={"If-Match": '"not-the-stored-hash"'},
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertNotIn(self.file.content_hash, str(resp.data))

    def test_a_reachable_file_still_answers_423(self):
        """Scoping the lookup must not cost a collaborator their lock conflict."""
        FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with=self.outsider,
            permission=FileShare.Permission.READ_WRITE,
        )
        now = timezone.now()
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.holder,
            locked_at=now,
            lock_expires_at=now + timedelta(minutes=5),
        )
        resp = self.client.put(
            f"{self._url()}/content", data=b"clobbered", content_type="text/markdown"
        )
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)


class ConcurrentWriteTests(APITestCase):
    """What lands on the row while a write is in flight, and who wins.

    Checking the stored hash and the lock before the write cannot settle this
    on its own - both callers read the same row and both conclude they may
    proceed. The conditional UPDATE that writes the row is what decides it, so
    these tests drive a competitor into the window between the check and the
    write and assert on the response rather than on timing.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="racer",
            email="racer@test.com",
            password="pass123",
        )
        self.rival = User.objects.create_user(
            username="rival",
            email="rival@test.com",
            password="pass123",
        )
        self.file = tree.create_file(
            self.user,
            "race.md",
            content=ContentFile(b"first", name="race.md"),
            mime_type="text/markdown",
        )
        self.loaded_hash = self.file.content_hash
        self.client.force_authenticate(self.user)

    def _url(self):
        return f"/api/v1/files/{self.file.uuid}"

    def _content(self):
        self.file.refresh_from_db()
        with self.file.content.open("rb") as handle:
            return handle.read()

    def _save(self, body, if_match=None):
        headers = {} if if_match is None else {"If-Match": f'"{if_match}"'}
        return self.client.put(
            f"{self._url()}/content",
            data=body,
            content_type="text/markdown",
            headers=headers,
        )

    def _lock_for_the_rival(self):
        now = timezone.now()
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.rival,
            locked_at=now,
            lock_expires_at=now + timedelta(minutes=5),
        )

    def _rival_saves(self, body=b"the rival's paragraphs"):
        update_content(
            File.objects.get(pk=self.file.pk),
            ContentFile(body, name="race.md"),
            name="race.md",
            acting_user=self.rival,
        )

    def _during_the_write(self, competitor):
        """Run *competitor* once, after the guards passed and before the write.

        The quota check is the first thing ``update_content`` does once the
        view has decided the guards still hold, which puts it exactly in
        the window the conditional write exists to close.
        """
        from workspace.files.services import content_writes

        real = content_writes.check_write_allowed
        fired = []

        def inject(**kwargs):
            if not fired:
                fired.append(True)
                competitor()
            return real(**kwargs)

        return patch(
            "workspace.files.services.content_writes.check_write_allowed", inject
        ), fired

    def test_the_second_writer_is_refused(self):
        injector, fired = self._during_the_write(self._rival_saves)
        with injector:
            resp = self._save(b"mine", if_match=self.loaded_hash)

        self.assertTrue(fired, "the competing write never ran")
        self.assertEqual(resp.status_code, status.HTTP_412_PRECONDITION_FAILED)
        self.assertNotEqual(self._content(), b"mine")
        # The answer carries the version that was current when the claim ran,
        # so the client can resynchronise without a second round trip.
        self.assertNotEqual(resp.data["content_hash"], self.loaded_hash)

    def test_a_lock_taken_in_the_same_window_is_caught(self):
        """The write carries the lock predicate, not just the hash.

        A lock is a lock whenever it arrives, so the answer is the 423 the
        holder would have got a moment earlier - naming them, like every other
        refusal on this file.
        """
        injector, fired = self._during_the_write(self._lock_for_the_rival)
        with injector:
            resp = self._save(b"mine", if_match=self.loaded_hash)

        self.assertTrue(fired, "the competing lock never ran")
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(resp.data["locked_by"]["username"], "rival")
        self.assertEqual(self._content(), b"first")

    def test_a_competing_write_that_changes_nothing_lets_us_through(self):
        """The claim keys on the version, not on "did anyone touch this row".

        A competing write that stores the bytes the caller started from leaves
        the hash where it was, so the caller's expectation is still accurate
        and there is nothing of the other write left to lose.
        """

        injector, fired = self._during_the_write(lambda: self._rival_saves(b"first"))
        with injector:
            resp = self._save(b"mine", if_match=self.loaded_hash)

        self.assertTrue(fired, "the competing write never ran")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._content(), b"mine")

    def test_a_write_without_a_precondition_still_wins_the_race(self):
        """Uploads and API scripts keep last-write-wins - no 412, no surprise.

        Sending no expectation is a caller saying it does not care what it is
        overwriting, and the write carries no hash predicate for it.
        """
        injector, fired = self._during_the_write(self._rival_saves)
        with injector:
            resp = self._save(b"mine")

        self.assertTrue(fired, "the competing write never ran")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._content(), b"mine")

    def test_a_lock_in_the_window_catches_a_write_with_no_precondition(self):
        """The lock is not the caller's to opt out of by sending no hash.

        Last-write-wins is a choice about other writers; the lock says nobody
        writes at all, and a write that sends no expectation still asks the
        database that question inside the statement that writes the row.
        """
        injector, fired = self._during_the_write(self._lock_for_the_rival)
        with injector:
            resp = self._save(b"mine")

        self.assertTrue(fired, "the competing lock never ran")
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(self._content(), b"first")

    def test_an_empty_precondition_is_a_precondition(self):
        """A row the hash backfill has not reached is at version ``""``.

        The viewer loads it, sends the empty string back, and used to have that
        read as "no precondition at all" - which left exactly the row with the
        least protection with none.
        """
        File.objects.filter(pk=self.file.pk).update(content_hash="")

        injector, fired = self._during_the_write(self._rival_saves)
        with injector:
            resp = self._save(b"mine", if_match="")

        self.assertTrue(fired, "the competing write never ran")
        self.assertEqual(resp.status_code, status.HTTP_412_PRECONDITION_FAILED)
        self.assertEqual(self._content(), b"the rival's paragraphs")

    def test_emptying_the_file_meets_the_lock_in_the_window(self):
        """A body of no bytes destroys content, so it is a content write too.

        The rival locks as the WHERE clause is being built, the last instant
        before the statement runs and long past both pre-write checks.
        """
        from workspace.files.services import locking

        real = locking.unlocked_for_q

        def lock_then_ask(user):
            self._lock_for_the_rival()
            return real(user)

        with patch("workspace.files.services.locking.unlocked_for_q", lock_then_ask):
            resp = self._save(b"")

        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(self._content(), b"first")

    def test_emptying_the_file_is_refused_when_the_version_moved(self):
        self._rival_saves()
        resp = self._save(b"", if_match=self.loaded_hash)
        self.assertEqual(resp.status_code, status.HTTP_412_PRECONDITION_FAILED)
        self.assertEqual(self._content(), b"the rival's paragraphs")

    def test_an_empty_body_makes_an_empty_file(self):
        resp = self._save(b"")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["size"], 0)
        self.assertEqual(self._content(), b"")

    def test_a_lock_let_go_before_the_reread_is_still_a_lock(self):
        """The read that classifies a refusal trails the write it explains.

        A holder that releases in between leaves that read looking clean, and
        answering "the file changed" there would tell a caller its version is
        stale when the version never moved - or, worse, tell a caller that sent
        no version at all that it did.
        """
        self._lock_for_the_rival()

        with (
            patch(
                "workspace.files.services.locking.conflicting_lock", return_value=None
            ),
            self.assertRaises(LockConflict),
        ):
            update_content(
                File.objects.get(pk=self.file.pk),
                ContentFile(b"mine", name="race.md"),
                name="race.md",
                acting_user=self.user,
            )
        self.assertEqual(self._content(), b"first")

    def test_a_rename_does_not_revert_a_content_write(self):
        """A rename writes the name, not a snapshot of the whole row.

        The instance a request renames was loaded before it began. Writing
        every column back from it would restore the hash and the size the file
        had then - while the blob on storage holds the bytes the save that
        landed in between put there. The row would describe content it no
        longer has, which is the one thing the conditional write exists to
        prevent, arrived at from the side.
        """
        renaming = File.objects.get(pk=self.file.pk)
        self._rival_saves()
        rival = File.objects.get(pk=self.file.pk)

        tree.rename(renaming, "renamed.md", acting_user=self.user)

        stored = File.objects.get(pk=self.file.pk)
        self.assertEqual(stored.name, "renamed.md")
        self.assertEqual(stored.content_hash, rival.content_hash)
        self.assertEqual(stored.size, rival.size)
        with stored.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"the rival's paragraphs")

    def test_a_move_does_not_revert_a_content_write(self):
        target = tree.create_folder(self.user, "elsewhere")
        moving = File.objects.get(pk=self.file.pk)
        self._rival_saves()
        rival = File.objects.get(pk=self.file.pk)

        tree.move(moving, target, acting_user=self.user)

        stored = File.objects.get(pk=self.file.pk)
        self.assertEqual(stored.parent_id, target.pk)
        self.assertEqual(stored.content_hash, rival.content_hash)
        with stored.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"the rival's paragraphs")

    def test_a_rename_does_not_revert_a_lock(self):
        """Same snapshot, and the lock is a column on it like any other."""
        renaming = File.objects.get(pk=self.file.pk)
        self._lock_for_the_rival()

        tree.rename(renaming, "renamed.md", acting_user=self.user)

        stored = File.objects.get(pk=self.file.pk)
        self.assertEqual(stored.locked_by_id, self.rival.pk)
        self.assertEqual(stored.name, "renamed.md")

    def test_a_metadata_patch_does_not_revert_a_lock(self):
        """The write that carries no content still must not undo one.

        Both pre-write checks read the row before the rival locks it, so they
        pass; what decides the outcome is whether the save that follows writes
        the type it was asked for or the whole row it remembers.
        """

        def guards_pass_then_the_rival_locks(user, target):
            self._lock_for_the_rival()

        with patch(
            "workspace.files.serializers.ensure_unlocked",
            guards_pass_then_the_rival_locks,
        ):
            resp = self.client.patch(
                self._url(), {"mime_type": "text/plain"}, format="json"
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.file.refresh_from_db()
        self.assertEqual(self.file.mime_type, "text/plain")
        self.assertEqual(self.file.locked_by_id, self.rival.pk)

    def test_an_upload_replacing_a_same_name_file_meets_the_lock(self):
        """The upload path writes through the same conditional statement."""
        injector, fired = self._during_the_write(self._lock_for_the_rival)
        with injector:
            resp = self.client.post(
                "/api/v1/files",
                {
                    "name": "race.md",
                    "node_type": File.NodeType.FILE,
                    "file": SimpleUploadedFile("race.md", b"mine"),
                    "on_conflict": "replace",
                },
                format="multipart",
            )

        self.assertTrue(fired, "the competing lock never ran")
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.assertEqual(self._content(), b"first")

    def _trash_in_another_tab(self):
        trash.trash_item(self.user, File.objects.get(pk=self.file.pk))

    def test_a_trip_to_the_trash_in_the_window_refuses_the_save(self):
        """The trash keeps the hash, so the expectation alone would let the
        save through to a file no longer in its folder. It is refused as a
        save of a deleted file is: nothing is left of the version it named."""
        injector, fired = self._during_the_write(self._trash_in_another_tab)
        with injector:
            resp = self._save(b"mine", if_match=self.loaded_hash)

        self.assertTrue(fired, "the trash never ran")
        self.assertEqual(resp.status_code, status.HTTP_412_PRECONDITION_FAILED)
        self.assertEqual(resp.data["content_hash"], "")
        self.assertEqual(self._content(), b"first")
        self.assertIsNotNone(self.file.deleted_at)
        self.assertEqual(self.file.content_hash, self.loaded_hash)

    def test_a_trip_to_the_trash_refuses_a_save_with_no_precondition(self):
        injector, fired = self._during_the_write(self._trash_in_another_tab)
        with injector:
            resp = self._save(b"last write wins")

        self.assertTrue(fired, "the trash never ran")
        self.assertEqual(resp.status_code, status.HTTP_412_PRECONDITION_FAILED)
        self.assertEqual(self._content(), b"first")


class LockNeedsWriteAccessTests(APITestCase):
    """Taking or clearing a lock takes a right to write the file."""

    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pass123")
        self.reader = User.objects.create_user(username="reader", password="pass123")
        self.file = tree.create_file(
            self.owner, "doc.txt", content=ContentFile(b"v1", name="doc.txt")
        )
        FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with=self.reader,
            permission=FileShare.Permission.READ_ONLY,
        )
        self.url = f"/api/v1/files/{self.file.uuid}/lock"

    def test_a_read_only_recipient_cannot_lock_the_owner_out(self):
        self.client.force_authenticate(self.reader)
        response = self.client.put(self.url)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.file.refresh_from_db()
        self.assertIsNone(self.file.locked_by_id)
        self.client.force_authenticate(self.owner)
        write = self.client.patch(
            f"/api/v1/files/{self.file.uuid}", {"name": "renamed.txt"}, format="json"
        )
        self.assertEqual(write.status_code, status.HTTP_200_OK, write.content)

    def test_a_read_only_recipient_cannot_clear_a_lock(self):
        File.objects.filter(pk=self.file.pk).update(
            locked_by=self.owner,
            locked_at=timezone.now() - timedelta(minutes=10),
            lock_expires_at=timezone.now() - timedelta(minutes=5),
        )
        self.client.force_authenticate(self.reader)

        response = self.client.delete(self.url)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by_id, self.owner.pk)

    def test_a_read_only_recipient_still_sees_the_lock_state(self):
        self.client.force_authenticate(self.reader)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)


class LockHolderChangeTests(APITestCase):
    """The lock token belongs to the holder who set it, never to the next one."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.file = File.objects.create(
            owner=self.alice, name="doc.md", node_type=File.NodeType.FILE
        )
        FileShare.objects.create(
            file=self.file,
            shared_by=self.alice,
            shared_with=self.bob,
            permission=FileShare.Permission.READ_WRITE,
        )
        self.url = f"/api/v1/files/{self.file.uuid}/lock"

    def _expire_lock(self):
        File.objects.filter(pk=self.file.pk).update(
            lock_expires_at=timezone.now() - timedelta(minutes=1)
        )

    def test_an_old_wopi_token_cannot_touch_the_next_holders_app_lock(self):
        from workspace.files.services.wopi import locks as wopi_locks

        self.assertTrue(wopi_locks.lock(self.file, self.alice, "wopi-1").ok)
        self._expire_lock()
        self.client.force_authenticate(self.bob)
        self.assertEqual(self.client.put(self.url).status_code, status.HTTP_200_OK)

        self.assertFalse(wopi_locks.unlock(self.file, self.alice, "wopi-1").ok)
        self.assertFalse(wopi_locks.refresh(self.file, "wopi-1").ok)
        self.assertEqual(wopi_locks.current_lock_token(self.file), "")
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by, self.bob)
        self.assertTrue(self.file.is_locked())

    def test_releasing_the_lock_drops_its_token(self):
        from workspace.files.services.wopi import locks as wopi_locks

        self.assertTrue(wopi_locks.lock(self.file, self.alice, "wopi-1").ok)
        self.client.force_authenticate(self.alice)
        resp = self.client.delete(self.url)

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.file.refresh_from_db()
        self.assertIsNone(self.file.locked_by_id)
        self.assertEqual(self.file.lock_token, "")

    def test_a_renew_does_not_extend_the_lock_somebody_took_meanwhile(self):
        """Alice's heartbeat reads her expired lock; Bob takes it before the
        renew's UPDATE runs. The renew must not land on Bob's lock."""
        from django.db.models.query import QuerySet

        self.client.force_authenticate(self.alice)
        self.client.put(self.url)
        self._expire_lock()
        bobs_expiry = timezone.now() + timedelta(minutes=1)
        real_first = QuerySet.first
        injected = []

        def first_then_take(qs_self):
            result = real_first(qs_self)
            if (
                not injected
                and isinstance(result, File)
                and result.pk == self.file.pk
                and result.locked_by_id == self.alice.pk
            ):
                injected.append(True)
                File.objects.filter(pk=self.file.pk).update(
                    locked_by=self.bob,
                    locked_at=timezone.now(),
                    lock_expires_at=bobs_expiry,
                )
            return result

        with patch.object(QuerySet, "first", first_then_take):
            resp = self.client.put(self.url)

        self.assertTrue(injected)
        self.assertEqual(resp.status_code, status.HTTP_423_LOCKED)
        self.file.refresh_from_db()
        self.assertEqual(self.file.locked_by, self.bob)
        self.assertEqual(self.file.lock_expires_at, bobs_expiry)

    def test_a_renew_leaves_the_holders_own_wopi_lock_alone(self):
        """The in-app viewer's heartbeat next to the same user's editing
        session: the lock is theirs already, and its token and deadline are
        the protocol's."""
        from workspace.files.services.wopi import locks as wopi_locks

        self.assertTrue(wopi_locks.lock(self.file, self.alice, "wopi-1").ok)
        self.file.refresh_from_db()
        wopi_expiry = self.file.lock_expires_at
        self.client.force_authenticate(self.alice)
        resp = self.client.put(self.url)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["locked_by"]["username"], "alice")
        self.file.refresh_from_db()
        self.assertEqual(self.file.lock_token, "wopi-1")
        self.assertEqual(self.file.lock_expires_at, wopi_expiry)
