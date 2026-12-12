"""Storage warnings: a notification per quota threshold a bucket crosses."""

import itertools
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import transaction
from django.test import SimpleTestCase, TestCase

from workspace.files.models import GroupStorageQuota, StorageUsage, UserStorageQuota
from workspace.files.services import tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.hard_delete import hard_delete_tree
from workspace.files.services.quota import effective_quota
from workspace.files.services.storage_alerts import check_bucket, next_level
from workspace.notifications.models import Notification
from workspace.users.services.settings import set_setting

User = get_user_model()

NBSP = "\u00a0"


class NextLevelTests(SimpleTestCase):
    def test_rises_to_the_highest_threshold_reached(self):
        self.assertEqual(next_level(79, 100, 0), 0)
        self.assertEqual(next_level(80, 100, 0), 80)
        self.assertEqual(next_level(97, 100, 0), 95)
        self.assertEqual(next_level(96, 100, 80), 95)

    def test_drops_only_past_the_margin(self):
        self.assertEqual(next_level(76, 100, 80), 80)
        self.assertEqual(next_level(74, 100, 80), 0)
        self.assertEqual(next_level(91, 100, 95), 95)
        self.assertEqual(next_level(89, 100, 95), 80)
        self.assertEqual(next_level(10, 100, 95), 0)

    def test_no_quota_has_no_level(self):
        self.assertEqual(next_level(10**12, None, 95), 0)

    def test_a_zero_quota_is_full(self):
        self.assertEqual(next_level(0, 0, 0), 95)


class StorageAlertTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        UserStorageQuota.objects.create(user=self.user, quota_bytes=100)
        self.names = itertools.count()

    def tearDown(self):
        cache.clear()

    def _upload(self, size, *, parent=None, owner=None, name=None):
        with self.captureOnCommitCallbacks(execute=True):
            return tree.create_file(
                owner or self.user,
                name or f"f{next(self.names)}.bin",
                parent=parent,
                content=ContentFile(b"x" * size, name="f.bin"),
            )

    def _resize(self, file_obj, size):
        with self.captureOnCommitCallbacks(execute=True):
            update_content(file_obj, ContentFile(b"x" * size, name=file_obj.name))

    def _warnings(self, user=None):
        return list(
            Notification.objects.filter(recipient=user or self.user).order_by(
                "created_at"
            )
        )

    def test_crossing_80_then_95_sends_one_each(self):
        self._upload(50)
        self.assertEqual(self._warnings(), [])

        self._upload(31)
        self._upload(5)
        first = self._warnings()
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].title, "Your storage is 81% full")
        self.assertEqual(first[0].url, "/files/storage")
        self.assertEqual(first[0].origin, "files")
        self.assertEqual(first[0].priority, "normal")

        self._upload(10)
        self._upload(1)
        warnings = self._warnings()
        self.assertEqual(len(warnings), 2)
        self.assertEqual(warnings[1].title, "Your storage is 96% full")
        self.assertEqual(warnings[1].priority, "high")

    def test_jumping_past_both_thresholds_sends_one(self):
        self._upload(97)
        warnings = self._warnings()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].title, "Your storage is 97% full")

    def test_hovering_around_a_threshold_does_not_notify_again(self):
        file_obj = self._upload(81)
        for size in (78, 82, 76, 81):
            self._resize(file_obj, size)
        self.assertEqual(len(self._warnings()), 1)

    def test_falling_well_below_rearms_the_threshold(self):
        file_obj = self._upload(81)
        self._resize(file_obj, 70)
        self._resize(file_obj, 81)
        self.assertEqual(len(self._warnings()), 2)

    def test_a_deletion_rearms_the_threshold(self):
        file_obj = self._upload(85)
        with self.captureOnCommitCallbacks(execute=True):
            hard_delete_tree(file_obj)
        self.assertEqual(StorageUsage.objects.get(owner=self.user).warned_level, 0)
        self._upload(85)
        self.assertEqual(len(self._warnings()), 2)

    def test_checked_only_once_the_write_commits(self):
        with self.captureOnCommitCallbacks() as callbacks:
            tree.create_file(
                self.user, "big.bin", content=ContentFile(b"x" * 90, name="big.bin")
            )
            self.assertEqual(self._warnings(), [])
        for callback in callbacks:
            callback()
        self.assertEqual(len(self._warnings()), 1)

    def test_a_write_rolled_back_never_notifies(self):
        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    tree.create_file(
                        self.user,
                        "big.bin",
                        content=ContentFile(b"x" * 90, name="big.bin"),
                    )
                    raise RuntimeError
            except RuntimeError:
                pass
        self._upload(1)
        self.assertEqual(self._warnings(), [])
        self.assertEqual(StorageUsage.objects.get(owner=self.user).warned_level, 0)

    def test_a_write_rolled_back_is_not_checked_by_a_later_commit(self):
        self._upload(50)
        UserStorageQuota.objects.filter(user=self.user).update(quota_bytes=60)
        try:
            with transaction.atomic():
                tree.create_file(
                    self.user, "big.bin", content=ContentFile(b"x", name="big.bin")
                )
                raise RuntimeError
        except RuntimeError:
            pass
        other = User.objects.create_user(username="bob", password="pw")
        self._upload(1, owner=other)
        self.assertEqual(self._warnings(), [])

    def test_a_check_that_loses_a_race_reads_the_bucket_again(self):
        self._upload(50)
        StorageUsage.objects.filter(owner=self.user).update(bytes=96)
        calls = []

        def another_check_wins_first(owner_id):
            if not calls:
                StorageUsage.objects.filter(owner=self.user).update(warned_level=80)
            calls.append(owner_id)
            return effective_quota(owner_id)

        with patch(
            "workspace.files.services.storage_alerts.effective_quota",
            side_effect=another_check_wins_first,
        ):
            check_bucket((self.user.pk, None))
        warnings = self._warnings()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].title, "Your storage is 96% full")
        self.assertEqual(StorageUsage.objects.get(owner=self.user).warned_level, 95)

    def test_a_bucket_without_a_quota_never_notifies(self):
        UserStorageQuota.objects.filter(user=self.user).update(quota_bytes=None)
        self._upload(10**6)
        self.assertEqual(self._warnings(), [])

    def test_a_quota_removed_after_seeding_never_notifies(self):
        self._upload(50)
        UserStorageQuota.objects.filter(user=self.user).update(quota_bytes=None)
        self._upload(10**6)
        self.assertEqual(self._warnings(), [])

    def test_written_in_the_recipients_language(self):
        set_setting(self.user, "core", "language", "fr")
        self._upload(90)
        warning = self._warnings()[0]
        self.assertEqual(warning.title, f"Votre stockage est plein à 90{NBSP}%")


class GroupStorageAlertTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.gone = User.objects.create_user(
            username="gone", password="pw", is_active=False
        )
        self.outsider = User.objects.create_user(username="outsider", password="pw")
        self.group = Group.objects.create(name="Design")
        for user in (self.alice, self.bob, self.gone):
            user.groups.add(self.group)
        self.root = tree.create_folder(self.alice, "Design", group=self.group)
        GroupStorageQuota.objects.create(group=self.group, quota_bytes=100)

    def tearDown(self):
        cache.clear()

    def test_every_active_member_is_warned(self):
        set_setting(self.bob, "core", "language", "fr")
        with self.captureOnCommitCallbacks(execute=True):
            tree.create_file(
                self.alice,
                "big.bin",
                parent=self.root,
                content=ContentFile(b"x" * 85, name="big.bin"),
            )
        warnings = {n.recipient: n for n in Notification.objects.all()}
        self.assertEqual(set(warnings), {self.alice, self.bob})
        self.assertEqual(
            warnings[self.alice].title, 'The group folder "Design" is 85% full'
        )
        self.assertEqual(
            warnings[self.bob].title,
            f"Le dossier de groupe «{NBSP}Design{NBSP}» est plein à 85{NBSP}%",
        )
        self.assertEqual(warnings[self.alice].url, f"/files/storage/{self.root.uuid}")

    def test_the_personal_bucket_of_the_writer_is_left_alone(self):
        UserStorageQuota.objects.create(user=self.alice, quota_bytes=100)
        with self.captureOnCommitCallbacks(execute=True):
            tree.create_file(
                self.alice,
                "big.bin",
                parent=self.root,
                content=ContentFile(b"x" * 85, name="big.bin"),
            )
        self.assertEqual(Notification.objects.filter(recipient=self.alice).count(), 1)
        self.assertEqual(StorageUsage.objects.get(group=self.group).warned_level, 80)
