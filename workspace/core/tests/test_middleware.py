from django.contrib.auth import get_user_model
from django.test import TestCase

ALPINE = {"HTTP_X_ALPINE_REQUEST": "true"}


class ApiFragmentGateTests(TestCase):
    """alpine-ajax renders whatever it is answered as markup, and the API
    answers with what other people wrote."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="alice", password="pass12345"
        )
        self.client.force_login(self.user)

    def test_the_api_refuses_a_page_fragment_request(self):
        response = self.client.get("/api/v1/files", **ALPINE)

        self.assertEqual(response.status_code, 400)
        self.assertIn("detail", response.json())

    def test_an_encoded_path_is_refused_too(self):
        response = self.client.get("/%61pi/v1/files", **ALPINE)

        self.assertEqual(response.status_code, 400)

    def test_the_api_answers_its_other_callers(self):
        self.assertEqual(self.client.get("/api/v1/files").status_code, 200)

    def test_an_answer_kept_by_the_browser_is_not_reused_for_a_fragment(self):
        self.assertIn(
            "X-Alpine-Request", self.client.get("/api/v1/files").headers["Vary"]
        )

    def test_a_page_still_answers_a_fragment_request(self):
        self.assertEqual(self.client.get("/notes", **ALPINE).status_code, 200)
