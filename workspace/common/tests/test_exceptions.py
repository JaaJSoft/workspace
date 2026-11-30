"""The API errors DRF has no class for: each answers its status with a body."""

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from workspace.common.exceptions import BadGateway, Conflict, Gone, Unavailable

STATUSES = {Conflict: 409, BadGateway: 502, Gone: 410, Unavailable: 503}


class _Raising(APIView):
    permission_classes = []
    authentication_classes = []
    error = None

    def get(self, request):
        raise self.error


class ApiExceptionTests(SimpleTestCase):
    def answer(self, error):
        return _Raising.as_view(error=error)(APIRequestFactory().get("/"))

    def test_each_answers_its_status_with_a_detail(self):
        for exception, status in STATUSES.items():
            with self.subTest(exception=exception.__name__):
                response = self.answer(exception())

                self.assertEqual(response.status_code, status)
                self.assertEqual(list(response.data), ["detail"])
                self.assertTrue(str(response.data["detail"]))
                self.assertEqual(response.data["detail"].code, exception.default_code)

    def test_a_message_given_replaces_the_default_one(self):
        for exception in STATUSES:
            with self.subTest(exception=exception.__name__):
                response = self.answer(exception("Too late to undo."))

                self.assertEqual(response.data, {"detail": "Too late to undo."})

    def test_a_conflict_may_say_more_than_a_detail(self):
        response = self.answer(
            Conflict({"detail": "Pick the name to keep.", "persons": [{"name": "Ann"}]})
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.data,
            {"detail": "Pick the name to keep.", "persons": [{"name": "Ann"}]},
        )
