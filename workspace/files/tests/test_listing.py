"""A listing of the file browser, a page at a time (services/listing.py)."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.db.backends.base.operations import BaseDatabaseOperations
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from workspace.files.models import File, FileFavorite, FileTag, Tag
from workspace.files.services import trash, tree
from workspace.files.services.listing import (
    InvalidListing,
    Listing,
    ListingView,
)

User = get_user_model()


class ListingFixtures:
    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user(username="alice", password="x")
        self.docs = tree.create_folder(self.alice, "Docs")

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def file(self, name, parent=None, size=0, **fields):
        return File.objects.create(
            owner=self.alice,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            parent=self.docs if parent is None else parent,
            size=size,
            **fields,
        )

    def folder(self, name):
        return tree.create_folder(self.alice, name, self.docs)

    def listing(self, query="", view=None, **options):
        request = RequestFactory().get("/files", query_params=query or None)
        request.user = self.alice
        return Listing(request, view or ListingView(folder=self.docs), **options)

    @staticmethod
    def names(nodes):
        return [node.name for node in nodes]

    def walk(self, listing, size):
        """Every node of *listing*, read *size* rows at a time."""
        seen = []
        cursor = None
        while True:
            nodes = listing.nodes()
            if cursor is not None:
                nodes = nodes.filter(listing.after(cursor))
            page = list(nodes[:size])
            seen.extend(page)
            if len(page) < size:
                return seen
            cursor = listing.cursor_of(page[-1])


class ListingOrderTests(ListingFixtures, TestCase):
    def test_folders_come_first_then_names_without_case_or_accents(self):
        self.file("zoe.txt")
        self.file("Éric.txt")
        self.file("emma.txt")
        self.folder("Zeta")
        self.folder("alpha")

        self.assertEqual(
            self.names(self.listing().nodes()),
            ["alpha", "Zeta", "emma.txt", "Éric.txt", "zoe.txt"],
        )

    def test_every_order_pages_through_every_node_once(self):
        now = timezone.now()
        for index, name in enumerate(["b", "A", "c", "a.md", "B.md", "e"]):
            node = self.file(name, size=index % 3 * 10)
            File.objects.filter(pk=node.pk).update(
                updated_at=now - timedelta(minutes=index % 2),
                created_at=now - timedelta(minutes=index % 3),
            )
        self.folder("dir")
        FileFavorite.objects.create(owner=self.alice, file=File.objects.get(name="c"))

        for ordering in [
            "default",
            "name",
            "-name",
            "size",
            "-size",
            "created",
            "-created",
            "modified",
            "-modified",
            "favorite",
            "-favorite",
            "type",
            "-type",
        ]:
            with self.subTest(ordering=ordering):
                listing = self.listing({"ordering": ordering})
                whole = self.names(listing.nodes())
                self.assertEqual(len(whole), 7)
                for size in (1, 2, 3):
                    self.assertEqual(self.names(self.walk(listing, size)), whole)

    def test_a_descending_sort_turns_its_ties_around_too(self):
        self.file("a", size=5)
        self.file("b", size=5)
        self.file("c", size=1)

        self.assertEqual(
            self.names(self.listing({"ordering": "size"}).nodes()), ["c", "a", "b"]
        )
        self.assertEqual(
            self.names(self.listing({"ordering": "-size"}).nodes()), ["b", "a", "c"]
        )

    def test_the_default_preference_applies_without_an_ordering(self):
        self.file("small", size=1)
        self.file("big", size=9)

        listing = self.listing(default_ordering="-size")

        self.assertEqual(listing.ordering, "-size")
        self.assertEqual(self.names(listing.nodes()), ["big", "small"])

    def test_a_default_preference_the_view_cannot_take_falls_back(self):
        node = self.file("gone")
        trash.soft_delete(node, acting_user=self.alice)

        listing = self.listing(
            view=ListingView(special="trash"), default_ordering="favorite"
        )

        self.assertEqual(listing.ordering, "default")

    def test_an_ordering_it_cannot_read_is_refused(self):
        for value in ("nope", "--name", "favorite"):
            with self.subTest(value=value), self.assertRaises(InvalidListing):
                self.listing({"ordering": value}, view=ListingView(special="trash"))

    def test_the_trash_lists_the_latest_deleted_first(self):
        first, second = self.file("first"), self.file("second")
        trash.soft_delete(first, acting_user=self.alice)
        trash.soft_delete(second, acting_user=self.alice)
        File.objects.filter(pk=first.pk).update(
            deleted_at=timezone.now() + timedelta(minutes=1)
        )

        listing = self.listing(view=ListingView(special="trash"))

        self.assertEqual(self.names(listing.nodes()), ["first", "second"])

    @override_settings(RECENT_FILES_LIMIT=2)
    def test_recent_keeps_the_latest_files_whatever_the_sort(self):
        now = timezone.now()
        for minutes, name in enumerate(["newest", "middle", "oldest"]):
            node = self.file(name)
            File.objects.filter(pk=node.pk).update(
                updated_at=now - timedelta(minutes=minutes)
            )

        default = self.listing(view=ListingView(special="recent"))
        by_name = self.listing({"ordering": "name"}, view=ListingView(special="recent"))

        self.assertEqual(self.names(default.nodes()), ["newest", "middle"])
        self.assertEqual(self.names(by_name.nodes()), ["middle", "newest"])


class ListingCursorTests(ListingFixtures, TestCase):
    def setUp(self):
        super().setUp()
        for name in ["a", "b", "c", "d", "e"]:
            self.file(name)

    def test_a_node_created_or_trashed_above_the_cursor_shifts_nothing_below(self):
        listing = self.listing()
        first_page = list(listing.nodes()[:2])
        cursor = listing.cursor_of(first_page[-1])

        trash.soft_delete(File.objects.get(name="a"), acting_user=self.alice)
        self.file("aa")

        rest = listing.nodes().filter(listing.after(cursor))
        self.assertEqual(self.names(rest), ["c", "d", "e"])

    def test_the_cursor_outlives_the_node_it_was_read_from(self):
        listing = self.listing()
        cursor = listing.cursor_of(list(listing.nodes()[:2])[-1])

        trash.soft_delete(File.objects.get(name="b"), acting_user=self.alice)

        self.assertEqual(
            self.names(listing.nodes().filter(listing.after(cursor))), ["c", "d", "e"]
        )

    def test_up_to_holds_the_cursor_node_and_what_came_before(self):
        listing = self.listing()
        cursor = listing.cursor_of(list(listing.nodes()[:3])[-1])
        self.file("bb")

        self.assertEqual(
            self.names(listing.nodes().filter(listing.up_to(cursor))),
            ["a", "b", "bb", "c"],
        )

    def test_a_cursor_of_another_order_is_refused(self):
        by_name = self.listing({"ordering": "name"})
        cursor = by_name.cursor_of(by_name.nodes().first())

        with self.assertRaises(InvalidListing):
            self.listing({"ordering": "-name"}).after(cursor)

    def test_a_malformed_cursor_is_refused(self):
        listing = self.listing()
        for cursor in (
            "",
            "%%%",
            "bm9wZQ",
            "WyJkZWZhdWx0Il0",
            "WyJkZWZhdWx0IiwxLDIsM10",
        ):
            with self.subTest(cursor=cursor), self.assertRaises(InvalidListing):
                listing.after(cursor)

    def test_paging_by_size_crosses_the_32_bit_boundary(self):
        # Django refuses a comparison its integer field cannot hold: past
        # 2**31 - 1 on PostgreSQL, past 2**63 - 1 on SQLite. The connection is
        # given PostgreSQL's ranges, where a size key typed 32-bit stopped
        # paging after the first file larger than 2 GiB.
        File.objects.filter(parent=self.docs).delete()
        for name, size in (("small", 10), ("large", 3 * 2**30), ("huge", 4 * 2**30)):
            self.file(name, size=size)
        listing = self.listing({"ordering": "size"})

        with patch.object(
            connection.ops,
            "integer_field_range",
            lambda internal_type: BaseDatabaseOperations.integer_field_ranges[
                internal_type
            ],
        ):
            self.assertEqual(
                self.names(self.walk(listing, 1)), ["small", "large", "huge"]
            )

    def test_the_predecessor_is_the_node_listed_right_before(self):
        listing = self.listing()
        nodes = {node.name: node for node in listing.nodes()}

        self.assertIsNone(listing.predecessor(nodes["a"]))
        self.assertEqual(listing.predecessor(nodes["c"]), nodes["b"].pk)


class ListingFilterTests(ListingFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.reunion = self.file("Réunion.md")
        self.report = self.file("report.txt", size=10)
        self.hidden = self.file(".hidden")
        self.sub = self.folder("Sub")
        self.tag = Tag.objects.create(owner=self.alice, name="Work")
        FileTag.objects.create(file=self.report, tag=self.tag)
        FileFavorite.objects.create(owner=self.alice, file=self.reunion)

    def test_q_matches_a_fragment_of_the_name_without_case_or_accents(self):
        self.assertEqual(
            self.names(self.listing({"q": "REUN"}).nodes()), ["Réunion.md"]
        )

    def test_the_toolbar_filters(self):
        cases = {
            "node_type=folder": ["Sub"],
            "node_type=file": ["report.txt", "Réunion.md"],
            "favorite=true": ["Réunion.md"],
            f"with_tag={self.tag.uuid}": ["report.txt"],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                key, value = query.split("=")
                self.assertCountEqual(
                    self.names(self.listing({key: value}).nodes()), expected
                )

    def test_another_users_tag_matches_nothing(self):
        bob = User.objects.create_user(username="bob", password="x")
        theirs = Tag.objects.create(owner=bob, name="Work")
        FileTag.objects.create(file=self.report, tag=theirs)

        self.assertEqual(list(self.listing({"with_tag": str(theirs.uuid)}).nodes()), [])

    def test_a_filter_it_cannot_read_is_refused(self):
        for query in ({"node_type": "nope"}, {"favorite": "maybe"}, {"with_tag": "x"}):
            with self.subTest(query=query), self.assertRaises(InvalidListing):
                self.listing(query)

    def test_hidden_files_stay_out_unless_asked_for(self):
        self.assertNotIn(".hidden", self.names(self.listing().nodes()))
        self.assertIn(".hidden", self.names(self.listing(show_hidden=True).nodes()))

    def test_totals_count_the_listing_before_its_filters(self):
        listing = self.listing({"q": "report"})

        self.assertTrue(listing.is_filtered)
        self.assertEqual(
            listing.totals(),
            {"folder_count": 1, "file_count": 2, "shortcut_count": 0, "total_size": 10},
        )
        self.assertEqual(listing.filtered_count(), 1)
        self.assertFalse(self.listing().is_filtered)

    def test_tags_are_the_users_own_on_the_listing_filtered_out_nodes_included(self):
        elsewhere = Tag.objects.create(owner=self.alice, name="Elsewhere")
        FileTag.objects.create(file=self.file("other", parent=self.sub), tag=elsewhere)

        self.assertEqual(self.listing({"q": "reunion"}).tags(), [self.tag])
