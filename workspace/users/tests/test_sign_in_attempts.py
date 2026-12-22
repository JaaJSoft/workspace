"""Neither sign-in form lets a password be found by trying them all."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.common.password_attempts import FROM_ONE_NETWORK

User = get_user_model()

PASSWORD = "correct-horse-battery-9"
REFUSAL = "Too many wrong passwords. Try again in 15 minutes."


class SignInAttemptsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser("root", password=PASSWORD)

    def sign_in(self, page, password, username="root"):
        return self.client.post(page, {"username": username, "password": password})

    def guess(self, page, username="root", times=FROM_ONE_NETWORK):
        for n in range(times):
            response = self.sign_in(page, f"wrong-{n}", username)
            self.assertNotContains(response, REFUSAL)

    def test_the_right_password_is_refused_after_too_many_wrong_ones(self):
        for tried, then in (
            ("/login", "/login"),
            ("/admin/login/", "/admin/login/"),
            ("/login", "/admin/login/"),
        ):
            with self.subTest(tried=tried, then=then):
                username = f"admin{len(tried)}{len(then)}"
                User.objects.create_superuser(username, password=PASSWORD)
                self.guess(tried, username)

                response = self.sign_in(then, PASSWORD, username)

                self.assertContains(response, REFUSAL)
                self.assertNotIn("_auth_user_id", self.client.session)

    def test_an_unknown_account_gets_the_same_answer(self):
        self.guess("/login", "nobody")

        self.assertContains(self.sign_in("/login", PASSWORD, "nobody"), REFUSAL)

    def test_a_few_mistakes_do_not_keep_the_owner_out(self):
        self.guess("/login", times=FROM_ONE_NETWORK - 1)

        self.assertEqual(self.sign_in("/login", PASSWORD).status_code, 302)

    def test_an_incomplete_form_is_no_attempt(self):
        for _ in range(2 * FROM_ONE_NETWORK):
            self.sign_in("/login", "")

        self.assertEqual(self.sign_in("/login", PASSWORD).status_code, 302)

    def test_a_wrong_password_still_says_so(self):
        response = self.sign_in("/login", "wrong")

        self.assertContains(response, "Invalid username or password.")
