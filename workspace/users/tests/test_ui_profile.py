from dataclasses import replace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from workspace.core.module_registry import registry

User = get_user_model()


class ProfileAsyncFeedTests(TestCase):
    """The profile page defers its activity feed to an async load, mirroring
    the dashboard, so the initial render skips the per-provider feed fan-out."""

    def setUp(self):
        self.user = User.objects.create_user(username="profuser", password="pass123")
        self.client.login(username="profuser", password="pass123")

    def tearDown(self):
        cache.clear()

    @patch("workspace.users.ui.views.get_recent_events")
    def test_does_not_compute_feed_on_initial_render(self, mock_events):
        mock_events.return_value = []
        resp = self.client.get(reverse("users_ui:profile"))
        self.assertEqual(resp.status_code, 200)
        mock_events.assert_not_called()

    def test_renders_async_feed_loader(self):
        resp = self.client.get(reverse("users_ui:profile"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="profile-activity"')
        self.assertContains(resp, "$ajax(feedUrl, { target: $el.id })")

    def test_activity_card_reads_the_profile_feed(self):
        resp = self.client.get(reverse("users_ui:profile"))
        feed_url = reverse(
            "users_ui:profile_activity_feed", kwargs={"username": "profuser"}
        )
        reload_url = reverse(
            "users_ui:profile_by_username", kwargs={"username": "profuser"}
        )
        self.assertContains(resp, f"return '{feed_url}' + ")
        self.assertContains(resp, "activityTab: 'all'")
        self.assertRegex(
            resp.content.decode(), rf'(?s)x-ref="feedFailed".*?href="{reload_url}"'
        )


class ProfileActivityVisibilityTests(TestCase):
    """The profile activity tabs must follow the *viewer*'s module visibility:
    a staff-restricted preview module must not appear for a non-staff viewer,
    on any profile. Uses the real registries, with the projects module forced
    into preview for the duration (no real module ships as preview right now)."""

    def setUp(self):
        mods = dict(registry._modules)
        mods["projects"] = replace(mods["projects"], preview=True)
        patcher = patch.object(registry, "_modules", mods)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.normal = User.objects.create_user(username="visnorm", password="pass123")
        self.staff = User.objects.create_user(
            username="visstaff", password="pass123", is_staff=True
        )

    def tearDown(self):
        cache.clear()

    def _source_slugs(self, resp):
        return [s["slug"] for s in resp.context["activity_sources"]]

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_preview_tab_hidden_from_normal_viewer_on_own_profile(self):
        self.client.login(username="visnorm", password="pass123")
        resp = self.client.get(reverse("users_ui:profile"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("projects", self._source_slugs(resp))

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_preview_tab_visible_to_staff_viewer(self):
        self.client.login(username="visstaff", password="pass123")
        resp = self.client.get(reverse("users_ui:profile"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("projects", self._source_slugs(resp))

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_visibility_follows_viewer_not_profile_owner(self):
        # A normal user viewing a staff member's profile must still not see
        # the preview tab: the filter keys off who is looking, not whose
        # profile it is.
        self.client.login(username="visnorm", password="pass123")
        resp = self.client.get(
            reverse(
                "users_ui:profile_by_username",
                kwargs={"username": "visstaff"},
            )
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("projects", self._source_slugs(resp))

    @override_settings(PREVIEW_VISIBILITY="staff")
    @patch("workspace.users.ui.views.get_sources")
    @patch("workspace.users.ui.views.get_recent_events")
    def test_feed_partial_forwards_viewer_to_service(self, mock_events, mock_sources):
        mock_events.return_value = []
        mock_sources.return_value = []
        self.client.login(username="visnorm", password="pass123")

        resp = self.client.get(
            reverse(
                "users_ui:profile_activity_feed",
                kwargs={"username": "visstaff"},
            ),
            HTTP_X_ALPINE_REQUEST="true",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_events.call_args.kwargs["visible_to"], self.normal)
        mock_sources.assert_called_once_with(self.normal)

    def _patch_projects_provider(self):
        from workspace.projects.activity import ProjectsActivityProvider

        today = timezone.localdate()
        for name, value in (
            ("get_daily_counts", {today: 41}),
            ("get_stats", {"total_tasks": 7}),
        ):
            patcher = patch.object(ProjectsActivityProvider, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _profiles_seen_by_normal_viewer(self):
        self._patch_projects_provider()
        self.client.login(username="visnorm", password="pass123")
        for url in (
            reverse("users_ui:profile"),
            reverse("users_ui:profile_by_username", kwargs={"username": "visstaff"}),
        ):
            cache.clear()
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            yield url, resp

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_hidden_preview_module_left_out_of_usage_stats(self):
        for url, resp in self._profiles_seen_by_normal_viewer():
            with self.subTest(url=url):
                self.assertNotIn("projects", resp.context["activity_stats"])

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_hidden_preview_module_left_out_of_heatmap(self):
        for url, resp in self._profiles_seen_by_normal_viewer():
            with self.subTest(url=url):
                self.assertEqual(resp.context["heatmap"]["total_contributions"], 0)

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_preview_module_counted_for_a_viewer_who_can_see_it(self):
        self._patch_projects_provider()
        self.client.login(username="visstaff", password="pass123")
        resp = self.client.get(reverse("users_ui:profile"))
        self.assertEqual(resp.context["activity_stats"]["projects"], {"total_tasks": 7})
        self.assertEqual(resp.context["heatmap"]["total_contributions"], 41)


class ProfileHeatmapTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="heatuser", password="pass123")
        self.client.login(username="heatuser", password="pass123")

    def tearDown(self):
        cache.clear()

    def test_profile_page_renders_heatmap(self):
        resp = self.client.get(reverse("users_ui:profile"))
        self.assertEqual(resp.status_code, 200)
        heatmap = resp.context["heatmap"]
        self.assertEqual(len(heatmap["weeks"]), 52)
        self.assertEqual(len(heatmap["month_labels"]), 52)
        self.assertEqual(heatmap["total_contributions"], 0)

    def test_daily_counts_fan_out_runs_once_across_repeat_views(self):
        """The per-provider 12-month aggregate fan-out is cached: a second
        profile render within the TTL must not hit the providers again."""
        with patch(
            "workspace.core.services.activity.activity_registry"
        ) as mock_registry:
            mock_registry.get_daily_counts.return_value = {}
            mock_registry.get_stats.return_value = {}
            self.client.get(reverse("users_ui:profile"))
            self.client.get(reverse("users_ui:profile"))
            self.assertEqual(mock_registry.get_daily_counts.call_count, 1)


class SettingsQueryBudgetTests(TestCase):
    """The settings page render, on a cold cache."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="settingsbudget", password="pw")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def test_settings_render_stays_within_its_query_budget(self):
        # 2 of these belong to the storage gauge (usage aggregate + quota row).
        with self.assertNumQueries(24):
            resp = self.client.get(reverse("users_ui:settings"))
        self.assertEqual(resp.status_code, 200)


class SettingsUsageTabTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="usageuser", password="pass123")
        self.client.login(username="usageuser", password="pass123")

    def tearDown(self):
        cache.clear()

    @patch("workspace.users.ui.views.get_usage_stats")
    def test_usage_tab_renders_the_counts(self, mock_stats):
        mock_stats.return_value = {"files": {"total_files": 1234}}
        resp = self.client.get(reverse("users_ui:settings"))
        self.assertRegex(resp.content.decode(), r">\s*1,234\s*<")
