"""E2E cover for optimizing files from the bulk bar.

The JS tests pin what the bar, the menu and the browser send; this checks
that a rendered page offers the action on JPEGs and that the operation
converts them. Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import io

import numpy
from django.core.files.base import ContentFile
from PIL import Image
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File
from workspace.files.services import tree


def _textured_jpeg(seed):
    # JPEG XL does not beat a tiny flat JPEG, which would be skipped.
    noise = numpy.random.default_rng(seed).integers(0, 255, (240, 320, 3), "uint8")
    buffer = io.BytesIO()
    Image.fromarray(noise).save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


class OptimizeFromTheBulkBarTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="photographer")
        self.photos = [
            tree.create_file(
                self.user,
                name,
                content=ContentFile(_textured_jpeg(seed), name=name),
            )
            for seed, name in enumerate(("beach.jpg", "sunset.jpg"))
        ]
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/files")

    def _select(self, node):
        self.page.locator(
            f'#listing-items tr[data-uuid="{node.pk}"] td[data-col="select"] '
            'input[type="checkbox"]'
        ).click()

    def test_the_selected_jpegs_become_jpeg_xl(self):
        for photo in self.photos:
            self._select(photo)

        optimize = self.page.locator('#folder-browser button[title="Optimize"]')
        expect(optimize).to_be_enabled()
        optimize.click()
        self.page.locator("#app-dialog-confirm-ok").click()

        expect(self.page.get_by_text("Optimized 2 files")).to_be_visible()
        expect(self.page.locator("#listing-items")).to_contain_text("beach.jxl")
        self.assertEqual(
            sorted(
                File.objects.filter(deleted_at__isnull=True).values_list(
                    "name", flat=True
                )
            ),
            ["beach.jxl", "sunset.jxl"],
        )
        self.assertEqual(
            sorted(
                File.objects.filter(deleted_at__isnull=False).values_list(
                    "name", flat=True
                )
            ),
            ["beach.jpg", "sunset.jpg"],
        )
