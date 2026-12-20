"""``PATCH /api/v1/files/{uuid}``: what it changes, what it refuses, and who
may send it."""

import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare
from workspace.files.services import tree

User = get_user_model()


class FileUpdateFixture(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.docs = tree.create_folder(self.alice, "Docs")
        self.note = tree.create_file(
            self.alice,
            "note.md",
            parent=self.docs,
            content=ContentFile(b"# first", name="note.md"),
            mime_type="text/markdown",
        )
        self.client.force_authenticate(self.alice)

    def patch(self, node, body, **kwargs):
        kwargs.setdefault("format", "json")
        return self.client.patch(f"/api/v1/files/{node.uuid}", body, **kwargs)

    def content(self):
        self.note.refresh_from_db()
        with self.note.content.open("rb") as handle:
            return handle.read()


class FileUpdateTests(FileUpdateFixture):
    def test_a_rename_answers_the_whole_file(self):
        response = self.patch(self.note, {"name": "renamed.md"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json(), self.client.get(f"/api/v1/files/{self.note.uuid}").json()
        )
        self.assertEqual(response.json()["name"], "renamed.md")
        self.assertEqual(response.json()["path"], "Docs/renamed.md")
        self.assertEqual(self.content(), b"# first")

    def test_a_folder_takes_an_icon_and_a_color(self):
        response = self.patch(self.docs, {"icon": "book", "color": "text-info"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            (response.json()["icon"], response.json()["color"]), ("book", "text-info")
        )
        self.docs.refresh_from_db()
        self.assertEqual((self.docs.icon, self.docs.color), ("book", "text-info"))

    def test_a_file_takes_no_icon_nor_color(self):
        for body in ({"icon": "book"}, {"color": "text-info"}):
            with self.subTest(body=body):
                response = self.patch(self.note, body)

                self.assertEqual(response.status_code, 403, response.content)
                self.assertIn("detail", response.json())
        self.note.refresh_from_db()
        self.assertEqual((self.note.icon, self.note.color), (None, None))

    def test_a_file_takes_a_mime_type(self):
        response = self.patch(self.note, {"mime_type": "text/plain"})

        self.assertEqual(response.status_code, 200, response.content)
        self.note.refresh_from_db()
        self.assertEqual(self.note.mime_type, "text/plain")

    def test_a_name_with_a_separator_is_refused_under_its_field(self):
        response = self.patch(self.note, {"name": "a/b.md"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["name"])
        self.assertIsInstance(response.json()["name"], list)

    def test_the_bytes_are_not_sent_through_a_patch(self):
        response = self.patch(
            self.note,
            {"file": SimpleUploadedFile("note.md", b"# clobbered")},
            format="multipart",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["file"])
        self.assertEqual(self.content(), b"# first")

    def test_what_a_node_is_cannot_be_changed(self):
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        for field, value in (
            ("node_type", "folder"),
            ("uuid", str(uuid.uuid4())),
            ("group", team.pk),
            ("shortcut_target", str(self.docs.uuid)),
        ):
            with self.subTest(field=field):
                response = self.patch(self.note, {field: value, "name": "moved.md"})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), [field])
        self.note.refresh_from_db()
        self.assertEqual(
            (self.note.name, self.note.node_type, self.note.group_id),
            ("note.md", "file", None),
        )

    def test_a_field_the_server_computes_is_left_alone(self):
        response = self.patch(self.note, {"size": 1, "content_hash": "forged"})

        self.assertEqual(response.status_code, 200, response.content)
        self.note.refresh_from_db()
        self.assertEqual(self.note.size, len(b"# first"))
        self.assertNotEqual(self.note.content_hash, "forged")


class FileUpdateAccessTests(FileUpdateFixture):
    def test_someone_the_file_is_shared_with_is_refused(self):
        for permission in (
            FileShare.Permission.READ_ONLY,
            FileShare.Permission.READ_WRITE,
        ):
            FileShare.objects.update_or_create(
                file=self.note,
                shared_with=self.bob,
                defaults={"shared_by": self.alice, "permission": permission},
            )
            self.client.force_authenticate(self.bob)
            for body in ({"name": "theirs.md"}, {"mime_type": "text/plain"}):
                with self.subTest(permission=permission, body=body):
                    response = self.patch(self.note, body)

                    self.assertEqual(response.status_code, 403)
                    self.assertIn("detail", response.json())
        self.note.refresh_from_db()
        self.assertEqual(
            (self.note.name, self.note.mime_type), ("note.md", "text/markdown")
        )

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.bob)

        hidden = self.patch(self.note, {"name": "theirs.md"})
        absent = self.client.patch(
            f"/api/v1/files/{uuid.uuid4()}", {"name": "theirs.md"}, format="json"
        )

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.note.refresh_from_db()
        self.assertEqual(self.note.name, "note.md")

    def test_a_group_member_updates_what_another_member_owns(self):
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        self.bob.groups.add(team)
        root = tree.create_folder(self.bob, "Team", group=team)
        sub = tree.create_folder(self.bob, "Plans", parent=root)

        response = self.patch(sub, {"color": "text-success"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["permission"], "edit")

    def test_the_folder_a_file_sits_in_must_be_one_the_caller_can_reach(self):
        theirs = tree.create_folder(self.bob, "Theirs")

        def answer(parent_uuid):
            response = self.patch(self.note, {"parent": str(parent_uuid)})
            # The refusal quotes the uuid it was sent, the one thing that may differ.
            return response.status_code, response.content.replace(
                str(parent_uuid).encode(), b"<uuid>"
            )

        hidden = answer(theirs.uuid)

        self.assertEqual(hidden[0], 400)
        self.assertEqual(hidden, answer(uuid.uuid4()))
        self.assertEqual(File.objects.get(pk=self.note.pk).parent_id, self.docs.pk)
