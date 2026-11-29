"""A remote entry is recognised by its id, not by where it is: a rename, a move
or an edit on the remote between two runs never ends up as a second copy."""

from unittest.mock import patch

from django.core.files.base import ContentFile
from django.db import DatabaseError
from django.test import override_settings

from workspace.files.models import File, FileFavorite, FileTag
from workspace.files.services import quota, tree
from workspace.files.services.locking import LockConflict
from workspace.imports.importers import files as files_importer
from workspace.imports.models import ImportJobItem
from workspace.imports.providers.base import RemoteEntry

from .test_files_importer import ImporterTestCase


def _file(file_id, path, etag="e1", size=4):
    return RemoteEntry(
        id=file_id,
        path=path,
        name=path.rsplit("/", 1)[-1],
        is_dir=False,
        size=size,
        etag=etag,
    )


def _folder(file_id, path):
    return RemoteEntry(id=file_id, path=path, name=path.rsplit("/", 1)[-1], is_dir=True)


class RemoteIdentityTestCase(ImporterTestCase):
    """A remote that hands out ids surviving renames, as Nextcloud does."""

    def setUp(self):
        super().setUp()
        self.provider.tree = {
            "/": [_folder("10", "/Docs"), _file("11", "/readme.txt")],
            "/Docs": [_file("12", "/Docs/report.pdf"), _folder("13", "/Docs/Archive")],
            "/Docs/Archive": [_file("14", "/Docs/Archive/old.txt")],
        }

    def _nodes(self, name):
        return list(
            File.objects.filter(owner=self.user, name=name, deleted_at__isnull=True)
        )

    def _node(self, name):
        nodes = self._nodes(name)
        self.assertEqual(len(nodes), 1, f"{len(nodes)} nodes named {name!r}")
        return nodes[0]

    def _content(self, file_obj):
        file_obj.refresh_from_db()
        with file_obj.content.open("rb") as fh:
            return fh.read()


class RenamedOnTheRemoteTests(RemoteIdentityTestCase):
    def test_a_renamed_file_is_not_imported_a_second_time(self):
        self._run(self._job())
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")
        job = self._job()
        self._run(job)

        self.assertEqual(self._nodes("report.pdf"), [])
        self.assertEqual(self._node("report-final.pdf").uuid, report.uuid)
        self.assertEqual(self.provider.last_source.opened, [])
        self.assertNotIn("files", job.stats["files"])
        self.assertEqual(job.stats["files"]["moved"], 1)

    def test_a_file_moved_to_another_folder_follows_there(self):
        self._run(self._job())
        readme = self._node("readme.txt")
        docs = self._node("Docs")

        self.provider.tree["/"] = [_folder("10", "/Docs")]
        self.provider.tree["/Docs"].append(_file("11", "/Docs/readme.txt"))
        self._run(self._job())

        readme.refresh_from_db()
        self.assertEqual(readme.parent_id, docs.uuid)
        self.assertEqual(self._node("readme.txt").uuid, readme.uuid)
        self.assertEqual(self.provider.last_source.opened, [])

    def test_a_renamed_folder_is_renamed_rather_than_copied_again(self):
        self._run(self._job())
        archive = self._node("Archive")
        old = self._node("old.txt")

        self.provider.tree["/Docs"][1] = _folder("13", "/Docs/Archives 2024")
        self.provider.tree["/Docs/Archives 2024"] = [
            _file("14", "/Docs/Archives 2024/old.txt")
        ]
        del self.provider.tree["/Docs/Archive"]
        self._run(self._job())

        self.assertEqual(self._nodes("Archive"), [])
        self.assertEqual(self._node("Archives 2024").uuid, archive.uuid)
        old.refresh_from_db()
        self.assertEqual(old.parent_id, archive.uuid)
        self.assertEqual(self._node("old.txt").uuid, old.uuid)
        self.assertEqual(self.provider.last_source.opened, [])

    def test_a_folder_moved_elsewhere_takes_its_content_along(self):
        self._run(self._job())
        archive = self._node("Archive")
        root = self._node("Nextcloud import")

        self.provider.tree["/"].append(_folder("13", "/Archive"))
        self.provider.tree["/Docs"] = [_file("12", "/Docs/report.pdf")]
        self.provider.tree["/Archive"] = [_file("14", "/Archive/old.txt")]
        del self.provider.tree["/Docs/Archive"]
        self._run(self._job())

        archive.refresh_from_db()
        self.assertEqual(archive.parent_id, root.uuid)
        self.assertEqual(len(self._nodes("old.txt")), 1)
        self.assertEqual(self.provider.last_source.opened, [])

    def test_a_local_copy_the_user_renamed_is_left_alone(self):
        self._run(self._job())
        report = self._node("report.pdf")
        tree.rename(report, "my report.pdf", acting_user=self.user)

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")
        self._run(self._job())
        # Not taken back on a later rename either.
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-v3.pdf")
        self._run(self._job())

        self.assertEqual(self._node("my report.pdf").uuid, report.uuid)
        self.assertEqual(self._nodes("report-final.pdf"), [])
        self.assertEqual(self._nodes("report-v3.pdf"), [])

    def test_a_local_copy_the_user_moved_is_left_alone(self):
        self._run(self._job())
        report = self._node("report.pdf")
        mine = tree.create_folder(self.user, "Mine")
        tree.move(report, mine, acting_user=self.user)

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")
        self._run(self._job())

        report.refresh_from_db()
        self.assertEqual((report.parent_id, report.name), (mine.uuid, "report.pdf"))
        self.assertEqual(self._nodes("report-final.pdf"), [])

    def test_a_rename_onto_a_name_already_taken_keeps_the_local_name(self):
        self._run(self._job())
        report = self._node("report.pdf")
        docs = self._node("Docs")
        tree.create_file(self.user, "final.pdf", docs)

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final.pdf")
        self._run(self._job())

        report.refresh_from_db()
        self.assertEqual(report.name, "report.pdf")
        self.assertEqual(len(self._nodes("final.pdf")), 1)
        self.assertEqual(self.provider.last_source.opened, [])

    def test_a_rename_is_recorded_under_the_new_path(self):
        self._run(self._job())
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")
        job = self._job()
        self._run(job)

        item = ImportJobItem.objects.get(job=job, remote_id="12")
        self.assertEqual(item.remote_path, "/Docs/report-final.pdf")
        self.assertEqual(item.target_name, "report-final.pdf")
        # Nothing moved since: the next run has nothing to do.
        job = self._job()
        self._run(job)
        self.assertFalse(ImportJobItem.objects.filter(job=job, remote_id="12").exists())


