"""The sign-in form, as the browser receives it."""

from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

User = get_user_model()


class _LoginInputs(HTMLParser):
    """The attributes of each named input of the sign-in form."""

    def __init__(self):
        super().__init__()
        self.inputs = {}
        self._in_login_form = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "form" and attributes.get("action") == reverse("login"):
            self._in_login_form = True
        elif tag == "input" and self._in_login_form and "name" in attributes:
            self.inputs[attributes["name"]] = attributes

    def handle_endtag(self, tag):
        if tag == "form":
            self._in_login_form = False


def login_inputs(response):
    parser = _LoginInputs()
    parser.feed(response.content.decode())
    return parser.inputs


class LoginPageTests(TestCase):
    def setUp(self):
        User.objects.create_user(username="alice", password="right-horse")

    def test_a_first_visit_starts_on_an_empty_username(self):
        inputs = login_inputs(self.client.get(reverse("login")))

        self.assertEqual(inputs["username"].get("value", ""), "")
        self.assertIn("autofocus", inputs["username"])
        self.assertNotIn("autofocus", inputs["password"])

    def test_a_refused_attempt_keeps_the_username_and_asks_for_the_password_again(self):
        response = self.client.post(
            reverse("login"), {"username": "alice", "password": "wrong-horse"}
        )
        inputs = login_inputs(response)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(inputs["username"].get("value"), "alice")
        self.assertIn("autofocus", inputs["password"])
        self.assertNotIn("autofocus", inputs["username"])
        self.assertNotIn("value", inputs["password"])
        self.assertNotContains(response, "wrong-horse")

    def test_password_managers_are_told_which_field_is_which(self):
        inputs = login_inputs(self.client.get(reverse("login")))

        self.assertEqual(inputs["username"].get("autocomplete"), "username")
        self.assertEqual(inputs["password"].get("autocomplete"), "current-password")
