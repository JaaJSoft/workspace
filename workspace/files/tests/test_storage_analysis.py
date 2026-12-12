"""Storage analysis: service figures, API endpoints, UI partial and the action."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone
from django.utils.html import escapejs
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.actions import ActionRegistry
from workspace.files.models import File, FileOperation, FileShare
from workspace.files.queries import FilePermission
from workspace.files.services.jpeg_xl import MAX_JXL_SIZE
from workspace.files.services.storage_analysis import (
    CATEGORY_SLICES,
    DUPLICATE_COPIES_LIMIT,
    DUPLICATE_GROUPS_LIMIT,
    EXTRA_COPIES,
    OPTIMIZABLE,
    StorageScope,
    analyze_storage,
    category_breakdown,
    cleanup_files,
    cleanup_summary,
    duplicate_groups,
    subfolder_breakdown,
)
from workspace.files.tasks import run_file_operation

User = get_user_model()


def _folder(owner, name, parent=None, group=None):
    return File.objects.create(
        owner=owner,
        name=name,
        node_type=File.NodeType.FOLDER,
        parent=parent,
        group=group,
    )


def _file(
    owner,
    name,
    parent=None,
    *,
    size,
    category="document",
    hash="",
    group=None,
    type="",
    content="",
):
    return File.objects.create(
        owner=owner,
        name=name,
        node_type=File.NodeType.FILE,
        parent=parent,
        size=size,
        category=category,
        content_hash=hash,
        group=group,
        type=type,
        content=content,
    )


def _jpeg(owner, name, parent=None, *, size, hash="jpeg"):
    return _file(
        owner,
        name,
        parent,
        size=size,
        category="image",
        hash=hash,
        type="jpeg",
        content=f"blobs/{name}",
    )


class _TreeMixin:
    """A small personal tree with a sibling user whose files must never leak.

    alice/
      photos/          (folder)
        a.jpg 300 image  hash=h1
        b.jpg 300 image  hash=h1   <- duplicate of a.jpg
        raw/           (folder)
          c.mov 1000 video
      docs/            (folder)
        d.pdf 100 document
      e.txt 50 text (loose at root)
      trashed.zip 700 archive (deleted)
    """

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        self.photos = _folder(self.alice, "photos")
        self.raw = _folder(self.alice, "raw", parent=self.photos)
        self.docs = _folder(self.alice, "docs")
        self.a = _file(
            self.alice, "a.jpg", self.photos, size=300, category="image", hash="h1"
        )
        self.b = _file(
            self.alice, "b.jpg", self.photos, size=300, category="image", hash="h1"
        )
        self.c = _file(self.alice, "c.mov", self.raw, size=1000, category="video")
        self.d = _file(self.alice, "d.pdf", self.docs, size=100, category="document")
        self.e = _file(self.alice, "e.txt", None, size=50, category="text")
        self.trashed = _file(
            self.alice, "trashed.zip", None, size=700, category="archive"
        )
        self.trashed.deleted_at = timezone.now()
        self.trashed.save(update_fields=["deleted_at"])
        # Bob has a same-named tree: path prefixes collide, owner must split them.
        bob_photos = _folder(self.bob, "photos")
        _file(self.bob, "z.jpg", bob_photos, size=99999, category="image", hash="h1")


class AnalyzeStorageServiceTests(_TreeMixin, TestCase):
    def test_root_totals_exclude_trash_and_other_users(self):
        result = analyze_storage(self.alice)
        self.assertEqual(result["total_size"], 1750)
        self.assertEqual(result["file_count"], 5)
        self.assertEqual(result["folder_count"], 3)
        self.assertTrue(result["is_root"])
        self.assertEqual(result["trash"], {"size": 700, "count": 1})
        self.assertIsNotNone(result["quota"])

    def test_categories_sum_to_total_with_percentages(self):
        cats = analyze_storage(self.alice)["categories"]
        self.assertEqual(
            [c["key"] for c in cats], ["video", "image", "document", "text"]
        )
        self.assertEqual(sum(c["size"] for c in cats), 1750)
        self.assertEqual(cats[0]["percent"], round(100 * 1000 / 1750, 1))
        self.assertEqual(cats[1]["count"], 2)

    def test_categories_past_the_slice_limit_fold_into_other(self):
        for i, key in enumerate(
            ["audio", "archive", "code", "font", "executable", "application"]
        ):
            _file(self.alice, f"x{i}", None, size=10 - i, category=key)
        _file(self.alice, "mystery", None, size=1, category="unknown")
        cats = category_breakdown(StorageScope(self.alice, None))
        self.assertEqual(len(cats), CATEGORY_SLICES + 1)
        other = cats[-1]
        self.assertEqual(other["key"], "other")
        # code(8) + font(7) + executable(6) + application(5) + unknown(1).
        self.assertEqual((other["size"], other["count"]), (27, 5))
        # Only the last "other" slice may be a merge; the rest are the largest categories.
        self.assertNotIn("other", [c["key"] for c in cats[:-1]])

    def test_subfolders_are_recursive_and_include_loose_files(self):
        entries = subfolder_breakdown(StorageScope(self.alice, None))
        by_name = {e["name"]: e for e in entries}
        self.assertEqual(by_name["photos"]["size"], 1600)  # 300+300+1000
        self.assertEqual(by_name["photos"]["count"], 3)
        self.assertEqual(by_name["docs"]["size"], 100)
        loose = by_name["Files in this folder"]
        self.assertIsNone(loose["uuid"])
        self.assertEqual((loose["size"], loose["count"]), (50, 1))
        self.assertEqual(
            [e["name"] for e in entries], ["photos", "docs", "Files in this folder"]
        )
        self.assertEqual(entries[0]["percent"], round(100 * 1600 / 1750, 1))
        self.assertAlmostEqual(sum(e["percent"] for e in entries), 100.0, delta=0.2)

    def test_folder_scope_only_counts_its_subtree(self):
        result = analyze_storage(self.alice, self.photos)
        self.assertFalse(result["is_root"])
        self.assertIsNone(result["trash"])
        self.assertIsNone(result["quota"])
        self.assertEqual(result["total_size"], 1600)
        self.assertEqual(result["folder"]["uuid"], str(self.photos.uuid))
        self.assertEqual(
            [e["name"] for e in result["subfolders"]], ["raw", "Files in this folder"]
        )
        self.assertEqual(result["subfolders"][0]["size"], 1000)

    def test_subfolder_sizes_follow_the_tree_owner_not_the_viewer(self):
        # The service does not check access; whoever asks, the subtree is
        # alice's, so the per-folder rows must add up to her total.
        result = analyze_storage(self.bob, self.photos)
        self.assertEqual(result["total_size"], 1600)
        self.assertEqual(sum(e["size"] for e in result["subfolders"]), 1600)

    def test_largest_files_order_and_category_filter(self):
        result = analyze_storage(self.alice)
        self.assertEqual(
            [f["name"] for f in result["largest_files"]][:3],
            ["c.mov", "a.jpg", "b.jpg"],
        )
        self.assertEqual(result["largest_files"][0]["parent"], str(self.raw.uuid))
        filtered = analyze_storage(self.alice, category="image")
        self.assertEqual(
            {f["name"] for f in filtered["largest_files"]}, {"a.jpg", "b.jpg"}
        )
        self.assertEqual(filtered["largest_files_category"], "image")

    def test_duplicates_are_scoped_and_ranked_by_wasted_bytes(self):
        # Three 200-byte copies waste 400 bytes: more than the two 300-byte
        # jpgs (300), even though the jpgs weigh more in total.
        _file(self.alice, "f1", self.docs, size=200, category="text", hash="h2")
        _file(self.alice, "f2", self.docs, size=200, category="text", hash="h2")
        _file(self.alice, "f3", self.docs, size=200, category="text", hash="h2")
        _file(self.alice, "nohash1", None, size=5)
        _file(self.alice, "nohash2", None, size=5)
        groups = duplicate_groups(StorageScope(self.alice, None))
        self.assertEqual([g["content_hash"] for g in groups], ["h2", "h1"])
        h2, h1 = groups
        self.assertEqual((h2["copies"], h2["size"], h2["wasted"]), (3, 200, 400))
        self.assertEqual((h1["copies"], h1["size"], h1["wasted"]), (2, 300, 300))
        # Bob's z.jpg shares h1 but is not in alice's scope.
        self.assertEqual({f["name"] for f in h1["files"]}, {"a.jpg", "b.jpg"})
        # Empty hashes never form a group.
        self.assertNotIn("", [g["content_hash"] for g in groups])
        # Scoped to docs, only h2 remains.
        self.assertEqual(
            [
                g["content_hash"]
                for g in duplicate_groups(StorageScope(self.alice, self.docs))
            ],
            ["h2"],
        )

    def test_same_hash_different_size_is_not_a_duplicate(self):
        # A hash collision (or a stale hash on a rewritten blob) must not
        # pair two files of different sizes.
        _file(self.alice, "odd.jpg", self.docs, size=301, category="image", hash="h1")
        groups = duplicate_groups(StorageScope(self.alice, None))
        (h1,) = [g for g in groups if g["content_hash"] == "h1"]
        self.assertEqual(h1["copies"], 2)
        self.assertEqual({f["name"] for f in h1["files"]}, {"a.jpg", "b.jpg"})

    def test_duplicate_copies_are_capped_per_group_and_the_rest_counted(self):
        for i in range(DUPLICATE_COPIES_LIMIT + 3):
            _file(
                self.alice, f"c{i:02d}", self.docs, size=10, category="text", hash="h3"
            )
        (group,) = [
            g
            for g in duplicate_groups(StorageScope(self.alice, self.docs))
            if g["content_hash"] == "h3"
        ]
        self.assertEqual(group["copies"], DUPLICATE_COPIES_LIMIT + 3)
        self.assertEqual(len(group["files"]), DUPLICATE_COPIES_LIMIT)
        self.assertEqual(group["omitted"], 3)
        self.assertEqual(group["files"][0]["name"], "c00")

    def test_duplicates_truncated_flag(self):
        for i in range(DUPLICATE_GROUPS_LIMIT):
            _file(self.alice, f"p{i}", self.docs, size=10, hash=f"dup{i}")
            _file(self.alice, f"q{i}", self.docs, size=10, hash=f"dup{i}")
        result = analyze_storage(self.alice, self.docs)
        self.assertEqual(len(result["duplicates"]), DUPLICATE_GROUPS_LIMIT)
        self.assertTrue(result["duplicates_truncated"])
        self.assertFalse(
            analyze_storage(self.alice, self.photos)["duplicates_truncated"]
        )

    def test_query_narrows_largest_files_to_matching_paths(self):
        # Matches the path (folder names included), case-insensitively.
        result = analyze_storage(self.alice, query="PHOTOS/")
        self.assertEqual(
            [f["name"] for f in result["largest_files"]], ["c.mov", "a.jpg", "b.jpg"]
        )
        self.assertTrue(all(f["matches"] for f in result["largest_files"]))
        self.assertEqual(result["query"], "PHOTOS/")
        # Category and query compose.
        both = analyze_storage(self.alice, category="image", query="b.jpg")
        self.assertEqual([f["name"] for f in both["largest_files"]], ["b.jpg"])
        # Totals, categories and sub-folders describe the whole subtree.
        self.assertEqual(both["total_size"], 1750)
        self.assertEqual(len(both["subfolders"]), 3)

    def test_query_keeps_duplicate_groups_with_a_matching_copy_but_lists_every_copy(
        self,
    ):
        _file(self.alice, "f1", self.docs, size=20, category="text", hash="h2")
        _file(self.alice, "f2", self.docs, size=20, category="text", hash="h2")
        groups = duplicate_groups(StorageScope(self.alice, None), query="a.jpg")
        self.assertEqual([g["content_hash"] for g in groups], ["h1"])
        files = {f["name"]: f["matches"] for f in groups[0]["files"]}
        self.assertEqual(files, {"a.jpg": True, "b.jpg": False})
        self.assertEqual(
            duplicate_groups(StorageScope(self.alice, None), query="zzz"), []
        )

    def test_query_ignores_accents_on_largest_files(self):
        _file(self.alice, "Résumé.pdf", self.docs, size=10, category="document")
        result = analyze_storage(self.alice, query="docs/resume")
        [entry] = result["largest_files"]
        self.assertEqual(entry["name"], "Résumé.pdf")
        self.assertTrue(entry["matches"])

    def test_query_ignores_accents_on_duplicate_groups(self):
        _file(self.alice, "Résumé.pdf", self.docs, size=20, category="text", hash="h2")
        _file(self.alice, "copy.pdf", self.docs, size=20, category="text", hash="h2")
        [group] = duplicate_groups(StorageScope(self.alice, None), query="RESUME")
        self.assertEqual(group["content_hash"], "h2")
        files = {f["name"]: f["matches"] for f in group["files"]}
        self.assertEqual(files, {"Résumé.pdf": True, "copy.pdf": False})

    def test_query_is_trimmed_and_capped(self):
        result = analyze_storage(self.alice, query="   ")
        self.assertIsNone(result["query"])
        long = "x" * 500
        self.assertEqual(len(analyze_storage(self.alice, query=long)["query"]), 100)

    def test_group_root_reports_the_group_trash(self):
        group = Group.objects.create(name="team")
        self.alice.groups.add(group)
        root = _folder(self.alice, "team", group=group)
        sub = _folder(self.bob, "shared", parent=root, group=group)
        _file(self.bob, "g1", sub, size=400, category="image", group=group)
        gone = _file(self.alice, "g2", root, size=250, category="image", group=group)
        gone.deleted_at = timezone.now()
        gone.save(update_fields=["deleted_at"])
        result = analyze_storage(self.alice, root)
        self.assertTrue(result["is_root"])
        self.assertEqual(result["total_size"], 400)
        self.assertEqual(result["trash"], {"size": 250, "count": 1})
        self.assertIsNone(result["quota"])
        self.assertEqual(result["subfolders"][0]["name"], "shared")
        self.assertEqual(result["subfolders"][0]["size"], 400)

    def test_personal_trash_leaves_out_trashed_group_files_the_user_made(self):
        group = Group.objects.create(name="team")
        self.alice.groups.add(group)
        root = _folder(self.alice, "team", group=group)
        gone = _file(self.alice, "g2", root, size=250, category="image", group=group)
        gone.deleted_at = timezone.now()
        gone.save(update_fields=["deleted_at"])

        result = analyze_storage(self.alice)

        self.assertEqual(result["trash"], {"size": 700, "count": 1})


class StorageApiTests(_TreeMixin, APITestCase):
    def test_root_endpoint(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.get("/api/v1/files/storage")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["total_size"], 1750)
        self.assertEqual(resp.data["trash"]["count"], 1)

    def test_folder_endpoint_and_category_filter(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.get(
            f"/api/v1/files/{self.photos.uuid}/storage?category=image"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["total_size"], 1600)
        self.assertEqual(
            {f["name"] for f in resp.data["largest_files"]}, {"a.jpg", "b.jpg"}
        )

    def test_query_param(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.get("/api/v1/files/storage?q=photos")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["query"], "photos")
        self.assertEqual(
            {f["name"] for f in resp.data["largest_files"]}, {"a.jpg", "b.jpg", "c.mov"}
        )
        too_long = self.client.get("/api/v1/files/storage?q=" + "x" * 101)
        self.assertEqual(too_long.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unknown_category_is_a_400(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.get("/api/v1/files/storage?category=nope")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_file_uuid_is_a_400(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.get(f"/api/v1/files/{self.a.uuid}/storage")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_malformed_uuid_is_a_404(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.get("/api/v1/files/not-a-uuid/storage")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_other_users_folder_is_a_404(self):
        self.client.force_authenticate(self.bob)
        resp = self.client.get(f"/api/v1/files/{self.photos.uuid}/storage")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_anonymous_is_rejected(self):
        resp = self.client.get("/api/v1/files/storage")
        self.assertIn(resp.status_code, (401, 403))


ALPINE = {"headers": {"X-Alpine-Request": "true"}}


class StorageUiViewTests(_TreeMixin, TestCase):
    def test_opened_on_its_own_it_leads_to_the_page_showing_the_dialog(self):
        self.client.force_login(self.alice)
        self.assertRedirects(
            self.client.get("/files/storage"),
            "/files?storage=root",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.get(f"/files/storage/{self.photos.uuid}?category=video&q=c"),
            f"/files?storage={self.photos.uuid}&storage_category=video&storage_q=c",
            fetch_redirect_response=False,
        )

    def test_root_partial_renders_every_section(self):
        self.client.force_login(self.alice)
        resp = self.client.get("/files/storage", **ALPINE)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('id="storage-analysis"', html)
        self.assertIn("Empty trash", html)
        self.assertIn(f"/files/storage/{self.photos.uuid}", html)
        self.assertIn("?category=video", html)
        self.assertIn("c.mov", html)

    def test_root_partial_offers_the_cleanups(self):
        self.client.force_login(self.alice)
        html = self.client.get("/files/storage", **ALPINE).content.decode()
        self.assertIn("Free up space", html)
        self.assertIn("emptyTrash()", html)
        self.assertIn("trashExtraCopies()", html)
        self.assertIn('id="storage-cleanup-data"', html)
        self.assertIn(f"toggle('{escapejs(str(self.c.uuid))}', 1000)", html)
        self.assertIn(f"keepCopy('h1', '{escapejs(str(self.b.uuid))}')", html)

    def test_a_viewer_who_cannot_edit_is_offered_no_cleanup(self):
        FileShare.objects.create(
            file=self.photos,
            shared_with=self.bob,
            shared_by=self.alice,
            permission="ro",
        )
        self.client.force_login(self.bob)
        html = self.client.get(
            f"/files/storage/{self.photos.uuid}", **ALPINE
        ).content.decode()
        self.assertIn("a.jpg", html)
        self.assertNotIn("Free up space", html)
        self.assertNotIn("toggle(", html)
        self.assertNotIn("trashGroupCopies(", html)
        self.assertNotIn("keepCopy(", html)

    def test_query_highlights_matches_and_travels_with_the_links(self):
        self.client.force_login(self.alice)
        html = self.client.get("/files/storage?q=photos", **ALPINE).content.decode()
        self.assertIn("<mark", html)
        self.assertIn('data-query="photos"', html)
        # Drill-down and category links keep the search.
        self.assertIn(f'href="/files/storage/{self.photos.uuid}?q=photos"', html)
        self.assertIn("?category=video&amp;q=photos", html)
        # The largest-files list is narrowed, the sub-folder rows are not.
        self.assertNotIn("d.pdf", html)
        self.assertIn("docs", html)
        # Markup in the search string is escaped, never rendered.
        evil = self.client.get(
            "/files/storage?q=%3Cscript%3E", **ALPINE
        ).content.decode()
        self.assertNotIn("<script>", evil)

    def test_other_category_is_not_a_link(self):
        for i, key in enumerate(["audio", "archive", "code", "font", "executable"]):
            _file(self.alice, f"x{i}", None, size=10 - i, category=key)
        self.client.force_login(self.alice)
        html = self.client.get("/files/storage", **ALPINE).content.decode()
        self.assertIn("Other", html)
        self.assertNotIn("?category=other", html)

    def test_folder_partial_links_back_to_the_parent(self):
        self.client.force_login(self.alice)
        resp = self.client.get(f"/files/storage/{self.raw.uuid}", **ALPINE)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn(f'href="/files/storage/{self.photos.uuid}"', html)
        self.assertNotIn("Empty trash", html)

    def test_folder_of_another_user_is_a_404(self):
        self.client.force_login(self.bob)
        self.assertEqual(
            self.client.get(f"/files/storage/{self.photos.uuid}").status_code, 404
        )

    def test_unknown_category_is_a_404(self):
        self.client.force_login(self.alice)
        self.assertEqual(
            self.client.get("/files/storage?category=nope").status_code, 404
        )


class AnalyzeStorageActionTests(_TreeMixin, TestCase):
    def test_available_on_live_folders_only(self):
        self.assertTrue(
            ActionRegistry.is_action_available(
                "analyze_storage",
                self.alice,
                self.photos,
                permission=FilePermission.MANAGE,
            )
        )
        self.assertFalse(
            ActionRegistry.is_action_available(
                "analyze_storage", self.alice, self.a, permission=FilePermission.MANAGE
            )
        )
        self.assertFalse(
            ActionRegistry.is_action_available(
                "analyze_storage", self.bob, self.photos, permission=None
            )
        )
        self.photos.deleted_at = timezone.now()
        self.assertFalse(
            ActionRegistry.is_action_available(
                "analyze_storage",
                self.alice,
                self.photos,
                permission=FilePermission.MANAGE,
            )
        )


class SharedFolderPathTests(APITestCase):
    """A share recipient analysing a shared folder reads names, not the owner's
    folders above it - in the figures, the search and the duplicate list."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        private = _folder(self.alice, "MedicalPrivate")
        self.shared = _folder(self.alice, "Shared", parent=private)
        sub = _folder(self.alice, "sub", parent=self.shared)
        _file(self.alice, "big.bin", self.shared, size=500, hash="h1")
        _file(self.alice, "deep.txt", sub, size=500, hash="h1")

    def _share(self, permission):
        FileShare.objects.update_or_create(
            file=self.shared,
            shared_with=self.bob,
            defaults={"shared_by": self.alice, "permission": permission},
        )

    def test_recipient_api_reads_names_only(self):
        for permission in ("ro", "rw"):
            with self.subTest(permission=permission):
                self._share(permission)
                self.client.force_authenticate(self.bob)

                data = self.client.get(
                    f"/api/v1/files/{self.shared.uuid}/storage"
                ).json()

                self.assertEqual(data["folder"]["path"], "Shared")
                self.assertIsNone(data["folder"]["parent"])
                self.assertEqual(
                    [f["path"] for f in data["largest_files"]],
                    ["big.bin", "deep.txt"],
                )
                self.assertEqual(
                    sorted(f["path"] for f in data["duplicates"][0]["files"]),
                    ["big.bin", "deep.txt"],
                )
                self.assertNotIn("MedicalPrivate", str(data))

    def test_recipient_search_does_not_match_the_owners_folders(self):
        self._share("ro")
        self.client.force_authenticate(self.bob)
        url = f"/api/v1/files/{self.shared.uuid}/storage"

        probe = self.client.get(url, {"q": "MedicalPrivate"}).json()
        self.assertEqual(probe["largest_files"], [])
        self.assertEqual(probe["duplicates"], [])

        found = self.client.get(url, {"q": "deep"}).json()
        self.assertEqual([f["name"] for f in found["largest_files"]], ["deep.txt"])
        self.assertTrue(found["largest_files"][0]["matches"])

    def test_recipient_partial_shows_no_owner_path(self):
        self._share("ro")
        self.client.force_login(self.bob)

        resp = self.client.get(f"/files/storage/{self.shared.uuid}", **ALPINE)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "deep.txt")
        self.assertNotContains(resp, "MedicalPrivate")

    def test_owner_reads_the_full_paths(self):
        self.client.force_authenticate(self.alice)

        data = self.client.get(f"/api/v1/files/{self.shared.uuid}/storage").json()

        self.assertEqual(data["folder"]["path"], "MedicalPrivate/Shared")
        self.assertIn(
            "MedicalPrivate/Shared/sub/deep.txt",
            [f["path"] for f in data["largest_files"]],
        )
        probe = self.client.get(
            f"/api/v1/files/{self.shared.uuid}/storage", {"q": "MedicalPrivate"}
        ).json()
        self.assertEqual(len(probe["largest_files"]), 2)