class EditedOnTheRemoteTests(RemoteIdentityTestCase):
    def test_a_new_version_updates_the_earlier_import_with_keep_both(self):
        self._run(self._job())
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report.pdf", etag="e2")
        self.provider.contents = {"/Docs/report.pdf": b"second version"}
        job = self._job()
        self._run(job)

        self.assertEqual(self._node("report.pdf").uuid, report.uuid)
        self.assertEqual(self._nodes("report (Copy).pdf"), [])
        self.assertEqual(self._content(report), b"second version")
        self.assertEqual(job.stats["files"]["updated"], 1)

    def test_a_new_version_updates_the_earlier_import_with_keep_mine(self):
        self._run(self._job(on_conflict="skip"))
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report.pdf", etag="e2")
        self.provider.contents = {"/Docs/report.pdf": b"second version"}
        job = self._job(on_conflict="skip")
        self._run(job)

        self.assertEqual(self._content(report), b"second version")
        self.assertNotIn("skipped", job.stats["files"])

    def test_a_new_version_does_not_touch_a_file_of_the_users(self):
        """Keep both still applies to the user's own file of that name: it is
        the earlier import that takes the new version, not the user's file."""
        self.provider.tree["/Docs"] = []
        self._run(self._job())
        docs = self._node("Docs")
        mine = tree.create_file(
            self.user, "report.pdf", docs, content=ContentFile(b"mine", name="r")
        )

        self.provider.tree["/Docs"] = [_file("12", "/Docs/report.pdf")]
        self._run(self._job())
        imported = self._node("report (Copy).pdf")

        self.provider.tree["/Docs"] = [_file("12", "/Docs/report.pdf", etag="e2")]
        self.provider.contents = {"/Docs/report.pdf": b"second version"}
        self._run(self._job())

        self.assertEqual(self._content(imported), b"second version")
        self.assertEqual(self._content(mine), b"mine")
        self.assertEqual(self._nodes("report (Copy 2).pdf"), [])

    def test_a_remote_identified_by_paths_updates_in_place_too(self):
        """Plain WebDAV has nothing stable but the path: an edit in place is
        still the same entry."""
        self.provider.tree = {
            "/": [RemoteEntry(id="/r.pdf", name="r.pdf", is_dir=False, etag="e1")]
        }
        self._run(self._job())
        self.provider.tree = {
            "/": [RemoteEntry(id="/r.pdf", name="r.pdf", is_dir=False, etag="e2")]
        }
        self._run(self._job())

        self.assertEqual(len(self._nodes("r.pdf")), 1)
        self.assertEqual(self._nodes("r (Copy).pdf"), [])

    def test_renamed_and_edited_at_once(self):
        self._run(self._job())
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final.pdf", etag="e2")
        self.provider.contents = {"/Docs/final.pdf": b"final version"}
        self._run(self._job())

        self.assertEqual(self._node("final.pdf").uuid, report.uuid)
        self.assertEqual(self._content(report), b"final version")
        self.assertEqual(self._nodes("report.pdf"), [])

    def test_a_rename_whose_new_version_failed_to_download_is_still_followed(self):
        self._run(self._job())
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final.pdf", etag="e2")
        self.provider.fail_open = {"/Docs/final.pdf"}
        self._run(self._job())
        self.assertEqual(self._node("report.pdf").uuid, report.uuid)

        self.provider.fail_open = set()
        self._run(self._job())
        self.assertEqual(self._node("final.pdf").uuid, report.uuid)
        # Still the import's own placement, so a later rename is followed too.
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final-v2.pdf", etag="e2")
        self._run(self._job())
        self.assertEqual(self._node("final-v2.pdf").uuid, report.uuid)

    def test_a_new_version_lands_on_a_copy_the_user_moved(self):
        self._run(self._job())
        report = self._node("report.pdf")
        tree.rename(report, "kept.pdf", acting_user=self.user)

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report.pdf", etag="e2")
        self.provider.contents = {"/Docs/report.pdf": b"second version"}
        self._run(self._job())

        self.assertEqual(self._node("kept.pdf").uuid, report.uuid)
        self.assertEqual(self._content(report), b"second version")
        self.assertEqual(self._nodes("report.pdf"), [])


