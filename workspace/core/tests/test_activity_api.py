from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, date, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from knox.models import AuthToken
from rest_framework.test import APIClient

from workspace.core.module_registry import registry
from workspace.core.services.activity import MAX_ACTIVITY_OFFSET
from workspace.photos.activity import PhotosActivityProvider
from workspace.users.services.settings import set_setting

User = get_user_model()

EVENTS = "/api/v1/activity/events"
SOURCES = "/api/v1/activity/sources"
DAILY = "/api/v1/activity/daily-counts"
STATS = "/api/v1/activity/stats"
REGISTRY_FEED = "workspace.core.activity_registry.ActivityRegistry.get_recent_events"


def _event(label, minute, actor=None, **extra):
    return {
        "icon": "image",
        "label": label,
        "description": f"{label}.jpg",
        "timestamp": datetime(2026, 3, 2, 9, minute, tzinfo=UTC),
        "url": "/photos",
        "actor": actor
        and {
            "id": actor.pk,
            "username": actor.username,
            "full_name": actor.get_full_name(),
        },
        **extra,
    }


class ActivityApiCase(TestCase):
    """A caller, and the Photos provider answering what a test hands it."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            username="alice", first_name="Alice", last_name="Martin", password="x"
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

    def photos(self, *, events=(), counts=None, stats=None):
        def page(user_id, limit=10, offset=0, **kwargs):
            return [dict(event) for event in events][offset : offset + limit]

        for name, behaviour in (
            ("get_recent_events", {"side_effect": page}),
            ("get_daily_counts", {"return_value": counts or {}}),
            ("get_stats", {"return_value": stats or {}}),
        ):
            self.stack.enter_context(
                patch.object(PhotosActivityProvider, name, **behaviour)
            )


class ActivityEventsTests(ActivityApiCase):
    def test_requires_auth(self):
        resp = APIClient().get(EVENTS)
        self.assertIn(resp.status_code, (401, 403))

    def test_an_event_names_its_source_and_its_actor_as_small_objects(self):
        self.photos(events=[_event("Photo added", 30, self.user)])

        resp = self.client.get(EVENTS)

        self.assertEqual(resp.status_code, 200)
        photos = registry.get("photos")
        self.assertEqual(
            resp.json(),
            [
                {
                    "icon": "image",
                    "label": "Photo added",
                    "description": "Photo added.jpg",
                    "url": "/photos",
                    "meta_icon": None,
                    "meta_text": None,
                    "created_at": "2026-03-02T09:30:00Z",
                    "source": {
                        "slug": "photos",
                        "label": resp.json()[0]["source"]["label"],
                        "icon": resp.json()[0]["source"]["icon"],
                        "color": photos.color,
                    },
                    "actor": {
                        "id": self.user.pk,
                        "username": "alice",
                        "first_name": "Alice",
                        "last_name": "Martin",
                        "avatar_url": f"/api/v1/users/{self.user.pk}/avatar",
                    },
                }
            ],
        )

    def test_an_event_of_nobody_and_its_second_line(self):
        self.photos(
            events=[_event("Album shared", 5, meta_icon="users", meta_text="Family")]
        )

        [event] = self.client.get(EVENTS).json()

        self.assertIsNone(event["actor"])
        self.assertEqual((event["meta_icon"], event["meta_text"]), ("users", "Family"))

    def test_an_actor_whose_account_is_gone_reads_as_nobody(self):
        gone = User.objects.create_user(username="gone", password="x")
        event = _event("Photo added", 1, gone)
        gone.delete()
        self.photos(events=[event])

        self.assertIsNone(self.client.get(EVENTS).json()[0]["actor"])

    def test_the_feed_is_paged_newest_first(self):
        self.photos(
            events=[_event("Third", 30), _event("Second", 20), _event("First", 10)]
        )

        first = self.client.get(EVENTS, {"limit": 2})
        rest = self.client.get(EVENTS, {"limit": 2, "offset": 2})

        self.assertEqual([e["label"] for e in first.json()], ["Third", "Second"])
        self.assertEqual(first["X-Has-More"], "true")
        self.assertEqual([e["label"] for e in rest.json()], ["First"])
        self.assertEqual(rest["X-Has-More"], "false")

    def test_the_feed_cannot_be_counted(self):
        resp = self.client.get(EVENTS, {"count": "true"})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["count"])

    def test_q_keeps_the_events_holding_the_text(self):
        self.photos(events=[_event("Photo added", 30), _event("Album shared", 20)])

        resp = self.client.get(EVENTS, {"q": "ALBUM"})

        self.assertEqual([e["label"] for e in resp.json()], ["Album shared"])

    def test_several_sources_are_kept_repeated_or_separated_by_commas(self):
        self.photos(events=[_event("Photo added", 30)])

        for query in ("source=photos,files", "source=photos&source=files"):
            with self.subTest(query=query):
                resp = self.client.get(f"{EVENTS}?{query}")
                self.assertEqual([e["label"] for e in resp.json()], ["Photo added"])
        self.assertEqual(self.client.get(EVENTS, {"source": "files"}).json(), [])

    def test_a_source_that_does_not_exist_is_a_400_naming_it(self):
        resp = self.client.get(EVENTS, {"source": "photos,nope"})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["source"])


class WhoseActivityTests(ActivityApiCase):
    def setUp(self):
        super().setUp()
        self.other = User.objects.create_user(username="bob", password="x")

    def _asked(self, **params):
        with patch(REGISTRY_FEED, return_value=[]) as feed:
            resp = self.client.get(EVENTS, params)
        self.assertEqual(resp.status_code, 200, resp.content)
        (user_id,), kwargs = feed.call_args
        return user_id, kwargs["viewer_id"]

    def test_the_callers_own_activity_by_default_and_by_the_word_me(self):
        own = (self.user.pk, None)
        self.assertEqual(self._asked(), own)
        self.assertEqual(self._asked(user="me"), own)
        self.assertEqual(self._asked(user=self.user.pk), own)

    def test_someone_elses_is_read_as_the_caller_may_see_it(self):
        self.assertEqual(self._asked(user=self.other.pk), (self.other.pk, self.user.pk))

    def test_a_user_that_is_not_one_is_a_400_naming_it(self):
        window = {"start": "2026-01-01", "end": "2026-01-31"}
        for path, params in ((EVENTS, {}), (STATS, {}), (DAILY, window)):
            with self.subTest(path=path):
                resp = self.client.get(path, {**params, "user": "abc"})
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), ["user"])


class ActivityDepthTests(ActivityApiCase):
    """An offset past the feed's depth reads no provider: each would load
    offset + limit rows to merge them."""

    def test_an_offset_past_the_depth_is_refused_before_any_read(self):
        with patch(REGISTRY_FEED, return_value=[]) as providers:
            resp = self.client.get(EVENTS, {"offset": MAX_ACTIVITY_OFFSET + 1})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["offset"])
        providers.assert_not_called()

    def test_an_offset_within_the_depth_still_reads(self):
        with patch(REGISTRY_FEED, return_value=[]) as providers:
            resp = self.client.get(EVENTS, {"offset": MAX_ACTIVITY_OFFSET})

        self.assertEqual(resp.status_code, 200)
        providers.assert_called_once()

    def test_a_page_longer_than_the_feed_serves_is_refused_before_any_read(self):
        with patch(REGISTRY_FEED, return_value=[]) as providers:
            resp = self.client.get(EVENTS, {"limit": 101})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["limit"])
        providers.assert_not_called()

    def test_the_longest_page_still_reads(self):
        with patch(REGISTRY_FEED, return_value=[]) as providers:
            resp = self.client.get(EVENTS, {"limit": 100})

        self.assertEqual(resp.status_code, 200)
        providers.assert_called_once()

    def test_the_dashboard_feed_reads_nothing_past_the_depth(self):
        from django.urls import reverse

        self.client.force_login(self.user)
        with patch(REGISTRY_FEED, return_value=[]) as providers:
            resp = self.client.get(
                f"{reverse('dashboard:activity_feed')}?offset=100000000",
                HTTP_X_ALPINE_REQUEST="true",
            )

        self.assertEqual(resp.status_code, 200)
        providers.assert_not_called()


class ActivitySourcesTests(ActivityApiCase):
    def test_the_sources_are_a_bare_array_of_what_publishes_events(self):
        resp = self.client.get(SOURCES)

        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("X-Has-More", resp)
        photos = next(s for s in resp.json() if s["slug"] == "photos")
        self.assertEqual(sorted(photos), ["color", "icon", "label", "slug"])
        self.assertEqual(photos["color"], registry.get("photos").color)


class ActivityDailyCountsTests(ActivityApiCase):
    def test_both_ends_of_the_window_are_required(self):
        resp = self.client.get(DAILY)

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(sorted(resp.json()), ["end", "start"])

    def test_a_day_that_is_not_one_is_a_400_naming_it(self):
        resp = self.client.get(DAILY, {"start": "2026-03-01", "end": "soon"})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["end"])

    def test_a_window_ending_before_it_starts_is_refused(self):
        resp = self.client.get(DAILY, {"start": "2026-03-31", "end": "2026-03-01"})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["end"])

    def test_the_days_with_activity_in_date_order(self):
        self.photos(counts={date(2026, 3, 9): 4, date(2026, 3, 2): 41})

        resp = self.client.get(DAILY, {"start": "2026-03-01", "end": "2026-03-31"})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            [{"date": "2026-03-02", "count": 41}, {"date": "2026-03-09", "count": 4}],
        )


class ActivityDailyCountsTimezoneTests(TestCase):
    """Days are the caller's: an action at 05:00 in Tokyo lands on that
    Tokyo day, whether the browser or a script with a token asks."""

    def setUp(self):
        from workspace.projects.models import TaskEvent
        from workspace.projects.services.projects import create_project
        from workspace.projects.services.tasks import create_task

        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="tokyo", password="x")
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        create_task(create_project(self.user, name="Rocket"), self.user, title="Go")
        # 05:00 on Mar 2 in Tokyo, still Mar 1 in UTC.
        TaskEvent.objects.filter(actor=self.user).update(
            created_at=datetime(2026, 3, 1, 20, 0, tzinfo=UTC)
        )

    def _days(self, client):
        resp = client.get(DAILY, {"start": "2026-03-01", "end": "2026-03-03"})
        self.assertEqual(resp.status_code, 200)
        return [row["date"] for row in resp.json()]

    def test_a_session_counts_on_the_caller_day(self):
        client = APIClient()
        client.force_login(self.user)
        self.assertEqual(self._days(client), ["2026-03-02"])

    def test_a_token_counts_on_the_caller_day(self):
        _, token = AuthToken.objects.create(self.user)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(self._days(client), ["2026-03-02"])


class ActivityStatsTests(ActivityApiCase):
    def test_requires_auth(self):
        resp = APIClient().get(STATS)
        self.assertIn(resp.status_code, (401, 403))

    def test_a_row_per_source_with_numbers(self):
        self.photos(stats={"albums": 3, "photos": 120})

        resp = self.client.get(STATS)

        self.assertEqual(resp.status_code, 200)
        photos = next(row for row in resp.json() if row["source"]["slug"] == "photos")
        self.assertEqual(photos["counts"], {"albums": 3, "photos": 120})
        self.assertEqual(sorted(photos["source"]), ["color", "icon", "label", "slug"])

    def test_a_source_with_no_number_is_left_out(self):
        self.photos(stats={})

        slugs = [row["source"]["slug"] for row in self.client.get(STATS).json()]

        self.assertNotIn("photos", slugs)


@override_settings(PREVIEW_VISIBILITY="staff")
class ActivityApiPreviewModuleVisibilityTests(ActivityApiCase):
    """A preview module hidden from the caller contributes nothing to the
    activity endpoints, and naming it as a source answers like an unknown one."""

    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user(
            username="staff", password="x", is_staff=True
        )
        # No module in preview has an activity provider: put Photos back there.
        self.stack.enter_context(
            patch.dict(
                registry._modules,
                {"photos": replace(registry.get("photos"), preview=True)},
            )
        )
        self.photos(
            events=[_event("photo-event", 30)],
            counts={date(2026, 3, 2): 41},
            stats={"albums": 3},
        )

    def _daily(self):
        return self.client.get(DAILY, {"start": "2026-03-01", "end": "2026-03-31"})

    def test_hidden_source_answers_like_an_unknown_source(self):
        # A refusal quotes the slug it was sent, the one part that may differ.
        def refusal(slug):
            resp = self.client.get(EVENTS, {"source": slug})
            return resp.status_code, resp.content.replace(slug.encode(), b"<slug>")

        self.assertEqual(refusal("photos"), refusal("nope"))
        self.assertEqual(refusal("photos")[0], 400)

    def test_the_feed_and_the_sources_leave_the_hidden_module_out(self):
        self.assertEqual(self.client.get(EVENTS).json(), [])
        self.assertNotIn("photos", [s["slug"] for s in self.client.get(SOURCES).json()])

    def test_daily_counts_leave_the_hidden_module_out(self):
        self.assertEqual(self._daily().json(), [])

    def test_stats_leave_the_hidden_module_out(self):
        slugs = [row["source"]["slug"] for row in self.client.get(STATS).json()]

        self.assertNotIn("photos", slugs)

    def test_staff_still_sees_the_preview_module(self):
        self.client.force_authenticate(user=self.staff)

        events = self.client.get(EVENTS, {"source": "photos"}).json()
        stats = self.client.get(STATS).json()

        self.assertEqual([e["label"] for e in events], ["photo-event"])
        self.assertIn("photos", [s["slug"] for s in self.client.get(SOURCES).json()])
        self.assertEqual(self._daily().json(), [{"date": "2026-03-02", "count": 41}])
        self.assertEqual(
            [row["counts"] for row in stats if row["source"]["slug"] == "photos"],
            [{"albums": 3}],
        )
