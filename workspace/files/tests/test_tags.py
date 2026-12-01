import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import IntegrityError
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare, FileTag, Tag

User = get_user_model()


class TagModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="testpass123",
        )

    def test_create_tag(self):
        tag = Tag.objects.create(owner=self.user, name="important", color="primary")
        self.assertEqual(tag.name, "important")
        self.assertEqual(tag.color, "primary")
        self.assertEqual(tag.owner, self.user)
        self.assertIsNotNone(tag.uuid)

    def test_tag_unique_per_user(self):
        Tag.objects.create(owner=self.user, name="work", color="accent")
        with self.assertRaises(IntegrityError):
            Tag.objects.create(owner=self.user, name="work", color="info")

    def test_tag_same_name_different_users(self):
        other = User.objects.create_user(
            username="other",
            email="other@example.com",
            password="testpass123",
        )
        Tag.objects.create(owner=self.user, name="work", color="accent")
        tag2 = Tag.objects.create(owner=other, name="work", color="info")
        self.assertEqual(tag2.name, "work")


class FileTagModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="testpass123",
        )
        self.tag = Tag.objects.create(
            owner=self.user, name="important", color="primary"
        )
        self.file = File.objects.create(
            owner=self.user,
            name="note.md",
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
        )

    def test_add_tag_to_file(self):
        ft = FileTag.objects.create(file=self.file, tag=self.tag)
        self.assertEqual(ft.file, self.file)
        self.assertEqual(ft.tag, self.tag)

    def test_unique_file_tag(self):
        FileTag.objects.create(file=self.file, tag=self.tag)
        with self.assertRaises(IntegrityError):
            FileTag.objects.create(file=self.file, tag=self.tag)

    def test_cascade_delete_file(self):
        FileTag.objects.create(file=self.file, tag=self.tag)
        self.file.delete()
        self.assertEqual(FileTag.objects.count(), 0)

    def test_cascade_delete_tag(self):
        FileTag.objects.create(file=self.file, tag=self.tag)
        self.tag.delete()
        self.assertEqual(FileTag.objects.count(), 0)


