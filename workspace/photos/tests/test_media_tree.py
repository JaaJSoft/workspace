"""The tree of its file each MediaItem row carries (File.owner, File.group):
written with the row, followed when the file changes tree, put back by the
catch-up, and never what decides who sees a photo."""

import importlib
from datetime import UTC, datetime

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from workspace.common.tests.migrations import schema_editor_stub
from workspace.core.tests.subscribers import about
from workspace.files.events import FileMoved
from workspace.files.models import File
from workspace.files.services import tree
from workspace.photos.models import MediaItem
from workspace.photos.queries import MINE, in_capture_order, library_files
from workspace.photos.services.analysis import (
    analyze_media,
    follow_tree,
    pending_media_qs,
    refresh_media_item,
)
from workspace.photos.services.handlers import follow_moved_photo

from .images import make_photo, upload

migration = importlib.import_module(
    "workspace.photos.migrations.0031_copy_mediaitem_trees"
)

User = get_user_model()
TAKEN = datetime(2024, 7, 14, 12, tzinfo=UTC)


class MediaTreeTestCase(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.family = Group.objects.create(name="Family")
        self.alice.groups.add(self.family)
        self.bob.groups.add(self.family)
        self.family_root = tree.create_folder(
            owner=self.alice, name="Family", group=self.family
        )

    def _tree(self, file_obj):
        return MediaItem.objects.values_list("owner_id", "group_id").get(file=file_obj)

    def _moved_unannounced(self, file_obj):
        """*file_obj* put in the family folder, its move's event lost."""
        File.objects.filter(pk=file_obj.pk).update(
            parent=self.family_root, group=self.family
        )


class WrittenTreeTests(MediaTreeTestCase):
    def test_the_analysis_writes_a_personal_file_s_tree(self):
        photo = upload(self.alice, "mine.jpg")

        analyze_media(photo)

        self.assertEqual(self._tree(photo), (self.alice.pk, None))

    def test_the_analysis_writes_a_group_file_s_tree(self):
        # A group's file keeps who added it as its owner.
        photo = upload(self.bob, "ours.jpg", parent=self.family_root)

        analyze_media(photo)

        self.assertEqual(self._tree(photo), (self.bob.pk, self.family.pk))

    def test_a_new_analysis_writes_the_tree_the_file_is_in_now(self):
        photo = upload(self.alice, "mine.jpg")
        analyze_media(photo)
        self._moved_unannounced(photo)

        analyze_media(photo)

        self.assertEqual(self._tree(photo), (self.alice.pk, self.family.pk))

    def test_a_row_created_without_a_tree_takes_its_file_s(self):
        photo = upload(self.bob, "ours.jpg", parent=self.family_root)

        MediaItem.objects.create(file=photo, analyzed_at=timezone.now())

        self.assertEqual(self._tree(photo), (self.bob.pk, self.family.pk))


class MovedTests(MediaTreeTestCase):
    def _follow(self, file_obj):
        follow_moved_photo(about(FileMoved, file_obj.pk))

    def test_a_photo_moved_to_a_group_folder_takes_the_group(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        tree.move(photo, self.family_root, acting_user=self.alice)

        self._follow(photo)

        self.assertEqual(self._tree(photo), (self.alice.pk, self.family.pk))

    def test_a_folder_moved_to_a_group_folder_takes_its_photos_along(self):
        holidays = tree.create_folder(owner=self.alice, name="Holidays")
        beach = tree.create_folder(owner=self.alice, name="Beach", parent=holidays)
        top = make_photo(self.alice, "top.jpg", TAKEN, parent=holidays)
        nested = make_photo(self.alice, "nested.jpg", TAKEN, parent=beach)
        elsewhere = make_photo(self.alice, "elsewhere.jpg", TAKEN)
        tree.move(holidays, self.family_root, acting_user=self.alice)

        self._follow(holidays)

        self.assertEqual(self._tree(top), (self.alice.pk, self.family.pk))
        self.assertEqual(self._tree(nested), (self.alice.pk, self.family.pk))
        self.assertEqual(self._tree(elsewhere), (self.alice.pk, None))

    def test_a_photo_taken_out_of_a_group_folder_is_its_mover_s(self):
        photo = make_photo(self.bob, "ours.jpg", TAKEN, parent=self.family_root)
        inbox = tree.create_folder(owner=self.alice, name="Inbox")
        tree.move(photo, inbox, acting_user=self.alice)

        self._follow(photo)

        self.assertEqual(self._tree(photo), (self.alice.pk, None))

    def test_a_move_within_a_tree_writes_no_row(self):
        holidays = tree.create_folder(owner=self.alice, name="Holidays")
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        tree.move(photo, holidays, acting_user=self.alice)

        self.assertEqual(follow_tree(File.objects.filter(pk=photo.pk)), 0)

    def test_only_the_files_named_are_followed(self):
        moved = make_photo(self.alice, "moved.jpg", TAKEN)
        other = make_photo(self.alice, "other.jpg", TAKEN)
        self._moved_unannounced(moved)
        self._moved_unannounced(other)

        self.assertEqual(follow_tree(File.objects.filter(pk=moved.pk)), 1)

        self.assertEqual(self._tree(moved), (self.alice.pk, self.family.pk))
        self.assertEqual(self._tree(other), (self.alice.pk, None))

    def test_a_deleted_group_leaves_the_row_in_its_file_s_tree(self):
        photo = make_photo(self.bob, "ours.jpg", TAKEN, parent=self.family_root)

        self.family.delete()

        photo.refresh_from_db()
        self.assertIsNone(photo.group_id)
        self.assertEqual(self._tree(photo), (self.bob.pk, None))
        self.assertNotIn(photo, pending_media_qs())


class DeletedAccountTests(MediaTreeTestCase):
    """The copy is no reason to delete a row. An account deleted while a row
    still names it, its file being someone else's by then, leaves the row
    with its file and what was corrected by hand on it."""

    def setUp(self):
        super().setUp()
        friends = Group.objects.create(name="Friends")
        self.alice.groups.add(friends)
        self.bob.groups.add(friends)
        friends_root = tree.create_folder(owner=self.bob, name="Friends", group=friends)
        self.photo = make_photo(
            self.alice, "theirs.jpg", TAKEN, parent=friends_root, taken_at_by_user=True
        )
        # Bob takes it out of the group: his file now, its row still Alice's.
        inbox = tree.create_folder(owner=self.bob, name="Inbox")
        tree.move(self.photo, inbox, acting_user=self.bob)

    def test_the_row_outlives_the_account_it_still_named(self):
        self.alice.delete()

        item = MediaItem.objects.get(file=self.photo)
        self.assertEqual(item.taken_at, TAKEN)
        self.assertTrue(item.taken_at_by_user)

    def test_it_is_left_without_an_owner_and_pending(self):
        self.alice.delete()

        self.assertIsNone(MediaItem.objects.get(file=self.photo).owner_id)
        self.assertIn(self.photo, pending_media_qs())

    def test_following_its_file_gives_it_the_file_s_owner(self):
        self.alice.delete()

        self.assertEqual(follow_tree(File.objects.filter(pk=self.photo.pk)), 1)

        self.assertEqual(self._tree(self.photo), (self.bob.pk, None))
        self.assertNotIn(self.photo, pending_media_qs())


class LostMoveTests(MediaTreeTestCase):
    """A move whose event never reached the subscriber: the hourly catch-up
    reads the file again, and its row takes the tree."""

    def test_a_row_in_another_group_than_its_file_is_pending(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        self._moved_unannounced(photo)

        self.assertIn(photo, pending_media_qs())

    def test_a_row_of_another_owner_than_its_file_is_pending(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        File.objects.filter(pk=photo.pk).update(owner=self.bob)

        self.assertIn(photo, pending_media_qs())

    def test_a_row_left_in_a_group_its_file_is_out_of_is_pending(self):
        photo = make_photo(self.bob, "ours.jpg", TAKEN, parent=self.family_root)
        File.objects.filter(pk=photo.pk).update(parent=None, group=None)

        self.assertIn(photo, pending_media_qs())

    def test_a_row_moved_between_two_groups_is_pending(self):
        friends = Group.objects.create(name="Friends")
        photo = make_photo(self.bob, "ours.jpg", TAKEN, parent=self.family_root)
        File.objects.filter(pk=photo.pk).update(group=friends)

        self.assertIn(photo, pending_media_qs())

    def test_a_row_without_an_owner_is_pending(self):
        # Its group is its file's, no group at all: the missing owner alone
        # puts it out of step.
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        MediaItem.objects.filter(file=photo).update(owner=None)

        self.assertIn(photo, pending_media_qs())
        self.assertEqual(follow_tree(File.objects.filter(pk=photo.pk)), 1)
        self.assertEqual(self._tree(photo), (self.alice.pk, None))

    def test_a_row_in_step_is_not_pending(self):
        # Two personal trees compare two null groups: equal, though SQL's
        # equality does not say so.
        mine = make_photo(self.alice, "mine.jpg", TAKEN)
        ours = make_photo(self.bob, "ours.jpg", TAKEN, parent=self.family_root)

        pending = pending_media_qs()

        self.assertNotIn(mine, pending)
        self.assertNotIn(ours, pending)

    def test_the_catch_up_puts_the_row_back_in_step(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        self._moved_unannounced(photo)
        photo.refresh_from_db()

        self.assertTrue(refresh_media_item(photo))

        self.assertEqual(self._tree(photo), (self.alice.pk, self.family.pk))
        self.assertNotIn(photo, pending_media_qs())


class LateCopyTests(MediaTreeTestCase):
    """Between a move and its subscriber the row names the tree the file
    left. The files decide what a library holds, so the photo is read in
    neither library, and never where its file is not."""

    def _read(self, user, scope):
        return in_capture_order(user, scope, library_files(user, scope))

    def test_a_photo_whose_move_is_not_followed_yet_is_in_neither_library(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        self._moved_unannounced(photo)

        self.assertNotIn(photo, self._read(self.alice, MINE))
        self.assertNotIn(photo, self._read(self.alice, self.family))
        # Unordered, the group's library has it: only the page waits.
        self.assertIn(photo, library_files(self.alice, self.family))

    def test_once_followed_it_is_in_the_library_it_moved_to(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        self._moved_unannounced(photo)

        follow_tree(File.objects.filter(pk=photo.pk))

        self.assertNotIn(photo, self._read(self.alice, MINE))
        self.assertIn(photo, self._read(self.alice, self.family))
        self.assertIn(photo, self._read(self.bob, self.family))

    def test_a_row_naming_a_group_does_not_put_its_file_there(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        MediaItem.objects.filter(file=photo).update(group=self.family)

        self.assertNotIn(photo, self._read(self.bob, self.family))

    def test_a_row_naming_an_owner_does_not_give_them_the_file(self):
        photo = make_photo(self.alice, "mine.jpg", TAKEN)
        MediaItem.objects.filter(file=photo).update(owner=self.bob)

        self.assertNotIn(photo, self._read(self.bob, MINE))


class CopyTreesMigrationTests(MediaTreeTestCase):
    def _migrate(self):
        migration.copy_trees(apps, schema_editor_stub())

    def test_every_row_takes_the_tree_of_its_file(self):
        mine = make_photo(self.alice, "mine.jpg", TAKEN)
        ours = make_photo(self.bob, "ours.jpg", TAKEN, parent=self.family_root)
        # Any tree but their file's, the columns having held nothing before.
        MediaItem.objects.filter(file=mine).update(owner=self.bob, group=self.family)
        MediaItem.objects.filter(file=ours).update(owner=self.alice, group=None)

        self._migrate()

        self.assertEqual(self._tree(mine), (self.alice.pk, None))
        self.assertEqual(self._tree(ours), (self.bob.pk, self.family.pk))
