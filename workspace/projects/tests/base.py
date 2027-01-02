from contextlib import contextmanager
from datetime import UTC, date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.utils import timezone

from workspace.projects.models import ProjectMember
from workspace.projects.services.members import add_member
from workspace.projects.services.projects import create_project

User = get_user_model()


@contextmanager
def tokyo_day_ahead_of_utc():
    """Freeze the clock where it is already tomorrow in Tokyo, the active
    zone, and give that local date."""
    now = datetime(2026, 3, 2, 20, 0, tzinfo=UTC)
    with (
        mock.patch("django.utils.timezone.now", return_value=now),
        timezone.override(ZoneInfo("Asia/Tokyo")),
    ):
        yield date(2026, 3, 3)


class ProjectTestMixin:
    """Creates admin/member/outsider users and one kanban project."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin1", email="admin1@test.com", password="pass123"
        )
        self.member = User.objects.create_user(
            username="member1", email="member1@test.com", password="pass123"
        )
        self.outsider = User.objects.create_user(
            username="outsider1", email="outsider1@test.com", password="pass123"
        )
        self.project = create_project(self.admin, name="Website")
        self.membership = add_member(self.project, self.member)
        self.admin_membership = ProjectMember.objects.get(
            project=self.project, user=self.admin
        )
