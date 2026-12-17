from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import path
from django_http_compression import middleware as compression

from workspace.common.middleware import CacheControlMiddleware
from workspace.common.pagination import HAS_MORE_HEADER, TOTAL_COUNT_HEADER

factory = RequestFactory()


def _run(response):
    middleware = CacheControlMiddleware(lambda request: response)
    return middleware(factory.get("/"))


class CacheControlMiddlewareTests(SimpleTestCase):
    def test_html_response_gets_private_no_cache(self):
        response = _run(HttpResponse("<html></html>"))
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_existing_cache_control_is_preserved(self):
        original = HttpResponse("<html></html>")
        original["Cache-Control"] = "private, max-age=604800, immutable"
        response = _run(original)
        self.assertEqual(
            response["Cache-Control"], "private, max-age=604800, immutable"
        )

    def test_a_response_of_any_type_gets_private_no_cache(self):
        """One user's JSON list or download is no more a shared cache's to
        keep than their page."""
        response = _run(JsonResponse({"ok": True}))
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_a_response_other_than_a_page_does_not_vary_on_the_swap(self):
        response = _run(JsonResponse({"ok": True}))
        self.assertFalse(response.has_header("Vary"))

    def test_html_response_varies_on_alpine_request(self):
        """A page and the fragment alpine-ajax swaps into it share a URL: back
        and forward would otherwise show the stored fragment as the page."""
        response = _run(HttpResponse("<html></html>"))
        self.assertIn("X-Alpine-Request", response["Vary"])

    def test_html_response_with_its_own_policy_still_varies(self):
        original = HttpResponse("<div id='fragment'></div>")
        original["Cache-Control"] = "private, no-store"
        response = _run(original)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertIn("X-Alpine-Request", response["Vary"])


def _html_page(request):
    return HttpResponse("<html><body>stable body</body></html>")


# The total the list page below reports, changed by a test between two reads.
_page_total = {"count": 4}


def _list_page(request):
    response = JsonResponse([{"name": "first row"}], safe=False)
    response[HAS_MORE_HEADER] = "true"
    response[TOTAL_COUNT_HEADER] = str(_page_total["count"])
    return response


def _long_page(request):
    return HttpResponse("<html><body>" + "a page long enough to compress " * 40)


urlpatterns = [
    path("test-html-page", _html_page),
    path("test-list-page", _list_page),
    path("test-long-page", _long_page),
]


@override_settings(ROOT_URLCONF="workspace.common.tests.test_middleware")
class CompressedRevalidationTests(TestCase):
    """The ETag names the page, not the coding it travelled in."""

    def _tag(self, coding):
        response = self.client.get("/test-long-page", HTTP_ACCEPT_ENCODING=coding)
        if coding != "identity":
            self.assertEqual(response.get("Content-Encoding"), coding)
        return response["ETag"]

    def test_every_coding_carries_the_tag_of_the_page(self):
        tags = {self._tag(coding) for coding in ("gzip", "br", "identity")}
        self.assertEqual(len(tags), 1)

    def test_a_304_carries_the_tag_its_200_would(self):
        """RFC 9110 section 15.4.5: the compression weakens the tag of a 200
        it compresses, and never sees the 304 that stands for it."""
        tag = self._tag("gzip")

        response = self.client.get(
            "/test-long-page", HTTP_ACCEPT_ENCODING="gzip", HTTP_IF_NONE_MATCH=tag
        )

        self.assertEqual(response.status_code, 304)
        self.assertEqual(response["ETag"], tag)

    def test_a_tag_taken_in_one_coding_revalidates_in_another(self):
        """A browser that changes what it accepts still gets its 304."""
        tag = self._tag("gzip")

        response = self.client.get(
            "/test-long-page", HTTP_ACCEPT_ENCODING="br", HTTP_IF_NONE_MATCH=tag
        )

        self.assertEqual(response.status_code, 304)

    def test_a_304_is_never_compressed_first(self):
        tag = self._tag("gzip")

        with mock.patch.object(
            compression, "gzip_compress", wraps=compression.gzip_compress
        ) as compressed:
            response = self.client.get(
                "/test-long-page", HTTP_ACCEPT_ENCODING="gzip", HTTP_IF_NONE_MATCH=tag
            )

        self.assertEqual(response.status_code, 304)
        compressed.assert_not_called()


@override_settings(ROOT_URLCONF="workspace.common.tests.test_middleware")
class FullStackCacheControlTests(TestCase):
    """The policy and the ETag/304 path must coexist through the real stack."""

    def test_html_page_carries_policy_and_etag(self):
        response = self.client.get("/test-html-page")
        self.assertEqual(response["Cache-Control"], "private, no-cache")
        self.assertTrue(response.has_header("ETag"))

    def test_conditional_get_returns_304(self):
        etag = self.client.get("/test-html-page")["ETag"]
        response = self.client.get("/test-html-page", HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(response.status_code, 304)
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_unchanged_list_page_returns_304(self):
        etag = self.client.get("/test-list-page")["ETag"]
        response = self.client.get("/test-list-page", HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(response.status_code, 304)

    def test_list_page_whose_total_changed_is_sent_again(self):
        """A 304 carries no X-Total-Count: matching it would leave the client
        on the total it stored, the rows of the page being the same."""
        self.addCleanup(_page_total.update, count=4)
        etag = self.client.get("/test-list-page")["ETag"]
        _page_total["count"] = 5

        response = self.client.get("/test-list-page", HTTP_IF_NONE_MATCH=etag)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response[TOTAL_COUNT_HEADER], "5")


class RealPagesCacheControlTests(TestCase):
    def test_authenticated_dashboard_carries_policy(self):
        user = get_user_model().objects.create_user("alice", password="pw")
        self.client.force_login(user)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_authenticated_page_revalidates_to_304(self):
        """A page rendered twice must be the same twice, or its ETag never
        matches: a CSRF token in it is masked afresh on every render."""
        user = get_user_model().objects.create_user("alice", password="pw")
        self.client.force_login(user)
        etag = self.client.get("/")["ETag"]

        response = self.client.get("/", HTTP_IF_NONE_MATCH=etag)

        self.assertEqual(response.status_code, 304)

    def test_a_page_sets_the_csrf_cookie_its_scripts_read(self):
        """No page renders the token: its scripts read it from the cookie, so
        a session signed in without the login form (SSO, a test) must get
        the cookie from the first page it opens."""
        user = get_user_model().objects.create_user("alice", password="pw")
        self.client.force_login(user)
        self.assertNotIn(settings.CSRF_COOKIE_NAME, self.client.cookies)

        response = self.client.get("/")

        self.assertIn(settings.CSRF_COOKIE_NAME, response.cookies)
        self.assertNotRegex(
            response.content.decode(), r'name="csrfmiddlewaretoken" value="[^"]+"'
        )

    def test_login_page_keeps_its_never_cache_policy(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