class StorageCleanupTests(_TreeMixin, TestCase):
    """The files the one-click cleanups act on, and what they would reclaim."""

    def _names(self, files):
        return [f.name for f in files]

    def test_extra_copies_keep_the_oldest_copy_of_each_group(self):
        _file(self.alice, "f1", self.docs, size=200, hash="h2")
        _file(self.alice, "f2", self.docs, size=200, hash="h2")
        _file(self.alice, "f0", self.docs, size=200, hash="h2")

        extra = cleanup_files(StorageScope(self.alice, None), EXTRA_COPIES)

        # a.jpg and f1 are the oldest of their groups; bob's copy never shows.
        self.assertEqual(self._names(extra), ["f0", "f2", "b.jpg"])

    def test_keep_names_the_copy_kept_in_place_of_the_oldest(self):
        extra = cleanup_files(
            StorageScope(self.alice, None), EXTRA_COPIES, keep=[self.b.pk]
        )

        self.assertEqual(self._names(extra), ["a.jpg"])

    def test_content_hash_narrows_to_one_group(self):
        _file(self.alice, "f1", self.docs, size=200, hash="h2")
        _file(self.alice, "f2", self.docs, size=200, hash="h2")

        extra = cleanup_files(
            StorageScope(self.alice, None), EXTRA_COPIES, content_hash="h2"
        )

        self.assertEqual(self._names(extra), ["f2"])

    def test_a_folder_scope_only_cleans_its_subtree(self):
        _file(self.alice, "f1", self.docs, size=200, hash="h2")
        _file(self.alice, "f2", self.docs, size=200, hash="h2")

        extra = cleanup_files(StorageScope(self.alice, self.docs), EXTRA_COPIES)

        self.assertEqual(self._names(extra), ["f2"])

    def test_optimizable_files_are_those_a_conversion_takes(self):
        big = _jpeg(self.alice, "big.jpg", self.photos, size=600)
        _jpeg(self.alice, "unhashed.jpg", self.photos, size=600, hash="")
        _jpeg(self.alice, "huge.jpg", self.photos, size=MAX_JXL_SIZE + 1)
        _file(self.alice, "nocontent.jpg", self.photos, size=600, hash="x", type="jpeg")
        _file(self.alice, "pic.png", self.photos, size=600, hash="y", type="png")

        optimizable = cleanup_files(StorageScope(self.alice, None), OPTIMIZABLE)

        self.assertEqual(list(optimizable), [big])

    def test_summary_counts_what_each_cleanup_reclaims(self):
        _file(self.alice, "f1", self.docs, size=200, hash="h2")
        _file(self.alice, "f2", self.docs, size=200, hash="h2")
        _file(self.alice, "f3", self.docs, size=200, hash="h2")
        _jpeg(self.alice, "big.jpg", self.photos, size=600)
        _jpeg(self.bob, "theirs.jpg", None, size=600)

        summary = cleanup_summary(StorageScope(self.alice, None))

        self.assertEqual(
            summary[EXTRA_COPIES], {"groups": 2, "count": 3, "size": 300 + 400}
        )
        self.assertEqual(summary[OPTIMIZABLE], {"count": 1, "size": 600, "saving": 100})

    def test_summary_of_a_scope_without_duplicates_is_empty(self):
        summary = cleanup_summary(StorageScope(self.alice, self.docs))

        self.assertEqual(summary[EXTRA_COPIES], {"groups": 0, "count": 0, "size": 0})

    def test_the_kept_copy_is_flagged_and_always_listed(self):
        oldest = _file(self.alice, "z-oldest", self.docs, size=10, hash="h3")
        for i in range(DUPLICATE_COPIES_LIMIT + 2):
            _file(self.alice, f"c{i:02d}", self.docs, size=10, hash="h3")

        (group,) = [
            g
            for g in duplicate_groups(StorageScope(self.alice, self.docs))
            if g["content_hash"] == "h3"
        ]

        kept = [f["uuid"] for f in group["files"] if f["is_kept"]]
        self.assertEqual(kept, [str(oldest.uuid)])
        # Listed in path order, the kept copy last here.
        self.assertEqual(group["files"][-1]["name"], "z-oldest")

    def test_only_a_viewer_who_may_edit_can_clean(self):
        FileShare.objects.create(
            file=self.photos,
            shared_with=self.bob,
            shared_by=self.alice,
            permission="ro",
        )

        self.assertTrue(analyze_storage(self.alice, None)["can_clean"])
        self.assertTrue(analyze_storage(self.alice, self.photos)["can_clean"])
        self.assertFalse(analyze_storage(self.bob, self.photos)["can_clean"])


