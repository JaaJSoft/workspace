"""Signing out leaves the browser nothing of the session to show."""

from django.contrib.auth import get_user_model
from django.test import TestCase

User = get_user_model()


class LogoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="leaving", password="pw")
        self.client.force_login(self.user)

    def test_signing_out_drops_what_the_browser_kept(self):
        """Pages, lists and files are stored ``private`` for the user, and the
        back-forward cache keeps their last pages: the next person on a shared
        computer would page back into them."""
        response = self.client.post("/logout")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Clear-Site-Data"], '"cache"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_sign_out_refused_by_its_csrf_check_drops_nothing(self):
        """A page of another site must not empty this one's cache."""
        client = self.client_class(enforce_csrf_checks=True)
        client.force_login(self.user)

        response = client.post("/logout")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.has_header("Clear-Site-Data"))
