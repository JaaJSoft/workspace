import importlib.util
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection
from django.template import Context, Template
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from workspace.core.context_processors import workspace_modules
from workspace.core.module_registry import CommandInfo, ModuleInfo, registry
from workspace.core.services.module_visibility import (
    current_module,
    filter_visible_commands,
    hidden_module_slugs,
    is_module_slug_visible,
    owning_module,
    user_can_see_module,
    visible_modules,
)

User = get_user_model()


def _module(slug="x", preview=False, active=True):
    return ModuleInfo(
        name=slug.title(),
        slug=slug,
        description="",
        icon="i",
        color="indigo",
        url=f"/{slug}",
        active=active,
        preview=preview,
    )


class UserCanSeeModuleTests(TestCase):
    def setUp(self):
        self.normal = User.objects.create_user(username="n", password="x")
        self.staff = User.objects.create_user(username="s", password="x", is_staff=True)
        self.admin = User.objects.create_superuser(username="a", password="x")

    def test_non_preview_visible_to_everyone(self):
        m = _module(preview=False)
        for u in (self.normal, self.staff, self.admin, AnonymousUser()):
            self.assertTrue(user_can_see_module(u, m))

    @override_settings(PREVIEW_VISIBILITY="all")
    def test_preview_all(self):
        m = _module(preview=True)
        self.assertTrue(user_can_see_module(self.normal, m))
        self.assertTrue(user_can_see_module(self.staff, m))
        self.assertTrue(user_can_see_module(self.admin, m))

    @override_settings(PREVIEW_VISIBILITY="staff")
    def test_preview_staff(self):
        m = _module(preview=True)
        self.assertFalse(user_can_see_module(self.normal, m))
        self.assertTrue(user_can_see_module(self.staff, m))
        self.assertTrue(user_can_see_module(self.admin, m))

    @override_settings(PREVIEW_VISIBILITY="admin")
    def test_preview_admin(self):
        m = _module(preview=True)
        self.assertFalse(user_can_see_module(self.normal, m))
        self.assertFalse(user_can_see_module(self.staff, m))
        self.assertTrue(user_can_see_module(self.admin, m))

    @override_settings(PREVIEW_VISIBILITY="none")
    def test_preview_none_hidden_from_all(self):
        m = _module(preview=True)
        self.assertFalse(user_can_see_module(self.normal, m))
        self.assertFalse(user_can_see_module(self.staff, m))
        self.assertFalse(user_can_see_module(self.admin, m))

    @override_settings(PREVIEW_VISIBILITY="garbage")
    def test_invalid_setting_falls_back_to_staff(self):
        m = _module(preview=True)
        self.assertFalse(user_can_see_module(self.normal, m))
        self.assertTrue(user_can_see_module(self.staff, m))


class VisibleModulesTests(TestCase):
    def setUp(self):
        self.normal = User.objects.create_user(username="n", password="x")

    @override_settings(PREVIEW_VISIBILITY="staff")
    @patch("workspace.core.services.module_visibility.registry")
    def test_visible_modules_filters_preview_and_keeps_order(self, mock_registry):
        mods = [_module("files"), _module("lab", preview=True), _module("mail")]
        mock_registry.get_active.return_value = mods
        result = visible_modules(self.normal)
        self.assertEqual([m.slug for m in result], ["files", "mail"])

    @override_settings(PREVIEW_VISIBILITY="staff")
    @patch("workspace.core.services.module_visibility.registry")
    def test_is_module_slug_visible(self, mock_registry):
        def fake_get(slug):
            return {"files": _module("files"), "lab": _module("lab", preview=True)}.get(
                slug
            )

        mock_registry.get.side_effect = fake_get
        self.assertTrue(is_module_slug_visible(self.normal, "files"))
        self.assertFalse(is_module_slug_visible(self.normal, "lab"))
        # unknown slug -> treated as visible (not a registered module)
        self.assertTrue(is_module_slug_visible(self.normal, "ghost"))

    @override_settings(PREVIEW_VISIBILITY="staff")
    @patch("workspace.core.services.module_visibility.registry")
    def test_hidden_module_slugs_lists_restricted_previews(self, mock_registry):
        mods = [_module("files"), _module("lab", preview=True)]
        mock_registry.get_all.return_value = mods
        self.assertEqual(hidden_module_slugs(self.normal), {"lab"})

    @override_settings(PREVIEW_VISIBILITY="staff")
    @patch("workspace.core.services.module_visibility.registry")
    def test_hidden_module_slugs_empty_for_staff(self, mock_registry):
        staff = User.objects.create_user(username="hs", password="x", is_staff=True)
        mods = [_module("files"), _module("lab", preview=True)]
        mock_registry.get_all.return_value = mods
        self.assertEqual(hidden_module_slugs(staff), set())

    @override_settings(PREVIEW_VISIBILITY="staff")
    @patch("workspace.core.services.module_visibility.registry")
    def test_filter_visible_commands(self, mock_registry):
        def fake_get(slug):
            return {"files": _module("files"), "lab": _module("lab", preview=True)}.get(
                slug
            )

        mock_registry.get.side_effect = fake_get
        cmds = [
            CommandInfo(
                name="Files",
                keywords=[],
                icon="i",
                url="/files",
                kind="navigate",
                module_slug="files",
            ),
            CommandInfo(
                name="Lab",
                keywords=[],
                icon="i",
                url="/lab",
                kind="navigate",
                module_slug="lab",
            ),
        ]
        result = filter_visible_commands(self.normal, cmds)
        self.assertEqual([c.module_slug for c in result], ["files"])


