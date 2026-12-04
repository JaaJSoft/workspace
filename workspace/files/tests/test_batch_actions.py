"""What a batch may do to a selection (services/batch_actions.py), asked at
``POST /api/v1/files/batch/available-actions`` for a listing or for rows."""

import uuid

from django.db import connection
from django.test.utils import CaptureQueriesContext

from workspace.files.models import FileFavorite, FileShare
from workspace.files.services import trash

from .test_listing_queries import QueryFixture


class BatchActionsTests(QueryFixture):
    def ids(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        return {action["id"] for action in response.json()["actions"]}

    def action(self, response, action_id):
        return next(a for a in response.json()["actions"] if a["id"] == action_id)

    def test_a_listing_answers_its_count_and_what_every_node_takes(self):
        response = self.actions(query=self.in_docs())
        self.assertEqual(response.json()["count"], 3)
        # A folder cannot be marked sensitive, a file cannot be pinned.
        self.assertEqual(
            self.ids(response),
            {"download", "toggle_favorite", "cut", "copy", "delete"},
        )

    def test_every_action_carries_the_same_keys(self):
        for action in self.actions(query=self.in_docs()).json()["actions"]:
            self.assertEqual(
                set(action),
                {
                    "id",
                    "label",
                    "icon",
                    "category",
                    "css_class",
                    "bulk",
                    "shortcut",
                    "state",
                },
            )
            self.assertIs(action["bulk"], True)

    def test_folders_alone_can_be_pinned(self):
        response = self.actions(query=self.in_docs(node_type=["folder"]))
        self.assertIn("toggle_pin", self.ids(response))

    def test_a_toggle_adds_until_every_node_carries_the_mark(self):
        FileFavorite.objects.create(owner=self.alice, file=self.sub)
        FileFavorite.objects.create(owner=self.alice, file=self.budget)
        toggle = self.action(self.actions(query=self.in_docs()), "toggle_favorite")
        self.assertEqual(toggle["state"], {"is_favorite": False})
        self.assertEqual(toggle["label"], "Add to favorites")

        FileFavorite.objects.create(owner=self.alice, file=self.report)
        toggle = self.action(self.actions(query=self.in_docs()), "toggle_favorite")
        self.assertEqual(toggle["state"], {"is_favorite": True})
        self.assertEqual(toggle["label"], "Remove from favorites")

    def test_an_excluded_node_no_longer_weighs(self):
        FileFavorite.objects.create(owner=self.alice, file=self.sub)
        FileFavorite.objects.create(owner=self.alice, file=self.budget)
        response = self.actions(query=self.in_docs(exclude=[str(self.report.pk)]))
        self.assertEqual(response.json()["count"], 2)
        self.assertEqual(
            self.action(response, "toggle_favorite")["state"], {"is_favorite": True}
        )

    def test_the_trash_offers_to_restore_and_to_purge(self):
        trash.trash_item(self.alice, self.report)
        response = self.actions(query={"view": "trash"})
        self.assertEqual(self.ids(response), {"restore", "purge"})

    def test_an_empty_listing_offers_nothing(self):
        response = self.actions(query=self.in_docs(q="no such name"))
        self.assertEqual(response.json(), {"count": 0, "actions": []})

    def test_a_shared_file_cannot_be_cut(self):
        FileShare.objects.create(
            file=self.their_file, shared_by=self.bob, shared_with=self.alice
        )
        response = self.actions(query={"view": "shared"})
        self.assertEqual(self.ids(response), {"download", "toggle_favorite"})

    def test_uuids_name_a_selection_too(self):
        response = self.actions(uuids=[str(self.report.pk), str(self.budget.pk)])
        self.assertEqual(response.json()["count"], 2)
        self.assertIn("delete", self.ids(response))

    def test_a_uuid_out_of_reach_leaves_no_action_like_an_unknown_one(self):
        hidden = self.actions(uuids=[str(self.report.pk), str(self.their_file.pk)])
        absent = self.actions(uuids=[str(self.report.pk), str(uuid.uuid4())])
        self.assertEqual(hidden.json(), {"count": 2, "actions": []})
        self.assertEqual(hidden.content, absent.content)

    def test_the_walk_costs_the_same_however_long_the_listing(self):
        self.actions(query=self.in_docs())
        with CaptureQueriesContext(connection) as short:
            self.actions(query=self.in_docs())
        for index in range(30):
            self.file(f"more-{index}.txt", self.docs)
        with CaptureQueriesContext(connection) as long:
            self.actions(query=self.in_docs())
        self.assertEqual(len(long), len(short))
