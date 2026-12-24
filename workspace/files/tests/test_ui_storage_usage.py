"""The Storage entry of the Files sidebar: the personal bucket at a glance."""

import re
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from workspace.files.models import UserStorageQuota
from workspace.files.services import trash, tree
from workspace.files.services.quota import personal_breakdown
from workspace.files.services.storage_gauge import StorageGauge
from workspace.files.tests.plans import instance_walks

User = get_user_model()

ALPINE = {"X-Alpine-Request": "true"}


class StorageGaugeTests(SimpleTestCase):
    def test_the_level_follows_the_alert_thresholds(self):
        levels = {
            used: StorageGauge(used=used, trashed=0, quota=100).level
            for used in (0, 79, 80, 94, 95, 100, 120)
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
                120: "critical",
            },
        )

    def test_a_bucket_without_a_quota_only_has_a_size(self):
        gauge = StorageGauge(used=2048, trashed=0, quota=None)

        self.assertEqual(gauge.level, "")
        self.assertIsNone(gauge.percent)
        self.assertIsNone(gauge.trashed_percent)
        self.assertEqual(gauge.figures, "2.0\N{NO-BREAK SPACE}KB used")
        self.assertEqual(gauge.summary, gauge.figures)

    def test_the_summary_names_the_trash_only_when_it_holds_something(self):
        clean = StorageGauge(used=1024, trashed=0, quota=4096)
        littered = StorageGauge(used=2048, trashed=1024, quota=4096)

        self.assertNotIn("trash", clean.summary)
        self.assertIn("(25%)", clean.summary)
        self.assertIn("1.0\N{NO-BREAK SPACE}KB of it in the trash", littered.summary)
        self.assertIn("(50%)", littered.summary)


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

        self.assertEqual(response.context["storage_gauge"].used, 2048)
        self.assertEqual(response.context["storage_gauge"].quota, 4096)
        self.assertContains(response, 'id="storage-usage"', count=1)
        self.assertEqual(response.context["storage_gauge"].percent, 50)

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

        self.assertEqual(response.context["storage_gauge"].kept_percent, 95)
        self.assertEqual(response.context["storage_gauge"].trashed_percent, 5)

    @skipUnless(connection.vendor == "sqlite", "SQLite query plans")
    def test_measuring_the_bucket_does_not_walk_the_instance(self):
        self.assertEqual(instance_walks(lambda: personal_breakdown(self.user)), [])

    def test_a_folder_navigation_does_not_measure_the_bucket(self):
        response = self.client.get(reverse("files_ui:index"), headers=ALPINE)

        self.assertNotIn("storage_gauge", response.context)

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


class SharedStorageBarTests(TestCase):
    """Every page showing the personal bucket draws the same bar."""

    def test_the_pages_agree_on_the_bar(self):
        user = User.objects.create_user(username="gauge", password="pw")
        UserStorageQuota.objects.create(user=user, quota_bytes=4096)
        for name, size in (("kept.txt", 2048), ("trashed.txt", 1024)):
            content = ContentFile(b"x" * size, name=name)
            node = tree.create_file(user, name, content=content)
        trash.soft_delete(node)
        self.client.force_login(user)

        bars = {}
        for url, headers in (
            (reverse("files_ui:storage_usage"), ALPINE),
            (reverse("files_ui:storage"), ALPINE),
            (reverse("dashboard:index"), {}),
            (reverse("users_ui:settings"), {}),
        ):
            page = self.client.get(url, headers=headers).content.decode()
            self.assertEqual(page.count("data-storage-fill"), 1, url)
            end = page.index("data-storage-fill")
            bars[url] = re.findall(r'(?:class|style)="[^"]*"', page[end:])[:4]

        self.assertEqual(len({tuple(bar) for bar in bars.values()}), 1, bars)
        self.assertIn('style="width: 50%"', bars[reverse("files_ui:storage_usage")])
        self.assertIn('style="width: 25%"', bars[reverse("files_ui:storage_usage")])
