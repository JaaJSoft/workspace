"""E2E: a JPEG XL opens in the image viewer, with or without a browser decoder.

Chromium decodes JPEG XL itself, so the viewer shows the file's bytes as they
are. A browser without the decoder errors on the <img>, and the viewer
converts the bytes with the vendored one. The second test plays that browser:
it refuses the <img> its request, and only it, so the viewer's own fetch of
the same bytes goes through. If the decoder fails to load, or its exports
change, the viewer is left on a broken image.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from django.core.files.base import ContentFile

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.services import tree
from workspace.files.tests.rasters import jxl_bytes

_SHOWN = """prefix => {
    const img = document.querySelector('#viewer-panel img[x-ref=image]');
    return img && img.src.startsWith(prefix) && img.complete && img.naturalWidth > 0;
}"""


class JpegXlViewerTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="jxl")
        self.file = tree.create_file(
            owner=self.user,
            name="IMG_0001.jxl",
            content=ContentFile(
                jxl_bytes(size=(96, 64), container=True), name="IMG_0001.jxl"
            ),
        )

    def _open_and_wait_for(self, src_prefix):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/files?open={self.file.uuid}")
        image = self.page.locator("#viewer-panel img[x-ref=image]")
        image.wait_for(state="attached")
        self.page.wait_for_function(_SHOWN, arg=src_prefix, timeout=30_000)
        return image.evaluate("img => [img.naturalWidth, img.naturalHeight]")

    def test_a_browser_with_a_decoder_shows_the_file_itself(self):
        size = self._open_and_wait_for(
            f"{self.live_server_url}/api/v1/files/{self.file.uuid}/content"
        )

        self.assertEqual(size, [96, 64])

    def test_a_browser_without_one_gets_it_converted(self):
        def refuse_the_image(route):
            if route.request.resource_type == "image":
                route.fulfill(status=415, body="")
            else:
                route.continue_()

        self.page.route(f"**/api/v1/files/{self.file.uuid}/content*", refuse_the_image)

        self.assertEqual(self._open_and_wait_for("blob:"), [96, 64])
