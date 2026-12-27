"""E2E: the image viewer's AI edit, on a desktop and on a phone."""

from __future__ import annotations

import io
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import override_settings
from PIL import Image
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File
from workspace.files.services import tree

VIEWER = "[data-file-viewer-inline]"


def _png(color, size=(320, 240)):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


@override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
class AIEditTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        for target, answer in (
            ("workspace.ai.services.image.ai_edit_image", _png("blue", (350, 200))),
            (
                "workspace.ai.services.edit_prompts.refine_edit_prompt",
                "Turn the red wall blue.",
            ),
        ):
            patcher = patch(target, return_value=answer)
            setattr(self, target.rpartition(".")[2], patcher.start())
            self.addCleanup(patcher.stop)
        self.owner = self.create_user(username="retoucher")
        self.login_as(self.owner)
        for name in ("a.png", "b.png"):
            self.image = tree.create_file(
                self.owner,
                name,
                content=ContentFile(_png("red"), name=name),
                mime_type="image/png",
            )

    def _open(self):
        self.page.goto(f"{self.live_server_url}/files?open={self.image.uuid}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        viewer = self.page.locator(VIEWER)
        viewer.get_by_test_id("ai-edit-start").click()
        return viewer

    def _generate(self, viewer, prompt="blue wall"):
        viewer.get_by_test_id("ai-edit-prompt").fill(prompt)
        viewer.get_by_test_id("ai-edit-generate").click()
        expect(viewer.get_by_test_id("ai-edit-version")).to_be_visible()

    def test_a_version_is_compared_then_saved_as_a_copy(self):
        viewer = self._open()
        self._generate(viewer)
        self.assertEqual(self.ai_edit_image.call_args[0][1], "Turn the red wall blue.")

        split = viewer.get_by_test_id("ai-edit-split")
        box = split.bounding_box()
        middle = box["y"] + box["height"] / 2
        self.page.mouse.move(box["x"] + box["width"] / 2, middle)
        self.page.mouse.down()
        self.page.mouse.move(box["x"] + box["width"] / 4, middle, steps=4)
        self.page.mouse.up()
        self.assertAlmostEqual(float(split.input_value()), 25, delta=2)

        # The original lies right behind the version, filling the same frame.
        frame = viewer.get_by_test_id("ai-edit-version").bounding_box()
        behind = viewer.locator('[x-ref="image"]').bounding_box()
        self.assertLessEqual(behind["x"], frame["x"] + 1)
        self.assertLessEqual(behind["y"], frame["y"] + 1)
        self.assertGreaterEqual(
            behind["y"] + behind["height"], frame["y"] + frame["height"] - 1
        )

        save = viewer.get_by_test_id("ai-edit-save")
        save.click()
        expect(save.get_by_text("Copy saved")).to_be_visible()
        copy = File.objects.get(owner=self.owner, name="b_edited.png")
        self.assertEqual(copy.parent_id, self.image.parent_id)

    def test_the_gallery_waits_and_leaving_asks(self):
        viewer = self._open()
        self._generate(viewer)
        self.page.locator("body").press("ArrowLeft")
        expect(viewer.locator("h3")).to_have_text("b.png")

        viewer.get_by_test_id("ai-edit-toolbar").get_by_text("Close").click()
        dialog = self.page.locator("#app-dialog-confirm")
        expect(dialog).to_be_visible()
        self.page.locator("#app-dialog-confirm-cancel").click()
        expect(viewer.get_by_test_id("ai-edit-version")).to_be_visible()

        viewer.get_by_test_id("ai-edit-toolbar").get_by_text("Close").click()
        self.page.locator("#app-dialog-confirm-ok").click()
        expect(viewer.get_by_test_id("ai-edit-panel")).to_be_hidden()

    def test_on_a_phone_the_prompt_sits_under_a_visible_image(self):
        self.page.set_viewport_size({"width": 360, "height": 740})
        viewer = self._open()
        self._generate(viewer)

        image = viewer.get_by_test_id("ai-edit-version").bounding_box()
        prompt = viewer.get_by_test_id("ai-edit-prompt").bounding_box()
        generate = viewer.get_by_test_id("ai-edit-generate").bounding_box()
        self.assertGreater(image["width"], 300)
        self.assertGreaterEqual(prompt["y"], image["y"] + image["height"])
        self.assertLessEqual(generate["y"] + generate["height"], 740)

    def test_the_switch_is_remembered(self):
        viewer = self._open()
        with self.page.expect_response(lambda r: "/api/v1/settings/" in r.url):
            viewer.get_by_test_id("ai-edit-refine").uncheck()
        self._generate(viewer)
        self.refine_edit_prompt.assert_not_called()

        self.page.once("dialog", lambda dialog: dialog.accept())
        viewer = self._open()
        expect(viewer.get_by_test_id("ai-edit-refine")).not_to_be_checked()
