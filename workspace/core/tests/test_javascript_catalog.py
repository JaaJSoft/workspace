from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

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

    @override_settings(DEBUG=False, APP_VERSION="1.2.3")
    def test_the_catalog_of_this_release_is_kept_for_good(self):
        """The shell links it under the release, and the next release is
        another URL: nothing to revalidate until then."""
        response = self.client.get("/i18n/fr", {"v": "1.2.3"})
        self.assertIn("immutable", response["Cache-Control"])
        self.assertIn("max-age=31536000", response["Cache-Control"])

    @override_settings(DEBUG=False, APP_VERSION="1.2.3")
    def test_the_catalog_under_another_release_is_kept_a_day(self):
        """A page left open across an upgrade asks under the release it had,
        and gets today's catalog: not a reason to keep it for good."""
        response = self.client.get("/i18n/fr", {"v": "1.2.2"})
        self.assertNotIn("immutable", response["Cache-Control"])
        self.assertIn("max-age=86400", response["Cache-Control"])

    @override_settings(DEBUG=False, APP_VERSION="dev")
    def test_dev_names_no_release(self):
        response = self.client.get("/i18n/fr", {"v": "dev"})
        self.assertNotIn("immutable", response["Cache-Control"])

    @override_settings(DEBUG=True)
    def test_revalidated_in_debug(self):
        response = self.client.get("/i18n/fr")
        self.assertEqual(response["Cache-Control"], "no-cache")
