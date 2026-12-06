"""Expired sessions are purged from the database store."""

from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore as DatabaseStore
from django.contrib.sessions.models import Session
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from workspace.core.tasks import purge_expired_sessions


@override_settings(SESSION_ENGINE="django.contrib.sessions.backends.db")
class PurgeExpiredSessionsTests(TestCase):
    def _session(self, expires_in):
        store = DatabaseStore()
        store["user"] = "alice"
        store.create()
        Session.objects.filter(session_key=store.session_key).update(
            expire_date=timezone.now() + expires_in
        )
        return store.session_key

    def test_an_expired_session_goes_and_a_live_one_stays(self):
        expired = self._session(timedelta(minutes=-1))
        live = self._session(timedelta(days=1))

        purge_expired_sessions()

        self.assertFalse(Session.objects.filter(session_key=expired).exists())
        self.assertTrue(Session.objects.filter(session_key=live).exists())


class PurgeExpiredSessionsCacheEngineTests(SimpleTestCase):
    @override_settings(SESSION_ENGINE="django.contrib.sessions.backends.cache")
    def test_a_cache_engine_has_nothing_to_purge(self):
        purge_expired_sessions()


class PurgeExpiredSessionsScheduleTests(SimpleTestCase):
    def test_runs_daily_from_beat(self):
        entry = settings.CELERY_BEAT_SCHEDULE["purge-expired-sessions"]
        self.assertEqual(entry["task"], "core.purge_expired_sessions")
        self.assertEqual(entry["schedule"].day_of_week, set(range(7)))
