"""``POST /api/v1/files/batch``: one change on a selection, all or nothing.

Marking files sensitive (`edit`) needs a file something rates, so it is
pinned with the photos (``photos/tests/test_sensitive_photos.py``).
"""

import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from rest_framework.test import APITestCase

from workspace.files.models import (
    File,
    FileFavorite,
    FileShare,
    FileTag,
    PinnedFolder,
    Tag,
)
from workspace.files.services import trash, tree

User = get_user_model()

URL = "/api/v1/files/batch"


class BatchFixture(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.docs = tree.create_folder(self.alice, "Docs")
        self.photos = tree.create_folder(self.alice, "Photos")
        self.report = tree.create_file(self.alice, "report.txt", parent=self.docs)
        self.notes = tree.create_file(self.alice, "notes.txt")
        self.theirs = tree.create_file(self.bob, "theirs.txt")
        self.client.force_authenticate(self.alice)

    def batch(self, action, nodes, data=None):
        body = {
            "action": action,
            "uuids": [str(getattr(node, "pk", node)) for node in nodes],
        }
        if data is not None:
            body["data"] = data
        return self.client.post(URL, body, format="json")

    def favorites(self):
        return set(
            FileFavorite.objects.filter(owner=self.alice).values_list(
                "file_id", flat=True
            )
        )

    def pins(self):
        return list(
            PinnedFolder.objects.filter(owner=self.alice)
            .order_by("position")
            .values_list("folder_id", flat=True)
        )


class BatchRequestTests(BatchFixture):
    def test_an_unknown_action_is_refused_under_its_name(self):
        for action in ("destroy", "", None, ["favorite"], {"favorite": True}):
            with self.subTest(action=action):
                response = self.client.post(
                    URL, {"action": action, "uuids": [str(self.docs.pk)]}, format="json"
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["action"])
        self.assertEqual(self.favorites(), set())

    def test_a_malformed_selection_is_refused_under_uuids(self):
        for uuids in (
            [],
            ["not-a-uuid"],
            [str(self.docs.pk), str(self.docs.pk)],
            [str(uuid.uuid4()) for _row in range(1001)],
            None,
        ):
            with self.subTest(count=len(uuids or ())):
                response = self.client.post(
                    URL, {"action": "favorite", "uuids": uuids}, format="json"
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["uuids"])
        self.assertEqual(self.favorites(), set())

    def test_one_unknown_uuid_refuses_the_lot_naming_it(self):
        ghost = uuid.uuid4()

        response = self.batch("favorite", [self.docs, ghost, self.notes])

        self.assertEqual(response.status_code, 400)
        (message,) = response.json()["uuids"]
        self.assertIn(str(ghost), message)
        self.assertEqual(self.favorites(), set())

    def _refusal(self, action, stranger, data=None):
        response = self.batch(action, [self.docs, stranger], data)
        # The refusal quotes the uuid it was sent, the one thing that may differ.
        return response.status_code, response.content.replace(
            str(getattr(stranger, "pk", stranger)).encode(), b"<uuid>"
        )

    def test_a_node_out_of_reach_is_refused_like_an_unknown_one(self):
        trashed = tree.create_file(self.alice, "gone.txt")
        trash.soft_delete(trashed, acting_user=self.alice)
        tag = Tag.objects.create(owner=self.alice, name="work")
        for action, data in (
            ("favorite", None),
            ("unfavorite", None),
            ("pin", None),
            ("tag", {"tag": str(tag.pk)}),
            ("edit", {"is_sensitive": True}),
        ):
            absent = self._refusal(action, uuid.uuid4(), data)
            for label, node in (("out of reach", self.theirs), ("trashed", trashed)):
                with self.subTest(action=action, node=label):
                    self.assertEqual(absent[0], 400)
                    self.assertEqual(self._refusal(action, node, data), absent)
        self.assertEqual(self.favorites(), set())
        self.assertEqual(self.pins(), [])
        self.assertFalse(FileTag.objects.exists())


class BatchMarksTests(BatchFixture):
    def test_favorite_answers_the_files_in_the_order_asked(self):
        asked = [self.report, self.photos, self.notes, self.docs]

        response = self.batch("favorite", asked)

        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()
        self.assertEqual(
            [row["uuid"] for row in rows], [str(node.pk) for node in asked]
        )
        self.assertTrue(all(row["is_favorite"] for row in rows))
        self.assertEqual(
            rows[0], self.client.get(f"/api/v1/files/{self.report.pk}").json()
        )
        self.assertEqual(self.favorites(), {node.pk for node in asked})

    def test_favorite_twice_changes_nothing_more(self):
        self.batch("favorite", [self.docs, self.notes])

        response = self.batch("favorite", [self.docs, self.notes])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.favorites(), {self.docs.pk, self.notes.pk})

    def test_unfavorite_takes_them_out_and_leaves_the_rest(self):
        self.batch("favorite", [self.docs, self.notes, self.report])

        response = self.batch("unfavorite", [self.notes, self.docs])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [(row["name"], row["is_favorite"]) for row in response.json()],
            [("notes.txt", False), ("Docs", False)],
        )
        self.assertEqual(self.favorites(), {self.report.pk})

    def test_a_shared_file_is_a_favorite_like_any_other(self):
        FileShare.objects.create(
            file=self.theirs, shared_by=self.bob, shared_with=self.alice
        )

        response = self.batch("favorite", [self.theirs, self.notes])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.favorites(), {self.theirs.pk, self.notes.pk})

    def test_pin_puts_the_folders_in_the_sidebar_in_the_order_asked(self):
        response = self.batch("pin", [self.photos, self.docs])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [(row["name"], row["is_pinned"]) for row in response.json()],
            [("Photos", True), ("Docs", True)],
        )
        self.assertEqual(self.pins(), [self.photos.pk, self.docs.pk])

    def test_unpin(self):
        self.batch("pin", [self.photos, self.docs])

        response = self.batch("unpin", [self.photos])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.pins(), [self.docs.pk])

    def test_a_file_among_the_folders_refuses_the_lot(self):
        for action in ("pin", "unpin"):
            with self.subTest(action=action):
                response = self.batch(action, [self.docs, self.notes])

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["uuids"])
                self.assertEqual(self.pins(), [])

    def test_a_folder_that_cannot_be_pinned_refuses_the_lot(self):
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        root = tree.create_folder(self.alice, "Team", group=team)

        response = self.batch("pin", [self.docs, root])

        self.assertEqual(response.status_code, 403)
        self.assertIn("detail", response.json())
        self.assertEqual(self.pins(), [])


