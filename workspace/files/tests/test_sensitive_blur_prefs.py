"""The blur of sensitive previews: one core setting, offered in the
Preferences panel of every module that shows previews."""

import json
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import TestCase

from workspace.files.sensitivity import blur_choices, blur_settings
from workspace.users.services.settings import set_setting

User = get_user_model()

_DATA = re.compile(
    r'<script id="sensitive-blur-data" type="application/json">(.*?)</script>'
)


class BlurSettingsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def tearDown(self):
        cache.clear()

    def test_the_slider_steps_run_from_strict_to_off(self):
        self.assertEqual(
            [choice["value"] for choice in blur_choices()],
            ["strict", "high", "standard", "low", "off"],
        )

    def test_defaults(self):
        settings = blur_settings(self.user)

        self.assertEqual(settings["value"], "standard")
        self.assertIs(settings["reveal_on_hover"], False)
        self.assertIs(settings["reveal_in_viewer"], False)
        self.assertEqual(settings["choices"], blur_choices())

    def test_a_visitor_gets_the_defaults(self):
        settings = blur_settings(AnonymousUser())

        self.assertEqual(settings["value"], "standard")
        self.assertIs(settings["reveal_on_hover"], False)

    def test_the_stored_core_settings(self):
        set_setting(self.user, "core", "sensitive_blur", "off")
        set_setting(self.user, "core", "reveal_sensitive_on_hover", True)
        set_setting(self.user, "core", "reveal_sensitive_in_viewer", True)

        settings = blur_settings(self.user)

        self.assertEqual(settings["value"], "off")
        self.assertIs(settings["reveal_on_hover"], True)
        self.assertIs(settings["reveal_in_viewer"], True)

    def test_a_malformed_value_reads_as_the_default(self):
        """Written before the API checked it, or by hand: never a broken page."""
        set_setting(self.user, "core", "sensitive_blur", False)
        set_setting(self.user, "core", "reveal_sensitive_on_hover", "yes")
        set_setting(self.user, "core", "reveal_sensitive_in_viewer", "on")

        settings = blur_settings(self.user)

        self.assertEqual(settings["value"], "standard")
        self.assertIs(settings["reveal_on_hover"], False)
        self.assertIs(settings["reveal_in_viewer"], False)


class BlurPreferencesPanelTests(TestCase):
    """Files and Photos offer the same widget, on the same setting."""

    PAGES = ("/files", "/photos")

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def _html(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_every_page_offers_the_widget_and_renders_its_data_once(self):
        for url in self.PAGES:
            with self.subTest(url=url):
                html = self._html(url)

                self.assertIn('data-testid="sensitive-blur-prefs"', html)
                # The five steps, strictest to off.
                self.assertIn('max="4"', html)
                self.assertEqual(len(_DATA.findall(html)), 1)
                self.assertIn("files/ui/js/sensitive_blur.js", html)

    def test_every_page_starts_from_the_value_set_in_another(self):
        set_setting(self.user, "core", "sensitive_blur", "low")
        set_setting(self.user, "core", "reveal_sensitive_in_viewer", True)

        for url in self.PAGES:
            with self.subTest(url=url):
                data = json.loads(_DATA.search(self._html(url)).group(1))

                self.assertEqual(data["value"], "low")
                self.assertIs(data["reveal_in_viewer"], True)
                self.assertIs(data["reveal_on_hover"], False)

    def test_nothing_is_offered_when_nothing_can_be_sensitive(self):
        with patch("workspace.files.sensitivity._provider", None):
            for url in self.PAGES:
                with self.subTest(url=url):
                    html = self._html(url)

                    self.assertNotIn('data-testid="sensitive-blur-prefs"', html)
                    self.assertIsNone(_DATA.search(html))
