"""The file browser's listing read a page at a time, filtered on the server.

A render starts with a page and ends with a sentinel holding the URL of the
next one (``?after=``); a refresh keeps every row the page had loaded
(``?until=``), and a link to a file opens on the rows up to it (``?open=``).
"""

import re
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.files.models import File, FileTag, Tag
from workspace.files.services import tree
from workspace.users.services.settings import set_setting

User = get_user_model()

ALPINE = {"X-Alpine-Request": "true"}


@patch("workspace.files.ui.views.PAGE_SIZE", 2)
class ListingPagesTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.docs = tree.create_folder(self.alice, "Docs")
        self.url = f"/files/{self.docs.uuid}"
        self.files = [
            self.file(name) for name in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt")
        ]
        self.client.force_login(self.alice)

    def tearDown(self):
        cache.clear()

    def file(self, name, **fields):
        return File.objects.create(
            owner=self.alice,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            parent=self.docs,
            **fields,
        )

    @staticmethod
    def listed(response):
        return [node.name for node in response.context["nodes"]]

    @staticmethod
    def more_url(response):
        match = re.search(
            r'id="listing-more"[^>]*data-url="([^"]*)"', response.content.decode()
        )
        return match.group(1).replace("&amp;", "&") if match else None

    def test_a_render_starts_with_a_page_and_the_url_of_the_next(self):
        response = self.client.get(self.url)

        self.assertEqual(self.listed(response), ["a.txt", "b.txt"])
        self.assertTrue(self.more_url(response).startswith(f"{self.url}?after="))
        self.assertContains(response, 'data-total="5"')

    def test_the_pages_read_every_node_once(self):
        response = self.client.get(self.url)
        names = self.listed(response)
        while url := self.more_url(response):
            response = self.client.get(url, headers=ALPINE)
            self.assertNotContains(response, 'id="folder-browser"')
            names += self.listed(response)

        self.assertEqual(names, ["a.txt", "b.txt", "c.txt", "d.txt", "e.txt"])
        self.assertNotContains(response, "data-url=")

    def test_a_refresh_once_every_page_is_in_keeps_every_row(self):
        response = self.client.get(self.url)
        while url := self.more_url(response):
            response = self.client.get(url, headers=ALPINE)
        end = re.search(
            r'id="listing-more" data-end="([^"]*)"', response.content.decode()
        ).group(1)
        self.file("f.txt")

        response = self.client.get(f"{self.url}?until={end}", headers=ALPINE)

        self.assertEqual(
            self.listed(response), ["a.txt", "b.txt", "c.txt", "d.txt", "e.txt"]
        )
        self.assertIsNotNone(self.more_url(response))

    def test_a_node_created_above_the_cursor_shifts_nothing(self):
        url = self.more_url(self.client.get(self.url))
        self.file("aa.txt")

        response = self.client.get(url, headers=ALPINE)

        self.assertEqual(self.listed(response), ["c.txt", "d.txt"])

    def test_the_next_page_keeps_its_order_when_the_default_sort_changes(self):
        url = self.more_url(self.client.get(self.url))
        set_setting(
            self.alice,
            "files",
            "preferences",
            {"defaultSort": "name", "defaultSortDir": "desc"},
        )

        response = self.client.get(url, headers=ALPINE)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.listed(response), ["c.txt", "d.txt"])

    def test_the_next_page_names_the_order_once(self):
        url = self.more_url(self.client.get(self.url, {"ordering": "-name"}))

        self.assertEqual(parse_qs(urlsplit(url).query)["ordering"], ["-name"])

    def test_all_reads_every_row_after_the_cursor(self):
        url = self.more_url(self.client.get(self.url))

        response = self.client.get(f"{url}&all=1", headers=ALPINE)

        self.assertEqual(self.listed(response), ["c.txt", "d.txt", "e.txt"])
        self.assertIsNone(self.more_url(response))

    def test_a_refresh_keeps_the_rows_the_page_had_loaded(self):
        page = self.client.get(self.more_url(self.client.get(self.url)), headers=ALPINE)
        cursor = re.search(r'data-cursor="([^"]*)"', page.content.decode()).group(1)
        self.file("bb.txt")

        response = self.client.get(f"{self.url}?until={cursor}", headers=ALPINE)

        self.assertEqual(
            self.listed(response), ["a.txt", "b.txt", "bb.txt", "c.txt", "d.txt"]
        )
        self.assertIsNotNone(self.more_url(response))

    def test_a_cursor_of_another_order_reads_a_first_page(self):
        cursor = parse_qs(urlsplit(self.more_url(self.client.get(self.url))).query)[
            "after"
        ][0]

        response = self.client.get(
            f"{self.url}?ordering=-name&until={cursor}", headers=ALPINE
        )

        self.assertEqual(self.listed(response), ["e.txt", "d.txt"])

    def test_a_link_to_a_file_opens_on_the_rows_up_to_it(self):
        response = self.client.get(f"{self.url}?open={self.files[3].uuid}")

        self.assertEqual(self.listed(response), ["a.txt", "b.txt", "c.txt", "d.txt"])
        self.assertNotIn("open=", self.more_url(response))

    def test_the_url_of_the_next_page_keeps_the_filters_and_the_sort(self):
        response = self.client.get(self.url, {"ordering": "-name", "q": ".txt"})

        query = parse_qs(urlsplit(self.more_url(response)).query)
        self.assertEqual(query["ordering"], ["-name"])
        self.assertEqual(query["q"], [".txt"])
        self.assertEqual(self.listed(response), ["e.txt", "d.txt"])

    def test_a_page_of_another_listing_cannot_be_read_with_a_cursor(self):
        bob = User.objects.create_user(username="bob", password="x")
        private = tree.create_folder(bob, "Private")
        cursor = parse_qs(urlsplit(self.more_url(self.client.get(self.url))).query)[
            "after"
        ][0]

        response = self.client.get(
            f"/files/{private.uuid}?after={cursor}", headers=ALPINE
        )

        self.assertEqual(response.status_code, 404)

    def test_a_cursor_it_cannot_read_is_refused(self):
        response = self.client.get(f"{self.url}?after=nope", headers=ALPINE)

        self.assertEqual(response.status_code, 400)


class ListingFiltersTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.docs = tree.create_folder(self.alice, "Docs")
        self.url = f"/files/{self.docs.uuid}"
        self.report = self.file("Rapport été.txt", size=10)
        self.notes = self.file("notes.txt", size=5)
        self.hidden = self.file(".hidden")
        self.sub = tree.create_folder(self.alice, "Sub", self.docs)
        self.client.force_login(self.alice)

    def tearDown(self):
        cache.clear()

    def file(self, name, **fields):
        return File.objects.create(
            owner=self.alice,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            parent=self.docs,
            **fields,
        )

    @staticmethod
    def listed(response):
        return [node.name for node in response.context["nodes"]]

    def test_the_name_filter_ignores_case_and_accents(self):
        response = self.client.get(self.url, {"q": "ETE"})

        self.assertEqual(self.listed(response), ["Rapport été.txt"])
        self.assertContains(response, "1 of 3 items")

    def test_the_toolbar_reads_its_controls_from_the_address(self):
        tag = Tag.objects.create(owner=self.alice, name="Work")
        FileTag.objects.create(file=self.report, tag=tag)

        response = self.client.get(
            self.url,
            {
                "q": "rap",
                "node_type": "file",
                "with_tag": str(tag.uuid),
                "ordering": "-size",
            },
        )

        self.assertEqual(
            response.context["listing_state"],
            {
                "q": "rap",
                "type": "files",
                "tags": [str(tag.uuid)],
                "sort": "size",
                "dir": "desc",
                "explicit_sort": True,
            },
        )
        self.assertEqual(self.listed(response), ["Rapport été.txt"])

    def test_the_toolbar_shows_the_filter_the_server_applies_however_spelled(self):
        for query, shown in (
            ("node_type=file&node_type=file", "files"),
            ("node_type=folder,folder", "folders"),
            ("favorite=on", "favorites"),
        ):
            with self.subTest(query=query):
                response = self.client.get(f"{self.url}?{query}")

                self.assertEqual(response.context["listing_state"]["type"], shown)

    def test_the_toolbar_names_each_tag_once(self):
        tag = Tag.objects.create(owner=self.alice, name="Work")

        response = self.client.get(
            f"{self.url}?with_tag={tag.uuid}&with_tag={tag.uuid},{tag.uuid}"
        )

        self.assertEqual(response.context["listing_state"]["tags"], [str(tag.uuid)])

    def test_the_default_sort_preference_applies_without_an_ordering(self):
        set_setting(
            self.alice,
            "files",
            "preferences",
            {"defaultSort": "size", "defaultSortDir": "desc"},
        )

        response = self.client.get(self.url)

        self.assertEqual(self.listed(response), ["Rapport été.txt", "notes.txt", "Sub"])
        self.assertEqual(response.context["listing_state"]["sort"], "size")
        self.assertFalse(response.context["listing_state"]["explicit_sort"])

    def test_hidden_files_follow_the_preference(self):
        self.assertNotIn(".hidden", self.listed(self.client.get(self.url)))

        set_setting(self.alice, "files", "preferences", {"showHiddenFiles": True})

        self.assertIn(".hidden", self.listed(self.client.get(self.url)))

    def test_a_filter_that_leaves_nothing_says_so_and_keeps_the_toolbar(self):
        response = self.client.get(self.url, {"q": "nothing like it"}, headers=ALPINE)

        self.assertContains(response, "No matching items")
        self.assertContains(response, 'data-testid="listing-filter-bar"')
        self.assertContains(response, "0 of 3 items")

    def test_an_empty_folder_shows_its_empty_state(self):
        empty = tree.create_folder(self.alice, "Empty")

        response = self.client.get(f"/files/{empty.uuid}")

        self.assertContains(response, "This folder is empty")
        self.assertNotContains(response, "No matching items")

    def test_a_filter_it_cannot_read_answers_400_to_the_page(self):
        response = self.client.get(self.url, {"node_type": "nope"}, headers=ALPINE)

        self.assertEqual(response.status_code, 400)

    def test_a_link_carrying_one_opens_the_listing_without_its_filters(self):
        response = self.client.get("/files?favorites=1&ordering=nope&q=x")

        self.assertRedirects(
            response, "/files?favorites=1", fetch_redirect_response=False
        )

    def test_a_folder_link_carrying_one_opens_the_folder(self):
        response = self.client.get(self.url, {"ordering": "nope", "q": "x"})

        self.assertRedirects(response, self.url, fetch_redirect_response=False)

    def test_a_tag_link_carrying_one_opens_the_tag(self):
        tag = Tag.objects.create(owner=self.alice, name="Work")

        response = self.client.get(
            "/files", {"tag": str(tag.uuid), "ordering": "nope", "shared": "1"}
        )

        self.assertRedirects(
            response, f"/files?tag={tag.uuid}", fetch_redirect_response=False
        )

    def test_a_trash_link_carrying_one_opens_the_trash(self):
        response = self.client.get("/files/trash", {"ordering": "nope"})

        self.assertRedirects(response, "/files/trash", fetch_redirect_response=False)

    def test_the_redirect_names_the_view_whatever_spelling_the_link_used(self):
        response = self.client.get("/files?favorites=yes&ordering=nope&junk=1")

        self.assertRedirects(
            response, "/files?favorites=1", fetch_redirect_response=False
        )
