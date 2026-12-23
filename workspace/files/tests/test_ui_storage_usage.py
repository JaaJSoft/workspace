"""The Storage entry of the Files sidebar: the personal bucket at a glance."""

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from workspace.files.models import UserStorageQuota
from workspace.files.services import trash, tree
from workspace.files.services.quota import trashed_usage
from workspace.files.templatetags.file_filters import storage_level
from workspace.files.tests.plans import instance_walks

User = get_user_model()

ALPINE = {"X-Alpine-Request": "true"}


class StorageLevelTests(SimpleTestCase):
    def test_the_level_follows_the_alert_thresholds(self):
        levels = {
            percent: storage_level(percent) for percent in (0, 79, 80, 94, 95, 100)
        }
        self.assertEqual(
            levels,
            {
                0: "",
                79: "",
                80: "warning",
                94: "warning",
                95: "critical",
                100: "critical",
            },
        )

    def test_a_bucket_without_a_quota_has_no_level(self):
        self.assertEqual(storage_level(None), "")


class SidebarStorageUsageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="gauge", password="pw")
        self.client.force_login(self.user)
        self.usage_url = reverse("files_ui:storage_usage")

    def _upload(self, name, size, owner=None):
        return tree.create_file(
            owner or self.user, name, content=ContentFile(b"x" * size, name=name)
        )

    def _quota(self, quota_bytes):
        UserStorageQuota.objects.update_or_create(
            user=self.user, defaults={"quota_bytes": quota_bytes}
        )

    def test_the_page_shows_the_personal_bucket_trash_included(self):
        self._quota(4096)
        self._upload("kept.txt", 1024)
        trash.soft_delete(self._upload("trashed.txt", 1024))
        self._upload(
            "theirs.txt", 512, owner=User.objects.create_user(username="other")
        )

        response = self.client.get(reverse("files_ui:index"))

        self.assertEqual(response.context["storage_usage"], 2048)
        self.assertEqual(response.context["storage_quota"], 4096)
        self.assertContains(response, 'id="storage-usage"', count=1)
        self.assertEqual(response.context["storage_percent"], 50)

    def test_the_bar_tells_the_trash_apart(self):
        self._quota(4096)
        self._upload("kept.txt", 2048)
        trash.soft_delete(self._upload("trashed.txt", 1024))

        response = self.client.get(self.usage_url)

        self.assertContains(response, "width: 50%", count=1)
        self.assertContains(response, "width: 25%", count=1)
        self.assertContains(response, "1.0\N{NO-BREAK SPACE}KB of it in the trash")

    def test_the_trash_never_overflows_a_full_bar(self):
        self._quota(1000)
        self._upload("kept.txt", 900)
        trash.soft_delete(self._upload("trashed.txt", 100))
        self._quota(950)

        response = self.client.get(self.usage_url)

        self.assertEqual(response.context["storage_kept_percent"], 95)
        self.assertEqual(response.context["storage_trashed_percent"], 5)

    def test_measuring_the_trash_does_not_walk_the_instance(self):
        self.assertEqual(instance_walks(lambda: trashed_usage(self.user)), [])

    def test_a_folder_navigation_does_not_measure_the_bucket(self):
        response = self.client.get(reverse("files_ui:index"), headers=ALPINE)

        self.assertNotIn("storage_usage", response.context)

    def test_the_figures_are_read_again_on_their_own(self):
        self._quota(4096)
        self.assertContains(self.client.get(self.usage_url), "width: 0%")

        self._upload("new.txt", 1024)

        response = self.client.get(self.usage_url)
        self.assertContains(response, 'id="storage-usage"', count=1)
        self.assertContains(response, "width: 25%")

    def test_an_unlimited_bucket_shows_its_size_without_a_bar(self):
        self._quota(None)
        self._upload("a.txt", 2048)

        response = self.client.get(self.usage_url)

        self.assertContains(response, "2.0\N{NO-BREAK SPACE}KB")
        self.assertNotContains(response, "width:")

    def test_a_quota_of_zero_is_full(self):
        self._quota(0)
        self.assertContains(self.client.get(self.usage_url), "width: 100%")

    def test_signed_out_visitors_are_sent_to_the_login_page(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.usage_url).status_code, 302)
