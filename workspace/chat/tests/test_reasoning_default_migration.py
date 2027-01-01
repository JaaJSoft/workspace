import importlib
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase

from workspace.users.models import UserSetting

# The module name starts with a digit: not reachable with a plain import.
migration = importlib.import_module(
    "workspace.chat.migrations.0037_reasoning_effort_has_a_default"
)

User = get_user_model()


class ReasoningEffortHasADefaultTests(TestCase):
    def _migrated(self, value):
        user = User.objects.create_user(username=f"user{User.objects.count()}")
        row = UserSetting.objects.create(
            user=user, module="chat", key="preferences", value=value
        )
        migration.forwards(apps, SimpleNamespace(connection=connection))
        row.refresh_from_db()
        return row.value

    def test_the_old_default_goes_and_the_rest_stays(self):
        self.assertEqual(
            self._migrated({"reasoningEffort": "auto", "compactMessageView": True}),
            {"compactMessageView": True},
        )

    def test_a_level_somebody_picked_stays(self):
        for value in ({"reasoningEffort": "none"}, {"compactMessageView": True}, None):
            with self.subTest(value=value):
                self.assertEqual(self._migrated(value), value)
