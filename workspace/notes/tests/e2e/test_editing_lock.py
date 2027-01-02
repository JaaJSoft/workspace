"""E2E: a note is locked while it is on screen for editing, and only then.

Closing a note used to leave its editor mounted behind the list: it renewed
the lock every two minutes, and everyone else found the note read-only. A note
opened while somebody else was editing it stayed read-only after they left.
An editor that goes with its note must not take unsaved words with it: when they
cannot be saved, the page asks first.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.files.base import ContentFile
from django.utils import timezone
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File
from workspace.files.services import tree


def _is_lock(method):
    return lambda r: (
        getattr(r, "request", r).method == method and r.url.endswith("/lock")
    )


class NoteEditingLockTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="note-lock")
        self.teammate = self.create_user(username="bob")
        self.folder = tree.create_folder(self.user, "Errands")
        self.note = self._note("Groceries", b"milk\n")
        self.other = self._note("Repairs", b"roof\n")
        self.login_as(self.user)
        self.title = self.page.locator('input[x-ref="noteTitle"]')
        self.editor = self.page.locator("#viewer-panel .ProseMirror").first
        self.confirm = self.page.locator("#app-dialog-confirm")
        self.banner = self.page.get_by_text("bob is editing this file")

    def _note(self, name, body):
        return tree.create_file(
            self.user,
            f"{name}.md",
            parent=self.folder,
            content=ContentFile(body, name=f"{name}.md"),
            mime_type="text/markdown",
        )

    def _visit_list(self):
        self.page.goto(
            f"{self.live_server_url}/notes?view=folder&folder={self.folder.uuid}"
        )
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def _row(self, note):
        return self.page.locator(f'button[data-note-uuid="{note.uuid}"]')

    def _select(self, note):
        self._row(note).click()
        expect(self.title).to_have_value(note.name.removesuffix(".md"))

    def _open_and_take_the_lock(self):
        self._visit_list()
        with self.page.expect_response(_is_lock("PUT"), timeout=20000) as taken:
            self._select(self.note)
        self.assertEqual(taken.value.status, 200)

    def _assert_released_by(self, close):
        self._open_and_take_the_lock()
        with self.page.expect_response(_is_lock("DELETE")):
            close()
        expect(self.title).to_be_hidden()
        self.note.refresh_from_db()
        self.assertIsNone(self.note.locked_by_id)

    def test_escape_releases_the_lock(self):
        self._assert_released_by(lambda: self.page.keyboard.press("Escape"))

    def test_the_browser_back_releases_the_lock(self):
        self._assert_released_by(self.page.go_back)

    def test_switching_view_releases_the_lock(self):
        favorites = self.page.get_by_role("button", name="Favorites")
        self._assert_released_by(favorites.first.click)

    def test_words_typed_right_before_closing_are_saved(self):
        self._open_and_take_the_lock()
        self._type(" and eggs")
        self.page.evaluate("document.activeElement.blur()")

        # The lock goes once the save has landed.
        with self.page.expect_response(_is_lock("DELETE")):
            self.page.keyboard.press("Escape")

        self.assertEqual(self._text(self.note), b"milk and eggs\n")

    def _type_what_cannot_be_saved(self):
        self._open_and_take_the_lock()
        self.page.route(
            "**/content",
            lambda route: (
                route.fulfill(status=500, body="")
                if route.request.method == "PUT"
                else route.continue_()
            ),
        )
        self._type(" and eggs")
        self.page.evaluate("document.activeElement.blur()")

    def _assert_kept_by(self, leave):
        self._type_what_cannot_be_saved()
        url = self.page.url

        leave()
        expect(self.confirm).to_be_visible()
        self.confirm.get_by_role("button", name="Keep editing").click()

        expect(self.confirm).to_be_hidden()
        expect(self.title).to_have_value("Groceries")
        expect(self.editor).to_have_text("milk and eggs")
        expect(self.page).to_have_url(url)
        # The server is back: the same editor still saves.
        self.page.unroute("**/content")
        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/content")
        ):
            self.editor.click()
            self.page.keyboard.press("Control+s")
        self.assertEqual(self._text(self.note), b"milk and eggs\n")

    def test_closing_over_words_that_cannot_be_saved_asks(self):
        self._assert_kept_by(lambda: self.page.keyboard.press("Escape"))

    def test_the_browser_back_over_words_that_cannot_be_saved_asks(self):
        self._assert_kept_by(self.page.go_back)

    def test_switching_view_over_words_that_cannot_be_saved_asks(self):
        favorites = self.page.get_by_role("button", name="Favorites")
        self._assert_kept_by(favorites.first.click)
        expect(self._row(self.other)).to_be_visible()

    def test_switching_note_over_words_that_cannot_be_saved_asks(self):
        self._assert_kept_by(self._row(self.other).click)

    def test_words_discarded_on_the_way_out_let_the_note_go(self):
        self._type_what_cannot_be_saved()
        self.page.keyboard.press("Escape")
        with self.page.expect_response(_is_lock("DELETE")):
            self.confirm.get_by_role("button", name="Discard changes").click()

        expect(self.title).to_be_hidden()
        self.assertEqual(self._text(self.note), b"milk\n")

    def test_a_note_let_go_by_a_teammate_becomes_editable_and_saves(self):
        self._lock_for_the_teammate()
        self._visit_list()
        self._select(self.note)
        expect(self.banner).to_be_visible(timeout=20000)
        save = self.page.locator("#viewer-panel").get_by_role("button", name="Save")
        expect(save).to_have_count(0)

        with self.page.expect_response(_is_lock("PUT"), timeout=20000):
            self._release_for_the_teammate()

        expect(self.banner).to_be_hidden()
        expect(save).to_be_visible()
        self._type(" and eggs")
        # Well inside the 2s autosave debounce.
        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/content")
        ):
            self._select(self.other)
        self.assertEqual(self._text(self.note), b"milk and eggs\n")

    def test_a_note_let_go_while_it_loads_opens_editable(self):
        """The answer on its way was rendered under the lock: the load started
        over on the release must not be given that one."""
        self._lock_for_the_teammate()
        self._visit_list()
        late = []

        def hold_the_first(route):
            if late:
                route.continue_()
            else:
                late.append((route, route.fetch()))

        self.page.route("**/files/view/**", hold_the_first)
        self._select(self.note)
        for _ in range(200):
            if late:
                break
            self.page.wait_for_timeout(50)

        self._release_for_the_teammate()
        route, answer = late[0]
        route.fulfill(response=answer)

        save = self.page.locator("#viewer-panel").get_by_role("button", name="Save")
        expect(save).to_be_visible(timeout=20000)
        expect(self.banner).to_be_hidden()

    def test_a_late_release_does_not_reload_the_note_being_edited(self):
        """Closing a note and opening it again can outrun the announcement of
        the first lock: reloading on it would release the new one, which
        announces a release, and so on."""
        self._open_and_take_the_lock()
        expect(self.editor).to_be_visible()
        views = []
        self.page.on(
            "request",
            lambda r: views.append(r.url) if "/files/view/" in r.url else None,
        )

        with self.page.expect_response(_is_lock("PUT")):
            self._announce_release()

        self.assertEqual(views, [])

    def _type(self, text):
        expect(self.editor).to_be_visible(timeout=20000)
        self.editor.click()
        self.page.keyboard.press("Control+End")
        self.page.keyboard.type(text)

    def _text(self, note):
        note.refresh_from_db()
        with note.content.open("rb") as handle:
            return handle.read()

    def _lock_for_the_teammate(self):
        now = timezone.now()
        File.objects.filter(pk=self.note.pk).update(
            locked_by=self.teammate,
            locked_at=now,
            lock_expires_at=now + timedelta(minutes=5),
        )

    def _release_for_the_teammate(self):
        File.objects.filter(pk=self.note.pk).update(
            locked_by=None, locked_at=None, lock_expires_at=None
        )
        self._announce_release()

    def _announce_release(self):
        # What the event stream, stubbed here, dispatches on the page.
        self.page.evaluate(
            """(file) => window.dispatchEvent(
                new CustomEvent('sse:files.lock.released', { detail: { file } }))""",
            str(self.note.uuid),
        )
