from rest_framework import status
from rest_framework.test import APITestCase

from workspace.common.tests.meanwhile import written_meanwhile
from workspace.projects.models import Label, TaskStatus
from workspace.projects.serializers import LabelSerializer, TaskStatusSerializer

from .base import ProjectTestMixin


class LabelApiTests(ProjectTestMixin, APITestCase):
    def test_member_lists_labels(self):
        self.project.labels.create(name="bug", color="#ff0000")
        self.client.force_authenticate(self.member)
        response = self.client.get(f"/api/v1/projects/{self.project.uuid}/labels")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["name"], "bug")

    def test_admin_creates_label(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/v1/projects/{self.project.uuid}/labels",
            {"name": "bug", "color": "#ff0000"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.project.labels.count(), 1)

    def test_member_cannot_create_label(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            f"/api/v1/projects/{self.project.uuid}/labels",
            {"name": "bug"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_duplicate_name_is_400(self):
        self.project.labels.create(name="bug", color="#ff0000")
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/v1/projects/{self.project.uuid}/labels",
            {"name": "bug"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_color_is_400(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/v1/projects/{self.project.uuid}/labels",
            {"name": "bug", "color": "url(//evil)"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.project.labels.count(), 0)

    def test_hex_and_empty_colors_are_accepted(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/v1/projects/{self.project.uuid}/labels",
            {"name": "bug", "color": "#3b82f6"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        response = self.client.post(
            f"/api/v1/projects/{self.project.uuid}/labels",
            {"name": "feature", "color": ""},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_duplicate_name_race_returns_400(self):
        from unittest.mock import patch

        self.project.labels.create(name="bug", color="#ff0000")
        self.client.force_authenticate(self.admin)
        with patch(
            "workspace.projects.serializers.LabelSerializer.validate_name",
            side_effect=lambda value: value,
        ):
            response = self.client.post(
                f"/api/v1/projects/{self.project.uuid}/labels",
                {"name": "bug"},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_admin_updates_and_deletes_label(self):
        label = self.project.labels.create(name="bug", color="#ff0000")
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f"/api/v1/projects/labels/{label.uuid}",
            {"name": "defect"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        response = self.client.delete(f"/api/v1/projects/labels/{label.uuid}")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self.project.labels.count(), 0)

    def test_a_patch_keeps_the_name_another_writer_gave_meanwhile(self):
        label = self.project.labels.create(name="bug", color="#ff0000")
        self.client.force_authenticate(self.admin)
        with written_meanwhile(
            LabelSerializer,
            lambda: Label.objects.filter(pk=label.pk).update(name="defect"),
        ):
            response = self.client.patch(
                f"/api/v1/projects/labels/{label.uuid}",
                {"color": "#00ff00"},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        label.refresh_from_db()
        self.assertEqual((label.name, label.color), ("defect", "#00ff00"))

    def test_a_label_deleted_meanwhile_answers_like_an_absent_one(self):
        label = self.project.labels.create(name="bug", color="#ff0000")
        url = f"/api/v1/projects/labels/{label.uuid}"
        self.client.force_authenticate(self.admin)
        with written_meanwhile(
            LabelSerializer, lambda: Label.objects.filter(pk=label.pk).delete()
        ):
            deleted = self.client.patch(url, {"color": "#00ff00"}, format="json")
        absent = self.client.patch(url, {"color": "#00ff00"}, format="json")
        self.assertEqual(deleted.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(deleted.content, absent.content)


class StatusApiTests(ProjectTestMixin, APITestCase):
    def test_member_lists_statuses_in_order(self):
        self.client.force_authenticate(self.member)
        response = self.client.get(f"/api/v1/projects/{self.project.uuid}/statuses")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [s["name"] for s in response.data],
            ["Backlog", "To do", "In progress", "Done"],
        )
        self.assertEqual(response.data[0]["category"], "backlog")

    def test_outsider_gets_404(self):
        self.client.force_authenticate(self.outsider)
        response = self.client.get(f"/api/v1/projects/{self.project.uuid}/statuses")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_patch_keeps_the_position_a_reorder_gave_meanwhile(self):
        column = self.project.statuses.get(name="To do")
        self.client.force_authenticate(self.admin)
        with written_meanwhile(
            TaskStatusSerializer,
            lambda: TaskStatus.objects.filter(pk=column.pk).update(position=7),
        ):
            response = self.client.patch(
                f"/api/v1/projects/statuses/{column.uuid}",
                {"color": "#00ff00"},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        column.refresh_from_db()
        self.assertEqual((column.position, column.color), (7, "#00ff00"))

    def test_a_column_deleted_meanwhile_answers_like_an_absent_one(self):
        column = self.project.statuses.create(
            name="Review", category=TaskStatus.Category.ACTIVE, position=9
        )
        url = f"/api/v1/projects/statuses/{column.uuid}"
        self.client.force_authenticate(self.admin)
        with written_meanwhile(
            TaskStatusSerializer,
            lambda: TaskStatus.objects.filter(pk=column.pk).delete(),
        ):
            deleted = self.client.patch(url, {"color": "#00ff00"}, format="json")
        absent = self.client.patch(url, {"color": "#00ff00"}, format="json")
        self.assertEqual(deleted.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(deleted.content, absent.content)
