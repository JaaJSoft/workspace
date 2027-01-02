from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase

from workspace.files.services import tree
from workspace.users.services.settings import set_setting

User = get_user_model()


class NotesIndexViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="iv", password="p")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def test_graph_view_is_preserved(self):
        # Reloading (F5) on the graph view must restore it, not fall back to
        # "My Notes" - so the index view must accept view=graph.
        resp = self.client.get("/notes?view=graph")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["initial_view"], "graph")

    def test_unknown_view_falls_back_to_all(self):
        resp = self.client.get("/notes?view=bogus")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["initial_view"], "all")

    def test_query_values_cannot_break_out_of_the_alpine_expression(self):
        # The values land inside a JS string in an x-data attribute: the
        # browser decodes &#x27; back to a quote before Alpine evaluates it.
        payload = "');alert(document.domain);//"
        for param in ("folder", "tag", "file"):
            with self.subTest(param=param):
                resp = self.client.get("/notes", {param: payload})
                self.assertEqual(resp.status_code, 200)
                self.assertNotIn("alert(document.domain)", resp.content.decode())

    def test_malformed_ids_are_dropped(self):
        resp = self.client.get("/notes", {"folder": "not-a-uuid", "file": "x'y"})
        self.assertEqual(resp.context["initial_id"], "")
        self.assertEqual(resp.context["initial_file"], "")

    def test_valid_ids_are_kept(self):
        folder = "0198a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
        file = "0198a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a6c"
        resp = self.client.get(
            "/notes", {"view": "folder", "folder": folder, "file": file}
        )
        self.assertEqual(resp.context["initial_id"], folder)
        self.assertEqual(resp.context["initial_file"], file)

    def test_sidebar_partial_carries_the_swap_target_id(self):
        # The sidebar refresh swaps this response into the page via
        # alpine-ajax, which removes the target element outright when an OK
        # response lacks the matching id - so the partial must render the
        # #notes-sidebar wrapper itself.
        resp = self.client.get("/notes", headers={"X-Alpine-Request": "true"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="notes-sidebar"')

    def test_sidebar_refresh_carries_the_groups_still_without_a_folder(self):
        team = Group.objects.create(name="Team")
        board = Group.objects.create(name="Board")
        self.user.groups.add(team, board)
        tree.create_folder(self.user, "Team", group=team)

        resp = self.client.get("/notes", headers={"X-Alpine-Request": "true"})

        self.assertContains(resp, 'id="group-folder-choices"', count=1)
        self.assertContains(resp, f'<option value="{board.id}">')
        self.assertNotContains(resp, f'<option value="{team.id}">')

    def test_sidebar_uses_the_shared_tag_section_instead_of_a_flat_list(self):
        from workspace.files.models import Tag

        Tag.objects.create(owner=self.user, name="research")

        resp = self.client.get("/notes")

        self.assertContains(resp, 'id="tag-sidebar-section"')
        self.assertContains(resp, 'id="tag-manager-dialog"')
        self.assertNotContains(resp, "data-tag-uuid")
        self.assertNotIn("tags", resp.context)

    def test_full_page_renders_the_sidebar_wrapper_once(self):
        # The wrapper lives in the partial; a second copy in the parent
        # template would produce duplicate ids and break the swap targeting.
        resp = self.client.get("/notes")
        self.assertEqual(resp.content.decode().count('id="notes-sidebar"'), 1)

    def test_saved_default_view_applies_when_the_url_has_no_view(self):
        # The template always passes initial_view to notesApp(), so the
        # defaultView preference has to be resolved server-side - the JS
        # fallback only fires when no view is passed at all.
        set_setting(self.user, "notes", "preferences", {"defaultView": "recent"})
        resp = self.client.get("/notes")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["initial_view"], "recent")

    def test_url_view_wins_over_the_saved_default_view(self):
        set_setting(self.user, "notes", "preferences", {"defaultView": "recent"})
        resp = self.client.get("/notes?view=graph")
        self.assertEqual(resp.context["initial_view"], "graph")

    def test_bogus_saved_default_view_falls_back_to_all(self):
        set_setting(self.user, "notes", "preferences", {"defaultView": "bogus"})
        resp = self.client.get("/notes")
        self.assertEqual(resp.context["initial_view"], "all")

    def test_full_page_embeds_the_stored_prefs_for_the_first_paint(self):
        # notes.js seeds its cache synchronously from this json_script -
        # without it the first Alpine paint falls back to the defaults and
        # reshuffles once a fetch lands.
        set_setting(self.user, "notes", "preferences", {"showTags": False})
        resp = self.client.get("/notes")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="notes-prefs-data"')
        self.assertEqual(resp.context["notes_prefs"]["showTags"], False)


class JournalWeekStartTests(TestCase):
    """The journal calendar starts its weeks where the user's calendar does."""

    def setUp(self):
        self.user = User.objects.create_user(username="ws", password="p")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def _week_start(self):
        resp = self.client.get("/notes?view=journal")
        self.assertEqual(resp.status_code, 200)
        return resp.context["week_start"]

    def test_monday_by_default(self):
        self.assertEqual(self._week_start(), 1)

    def test_the_calendar_preference_is_followed(self):
        set_setting(self.user, "calendar", "preferences", {"firstDay": 0})

        self.assertEqual(self._week_start(), 0)
        self.assertIn(b"weekStart: 0 }", self.client.get("/notes").content)

    def test_a_stored_value_out_of_range_falls_back_to_monday(self):
        for value in (7, -1, "0", True, None):
            with self.subTest(value=value):
                set_setting(self.user, "calendar", "preferences", {"firstDay": value})
                self.assertEqual(self._week_start(), 1)
