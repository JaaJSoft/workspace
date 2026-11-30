from datetime import UTC, datetime

from django.core.cache import cache
from knox.models import AuthToken
from rest_framework.test import APITestCase

from workspace.ai.models import ScheduledMessage
from workspace.users.services.settings import set_setting

from .test_bot_task_ownership import BotTaskOwnershipMixin


class ScheduledMessageTimezoneTests(BotTaskOwnershipMixin, APITestCase):
    """A time written without an offset is the creator's wall clock, also
    when a script sends it with a token."""

    def setUp(self):
        super().setUp()
        set_setting(self.alice, "core", "timezone", "Asia/Tokyo")
        self.schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.alice,
            prompt="Summarize my inbox.",
            kind=ScheduledMessage.Kind.ONCE,
            scheduled_at=self.soon,
            next_run_at=self.soon,
        )

    def tearDown(self):
        cache.clear()

    def test_a_naive_time_is_read_on_the_creator_clock(self):
        _, token = AuthToken.objects.create(self.alice)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

        resp = self.client.patch(
            f"/api/v1/chat/schedules/{self.schedule.uuid}",
            {"scheduled_at": "2030-01-07T09:00"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["next_run_at"], "2030-01-07T00:00:00Z")
        self.schedule.refresh_from_db()
        self.assertEqual(
            self.schedule.next_run_at, datetime(2030, 1, 7, 0, 0, tzinfo=UTC)
        )
