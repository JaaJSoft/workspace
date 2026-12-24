"""Bucket totals: what counts, against which bucket, and who agrees on it."""

from unittest import skipUnless

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.checks import run_checks
from django.core.files.base import ContentFile
from django.db import connection
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from workspace.files.models import (
    File,
    GroupStorageQuota,
    StorageUsage,
    UserStorageQuota,
)
from workspace.files.services import quota, trash, tree
from workspace.files.services.hard_delete import hard_delete_tree

User = get_user_model()

MB = 1024 * 1024


class BucketUsageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="usage", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")
        self.group = Group.objects.create(name="Design")
        self.user.groups.add(self.group)
        self.group_root = tree.create_folder(self.user, "Design", group=self.group)

    def _upload(self, name, payload, parent=None, owner=None):
        return tree.create_file(
            owner or self.user,
            name,
            parent=parent,
            content=ContentFile(payload, name=name),
        )

    def test_personal_usage_sums_live_personal_files(self):
        self._upload("a.txt", b"12345")
        self._upload("b.txt", b"123")
        self.assertEqual(quota.personal_usage(self.user), 8)

    def test_markdown_notes_count(self):
        self._upload("note.md", b"# hello")
        self.assertEqual(quota.personal_usage(self.user), 7)

    def test_trashed_files_keep_counting(self):
        f = self._upload("a.txt", b"12345")
        trash.soft_delete(f)
        self.assertEqual(quota.personal_usage(self.user), 5)

    def test_hard_deleting_frees_the_bucket(self):
        f = self._upload("a.txt", b"12345")
        hard_delete_tree(f)
        self.assertEqual(quota.personal_usage(self.user), 0)

    def test_group_files_count_against_the_group_only(self):
        self._upload("team.txt", b"1234567890", parent=self.group_root)
        self.assertEqual(quota.group_usage(self.group), 10)
        self.assertEqual(quota.personal_usage(self.user), 0)

    def test_folders_do_not_count(self):
        tree.create_folder(self.user, "empty")
        self.assertEqual(quota.personal_usage(self.user), 0)

    def test_a_folder_row_with_a_size_still_does_not_count(self):
        File.objects.create(
            owner=self.user,
            name="empty",
            node_type=File.NodeType.FOLDER,
            size=999,
        )
        self.assertEqual(quota.personal_usage(self.user), 0)

    def test_every_file_lands_in_exactly_one_bucket(self):
        self._upload("a.txt", b"12345")
        self._upload("note.md", b"# hello")
        trashed = self._upload("gone.txt", b"999")
        trash.soft_delete(trashed)
        self._upload("team.txt", b"1234567890", parent=self.group_root)
        self._upload("theirs.txt", b"77", owner=self.other)

        buckets = (
            quota.personal_usage(self.user)
            + quota.personal_usage(self.other)
            + quota.group_usage(self.group)
        )
        whole_tree = File.objects.filter(node_type=File.NodeType.FILE).aggregate(
            total=Sum("size")
        )["total"]
        self.assertEqual(buckets, whole_tree)


@override_settings(STORAGE_QUOTA_BYTES=10 * MB)
class RemainingBytesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="remaining", password="pw")
        self.group = Group.objects.create(name="Design")

    def test_personal_remaining_is_quota_minus_usage(self):
        tree.create_file(
            self.user, "a.txt", content=ContentFile(b"x" * 1024, name="a.txt")
        )
        self.assertEqual(
            quota.remaining_bytes(owner=self.user, group=None), 10 * MB - 1024
        )

    def test_unlimited_group_has_no_remaining_figure(self):
        self.assertIsNone(quota.remaining_bytes(owner=self.user, group=self.group))

    def test_bucket_state_reports_usage_and_limit(self):
        self.assertEqual(quota.bucket_state(owner=self.user, group=None), (0, 10 * MB))
        used, limit = quota.bucket_state(owner=self.user, group=self.group)
        self.assertEqual(used, 0)
        self.assertIsNone(limit)


class SurfacesAgreeTests(TestCase):
    """The gauge, the WebDAV report and the insights panel must not diverge."""

    def setUp(self):
        self.user = User.objects.create_user(username="surfaces", password="pw")
        tree.create_file(
            self.user, "a.txt", content=ContentFile(b"x" * 2048, name="a.txt")
        )
        trashed = tree.create_file(
            self.user, "b.txt", content=ContentFile(b"y" * 512, name="b.txt")
        )
        trash.soft_delete(trashed)

    def test_storage_analysis_reports_the_bucket_usage(self):
        from workspace.files.services.storage_analysis import analyze_storage

        analysis = analyze_storage(self.user, None)
        self.assertEqual(analysis["quota_used"], quota.personal_usage(self.user))
        self.assertEqual(analysis["quota"], quota.effective_quota(self.user))
        self.assertEqual(
            (analysis["quota_used"], analysis["trash"]["size"]),
            quota.personal_breakdown(self.user),
        )


class UsageQueryCountTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="counted", password="pw")
        self.group = Group.objects.create(name="Design")

    def test_each_bucket_total_is_a_single_aggregate(self):
        with self.assertNumQueries(1):
            quota.personal_usage(self.user)
        with self.assertNumQueries(1):
            quota.group_usage(self.group)

    def test_a_total_and_its_trash_come_from_one_statement(self):
        """Read apart, a write in between shows more trash than there are files."""
        with self.assertNumQueries(1):
            quota.personal_breakdown(self.user)
        with self.assertNumQueries(1):
            quota.group_breakdown(self.group)

    def test_remaining_costs_one_lookup_and_one_counter_read(self):
        quota.remaining_bytes(owner=self.user, group=None)  # seeds the counter
        with self.assertNumQueries(2):
            quota.remaining_bytes(owner=self.user, group=None)

    def test_the_first_check_of_a_bucket_seeds_its_counter_once(self):
        with self.assertNumQueries(7):
            # Quota lookup, counter miss, savepoint, aggregate, insert,
            # release, counter read.
            quota.remaining_bytes(owner=self.user, group=None)
        self.assertTrue(StorageUsage.objects.filter(owner=self.user).exists())

    def test_an_unlimited_bucket_skips_the_aggregate(self):
        with self.assertNumQueries(1):
            quota.remaining_bytes(owner=self.user, group=self.group)


class GroupLabelQueryCountTests(TestCase):
    """Naming a group given only its pk costs a query - a refusal may pay it.

    Callers on hot paths (``update_content``, WebDAV PROPFIND) hand over
    ``group_id``, so passing a ``Group`` instance here would hide the lookup.
    """

    def setUp(self):
        self.user = User.objects.create_user(username="labelled", password="pw")
        self.group = Group.objects.create(name="Design")

    def test_an_allowed_write_never_names_the_group(self):
        GroupStorageQuota.objects.create(group=self.group, quota_bytes=10 * MB)
        quota.remaining_bytes(owner=self.user.pk, group=self.group.pk)
        with self.assertNumQueries(2):
            quota.check_write_allowed(
                owner=self.user.pk, group=self.group.pk, additional_bytes=1
            )

    def test_a_refused_write_names_the_group(self):
        GroupStorageQuota.objects.create(group=self.group, quota_bytes=1)
        quota.remaining_bytes(owner=self.user.pk, group=self.group.pk)
        with self.assertNumQueries(3), self.assertRaises(quota.QuotaExceeded) as caught:
            quota.check_write_allowed(
                owner=self.user.pk, group=self.group.pk, additional_bytes=10 * MB
            )
        self.assertIn("Design", str(caught.exception.detail))

    def test_remaining_bytes_on_an_unlimited_group_pk_is_one_query(self):
        with self.assertNumQueries(1):
            quota.remaining_bytes(owner=self.user.pk, group=self.group.pk)


@override_settings(STORAGE_QUOTA_BYTES=10 * MB)
class GaugeContextTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="gauge", password="pw")
        self.client.force_login(self.user)
        tree.create_file(
            self.user, "note.md", content=ContentFile(b"# hello", name="note.md")
        )
        trashed = tree.create_file(
            self.user, "gone.txt", content=ContentFile(b"12345", name="gone.txt")
        )
        trash.soft_delete(trashed)

    def test_the_dashboard_gauge_uses_the_bucket_usage(self):
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.context["storage_gauge"].used, 12)
        self.assertEqual(response.context["storage_gauge"].quota, 10 * MB)
        self.assertEqual(response.context["storage_gauge"].percent, 0)

    def test_the_settings_gauge_uses_the_bucket_usage(self):
        response = self.client.get(reverse("users_ui:settings"))
        self.assertEqual(response.context["storage_gauge"].used, 12)

    def test_an_unlimited_user_gets_a_null_quota(self):
        UserStorageQuota.objects.create(user=self.user, quota_bytes=None)
        response = self.client.get(reverse("dashboard:index"))
        self.assertIsNone(response.context["storage_gauge"].quota)
        self.assertIsNone(response.context["storage_gauge"].percent)
        self.assertNotContains(response, "data-storage-fill")

    def test_the_percent_clamps_at_100_when_usage_exceeds_quota(self):
        UserStorageQuota.objects.create(user=self.user, quota_bytes=5)
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.context["storage_gauge"].percent, 100)

    def test_a_zero_quota_renders_as_full_not_unlimited(self):
        UserStorageQuota.objects.create(user=self.user, quota_bytes=0)
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.context["storage_gauge"].quota, 0)
        self.assertEqual(response.context["storage_gauge"].percent, 100)


@skipUnless(connection.vendor == "sqlite", "SQLite query plans")
class BucketUsageIndexTests(TestCase):
    """The bucket sums read an index alone, never the table, on SQLite too."""

    def setUp(self):
        self.user = User.objects.create_user(username="usage", password="pw")
        self.group = Group.objects.create(name="Design")

    def _plan(self, call):
        with CaptureQueriesContext(connection) as captured:
            call()
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN QUERY PLAN " + captured.captured_queries[-1]["sql"])
            return " ".join(row[-1] for row in cursor.fetchall())

    def test_personal_usage_is_answered_from_its_index(self):
        plan = self._plan(lambda: quota.personal_usage(self.user))
        self.assertIn("COVERING INDEX file_personal_usage", plan)

    def test_group_usage_is_answered_from_its_index(self):
        plan = self._plan(lambda: quota.group_usage(self.group))
        self.assertIn("COVERING INDEX file_group_usage", plan)

    def test_the_breakdowns_keep_the_totals_on_their_index(self):
        personal = self._plan(lambda: quota.personal_breakdown(self.user))
        group = self._plan(lambda: quota.group_breakdown(self.group))
        self.assertIn("COVERING INDEX file_personal_usage", personal)
        self.assertIn("COVERING INDEX file_group_usage", group)

    def test_no_index_relies_on_include(self):
        warnings = run_checks(app_configs=[apps.get_app_config("files")])
        self.assertEqual([w for w in warnings if w.id == "models.W040"], [])
