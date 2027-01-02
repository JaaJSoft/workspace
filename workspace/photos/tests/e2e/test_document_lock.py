"""E2E: a document opened on the Photos page takes its editing lock.

Photos only links to photos and videos, but ``?open=`` shows whatever file it
names. A text or Markdown one came up editable without taking the lock, so
nobody else was told.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from django.core.files.base import ContentFile

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.services import tree


class DocumentLockTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="photo-lock")
        self.login_as(self.user)

    def _assert_opening_locks(self, name, mime_type):
        document = tree.create_file(
            self.user,
            name,
            content=ContentFile(b"Draft\n", name=name),
            mime_type=mime_type,
        )

        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/lock"),
            timeout=20000,
        ) as taken:
            self.page.goto(f"{self.live_server_url}/photos?open={document.uuid}")

        self.assertEqual(taken.value.status, 200)
        document.refresh_from_db()
        self.assertEqual(document.locked_by_id, self.user.pk)

    def test_text_file(self):
        self._assert_opening_locks("draft.txt", "text/plain")

    def test_markdown_file(self):
        self._assert_opening_locks("draft.md", "text/markdown")
