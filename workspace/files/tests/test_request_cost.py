"""A request about nodes it names does not read everything its caller can open.

``reachable_files`` lists a user's whole library before anything narrows it:
right for a list that crosses their trees, a cost linear in the library
anywhere else. It is the one caller of ``accessible_file_ids`` in a request.
"""

import uuid
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare
from workspace.files.queries import (
    accessible_file_ids,
    reachable_among,
    reachable_files,
    reachable_hits,
    shared_files_qs,
    tree_folders,
    user_files_qs,
)
from workspace.files.search import search_files
from workspace.files.services import trash, tree
from workspace.files.services.search_index import index_file
from workspace.files.services.sharing import share_file
from workspace.files.webdav.namespace import shared_file, shared_listing

from .plans import instance_walks

User = get_user_model()
QUERIES = "workspace.files.queries"


class NarrowRequestsTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.team = Group.objects.create(name="Team")
        self.alice.groups.add(self.team)
        self.docs = tree.create_folder(self.alice, "Docs")
        self.sub = tree.create_folder(self.alice, "Sub", parent=self.docs)
        self.note = tree.create_file(
            self.alice,
            "note.txt",
            parent=self.docs,
            content=ContentFile(b"first", name="note.txt"),
            mime_type="text/plain",
        )
        self.team_root = tree.create_folder(self.alice, "Team", group=self.team)
        self.client.force_authenticate(self.alice)

    def assertReadsNoLibrary(self, send, expected_status=200):
        with patch(
            f"{QUERIES}.accessible_file_ids", wraps=accessible_file_ids
        ) as listed:
            response = send()
        self.assertEqual(response.status_code, expected_status)
        if getattr(response, "streaming", False):
            # Read to its end: closed by hand, it would close the test's connection.
            response.getvalue()
        listed.assert_not_called()
        return response

    def test_a_list_across_the_trees_does_read_it(self):
        # Without this, a patch gone stale would pass every test below.
        with patch(
            f"{QUERIES}.accessible_file_ids", wraps=accessible_file_ids
        ) as listed:
            response = self.client.get("/api/v1/files")

        self.assertEqual(response.status_code, 200)
        listed.assert_called()

    def test_reading_one_node(self):
        self.assertReadsNoLibrary(
            lambda: self.client.get(f"/api/v1/files/{self.note.uuid}")
        )

    def test_updating_one_node(self):
        self.assertReadsNoLibrary(
            lambda: self.client.patch(
                f"/api/v1/files/{self.sub.uuid}", {"color": "text-info"}, format="json"
            )
        )

    def test_creating_a_node_in_a_folder(self):
        self.assertReadsNoLibrary(
            lambda: self.client.post(
                "/api/v1/files",
                {"name": "New", "node_type": "folder", "parent": str(self.docs.uuid)},
                format="json",
            ),
            201,
        )

    def test_replacing_the_content_of_a_file(self):
        self.assertReadsNoLibrary(
            lambda: self.client.put(
                f"/api/v1/files/{self.note.uuid}/content",
                data=b"second",
                content_type="text/plain",
            )
        )

    def test_marking_one_node(self):
        self.assertReadsNoLibrary(
            lambda: self.client.put(f"/api/v1/files/{self.note.uuid}/favorite"), 204
        )
        self.assertReadsNoLibrary(
            lambda: self.client.put(f"/api/v1/files/{self.docs.uuid}/pin"), 204
        )

    def test_a_batch(self):
        self.assertReadsNoLibrary(
            lambda: self.client.post(
                "/api/v1/files/batch",
                {
                    "action": "favorite",
                    "uuids": [str(self.note.uuid), str(self.docs.uuid)],
                },
                format="json",
            )
        )

    def test_the_duplicates_of_a_file_of_ones_own(self):
        self.assertReadsNoLibrary(
            lambda: self.client.get(f"/api/v1/files/{self.note.uuid}/duplicates")
        )

    def test_the_archive_of_a_selection(self):
        self.assertReadsNoLibrary(
            lambda: self.client.post(
                "/api/v1/files/download",
                {"uuids": [str(self.note.uuid)]},
                format="json",
            )
        )

    def test_listing_a_folder(self):
        response = self.assertReadsNoLibrary(
            lambda: self.client.get("/api/v1/files", {"parent": str(self.docs.uuid)})
        )
        self.assertEqual({row["name"] for row in response.json()}, {"Sub", "note.txt"})

    def test_listing_a_subtree(self):
        response = self.assertReadsNoLibrary(
            lambda: self.client.get("/api/v1/files", {"ancestor": str(self.docs.uuid)})
        )
        self.assertEqual({row["name"] for row in response.json()}, {"Sub", "note.txt"})

    def test_listing_one_space(self):
        mine = self.assertReadsNoLibrary(
            lambda: self.client.get(
                "/api/v1/files", {"scope": "mine", "parent": "none"}
            )
        )
        self.assertEqual([row["name"] for row in mine.json()], ["Docs"])
        groups = self.assertReadsNoLibrary(
            lambda: self.client.get("/api/v1/files", {"scope": "groups"})
        )
        self.assertEqual([row["name"] for row in groups.json()], ["Team"])