class RecordedBeforeIdsTests(RemoteIdentityTestCase):
    """A connection imported while entries were identified by their path."""

    def setUp(self):
        super().setUp()
        self.ids = self.provider.tree
        # What the listing gave before: the path as the id.
        self.provider.tree = {
            folder: [
                RemoteEntry(
                    id=e.path,
                    name=e.name,
                    is_dir=e.is_dir,
                    size=e.size,
                    etag=e.etag,
                )
                for e in entries
            ]
            for folder, entries in self.ids.items()
        }
        self._run(self._job())
        self.provider.tree = self.ids

    def test_files_are_matched_by_path_and_not_imported_again(self):
        job = self._job()
        self._run(job)

        self.assertEqual(self.provider.last_source.opened, [])
        self.assertEqual(len(self._nodes("report.pdf")), 1)
        self.assertEqual(len(self._nodes("Docs")), 1)
        self.assertEqual(job.stats["files"]["unchanged"], 3)

    def test_they_are_recorded_under_their_id_from_then_on(self):
        self._run(self._job())
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")
        self._run(self._job())

        self.assertEqual(self._node("report-final.pdf").uuid, report.uuid)
        self.assertEqual(self.provider.last_source.opened, [])

    def test_a_path_matches_once(self):
        """Another entry turning up later at a path an id has taken over is a
        new entry."""
        self._run(self._job())
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")
        self.provider.tree["/Docs"].append(_file("99", "/Docs/report.pdf"))
        self._run(self._job())

        self.assertEqual(self._node("report-final.pdf").uuid, report.uuid)
        self.assertEqual(self.provider.last_source.opened, ["/Docs/report.pdf"])
        self.assertEqual(len(self._nodes("report.pdf")), 1)

    def test_an_entry_without_an_id_at_a_path_an_id_took_over_is_new(self):
        """The server gave no file id for this one, so its id is its path: the
        row recorded under that path no longer speaks for it."""
        self._run(self._job())
        report = self._node("report.pdf")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")
        self.provider.tree["/Docs"].append(
            _file("/Docs/report.pdf", "/Docs/report.pdf", etag="other")
        )
        self.provider.contents = {"/Docs/report.pdf": b"another file"}
        self._run(self._job())

        self.assertEqual(self._node("report-final.pdf").uuid, report.uuid)
        self.assertEqual(self._content(report), b"content of report.pdf")
        self.assertEqual(self._content(self._node("report.pdf")), b"another file")

    def test_favorites_and_tags_still_land_on_the_imported_files(self):
        self.provider.favorites = ["12", "10"]
        self.provider.tags = [("1", "Work", ["11"])]
        self._run(self._job())

        self.assertEqual(
            set(
                FileFavorite.objects.filter(owner=self.user).values_list(
                    "file__name", flat=True
                )
            ),
            {"report.pdf", "Docs"},
        )
        self.assertEqual(
            list(
                FileTag.objects.filter(file__owner=self.user).values_list(
                    "file__name", "tag__name"
                )
            ),
            [("readme.txt", "Work")],
        )


