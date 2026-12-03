"""``PUT /api/v1/files/{uuid}/content``: the body is the new content.

Locks and stale versions are pinned in ``test_locking``; this file holds who
may write, what a write answers and what cannot be written.
"""

import hashlib
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare
from workspace.files.services import trash, tree

User = get_user_model()


class ContentPutFixture(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.docs = tree.create_folder(self.alice, "Docs")
        self.note = tree.create_file(
            self.alice,
            "note.txt",
            parent=self.docs,
            content=ContentFile(b"first", name="note.txt"),
            mime_type="text/plain",
        )
        self.client.force_authenticate(self.alice)

    def put(self, node, body=b"second", content_type="text/plain", **kwargs):
        target = getattr(node, "uuid", node)
        return self.client.put(
            f"/api/v1/files/{target}/content",
            data=body,
            content_type=content_type,
            **kwargs,
        )

    def stored(self):
        self.note.refresh_from_db()
        with self.note.content.open("rb") as handle:
            return handle.read()


class ContentPutTests(ContentPutFixture):
    def test_the_owner_replaces_the_bytes_and_reads_the_file_back(self):
        response = self.put(self.note)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored(), b"second")
        data = response.json()
        self.assertEqual(
            data, self.client.get(f"/api/v1/files/{self.note.uuid}").json()
        )
        self.assertEqual(data["size"], 6)
        self.assertEqual(data["content_hash"], hashlib.sha256(b"second").hexdigest())
        self.assertEqual(data["name"], "note.txt")
        self.assertEqual(data["parent"], {"uuid": str(self.docs.uuid), "name": "Docs"})

    def test_the_new_bytes_are_what_a_read_serves_next(self):
        before = self.client.get(f"/api/v1/files/{self.note.uuid}/content")
        self.assertEqual(before.getvalue(), b"first")
        self.put(self.note)

        after = self.client.get(f"/api/v1/files/{self.note.uuid}/content")

        self.assertEqual(b"".join(after.streaming_content), b"second")
        self.assertNotEqual(after["ETag"], before["ETag"])

    def test_the_body_is_stored_as_sent_whatever_its_type(self):
        # A JSON or a form body is the file, never a request to parse.
        for content_type, body in (
            ("application/json", b'{"name": "renamed.txt", "node_type": "folder"}'),
            ("application/x-www-form-urlencoded", b"name=renamed.txt"),
            ("application/octet-stream", bytes(range(256))),
        ):
            with self.subTest(content_type=content_type):
                response = self.put(self.note, body, content_type)

                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self.stored(), body)
                self.assertEqual(self.note.name, "note.txt")
                self.assertEqual(self.note.node_type, File.NodeType.FILE)

    def test_a_form_is_refused_rather_than_stored_whole(self):
        # Taken as raw bytes, the file would hold the boundaries and the
        # headers of the form around the bytes its sender meant.
        form = b"\r\n".join(
            [
                b"--frontier",
                b'Content-Disposition: form-data; name="file"; filename="note.txt"',
                b"",
                b"second",
                b"--frontier--",
                b"",
            ]
        )

        response = self.put(
            self.note, form, content_type="multipart/form-data; boundary=frontier"
        )

        self.assertEqual(response.status_code, 415, response.content)
        self.assertIn("detail", response.json())
        self.assertEqual(self.stored(), b"first")

    def test_a_folder_has_no_content_to_replace(self):
        response = self.put(self.docs)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["detail"])


class ContentPutAccessTests(ContentPutFixture):
    def share(self, permission):
        FileShare.objects.create(
            file=self.note,
            shared_by=self.alice,
            shared_with=self.bob,
            permission=permission,
        )
        self.client.force_authenticate(self.bob)

    def test_a_read_write_share_writes(self):
        self.share(FileShare.Permission.READ_WRITE)

        response = self.put(self.note)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored(), b"second")
        # The folders above it stay the owner's to know.
        self.assertIsNone(response.json()["parent"])
        self.assertEqual(response.json()["path"], "note.txt")
        self.assertEqual(response.json()["permission"], "write")

    def test_a_read_only_share_is_refused(self):
        self.share(FileShare.Permission.READ_ONLY)

        response = self.put(self.note)

        self.assertEqual(response.status_code, 403)
        self.assertIn("detail", response.json())
        self.assertEqual(self.stored(), b"first")

    def test_a_group_member_writes_a_file_of_the_group(self):
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        self.bob.groups.add(team)
        root = tree.create_folder(self.alice, "Team", group=team)
        plan = tree.create_file(
            self.alice, "plan.md", parent=root, content=ContentFile(b"v1")
        )
        self.client.force_authenticate(self.bob)

        response = self.put(plan, b"v2")

        self.assertEqual(response.status_code, 200, response.content)
        with File.objects.get(pk=plan.pk).content.open("rb") as handle:
            self.assertEqual(handle.read(), b"v2")

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.bob)

        hidden = self.put(self.note)
        absent = self.put(uuid.uuid4())

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(self.stored(), b"first")

    def test_a_trashed_file_answers_like_an_unknown_one(self):
        # Its bytes are still read, for the previews of the trash; never written.
        trash.soft_delete(self.note, acting_user=self.alice)

        trashed = self.put(self.note)
        absent = self.put(uuid.uuid4())

        self.assertEqual(trashed.status_code, 404)
        self.assertEqual(
            (trashed.status_code, trashed.content), (absent.status_code, absent.content)
        )
        self.assertEqual(self.stored(), b"first")

    def test_an_anonymous_caller_is_refused(self):
        self.client.force_authenticate(None)

        response = self.put(self.note)

        self.assertIn(response.status_code, (401, 403))
        self.assertEqual(self.stored(), b"first")