class ReachableHitsTests(TestCase):
    """Access asked of each match opens the nodes the lists do, no other."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.team = Group.objects.create(name="Team")
        self.left = Group.objects.create(name="Left")
        self.alice.groups.add(self.team)
        docs = tree.create_folder(self.alice, "Docs")
        self._file(self.alice, "mine.md", docs)
        trash.trash_subtree(self._file(self.alice, "trashed.md", docs))
        for group in (self.team, self.left):
            root = tree.create_folder(self.bob, group.name, group=group)
            self._file(self.bob, f"{group.name} bob.md", root)
            self._file(self.alice, f"{group.name} alice.md", root)
        private = tree.create_folder(self.bob, "Private")
        self._file(self.bob, "unshared.md", private)
        # Shared twice: listed once all the same.
        self._share(self._file(self.bob, "shared.md", private), target_user=self.alice)
        self._share(File.objects.get(name="shared.md"), target_group=self.team)
        binned = self._file(self.bob, "binned.md", private)
        self._share(binned, target_user=self.alice)
        trash.trash_subtree(binned)

    def _file(self, owner, name, parent):
        return tree.create_file(
            owner,
            name,
            parent=parent,
            content=ContentFile(b"x", name=name),
            mime_type="text/markdown",
        )

    def _share(self, file_obj, **target):
        share_file(
            file_obj,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
            **target,
        )

    @staticmethod
    def _names(files):
        return sorted(files.values_list("name", flat=True))

    def test_the_nodes_the_user_can_open(self):
        found = self._names(reachable_hits(self.alice))
        self.assertEqual(found, self._names(reachable_files(self.alice)))
        self.assertEqual(
            found,
            ["Docs", "Team", "Team alice.md", "Team bob.md", "mine.md", "shared.md"],
        )

    def test_their_personal_tree(self):
        found = self._names(reachable_hits(self.alice, mine=True))
        self.assertEqual(found, self._names(user_files_qs(self.alice)))
        self.assertEqual(found, ["Docs", "mine.md"])

    def test_narrowed_to_a_type(self):
        self.assertEqual(
            self._names(reachable_hits(self.alice, mime_type="text/markdown")),
            ["Team alice.md", "Team bob.md", "mine.md", "shared.md"],
        )

    def test_a_search_does_not_list_the_library(self):
        note = File.objects.get(name="mine.md")
        index_file(note)
        with patch(
            f"{QUERIES}.accessible_file_ids", wraps=accessible_file_ids
        ) as listed:
            hits = search_files("mine", self.alice, 10)

        self.assertEqual([hit.uuid for hit in hits], [str(note.pk)])
        listed.assert_not_called()


class NarrowListsStayWithinReachTests(APITestCase):
    """Starting a list from the folder it names must open no folder the
    caller cannot list: the shortcut answers like the full check."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.private = tree.create_folder(self.alice, "Private")
        self.secret = tree.create_file(
            self.alice,
            "secret.txt",
            parent=self.private,
            content=ContentFile(b"s", name="secret.txt"),
        )
        self.shared = tree.create_file(
            self.alice,
            "shared.txt",
            parent=self.private,
            content=ContentFile(b"x", name="shared.txt"),
        )
        FileShare.objects.create(
            file=self.shared, shared_by=self.alice, shared_with=self.bob
        )
        self.client.force_authenticate(self.bob)

    def test_someone_elses_folder_lists_nothing_by_parent(self):
        response = self.client.get("/api/v1/files", {"parent": str(self.private.uuid)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_someone_elses_folder_lists_nothing_by_ancestor(self):
        response = self.client.get(
            "/api/v1/files", {"ancestor": str(self.private.uuid)}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_the_shared_file_still_lists_among_the_roots(self):
        response = self.client.get("/api/v1/files", {"parent": "none"})

        self.assertEqual([row["name"] for row in response.json()], ["shared.txt"])

    def test_the_duplicates_of_a_shared_file_stop_at_what_was_shared(self):
        # Same bytes as the shared file, in a folder that was not shared.
        tree.create_file(
            self.alice,
            "copy.txt",
            parent=self.private,
            content=ContentFile(b"x", name="copy.txt"),
        )

        response = self.client.get(f"/api/v1/files/{self.shared.uuid}/duplicates")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])


@skipUnless(connection.vendor == "sqlite", "SQLite query plans")
class NamedRowsPlanTests(TestCase):
    """The nodes a request names are read by their keys, whatever the size of
    the list: never from the trash index, which holds every live file."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.docs = tree.create_folder(self.alice, "Docs")

    def _plans(self, helper, named):
        with CaptureQueriesContext(connection) as captured:
            helper(self.alice, named)
        plans = []
        with connection.cursor() as cursor:
            for query in captured.captured_queries:
                if "files_file" not in query["sql"].split(" WHERE ")[0]:
                    continue
                cursor.execute("EXPLAIN QUERY PLAN " + query["sql"])
                plans.append(" ".join(row[-1] for row in cursor.fetchall()))
        return plans

    def test_the_named_nodes_are_read_by_their_keys(self):
        for size in (3, 600):
            named = [self.docs.uuid, *(uuid.uuid4() for _ in range(size - 1))]
            for helper in (reachable_among, tree_folders):
                with self.subTest(helper=helper.__name__, size=size):
                    plans = self._plans(helper, named)

                    self.assertTrue(plans)
                    for plan in plans:
                        self.assertNotIn("deleted_at", plan)


@skipUnless(connection.vendor == "sqlite", "SQLite query plans")
class SharedFilesPlanTests(APITestCase):
    """What was shared with a user is read from the shares that reach them,
    each file by its key: never from the trash index, which holds every live
    file of every user."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        bob = User.objects.create_user(username="bob", password="pw")
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        for name, target in (
            ("direct.txt", {"target_user": self.alice}),
            ("team.txt", {"target_group": team}),
        ):
            shared = tree.create_file(
                bob, name, content=ContentFile(b"x", name=name), mime_type="text/plain"
            )
            share_file(
                shared,
                permission=FileShare.Permission.READ_ONLY,
                acting_user=bob,
                **target,
            )
        self.client.force_authenticate(self.alice)

    def test_testing_the_trash_on_the_files_walks_the_instance(self):
        # The control: what the queries below must not do, seen by the same check.
        reaching = FileShare.objects.reaching(self.alice).values("file_id")
        self.assertTrue(
            instance_walks(
                lambda: list(
                    File.objects.filter(pk__in=reaching, deleted_at__isnull=True)
                )
            )
        )

    def test_the_files_shared_with_the_user(self):
        self.assertEqual(instance_walks(lambda: len(shared_files_qs(self.alice))), [])

    def test_the_shared_scope_of_the_list(self):
        def listed():
            response = self.client.get("/api/v1/files", {"scope": "shared"})
            self.assertEqual(
                {node["name"] for node in response.json()}, {"direct.txt", "team.txt"}
            )

        self.assertEqual(instance_walks(listed), [])

    def test_the_shared_folder_of_webdav(self):
        self.assertEqual(instance_walks(lambda: shared_listing(self.alice)), [])
        self.assertEqual(
            instance_walks(lambda: shared_file(self.alice, "direct.txt")), []
        )
