"""Tests for workspace.core.services.search - the shared unified-search path.

The API view and the assistant's `search_everything` tool both go through
these helpers, so the visibility filter is pinned here rather than once per
caller.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from workspace.core.module_registry import CommandInfo, ModuleInfo, SearchScope
from workspace.core.services.search import (
    list_commands,
    search_modules,
    search_types,
)

User = get_user_model()


def _module(slug, preview=False):
    return ModuleInfo(
        name=slug.title(),
        slug=slug,
        description="",
        icon="i",
        color="indigo",
        url=f"/{slug}",
        preview=preview,
    )


def _command(slug):
    return CommandInfo(
        name=slug.title(),
        keywords=[],
        icon="i",
        url=f"/{slug}",
        kind="navigate",
        module_slug=slug,
    )


class SearchModulesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="alice", password="pass")

    @patch("workspace.core.services.search.registry")
    def test_short_query_never_reaches_the_providers(self, mock_registry):
        self.assertEqual(search_modules("a", self.user), [])
        self.assertEqual(search_modules("  ", self.user), [])
        mock_registry.search.assert_not_called()

    @patch("workspace.core.services.search.registry")
    def test_query_is_stripped_and_limit_forwarded_per_provider(self, mock_registry):
        mock_registry.search.return_value = []

        search_modules("  alpha  ", self.user, limit=4)

        mock_registry.search.assert_called_once_with(
            "alpha", self.user, 4, scope=SearchScope.ALL, types=None
        )

    @patch("workspace.core.services.search.registry")
    def test_scope_is_forwarded_to_the_providers(self, mock_registry):
        mock_registry.search.return_value = []

        search_modules("alpha", self.user, scope=SearchScope.MINE)

        mock_registry.search.assert_called_once_with(
            "alpha", self.user, 10, scope=SearchScope.MINE, types=None
        )

    @patch("workspace.core.services.search.registry")
    def test_the_kinds_asked_for_are_forwarded_to_the_registry(self, mock_registry):
        mock_registry.search.return_value = []

        search_modules("alpha", self.user, types=["files", "notes"])

        mock_registry.search.assert_called_once_with(
            "alpha", self.user, 10, scope=SearchScope.ALL, types=["files", "notes"]
        )

    @override_settings(PREVIEW_VISIBILITY="none")
    def test_the_kinds_of_a_hidden_module_are_not_among_the_ones_to_ask_for(self):
        from workspace.core.module_registry import registry

        kinds = search_types(self.user)

        self.assertIn("files", kinds)
        for provider in registry.search_providers():
            hidden = registry.get(provider.module_slug).preview
            self.assertEqual(provider.slug in kinds, not hidden, provider.slug)

    @override_settings(PREVIEW_VISIBILITY="none")
    @patch("workspace.core.services.module_visibility.registry")
    @patch("workspace.core.services.search.registry")
    def test_hits_from_modules_the_user_cannot_see_are_dropped(
        self, mock_registry, mock_visibility_registry
    ):
        mock_registry.refinements.return_value = {}
        mock_registry.search.return_value = [
            {
                "uuid": "u1",
                "provider_slug": "files",
                "module_slug": "files",
                "name": "doc",
            },
            {
                "uuid": "u2",
                "provider_slug": "lab",
                "module_slug": "lab",
                "name": "secret",
            },
        ]
        mock_visibility_registry.get.side_effect = lambda slug: _module(
            slug, preview=slug == "lab"
        )

        hits = search_modules("alpha", self.user)

        self.assertEqual([h["name"] for h in hits], ["doc"])


class SearchCommandsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="bob", password="pass")

    @patch("workspace.core.services.search.registry")
    def test_without_a_query_every_command_is_listed(self, mock_registry):
        mock_registry.get_active_commands.return_value = [_command("files")]

        commands = list_commands(self.user, "  ")

        self.assertEqual([c.module_slug for c in commands], ["files"])
        mock_registry.search_commands.assert_not_called()

    @override_settings(PREVIEW_VISIBILITY="none")
    @patch("workspace.core.services.module_visibility.registry")
    @patch("workspace.core.services.search.registry")
    def test_commands_of_a_hidden_module_are_left_out(
        self, mock_registry, mock_visibility_registry
    ):
        mock_registry.search_commands.return_value = [
            _command("files"),
            _command("lab"),
        ]
        mock_visibility_registry.get.side_effect = lambda slug: _module(
            slug, preview=slug == "lab"
        )

        commands = list_commands(self.user, "fil")

        mock_registry.search_commands.assert_called_once_with("fil")
        self.assertEqual([c.url for c in commands], ["/files"])


def _hit(uuid, provider_slug, module_slug=None):
    return {
        "uuid": uuid,
        "provider_slug": provider_slug,
        "module_slug": module_slug or provider_slug,
        "name": f"{provider_slug}-{uuid}",
        "url": f"/{provider_slug}/{uuid}",
    }


class SearchModulesRefinementTests(TestCase):
    """A provider that refines another wins the row they both answer with."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="carol", password="pass")

    @patch("workspace.core.services.search.registry")
    def test_the_refining_provider_supersedes_the_one_it_refines(self, mock_registry):
        mock_registry.refinements.return_value = {"notes": frozenset({"files"})}
        mock_registry.search.return_value = [_hit("u1", "files"), _hit("u1", "notes")]

        hits = search_modules("alpha", self.user)

        self.assertEqual([h["provider_slug"] for h in hits], ["notes"])

    @patch("workspace.core.services.search.registry")
    def test_the_same_uuid_from_unrelated_providers_is_left_alone(self, mock_registry):
        mock_registry.refinements.return_value = {"notes": frozenset({"files"})}
        mock_registry.search.return_value = [_hit("u1", "mail"), _hit("u1", "chat")]

        hits = search_modules("alpha", self.user)

        self.assertEqual([h["provider_slug"] for h in hits], ["mail", "chat"])

    @patch("workspace.core.services.search.registry")
    def test_a_row_only_the_refined_provider_answers_with_is_kept(self, mock_registry):
        mock_registry.refinements.return_value = {"notes": frozenset({"files"})}
        mock_registry.search.return_value = [_hit("u1", "files"), _hit("u2", "notes")]

        hits = search_modules("alpha", self.user)

        self.assertEqual([h["uuid"] for h in hits], ["u1", "u2"])

    @patch("workspace.core.services.search.is_module_slug_visible")
    @patch("workspace.core.services.search.registry")
    def test_the_refined_row_survives_when_the_refining_module_is_hidden(
        self, mock_registry, mock_visible
    ):
        mock_registry.refinements.return_value = {"notes": frozenset({"files"})}
        mock_registry.search.return_value = [_hit("u1", "files"), _hit("u1", "notes")]
        mock_visible.side_effect = lambda user, slug: slug != "notes"

        hits = search_modules("alpha", self.user)

        self.assertEqual([h["provider_slug"] for h in hits], ["files"])
