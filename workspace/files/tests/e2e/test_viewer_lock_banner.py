"""E2E: an editor opened on a file someone else is editing says who.

The text and markdown editors open read-only on a file another user holds
the lock of, under a banner naming that user, and become editable once the
lock is let go.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.files.base import ContentFile
from django.utils import timezone
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File
from workspace.files.services import tree


class ViewerLockBannerTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="owner")
        self.editor = self.create_user(username="bob")
        self.login_as(self.owner)

    def _locked_file(self, name, mime_type):
        file_obj = tree.create_file(
            self.owner,
            name,
            content=ContentFile(b"# Draft\n", name=name),
            mime_type=mime_type,
        )
        now = timezone.now()
        File.objects.filter(pk=file_obj.pk).update(
            locked_by=self.editor,
            locked_at=now,
            lock_expires_at=now + timedelta(minutes=10),
        )
        return file_obj

    def _let_go(self, file_obj):
        File.objects.filter(pk=file_obj.pk).update(
            locked_by=None, locked_at=None, lock_expires_at=None
        )

    def _assert_read_only_until_released(self, name, mime_type):
        file_obj = self._locked_file(name, mime_type)
        self.page.goto(f"{self.live_server_url}/files?open={file_obj.uuid}")

        panel = self.page.locator("#viewer-panel")
        expect(panel.get_by_text("bob is editing this file")).to_be_visible(
            timeout=20000
        )
        save = panel.get_by_role("button", name="Save")
        expect(save).to_have_count(0)
        # The server refuses to take a live lock over: nothing may offer it.
        expect(panel.get_by_role("button", name="Force unlock")).to_have_count(0)

        self._let_go(file_obj)
        # What the event stream, stubbed here, dispatches on the page.
        self.page.evaluate(
            """(file) => window.dispatchEvent(
                new CustomEvent('sse:files.lock.released', { detail: { file } }))""",
            str(file_obj.uuid),
        )

        expect(save).to_be_visible(timeout=20000)
        expect(panel.get_by_text("bob is editing this file")).to_be_hidden()

    def test_text_editor(self):
        self._assert_read_only_until_released("draft.txt", "text/plain")

    def test_markdown_editor(self):
        self._assert_read_only_until_released("draft.md", "text/markdown")

    def test_a_release_missed_while_the_file_loads(self):
        """The answer on its way was rendered under the lock: the load started
        over when the stream comes back must not be given that one."""
        file_obj = self._locked_file("draft.txt", "text/plain")
        late = []

        def hold_the_first(route):
            if late:
                route.continue_()
            else:
                late.append((route, route.fetch()))

        self.page.route("**/files/view/**", hold_the_first)
        self.page.goto(f"{self.live_server_url}/files?open={file_obj.uuid}")
        expect(self.page.locator("#viewer-panel")).to_be_attached()
        self._wait_until(lambda: late)

        self._let_go(file_obj)
        self.page.evaluate("window.dispatchEvent(new CustomEvent('sse:reconnect'))")
        route, answer = late[0]
        route.fulfill(response=answer)

        panel = self.page.locator("#viewer-panel")
        expect(panel.get_by_role("button", name="Save")).to_be_visible(timeout=20000)
        expect(panel.get_by_text("bob is editing this file")).to_be_hidden()

    def _wait_until(self, done):
        for _ in range(200):
            if done():
                return
            self.page.wait_for_timeout(50)
        self.fail("The file was never asked for.")