class BatchTagTests(BatchFixture):
    def setUp(self):
        super().setUp()
        self.work = Tag.objects.create(owner=self.alice, name="work")
        self.data = {"tag": str(self.work.pk)}

    def tagged(self, tag=None):
        return set(
            FileTag.objects.filter(tag=tag or self.work).values_list(
                "file_id", flat=True
            )
        )

    def test_tag_puts_the_tag_on_every_row(self):
        FileTag.objects.create(file=self.notes, tag=self.work)

        response = self.batch("tag", [self.notes, self.report, self.docs], self.data)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [[tag["name"] for tag in row["tags"]] for row in response.json()],
            [["work"], ["work"], ["work"]],
        )
        self.assertEqual(self.tagged(), {self.notes.pk, self.report.pk, self.docs.pk})
        self.assertEqual(FileTag.objects.filter(file=self.notes).count(), 1)

    def test_untag_takes_it_off_and_leaves_the_other_tags(self):
        idea = Tag.objects.create(owner=self.alice, name="idea")
        for node in (self.notes, self.report):
            FileTag.objects.create(file=node, tag=self.work)
            FileTag.objects.create(file=node, tag=idea)

        response = self.batch("untag", [self.notes, self.docs], self.data)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [[tag["name"] for tag in row["tags"]] for row in response.json()],
            [["idea"], []],
        )
        self.assertEqual(self.tagged(), {self.report.pk})
        self.assertEqual(self.tagged(idea), {self.notes.pk, self.report.pk})

    def test_the_tag_is_required(self):
        for data in (None, {}, {"tag": "not-a-uuid"}):
            with self.subTest(data=data):
                response = self.batch("tag", [self.notes], data)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["data"])
        self.assertEqual(self.tagged(), set())

    def test_someone_elses_tag_is_refused_like_an_unknown_one(self):
        theirs = Tag.objects.create(owner=self.bob, name="work")

        def answer(tag_uuid):
            response = self.batch("tag", [self.notes], {"tag": str(tag_uuid)})
            return response.status_code, response.content.replace(
                str(tag_uuid).encode(), b"<uuid>"
            )

        hidden = answer(theirs.pk)

        self.assertEqual(hidden[0], 400)
        self.assertEqual(hidden, answer(uuid.uuid4()))
        self.assertFalse(FileTag.objects.exists())

    def test_a_row_that_cannot_be_tagged_refuses_the_lot(self):
        FileShare.objects.create(
            file=self.theirs,
            shared_by=self.bob,
            shared_with=self.alice,
            permission=FileShare.Permission.READ_WRITE,
        )
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        root = tree.create_folder(self.alice, "Team", group=team)
        plan = File.objects.create(
            owner=self.alice,
            name="plan.md",
            node_type=File.NodeType.FILE,
            parent=root,
            group=team,
        )
        for label, refusing in (("shared", self.theirs), ("group", plan)):
            with self.subTest(row=label):
                response = self.batch("tag", [self.notes, refusing], self.data)

                self.assertEqual(response.status_code, 403)
                self.assertIn("detail", response.json())
                self.assertEqual(self.tagged(), set())