class CurrentModuleTests(TestCase):
    def setUp(self):
        self.files = _module("files")
        self.notes = _module("notes")
        self.home = ModuleInfo(
            name="Dashboard",
            slug="dashboard",
            description="",
            icon="i",
            color="indigo",
            url="/",
        )
        self.tool = ModuleInfo(
            name="Tasks",
            slug="tasks",
            description="",
            icon="i",
            color="indigo",
            url=None,
        )
        self.modules = [self.home, self.files, self.notes, self.tool]

    def test_exact_module_home(self):
        self.assertIs(current_module(self.modules, "/files"), self.files)

    def test_sub_page(self):
        self.assertIs(current_module(self.modules, "/notes/abc/edit"), self.notes)

    def test_prefix_must_end_on_a_path_segment(self):
        self.assertIsNone(current_module(self.modules, "/filesystem"))

    def test_dashboard_is_never_current(self):
        self.assertIsNone(current_module(self.modules, "/"))

    def test_page_outside_any_module(self):
        self.assertIsNone(current_module(self.modules, "/users/settings"))

    def test_module_without_url_is_skipped(self):
        self.assertIsNone(current_module([self.tool], "/tasks"))


class ContextProcessorVisibilityTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.normal = User.objects.create_user(username="cn", password="x")
        self.staff = User.objects.create_user(
            username="cs", password="x", is_staff=True
        )

    def tearDown(self):
        cache.clear()

    def _ctx(self, user):
        request = self.factory.get("/")
        request.user = user
        return workspace_modules(request)

    @override_settings(PREVIEW_VISIBILITY="staff")
    @patch("workspace.core.serializers.registry")
    @patch("workspace.core.services.search.registry")
    @patch("workspace.core.services.module_visibility.registry")
    def test_preview_module_hidden_from_normal_user(
        self, svc_registry, search_registry, serializer_registry
    ):
        mods = [_module("files"), _module("lab", preview=True)]
        cmds = [
            CommandInfo(
                name="Lab",
                keywords=[],
                icon="i",
                url="/lab",
                kind="navigate",
                module_slug="lab",
            ),
        ]
        by_slug = {m.slug: m for m in mods}
        search_registry.get_active_commands.return_value = cmds
        serializer_registry.get.side_effect = lambda s: by_slug.get(s)
        svc_registry.get_active.return_value = mods
        svc_registry.get.side_effect = lambda s: by_slug.get(s)

        normal_ctx = self._ctx(self.normal)
        staff_ctx = self._ctx(self.staff)

        normal_slugs = {m["slug"] for m in normal_ctx["workspace_active_modules"]}
        staff_slugs = {m["slug"] for m in staff_ctx["workspace_active_modules"]}
        self.assertNotIn("lab", normal_slugs)
        self.assertIn("lab", staff_slugs)
        self.assertEqual(normal_ctx["workspace_commands"](), [])
        self.assertEqual(
            [c["module"]["slug"] for c in staff_ctx["workspace_commands"]()], ["lab"]
        )

    @patch("workspace.core.services.search.registry")
    @patch("workspace.core.services.module_visibility.registry")
    def test_current_module_follows_the_request_path(
        self, svc_registry, search_registry
    ):
        mods = [_module("files"), _module("notes")]
        search_registry.get_active_commands.return_value = []
        svc_registry.get_active.return_value = mods

        request = self.factory.get("/notes/some-note")
        request.user = self.normal
        ctx = workspace_modules(request)

        self.assertEqual(ctx["workspace_current_module"]["slug"], "notes")
        self.assertEqual(
            [m["slug"] for m in ctx["workspace_switcher_modules"]], ["files", "notes"]
        )

    @patch("workspace.core.services.search.registry")
    @patch("workspace.core.services.module_visibility.registry")
    def test_current_module_is_none_on_the_home_page(
        self, svc_registry, search_registry
    ):
        mods = [_module("files")]
        search_registry.get_active_commands.return_value = []
        svc_registry.get_active.return_value = mods

        ctx = self._ctx(self.normal)
        self.assertIsNone(ctx["workspace_current_module"])
        self.assertEqual(
            [m["slug"] for m in ctx["workspace_switcher_modules"]], ["files"]
        )

    @patch("workspace.core.services.search.registry")
    @patch("workspace.core.services.module_visibility.registry")
    def test_switcher_modules_are_resolved_lazily(self, svc_registry, search_registry):
        mods = [_module("files"), _module("notes")]
        search_registry.get_active_commands.return_value = []
        svc_registry.get_active.return_value = mods

        request = self.factory.get("/notes/some-note")
        request.user = self.normal

        with CaptureQueriesContext(connection) as capture:
            ctx = workspace_modules(request)
        self.assertFalse(
            any(
                "notifications_notification" in q["sql"]
                for q in capture.captured_queries
            )
        )

        with CaptureQueriesContext(connection) as capture:
            list(ctx["workspace_switcher_modules"])
        self.assertTrue(
            any(
                "notifications_notification" in q["sql"]
                for q in capture.captured_queries
            )
        )

    @patch("workspace.core.context_processors.CommandSerializer")
    @patch("workspace.core.services.search.registry")
    @patch("workspace.core.services.module_visibility.registry")
    def test_the_palette_is_built_only_by_a_template_that_draws_it(
        self, svc_registry, search_registry, serializer
    ):
        svc_registry.get_active.return_value = [_module("files")]
        search_registry.get_active_commands.return_value = []
        serializer.return_value.data = [{"name": "Files"}]

        ctx = self._ctx(self.normal)
        Template("{{ workspace_current_module }}").render(Context(ctx))
        serializer.assert_not_called()

        html = Template(
            '{{ workspace_commands|json_script:"workspace-commands" }}'
        ).render(Context(ctx))
        serializer.assert_called_once()
        self.assertIn('[{"name": "Files"}]', html)


