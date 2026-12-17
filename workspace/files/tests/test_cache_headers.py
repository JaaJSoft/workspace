"""What a browser may keep of the file browser and of a file's bytes."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.files.models import File

User = get_user_model()

ALPINE = {"HTTP_X_ALPINE_REQUEST": "true"}


class BrowserFragmentVaryTests(TestCase):
    """The browser and the part alpine-ajax swaps in are served at one URL."""

    def setUp(self):
        self.user = User.objects.create_user(username="vary", password="x")
        self.client.force_login(self.user)
        self.folder = File.objects.create(
            owner=self.user, name="Archive", node_type=File.NodeType.FOLDER
        )

    def test_the_page_and_its_fragment_vary_on_the_alpine_request(self):
        """Back and forward reuse what the browser stored under the URL
        without revalidating it: the last swap, shown as the page, unless
        the stored response says it depended on the header."""
        url = f"/files/{self.folder.uuid}"
        page = self.client.get(url)
        fragment = self.client.get(url, **ALPINE)

        self.assertContains(page, "<html")
        self.assertNotContains(fragment, "<html")
        for response in (page, fragment):
            self.assertIn("X-Alpine-Request", response["Vary"])
