"""A list or a graph that does not load says so, and can be asked for again.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File, FileShare

LIST_ERROR = "The notes could not be loaded."
GRAPH_ERROR = "The graph could not be loaded."


def _refuse(route):
    route.fulfill(status=500, body="")


class NotesLoadFailureTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="note-failures")
        self.login_as(self.user)

    def _note(self, name, owner=None):
        return File.objects.create(
            owner=owner or self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            type="markdown",
        )

    def test_a_failed_list_is_not_an_empty_one(self):
        self._note("Plan.md")
        listing = "**/api/v1/files?type=markdown**"
        self.page.route(listing, _refuse)
        self.page.goto(f"{self.live_server_url}/notes?view=recent")

        error = self.page.locator(".empty-state", has_text=LIST_ERROR)
        expect(error).to_be_visible()
        expect(self.page.get_by_text("No notes found")).to_be_hidden()

        self.page.unroute(listing)
        self.page.get_by_role("button", name="Retry").click()

        expect(self.page.locator("button[data-note-uuid]")).to_have_count(1)
        expect(error).to_be_hidden()

    def test_a_failed_graph_hides_the_one_of_the_previous_filter(self):
        self._note("Plan.md")
        graph = "**/api/v1/files/graph**"
        with self.page.expect_response(graph):
            self.page.goto(f"{self.live_server_url}/notes?view=graph")
        expect(self.page.get_by_text(GRAPH_ERROR)).to_be_hidden()

        self.page.route(graph, _refuse)
        self.page.locator('select[x-model="graphKind"]').select_option("favorite")
        expect(self.page.get_by_text(GRAPH_ERROR)).to_be_visible()

        self.page.unroute(graph)
        with self.page.expect_request(graph) as retried:
            self.page.get_by_role("button", name="Retry").click()
        self.assertIn("favorite=true", retried.value.url)
        expect(self.page.get_by_text(GRAPH_ERROR)).to_be_hidden()

    def test_a_graph_whose_library_did_not_load_can_be_retried(self):
        library = "**/vendor/force-graph/force-graph.js"
        self.page.route(library, lambda route: route.abort())
        self.page.goto(f"{self.live_server_url}/notes?view=graph")

        expect(self.page.get_by_text(GRAPH_ERROR)).to_be_visible()

        self.page.unroute(library)
        self.page.get_by_role("button", name="Retry").click()

        expect(self.page.locator('[x-ref="graphCanvas"] canvas')).to_be_visible()
        expect(self.page.get_by_text(GRAPH_ERROR)).to_be_hidden()

    def test_a_view_only_note_does_not_offer_the_move(self):
        note = self._note("Shared.md", owner=self.create_user(username="note-owner"))
        FileShare.objects.create(
            file=note, shared_by=note.owner, shared_with=self.user, permission="ro"
        )
        self.page.goto(f"{self.live_server_url}/notes?file={note.uuid}")

        star = self.page.locator('button[\\@click="toggleFavorite(selectedNote)"]')
        move = self.page.locator('button[\\@click="moveSelectedNote()"]')
        expect(star).to_be_enabled()
        expect(move).to_be_disabled()
