import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from workspace.core.services.translations import catalog_fingerprint, catalog_version
from workspace.users.services.settings import set_setting

User = get_user_model()


class JavaScriptCatalogTests(TestCase):
    def tearDown(self):
        cache.clear()

    def test_serves_the_catalog_of_the_language_in_the_url(self):
        response = self.client.get("/i18n/fr")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/javascript"))
        self.assertEqual(response["Content-Language"], "fr")
        self.assertContains(response, '"Today": "Aujourd\\u2019hui"')

    def test_language_comes_from_the_url_not_the_user(self):
        # A browser-cached response must not depend on who asked for it.
        user = User.objects.create_user(username="catalog", password="pass")
        set_setting(user, "core", "language", "fr")
        self.client.force_login(user)
        response = self.client.get("/i18n/en")
        self.assertEqual(response["Content-Language"], "en")
        self.assertNotContains(response, "Aujourd")

    def test_serves_the_shared_server_side_catalog_too(self):
        # One translation of the words every module uses, for scripts too.
        response = self.client.get("/i18n/fr")
        self.assertContains(response, '"Cancel": "Annuler"')

    def test_unknown_language_is_not_found(self):
        self.assertEqual(self.client.get("/i18n/xx").status_code, 404)

    def test_django_own_catalogs_stay_out(self):
        # The admin's djangojs catalog translates "Today" in its own words
        # (with a straight apostrophe) and "Now", which no workspace catalog
        # carries.
        response = self.client.get("/i18n/fr")
        self.assertNotContains(response, "Aujourd'hui")
        self.assertNotContains(response, '"Now"')

    @override_settings(DEBUG=False)
    def test_browser_may_cache_it(self):
        response = self.client.get("/i18n/fr")
        self.assertIn("max-age=86400", response["Cache-Control"])
        self.assertIn("public", response["Cache-Control"])

    @override_settings(DEBUG=False)
    def test_the_catalog_the_shell_links_is_kept_for_good(self):
        """Named by what it serves: another translation is another URL,
        nothing to revalidate until then."""
        response = self.client.get("/i18n/fr", {"v": catalog_version()})
        self.assertIn("immutable", response["Cache-Control"])
        self.assertIn("max-age=31536000", response["Cache-Control"])

    @override_settings(DEBUG=False)
    def test_the_catalog_under_another_token_is_kept_a_day(self):
        """A page left open across an upgrade asks under the token it had,
        and gets today's catalog: not a reason to keep it for good."""
        response = self.client.get("/i18n/fr", {"v": "0.47.0"})
        self.assertNotIn("immutable", response["Cache-Control"])
        self.assertIn("max-age=86400", response["Cache-Control"])

    def test_the_shell_links_the_catalog_under_its_fingerprint(self):
        """Not under the app's version: a build of main, or a release rebuilt
        with other translations, keeps the same one."""
        user = User.objects.create_user("reader", password="pw")
        self.client.force_login(user)
        response = self.client.get("/")
        self.assertContains(response, f"/i18n/en?v={catalog_version()}")

    def test_another_translation_is_another_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            compiled = Path(tmp) / "django.mo"
            compiled.write_bytes(b"one translation")
            before = catalog_fingerprint([compiled], "6.0")
            compiled.write_bytes(b"another translation")

            self.assertNotEqual(catalog_fingerprint([compiled], "6.0"), before)

    def test_another_django_is_another_fingerprint(self):
        """Django ships translations of its own, merged into the catalog."""
        with tempfile.TemporaryDirectory() as tmp:
            compiled = Path(tmp) / "django.mo"
            compiled.write_bytes(b"one translation")

            self.assertNotEqual(
                catalog_fingerprint([compiled], "6.1"),
                catalog_fingerprint([compiled], "6.0"),
            )

    @override_settings(DEBUG=True)
    def test_revalidated_in_debug(self):
        response = self.client.get("/i18n/fr")
        self.assertEqual(response["Cache-Control"], "no-cache")
