"""E2E: the square picked in the avatar cropper is the one the server keeps.

The browser sends the square in pixels of the picture, worked out from what
the cropper shows. A square off by an offset or a scale still uploads, so the
tests read the stored avatar rather than the request.
"""

from __future__ import annotations

import io

from django.core.files.storage import default_storage
from PIL import Image
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.users.services.avatar import get_avatar_path

RED, GREEN, BLUE = (220, 30, 30), (30, 180, 60), (30, 60, 220)


def _stripes(size=(900, 300)):
    """A wide picture in three square stripes: red, green, blue."""
    width, height = size
    picture = Image.new("RGB", size, GREEN)
    picture.paste(RED, (0, 0, width // 3, height))
    picture.paste(BLUE, (width - width // 3, 0, width, height))
    buffer = io.BytesIO()
    picture.save(buffer, format="PNG")
    return buffer.getvalue()


class AvatarCropperTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/users/settings#profile")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        self._pick(_stripes())
        self.selection = self.page.locator("cropper-selection")
        expect(self.selection).to_be_visible()
        # The dialog scales in: coordinates read before it settles are off.
        self.page.wait_for_timeout(500)

    def _pick(self, content):
        self.page.locator('input[type="file"][accept^="image/"]').set_input_files(
            {"name": "me.png", "mimeType": "image/png", "buffer": content}
        )

    def _drag(self, start, end):
        self.page.mouse.move(*start)
        self.page.mouse.down()
        # Two jumps: a fast hand, whose pointer lands far past the edge.
        self.page.mouse.move((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
        self.page.mouse.move(*end)
        self.page.mouse.up()

    def _drag_selection(self, dx, dy=0):
        box = self.selection.bounding_box()
        start = (box["x"] + box["width"] / 4, box["y"] + box["height"] / 4)
        self._drag(start, (start[0] + dx, start[1] + dy))

    def _drag_corner(self, dx, dy):
        box = self.selection.bounding_box()
        start = (box["x"] + box["width"], box["y"] + box["height"])
        self._drag(start, (start[0] + dx, start[1] + dy))

    def _confirm(self):
        """Upload, and return the avatar the server stored."""
        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and "/api/v1/users/me/avatar" in r.url
        ) as response:
            self.page.get_by_role("button", name="Confirm").click()
        self.assertTrue(response.value.ok, response.value.text())
        with default_storage.open(get_avatar_path(self.user.id)) as stored:
            return Image.open(io.BytesIO(stored.read())).convert("RGB")

    def assertColor(self, picture, at, color):
        pixel = picture.getpixel(at)
        self.assertTrue(
            all(abs(a - b) < 40 for a, b in zip(pixel, color, strict=True)),
            f"{pixel} at {at}, expected about {color}",
        )

    def test_the_square_offered_is_the_middle_of_the_picture(self):
        avatar = self._confirm()

        for at in ((4, 4), (128, 128), (251, 251)):
            self.assertColor(avatar, at, GREEN)

    def test_a_square_dragged_past_the_edge_stops_at_the_edge(self):
        self._drag_selection(-2000)

        avatar = self._confirm()

        for at in ((4, 4), (128, 128), (251, 251)):
            self.assertColor(avatar, at, RED)

    def test_a_corner_dragged_past_the_edge_takes_all_there_is(self):
        # In the top left corner of the picture, then grown as far as it goes:
        # the whole height, which is exactly the red stripe.
        self._drag_selection(-2000, -2000)
        self._drag_corner(1000, 1000)

        box = self.selection.bounding_box()
        picture = self.page.locator("cropper-canvas").bounding_box()
        self.assertAlmostEqual(box["height"], picture["height"], delta=2)
        self.assertAlmostEqual(box["width"], box["height"], delta=2)

        avatar = self._confirm()
        for at in ((4, 4), (128, 128), (247, 247)):
            self.assertColor(avatar, at, RED)

    def test_a_corner_pulled_through_the_opposite_one_leaves_a_square_to_grab(self):
        self._drag_selection(-2000, -2000)
        self._drag_corner(-1000, -1000)

        box = self.selection.bounding_box()
        self.assertGreater(box["width"], 20)
        self._drag_corner(1000, 1000)
        self.assertGreater(self.selection.bounding_box()["width"], box["width"] * 2)

    def test_zooming_in_narrows_the_square_to_what_is_under_the_pointer(self):
        picture = self.page.locator("cropper-canvas").bounding_box()
        # Half on the red stripe, half on the green one.
        self._drag_selection(-150 * picture["width"] / 900)
        box = self.selection.bounding_box()

        self.page.mouse.move(box["x"] + 2, box["y"] + box["height"] / 2)
        for _ in range(8):
            self.page.mouse.wheel(0, -100)
            # The cropper drops the wheel events that come too close.
            self.page.wait_for_timeout(100)

        avatar = self._confirm()
        for at in ((4, 128), (128, 128), (240, 128)):
            self.assertColor(avatar, at, RED)

    def test_a_screen_turned_around_keeps_the_square(self):
        self._drag_selection(-2000)
        wide = self.page.locator("cropper-canvas").bounding_box()["width"]

        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.wait_for_function(
            "(wide) => document.querySelector('cropper-canvas').offsetWidth < wide - 50",
            arg=wide,
        )

        box = self.selection.bounding_box()
        picture = self.page.locator("cropper-canvas").bounding_box()
        self.assertAlmostEqual(box["x"], picture["x"], delta=2)
        self.assertAlmostEqual(box["height"], picture["height"] * 0.8, delta=2)
        avatar = self._confirm()
        for at in ((4, 4), (128, 128), (251, 251)):
            self.assertColor(avatar, at, RED)

    def test_a_file_that_is_no_picture_says_so(self):
        self.page.get_by_role("button", name="Cancel").click()
        self._pick(b"not a picture")

        expect(self.page.get_by_text("Upload failed.")).to_be_visible()
        expect(self.page.get_by_role("button", name="Confirm")).to_be_hidden()
