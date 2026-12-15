"""The command palette every page embeds."""

from dataclasses import replace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.utils import translation

from workspace.core.context_processors import workspace_modules
from workspace.core.module_registry import registry
from workspace.core.serializers import CommandSerializer

User = get_user_model()


class CommandPaletteTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="camille", password="x")
        recent = next(
            command
            for command in registry.get_active_commands()
            if command.url == "/files?recent=1"
        )
        # A command of its own: no palette read before this test answers for it.
        self.command = replace(recent)
        commands = patch.object(registry, "_commands", [self.command])
        commands.start()
        self.addCleanup(commands.stop)

    def tearDown(self):
        cache.clear()

    def _palette(self, user):
        request = RequestFactory().get("/")
        request.user = user
        return workspace_modules(request)["workspace_commands"]()

    def test_the_commands_are_read_once_for_every_page_showing_them(self):
        reader = User.objects.create_user(username="dana", password="x")

        with patch.object(
            CommandSerializer,
            "to_representation",
            autospec=True,
            side_effect=CommandSerializer.to_representation,
        ) as read:
            first = self._palette(self.user)
            again = self._palette(self.user)
            other = self._palette(reader)

        self.assertEqual([command["url"] for command in first], ["/files?recent=1"])
        self.assertEqual(again, first)
        self.assertEqual(other, first)
        self.assertEqual(read.call_count, 1)

    def test_each_reader_gets_the_palette_in_their_language(self):
        with translation.override("fr"):
            french = self._palette(self.user)
        with translation.override("en"):
            english = self._palette(self.user)

        self.assertEqual(
            [(command["name"], command["module"]["name"]) for command in french],
            [("Fichiers récents", "Fichiers")],
        )
        self.assertEqual(
            [(command["name"], command["module"]["name"]) for command in english],
            [("Recent files", "Files")],
        )

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_the_commands_of_a_preview_module_reach_its_audience_only(self):
        staff = User.objects.create_user(username="sam", password="x", is_staff=True)
        previewed = replace(registry.get("files"), preview=True)

        with patch.dict(registry._modules, {"files": previewed}):
            hidden = self._palette(self.user)
            shown = self._palette(staff)
        released = self._palette(self.user)

        self.assertEqual(hidden, [])
        self.assertEqual([command["url"] for command in shown], ["/files?recent=1"])
        self.assertEqual(released, shown)

    def test_a_module_the_registry_replaces_is_read_again(self):
        self._palette(self.user)
        recolored = replace(registry.get("files"), color="rose")

        with patch.dict(registry._modules, {"files": recolored}):
            palette = self._palette(self.user)

        self.assertEqual([command["module"]["color"] for command in palette], ["rose"])
