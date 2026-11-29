"""What GET /search, /modules and /modules/commands take and answer."""

from dataclasses import replace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from workspace.core.module_registry import SearchScope, registry

User = get_user_model()

SEARCH = "/api/v1/search"
COMMANDS = "/api/v1/modules/commands"
MODULES = "/api/v1/modules"
SEARCH_MODULES = "workspace.core.services.search.search_modules"


def _hit(uuid="019a0000-0000-7000-8000-000000000001", **fields):
    return {
        "uuid": uuid,
        "name": "Budget 2027.xlsx",
        "url": f"/files?open={uuid}",
        "matched_value": "Budget 2027.xlsx",
        "match_type": "name",
        "type_icon": "file-spreadsheet",
        "module_slug": "files",
        "date": None,
        "tags": [{"label": "client", "color": "info"}],
        "provider_slug": "files",
        "module_color": "indigo",
        **fields,
    }


class ApiCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="alice", password="x")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)


class SearchApiTests(ApiCase):
    def _search(self, query_string, hits=()):
        with patch(SEARCH_MODULES, return_value=list(hits)) as search_modules:
            resp = self.client.get(f"{SEARCH}?{query_string}")
        return resp, search_modules

    def test_requires_auth(self):
        self.assertIn(APIClient().get(SEARCH, {"q": "budget"}).status_code, (401, 403))

    def test_a_result_names_its_kind_and_its_module(self):
        resp, _search = self._search("q=budget", [_hit()])

        self.assertEqual(resp.status_code, 200)
        files = registry.get("files")
        self.assertEqual(
            resp.json(),
            [
                {
                    "uuid": "019a0000-0000-7000-8000-000000000001",
                    "type": "files",
                    "name": "Budget 2027.xlsx",
                    "url": "/files?open=019a0000-0000-7000-8000-000000000001",
                    "icon": "file-spreadsheet",
                    "matched_value": "Budget 2027.xlsx",
                    "match_type": "name",
                    "date": None,
                    "tags": [{"label": "client", "color": "info"}],
                    "module": {
                        "slug": "files",
                        "name": str(files.name),
                        "icon": files.icon,
                        "color": files.color,
                    },
                }
            ],
        )
        self.assertNotIn("X-Has-More", resp)

    def test_what_was_asked_reaches_the_search(self):
        _resp, search_modules = self._search("q=%20budget%20&limit=5&scope=mine")

        search_modules.assert_called_once_with(
            "budget", self.user, 5, scope=SearchScope.MINE, types=None
        )

    def test_a_query_missing_or_too_short_is_a_400_naming_it(self):
        for query_string in ("", "q=", "q=a", "q=%20a%20"):
            with self.subTest(query_string=query_string):
                resp, search_modules = self._search(query_string)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), ["q"])
                search_modules.assert_not_called()

    def test_a_limit_out_of_range_is_a_400_naming_it(self):
        for limit in ("0", "51", "many"):
            with self.subTest(limit=limit):
                resp, _search = self._search(f"q=budget&limit={limit}")
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), ["limit"])

    def test_the_kinds_to_keep_are_named_repeated_or_separated_by_commas(self):
        for query_string in ("type=files,notes", "type=files&type=notes"):
            with self.subTest(query_string=query_string):
                cache.clear()
                _resp, search_modules = self._search(f"q=budget&{query_string}")
                self.assertEqual(
                    search_modules.call_args.kwargs["types"], ["files", "notes"]
                )

    def test_two_lists_of_kinds_are_cached_apart(self):
        first, _search = self._search("q=budget&type=files&type=notes", [_hit()])
        second, search_modules = self._search("q=budget&type=notes")

        self.assertEqual(len(first.json()), 1)
        search_modules.assert_called_once()
        self.assertEqual(second.json(), [])

    @override_settings(PREVIEW_VISIBILITY="none")
    def test_a_kind_of_a_hidden_module_is_refused_like_one_that_does_not_exist(self):
        # No module in preview has a search provider: put Photos back there.
        hiding = patch.dict(
            registry._modules, {"photos": replace(registry.get("photos"), preview=True)}
        )
        hiding.start()
        self.addCleanup(hiding.stop)
        hidden = next(
            provider.slug
            for provider in registry.search_providers()
            if provider.module_slug == "photos"
        )

        # A refusal quotes the kind it was sent, the one part that may differ.
        def refusal(kind):
            resp, search_modules = self._search(f"q=budget&type={kind}")
            search_modules.assert_not_called()
            return resp.status_code, resp.content.replace(kind.encode(), b"<kind>")

        self.assertEqual(refusal(hidden), refusal("nope"))
        self.assertEqual(refusal("nope")[0], 400)
        self.assertEqual(list(self._search("q=budget&type=nope")[0].json()), ["type"])


class CommandsApiTests(ApiCase):
    @override_settings(PREVIEW_VISIBILITY="none")
    def test_every_command_in_palette_order_as_a_bare_array(self):
        resp = self.client.get(COMMANDS)

        self.assertEqual(resp.status_code, 200)
        commands = resp.json()
        self.assertEqual(
            [c["url"] for c in commands],
            [
                c.url
                for c in registry.get_active_commands()
                if not registry.get(c.module_slug).preview
            ],
        )
        first = commands[0]
        self.assertEqual(
            sorted(first),
            ["icon", "keywords", "kind", "module", "name", "order", "url"],
        )
        self.assertEqual(sorted(first["module"]), ["color", "icon", "name", "slug"])
        self.assertIn(first["kind"], ("navigate", "action"))

    def test_q_keeps_the_matches_on_a_name_then_on_a_keyword(self):
        resp = self.client.get(COMMANDS, {"q": "recent files"})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [c["url"] for c in resp.json()],
            [c.url for c in registry.search_commands("recent files")],
        )
        self.assertTrue(resp.json())

    def test_the_page_embeds_the_commands_as_the_api_answers_them(self):
        import json
        import re

        self.client.force_login(self.user)
        html = self.client.get("/").content.decode()
        embedded = json.loads(
            re.search(
                r'<script id="workspace-commands" type="application/json">(.*?)</script>',
                html,
                re.S,
            ).group(1)
        )

        self.assertEqual(embedded, self.client.get(COMMANDS).json())


class ModulesApiTests(ApiCase):
    def test_the_modules_are_a_bare_array(self):
        resp = self.client.get(MODULES)

        self.assertEqual(resp.status_code, 200)
        files = next(m for m in resp.json() if m["slug"] == "files")
        info = registry.get("files")
        self.assertEqual(
            files,
            {
                "slug": "files",
                "name": str(info.name),
                "icon": info.icon,
                "color": info.color,
                "description": str(info.description),
                "url": info.url,
                "order": info.order,
                "is_active": True,
                "is_preview": False,
                "is_on_dashboard": info.show_on_dashboard,
            },
        )
        self.assertEqual(
            [m["order"] for m in resp.json()], sorted(m["order"] for m in resp.json())
        )
