"""End-to-end tests for the sheet the mobile "New" button opens.

With AI enabled, "New" in the bar under the conversation list opens a bottom
sheet to start a conversation or an AI chat. Dragged far or fast enough it
closes; a short drag springs back, and a drag that ends over a row never picks
it.

Skipped unless ``E2E=1`` is set.
"""

from __future__ import annotations

import time

from django.core.cache import cache
from django.test import override_settings
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase

MOBILE_VIEWPORT = {"width": 375, "height": 667}
DESKTOP_VIEWPORT = {"width": 1280, "height": 900}


@override_settings(AI_API_KEY="e2e-dummy")
class NewChatSheetTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="viewer", password="pass12345")
        self.page.set_viewport_size(MOBILE_VIEWPORT)
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat")
        self.page.locator("nav[aria-label='Chat actions']").get_by_role(
            "button", name="New"
        ).click()
        self.sheet = self.page.locator("#chat-new-sheet")
        expect(self.sheet).to_have_attribute("open", "")
        self.box = self.sheet.locator(".modal-box")
        # Let daisyUI's opening slide end, so the box sits at its resting place.
        self.page.wait_for_timeout(400)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _drag_down(self, distance, *, start=None, steps=12, frame_ms=16, hold_ms=0):
        """Press, move down `distance` px in `steps` moves `frame_ms` apart,
        hold still `hold_ms`, release."""
        box = self.box.bounding_box()
        x, y = start or (box["x"] + box["width"] / 2, box["y"] + 10)
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        for step in range(1, steps + 1):
            self.page.mouse.move(x, y + distance * step / steps)
            if frame_ms:
                self.page.wait_for_timeout(frame_ms)
        if hold_ms:
            self.page.wait_for_timeout(hold_ms)
        self.page.mouse.up()

    def _flick_down(self, distance, *, moves=3, frame_ms=16):
        """Press, move down `distance` px in `moves` moves and release, as if
        `frame_ms` apart: the browser stamps the events with the times given
        here, so the speed of the flick is not the machine's."""
        box = self.box.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + 10
        devtools = self.context.new_cdp_session(self.page)
        pressed_at = time.time()

        def send(event, step, buttons):
            devtools.send(
                "Input.dispatchMouseEvent",
                {
                    "type": event,
                    "x": x,
                    "y": y + distance * min(step, moves) / moves,
                    "button": "left",
                    "buttons": buttons,
                    "clickCount": 1,
                    "timestamp": pressed_at + step * frame_ms / 1000,
                },
            )

        send("mousePressed", 0, 1)
        for step in range(1, moves + 1):
            send("mouseMoved", step, 1)
        send("mouseReleased", moves + 1, 0)

    def _box_offset(self):
        return self.page.evaluate(
            "() => new DOMMatrix(getComputedStyle("
            "document.querySelector('#chat-new-sheet .modal-box')).transform).m42"
        )

    def test_a_long_drag_closes_the_sheet(self):
        self._drag_down(self.box.bounding_box()["height"] * 0.6)

        expect(self.sheet).not_to_have_attribute("open", "")

    def test_a_short_fast_flick_closes_the_sheet(self):
        self._flick_down(60)

        expect(self.sheet).not_to_have_attribute("open", "")

    def test_a_short_slow_drag_springs_back(self):
        self._drag_down(20, steps=20)
        self.page.wait_for_timeout(400)

        expect(self.sheet).to_have_attribute("open", "")
        self.assertEqual(self._box_offset(), 0)

    def test_a_drag_ending_over_a_row_does_not_pick_it(self):
        row = self.sheet.get_by_role("button", name="New conversation")
        row_box = row.bounding_box()
        start = (row_box["x"] + row_box["width"] / 2, row_box["y"] + 5)

        self._drag_down(20, start=start, steps=20)
        self.page.wait_for_timeout(400)

        expect(self.sheet).to_have_attribute("open", "")
        expect(
            self.page.get_by_role("heading", name="New conversation")
        ).not_to_be_visible()

    def test_a_tap_on_a_row_still_picks_it(self):
        self.sheet.get_by_role("button", name="New conversation").click()

        expect(self.sheet).not_to_have_attribute("open", "")
        expect(
            self.page.get_by_role("heading", name="New conversation")
        ).to_be_visible()

    def test_a_flick_followed_by_a_pause_springs_back(self):
        self._drag_down(30, steps=3, frame_ms=0, hold_ms=400)
        self.page.wait_for_timeout(400)

        expect(self.sheet).to_have_attribute("open", "")
        self.assertEqual(self._box_offset(), 0)

    def test_a_drag_dismissal_never_closes_the_next_opening(self):
        self._drag_down(self.box.bounding_box()["height"] * 0.6)
        # Closed and opened again before the drag's closing slide is over.
        self.page.evaluate(
            "() => { const d = document.getElementById('chat-new-sheet');"
            " d.close(); d.showModal(); }"
        )
        self.page.wait_for_timeout(500)

        expect(self.sheet).to_have_attribute("open", "")

    def test_widening_past_the_phone_layout_closes_the_sheet(self):
        self.page.set_viewport_size(DESKTOP_VIEWPORT)

        expect(self.sheet).not_to_have_attribute("open", "")
        self.page.get_by_role("button", name="New conversation (Alt+N)").click()
        expect(
            self.page.get_by_role("heading", name="New conversation")
        ).to_be_visible()