class OwningModuleTests(SimpleTestCase):
    def test_a_view_module_resolves_to_the_module_of_its_package(self):
        self.assertEqual(owning_module("workspace.vault.views.entries").slug, "vault")
        self.assertEqual(owning_module("workspace.vault.ui.views").slug, "vault")

    def test_the_package_name_must_match_exactly(self):
        self.assertIsNone(owning_module("workspace.vaultish.views"))

    def test_code_outside_a_registered_module_has_no_owner(self):
        self.assertIsNone(owning_module("workspace.core.views.health"))
        self.assertIsNone(owning_module("rest_framework.views"))
        self.assertIsNone(owning_module("workspace"))

    def test_every_preview_module_lives_in_the_package_named_after_its_slug(self):
        """owning_module() maps a package to a slug. A preview module whose
        slug differs from its package would be owned by nothing, and so
        guarded by nothing."""
        previews = [m for m in registry.get_all() if m.preview]
        self.assertTrue(previews)
        for module in previews:
            with self.subTest(module=module.slug):
                self.assertIsNotNone(
                    importlib.util.find_spec(f"workspace.{module.slug}")
                )


class SuiteDefaultTests(SimpleTestCase):
    def test_the_suite_opens_preview_modules_to_everyone(self):
        """Fixture users are regular users: under the production default a
        preview module's own tests would all be refused. Tests of the audience
        override it back."""
        self.assertEqual(settings.PREVIEW_VISIBILITY, "all")


@override_settings(PREVIEW_VISIBILITY="staff")
class ModulesEndpointTests(TestCase):
    """GET /api/v1/modules names a preview module to its audience only."""

    def setUp(self):
        self.normal = User.objects.create_user(username="n", password="x")
        self.staff = User.objects.create_user(username="s", password="x", is_staff=True)
        self.previews = {m.slug for m in registry.get_all() if m.preview}

    def tearDown(self):
        cache.clear()

    def _listed(self, user):
        self.client.force_login(user)
        return {module["slug"] for module in self.client.get("/api/v1/modules").json()}

    def test_a_preview_module_is_listed_to_its_audience_only(self):
        self.assertTrue(self.previews)
        # Staff first: an answer shared between users would hand theirs on.
        self.assertLessEqual(self.previews, self._listed(self.staff))
        self.assertFalse(self.previews & self._listed(self.normal))