class FollowingRetriesTests(RemoteIdentityTestCase):
    """A move the import could not make is made on a later run."""

    def test_a_rename_refused_for_a_lock_is_made_on_the_next_run(self):
        self._run(self._job())
        report = self._node("report.pdf")
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report-final.pdf")

        with patch.object(tree, "rename", side_effect=LockConflict("locked")):
            self._run(self._job())
        self.assertEqual(self._node("report.pdf").uuid, report.uuid)

        self._run(self._job())
        self.assertEqual(self._node("report-final.pdf").uuid, report.uuid)

    def test_a_rename_refused_after_the_move_leaves_the_file_readable(self):
        """Moving and renaming are two steps: when the second fails, the file
        is where the first put it, its bytes with it, and the next run
        finishes the job."""
        self._run(self._job())
        report = self._node("report.pdf")
        root = self._node("Nextcloud import")
        self.provider.tree["/"].append(_file("12", "/final.pdf"))
        self.provider.tree["/Docs"] = [_folder("13", "/Docs/Archive")]

        with patch.object(tree, "rename", side_effect=OSError("disk")):
            self._run(self._job())
        report.refresh_from_db()
        self.assertEqual((report.parent_id, report.name), (root.uuid, "report.pdf"))
        self.assertEqual(self._content(report), b"content of report.pdf")

        self._run(self._job())
        self.assertEqual(self._node("final.pdf").uuid, report.uuid)
        self.assertEqual(self._content(report), b"content of report.pdf")

    def test_an_unexpected_error_after_the_move_leaves_the_file_readable(self):
        """An error nothing catches still does not take the move's row back
        while its bytes stay moved."""
        self._run(self._job())
        report = self._node("report.pdf")
        root = self._node("Nextcloud import")
        self.provider.tree["/"].append(_file("12", "/final.pdf"))
        self.provider.tree["/Docs"] = [_folder("13", "/Docs/Archive")]

        with (
            patch.object(tree, "rename", side_effect=DatabaseError("busy")),
            self.assertRaises(DatabaseError),
        ):
            self._run(self._job())

        report.refresh_from_db()
        self.assertEqual((report.parent_id, report.name), (root.uuid, "report.pdf"))
        self.assertEqual(self._content(report), b"content of report.pdf")
        # Halfway there, by the import's own hand: the next run finishes it.
        self._run(self._job())
        self.assertEqual(self._node("final.pdf").uuid, report.uuid)
        self.assertEqual(self._content(report), b"content of report.pdf")

    def test_a_move_stopped_halfway_is_finished_by_the_same_job(self):
        """The next slice of the job that stopped picks the move up, although
        the entry is already recorded done in that job."""
        self._run(self._job())
        report = self._node("report.pdf")
        self.provider.tree["/"].append(_file("12", "/final.pdf"))
        self.provider.tree["/Docs"] = [_folder("13", "/Docs/Archive")]
        job = self._job()

        with (
            patch.object(tree, "rename", side_effect=DatabaseError("busy")),
            self.assertRaises(DatabaseError),
        ):
            self._run(job)
        self._run(job)

        self.assertEqual(self._node("final.pdf").uuid, report.uuid)

    def test_a_step_whose_record_never_came_is_still_known_as_the_imports(self):
        """A worker that dies right after a step, before recording it: the
        place was announced before the step, so the next run still knows the
        node is where the import put it, and keeps following it."""
        self._run(self._job())
        report = self._node("report.pdf")
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final.pdf")
        real_rename = tree.rename

        def rename_then_die(*args, **kwargs):
            real_rename(*args, **kwargs)
            raise DatabaseError("worker lost")

        with (
            patch.object(tree, "rename", side_effect=rename_then_die),
            self.assertRaises(DatabaseError),
        ):
            self._run(self._job())
        self._run(self._job())
        self.assertEqual(self._node("final.pdf").uuid, report.uuid)

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final-v2.pdf")
        self._run(self._job())
        self.assertEqual(self._node("final-v2.pdf").uuid, report.uuid)

    def test_an_announced_step_survives_a_new_version_before_the_next_run(self):
        """The entry changed on the remote too before the run after the lost
        record: updating its content keeps what the step had announced."""
        self._run(self._job())
        report = self._node("report.pdf")
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final.pdf")
        real_rename = tree.rename

        def rename_then_die(*args, **kwargs):
            real_rename(*args, **kwargs)
            raise DatabaseError("worker lost")

        with (
            patch.object(tree, "rename", side_effect=rename_then_die),
            self.assertRaises(DatabaseError),
        ):
            self._run(self._job())
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final.pdf", etag="e2")
        self.provider.contents = {"/Docs/final.pdf": b"second version"}
        self._run(self._job())
        self.assertEqual(self._content(report), b"second version")

        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final-v2.pdf", etag="e2")
        self._run(self._job())
        self.assertEqual(self._node("final-v2.pdf").uuid, report.uuid)

    def test_a_user_move_to_where_a_followed_move_would_stop_halfway_is_kept(self):
        """Moved to the folder the remote moved it to, under its old name: the
        user's doing, not an interrupted move of the import's own."""
        self._run(self._job())
        report = self._node("report.pdf")
        root = self._node("Nextcloud import")
        tree.move(report, root, acting_user=self.user)
        self.provider.tree["/"].append(_file("12", "/final.pdf"))
        self.provider.tree["/Docs"] = [_folder("13", "/Docs/Archive")]

        self._run(self._job())

        report.refresh_from_db()
        self.assertEqual((report.parent_id, report.name), (root.uuid, "report.pdf"))
        self.assertEqual(self._nodes("final.pdf"), [])

    def test_a_rename_the_user_makes_during_a_download_is_kept(self):
        self._run(self._job())
        report = self._node("report.pdf")
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/final.pdf", etag="e2")
        real_update = files_importer.update_content

        def user_renames_meanwhile(*args, **kwargs):
            tree.rename(
                File.objects.get(pk=report.pk), "mine.pdf", acting_user=self.user
            )
            return real_update(*args, **kwargs)

        with patch.object(
            files_importer, "update_content", side_effect=user_renames_meanwhile
        ):
            self._run(self._job())

        self.assertEqual(self._node("mine.pdf").uuid, report.uuid)
        self.assertEqual(self._nodes("final.pdf"), [])