class TagAPITests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="testpass123",
        )
        self.client.force_authenticate(self.user)

    def test_list_tags(self):
        Tag.objects.create(owner=self.user, name="work", color="primary")
        Tag.objects.create(owner=self.user, name="personal", color="accent")
        resp = self.client.get("/api/v1/files/tags")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 2)

    def test_list_tags_only_own(self):
        other = User.objects.create_user(
            username="other",
            email="other@example.com",
            password="testpass123",
        )
        Tag.objects.create(owner=self.user, name="mine", color="primary")
        Tag.objects.create(owner=other, name="theirs", color="accent")
        resp = self.client.get("/api/v1/files/tags")
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["name"], "mine")

    def test_create_tag(self):
        resp = self.client.post(
            "/api/v1/files/tags", {"name": "urgent", "color": "error"}
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["name"], "urgent")
        self.assertEqual(Tag.objects.filter(owner=self.user).count(), 1)

    def test_create_tag_duplicate_name(self):
        Tag.objects.create(owner=self.user, name="work", color="primary")
        resp = self.client.post(
            "/api/v1/files/tags", {"name": "work", "color": "accent"}
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_update_tag(self):
        tag = Tag.objects.create(owner=self.user, name="old", color="primary")
        resp = self.client.patch(f"/api/v1/files/tags/{tag.uuid}", {"name": "new"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        tag.refresh_from_db()
        self.assertEqual(tag.name, "new")

    def test_delete_tag(self):
        tag = Tag.objects.create(owner=self.user, name="temp", color="ghost")
        resp = self.client.delete(f"/api/v1/files/tags/{tag.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Tag.objects.filter(uuid=tag.uuid).exists())

    def test_cannot_update_other_users_tag(self):
        other = User.objects.create_user(
            username="other",
            email="other@example.com",
            password="testpass123",
        )
        tag = Tag.objects.create(owner=other, name="theirs", color="primary")
        resp = self.client.patch(f"/api/v1/files/tags/{tag.uuid}", {"name": "mine now"})
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_get_one_tag(self):
        tag = Tag.objects.create(owner=self.user, name="work", color="primary")
        resp = self.client.get(f"/api/v1/files/tags/{tag.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(resp.data),
            {
                "uuid",
                "name",
                "icon",
                "color",
                "is_favorite",
                "file_count",
                "created_at",
            },
        )
        self.assertEqual(resp.data["name"], "work")

    def test_someone_elses_tag_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="other", password="testpass123")
        theirs = Tag.objects.create(owner=other, name="theirs", color="primary")
        for method in ("get", "delete"):
            with self.subTest(method=method):
                call = getattr(self.client, method)
                hidden = call(f"/api/v1/files/tags/{theirs.uuid}")
                absent = call(f"/api/v1/files/tags/{uuid.uuid4()}")
                self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (absent.status_code, absent.content),
                )
        self.assertTrue(Tag.objects.filter(pk=theirs.pk).exists())


class FileTagAPITests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="testpass123",
        )
        self.client.force_authenticate(self.user)
        self.file = File.objects.create(
            owner=self.user,
            name="note.md",
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
        )
        self.tag = Tag.objects.create(owner=self.user, name="work", color="primary")

    def _link(self, file_obj=None, tag=None):
        file_uuid = getattr(file_obj or self.file, "uuid", file_obj)
        tag_uuid = getattr(tag or self.tag, "uuid", tag)
        return f"/api/v1/files/{file_uuid}/tags/{tag_uuid}"

    def test_add_tag_to_file(self):
        resp = self.client.put(self._link())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertTrue(FileTag.objects.filter(file=self.file, tag=self.tag).exists())

    def test_adding_a_tag_twice_keeps_one_link(self):
        FileTag.objects.create(file=self.file, tag=self.tag)
        resp = self.client.put(self._link())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(FileTag.objects.filter(file=self.file).count(), 1)

    def test_someone_elses_tag_answers_like_an_unknown_one(self):
        other = User.objects.create_user(
            username="other",
            email="other@example.com",
            password="testpass123",
        )
        other_tag = Tag.objects.create(owner=other, name="theirs", color="accent")
        for method in ("put", "delete"):
            with self.subTest(method=method):
                call = getattr(self.client, method)
                hidden = call(self._link(tag=other_tag))
                absent = call(self._link(tag=uuid.uuid4()))
                self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (absent.status_code, absent.content),
                )
        self.assertFalse(FileTag.objects.filter(file=self.file).exists())

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="other", password="testpass123")
        theirs = File.objects.create(
            owner=other, name="theirs.md", node_type=File.NodeType.FILE
        )
        hidden = self.client.put(self._link(file_obj=theirs))
        absent = self.client.put(self._link(file_obj=uuid.uuid4()))
        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertFalse(FileTag.objects.exists())

    def test_remove_tag_from_file(self):
        FileTag.objects.create(file=self.file, tag=self.tag)
        resp = self.client.delete(self._link())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(FileTag.objects.filter(file=self.file, tag=self.tag).exists())

    def test_removing_a_tag_the_file_does_not_carry_answers_alike(self):
        resp = self.client.delete(self._link())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)

    def test_a_tag_id_that_is_not_a_uuid_names_no_link(self):
        resp = self.client.put(f"/api/v1/files/{self.file.uuid}/tags/not-a-uuid")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_group_file_cannot_be_tagged(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        root = File.objects.create(
            owner=self.user, name="Team", node_type=File.NodeType.FOLDER, group=team
        )
        shared = File.objects.create(
            owner=self.user,
            name="plan.md",
            node_type=File.NodeType.FILE,
            group=team,
            parent=root,
        )
        for method in ("put", "delete"):
            with self.subTest(method=method):
                resp = getattr(self.client, method)(self._link(file_obj=shared))
                self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
                self.assertIn("detail", resp.json())
        self.assertFalse(FileTag.objects.filter(file=shared).exists())

    def test_a_file_shared_with_the_caller_cannot_be_tagged(self):
        other = User.objects.create_user(username="other", password="testpass123")
        theirs = File.objects.create(
            owner=other, name="theirs.md", node_type=File.NodeType.FILE
        )
        FileShare.objects.create(
            file=theirs,
            shared_by=other,
            shared_with=self.user,
            permission=FileShare.Permission.READ_WRITE,
        )
        resp = self.client.put(self._link(file_obj=theirs))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(FileTag.objects.filter(file=theirs).exists())


class FileTagFilterTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="testpass123",
        )
        self.client.force_authenticate(self.user)
        self.tag1 = Tag.objects.create(owner=self.user, name="work", color="primary")
        self.tag2 = Tag.objects.create(owner=self.user, name="personal", color="accent")
        self.file1 = File.objects.create(
            owner=self.user,
            name="note1.md",
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            type="markdown",
        )
        self.file2 = File.objects.create(
            owner=self.user,
            name="note2.md",
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            type="markdown",
        )
        FileTag.objects.create(file=self.file1, tag=self.tag1)
        FileTag.objects.create(file=self.file2, tag=self.tag2)

    def test_file_list_includes_tags(self):
        resp = self.client.get("/api/v1/files")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        file1_data = next(f for f in resp.data if f["uuid"] == str(self.file1.uuid))
        self.assertEqual(len(file1_data["tags"]), 1)
        self.assertEqual(file1_data["tags"][0]["name"], "work")

    def test_filter_by_tag(self):
        resp = self.client.get(f"/api/v1/files?tag={self.tag1.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(self.file1.uuid))

    def test_filter_by_tag_name_ignores_accents_and_case(self):
        summer = Tag.objects.create(owner=self.user, name="Été", color="info")
        FileTag.objects.create(file=self.file2, tag=summer)
        for tag_name in ("ete", "ÉTÉ"):
            resp = self.client.get(f"/api/v1/files?tag_name={tag_name}")
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            self.assertEqual([f["uuid"] for f in resp.data], [str(self.file2.uuid)])

    def test_filter_by_malformed_tag_uuid_returns_400(self):
        """Regression: raw strings reaching filter(tag__uuid__in=...) raised
        ValidationError from UUIDField.to_python and surfaced as a 500."""
        resp = self.client.get("/api/v1/files?tag=not-a-uuid")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("tag", resp.json())

    def test_filter_by_type(self):
        File.objects.create(
            owner=self.user,
            name="image.png",
            node_type=File.NodeType.FILE,
            mime_type="image/png",
            type="png",
        )
        resp = self.client.get("/api/v1/files?type=markdown")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        names = {f["name"] for f in resp.data}
        self.assertIn("note1.md", names)
        self.assertNotIn("image.png", names)
