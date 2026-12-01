"""Tests for GET /api/v1/files/<uuid>/events."""

import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File, FileEvent, FileShare
from workspace.files.services.events import record_event

User = get_user_model()


class FileEventsListTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            first_name="Alice",
            email="a@test.com",
            password="pass",
        )
        self.other_user = User.objects.create_user(
            username="bob",
            email="b@test.com",
            password="pass",
        )
        self.client.force_authenticate(user=self.user)

        self.file = File.objects.create(
            owner=self.user,
            name="doc.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )

    def test_returns_events_newest_first(self):
        record_event(self.file, self.user, FileEvent.Action.CREATED)
        record_event(
            self.file,
            self.user,
            FileEvent.Action.RENAMED,
            {"old_name": "a", "new_name": "b"},
        )
        record_event(
            self.file,
            self.user,
            FileEvent.Action.SHARED,
            {"shared_with_username": "bob"},
        )

        response = self.client.get(f"/api/v1/files/{self.file.uuid}/events")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [e["action"] for e in response.json()], ["shared", "renamed", "created"]
        )

    def test_each_event_has_human_label_icon_and_actor(self):
        record_event(
            self.file,
            self.user,
            FileEvent.Action.RENAMED,
            {"old_name": "a", "new_name": "b"},
        )

        response = self.client.get(f"/api/v1/files/{self.file.uuid}/events")

        (ev,) = response.json()
        self.assertEqual(
            set(ev),
            {"uuid", "action", "label", "icon", "actor", "metadata", "created_at"},
        )
        self.assertEqual(ev["action"], "renamed")
        self.assertEqual(ev["label"], "Renamed")
        self.assertEqual(ev["icon"], "pencil")
        self.assertEqual(
            set(ev["actor"]),
            {"id", "username", "first_name", "last_name", "avatar_url"},
        )
        self.assertEqual(ev["actor"]["username"], "alice")
        self.assertEqual(ev["metadata"], {"old_name": "a", "new_name": "b"})
        self.assertTrue(ev["created_at"].endswith("Z"))

    def test_an_event_without_an_actor_reads_null(self):
        record_event(self.file, None, FileEvent.Action.CREATED)

        response = self.client.get(f"/api/v1/files/{self.file.uuid}/events")

        self.assertIsNone(response.json()[0]["actor"])

    def test_pagination_limit_and_offset(self):
        for i in range(5):
            record_event(self.file, self.user, FileEvent.Action.RENAMED, {"i": i})

        url = f"/api/v1/files/{self.file.uuid}/events"
        page = self.client.get(f"{url}?limit=2&offset=1&count=true")
        last = self.client.get(f"{url}?limit=2&offset=4")

        # Newest first: the five events read i = 4, 3, 2, 1, 0.
        self.assertEqual([e["metadata"]["i"] for e in page.json()], [3, 2])
        self.assertEqual(page["X-Has-More"], "true")
        self.assertEqual(page["X-Total-Count"], "5")
        self.assertEqual([e["metadata"]["i"] for e in last.json()], [0])
        self.assertEqual(last["X-Has-More"], "false")
        self.assertNotIn("X-Total-Count", last)

    def test_a_limit_out_of_bounds_is_refused(self):
        record_event(self.file, self.user, FileEvent.Action.CREATED)

        for limit in ("99999", "garbage"):
            with self.subTest(limit=limit):
                response = self.client.get(
                    f"/api/v1/files/{self.file.uuid}/events?limit={limit}"
                )
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("limit", response.json())

    def test_unknown_uuid_returns_404(self):
        response = self.client.get(
            "/api/v1/files/00000000-0000-0000-0000-000000000000/events"
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        record_event(self.file, self.user, FileEvent.Action.RENAMED)
        self.client.force_authenticate(user=self.other_user)

        hidden = self.client.get(f"/api/v1/files/{self.file.uuid}/events")
        absent = self.client.get(f"/api/v1/files/{uuid.uuid4()}/events")

        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_shared_user_can_read_events(self):
        FileShare.objects.create(
            file=self.file,
            shared_by=self.user,
            shared_with=self.other_user,
            permission="ro",
        )
        record_event(
            self.file,
            self.user,
            FileEvent.Action.RENAMED,
            {"old_name": "a", "new_name": "b"},
        )
        self.client.force_authenticate(user=self.other_user)

        response = self.client.get(f"/api/v1/files/{self.file.uuid}/events")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.json()), 1)

    def test_events_from_other_files_are_not_included(self):
        other_file = File.objects.create(
            owner=self.user,
            name="other.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        record_event(self.file, self.user, FileEvent.Action.CREATED)
        record_event(other_file, self.user, FileEvent.Action.CREATED)
        record_event(other_file, self.user, FileEvent.Action.RENAMED)

        response = self.client.get(f"/api/v1/files/{self.file.uuid}/events")

        self.assertEqual([e["action"] for e in response.json()], ["created"])