class StorageCleanupOperationTests(_TreeMixin, APITestCase):
    """POST /api/v1/files/operations with `storage`: the server reads the
    files of a cleanup when the request is served."""

    URL = "/api/v1/files/operations"

    def setUp(self):
        super().setUp()
        queued = patch.object(run_file_operation, "delay")
        queued.start()
        self.addCleanup(queued.stop)
        self.client.force_authenticate(self.alice)

    def post(self, kind="trash", **storage):
        return self.client.post(
            self.URL, {"kind": kind, "storage": storage}, format="json"
        )

    def items(self, response):
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED, response.data)
        operation = FileOperation.objects.get(pk=response.data["uuid"])
        return [item["uuid"] for item in operation.items]

    def test_extra_copies_of_the_personal_files(self):
        _file(self.alice, "f1", self.docs, size=200, hash="h2")
        f2 = _file(self.alice, "f2", self.docs, size=200, hash="h2")

        response = self.post(kind="trash", type=EXTRA_COPIES)

        # In path order: docs/ before photos/.
        self.assertEqual(self.items(response), [str(f2.pk), str(self.b.pk)])

    def test_extra_copies_of_one_group_in_a_folder_keeping_another_copy(self):
        response = self.post(
            kind="trash",
            type=EXTRA_COPIES,
            folder=str(self.photos.pk),
            keep=[str(self.b.pk)],
            content_hash="h1",
        )

        self.assertEqual(self.items(response), [str(self.a.pk)])

    def test_optimizable_files(self):
        big = _jpeg(self.alice, "big.jpg", self.photos, size=600)

        response = self.post(kind="optimize", type=OPTIMIZABLE)

        self.assertEqual(self.items(response), [str(big.pk)])

    def test_a_folder_out_of_reach_answers_like_one_that_does_not_exist(self):
        theirs = _folder(self.bob, "secret")

        hidden = self.post(kind="trash", type=EXTRA_COPIES, folder=str(theirs.pk))
        absent = self.post(kind="trash", type=EXTRA_COPIES, folder=str(uuid.uuid4()))

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_keep_and_content_hash_only_go_with_extra_copies(self):
        response = self.post(
            kind="optimize", type=OPTIMIZABLE, keep=[str(self.a.pk)], content_hash="h1"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(set(response.data["storage"]), {"keep", "content_hash"})

    def test_a_cleanup_is_one_way_of_naming_the_items(self):
        response = self.client.post(
            self.URL,
            {
                "kind": "trash",
                "items": [{"uuid": str(self.a.pk)}],
                "storage": {"type": EXTRA_COPIES},
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("storage", response.data)

    def test_a_cleanup_cannot_be_restored_or_purged(self):
        for kind in ("restore", "purge"):
            with self.subTest(kind=kind):
                response = self.post(kind=kind, type=EXTRA_COPIES)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("storage", response.data)