class QuotaOfANewVersionTests(RemoteIdentityTestCase):
    def test_a_new_version_counts_only_what_it_adds(self):
        self.provider.tree["/Docs"][0] = _file("12", "/Docs/report.pdf", size=1000)
        self.provider.contents = {"/Docs/report.pdf": b"x" * 1000}
        self._run(self._job())

        self.provider.tree["/Docs"][0] = _file(
            "12", "/Docs/report.pdf", etag="e2", size=1010
        )
        self.provider.contents = {"/Docs/report.pdf": b"y" * 1010}
        used = quota.personal_usage(self.user)
        with override_settings(STORAGE_QUOTA_BYTES=used + 100):
            job = self._job()
            self._run(job)

        self.assertEqual(job.stats["files"].get("updated"), 1, job.stats)
        self.assertEqual(self._content(self._node("report.pdf")), b"y" * 1010)


class MetadataByPathTests(RemoteIdentityTestCase):
    def test_a_favorite_read_by_path_lands_on_a_file_recorded_by_id(self):
        """A metadata answer missing the file id names the entry by path."""
        self.provider.favorites = ["/Docs/report.pdf"]
        self._run(self._job())

        self.assertEqual(
            list(
                FileFavorite.objects.filter(owner=self.user).values_list(
                    "file__name", flat=True
                )
            ),
            ["report.pdf"],
        )
