"""A search reads the rows its words match, never everything the user can open.

The palette asks every provider on every pause in the typing, so a provider
that walks the user's library, or every row of the instance, costs that much
for a word nothing holds. The plan is what tells: the test database is too
small for a timing, and has no statistics, the case where SQLite takes any
equality on an indexed column for a better start than the matches.
"""

import re
from sqlite3 import sqlite_version_info
from unittest import skipIf, skipUnless
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from rest_framework.test import APIClient

from workspace.chat.services.message_search import search_messages_qs
from workspace.common.search import apply_fulltext, fts5_available
from workspace.core.module_registry import SearchScope, registry
from workspace.files.models import File
from workspace.files.services.search_index import FILES_FTS
from workspace.mail.models import MailAccount, MailFolder
from workspace.projects.services.projects import create_project

User = get_user_model()

# `projects` is searched too, among the user's own projects, read by their
# keys: they are few, and nothing else is.
PROVIDERS = {
    "calendar",
    "chat-messages",
    "files",
    "mail",
    "notes",
    "photos",
    "project-tasks",
}

_SEARCHED = re.compile(r'"(\w+)_fts" MATCH')
_BY_MATCH = re.compile(r"[( ](fts_)?rowid=\?\)")


def _reads_of_the_searched_table(run):
    """How each full-text query *run* makes reads the table it searches: the
    step of its plan, subqueries left out."""
    statements = []

    def record(execute, sql, params, many, context):
        if _SEARCHED.search(sql):
            statements.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(record):
        run()

    reads = []
    for sql, params in statements:
        table = _SEARCHED.search(sql)[1]
        with connection.cursor() as cursor:
            cursor.execute(f"EXPLAIN QUERY PLAN {sql}", params)
            steps = cursor.fetchall()
        reads += [
            detail
            for _id, parent, _unused, detail in steps
            if parent == 0 and detail.split()[1] == table
        ]
    return reads


@skipUnless(
    connection.vendor == "sqlite" and fts5_available(), "SQLite full-text plans"
)
class SearchReadsTheMatchesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.user.groups.add(Group.objects.create(name="Team"))
        # Without a project to look in, the tasks are not searched at all.
        create_project(self.user, name="Website")

    def test_every_fulltext_provider(self):
        for provider in registry.search_providers():
            if provider.slug not in PROVIDERS:
                continue
            for scope in SearchScope.CHOICES if provider.scoped else (None,):
                options = {"scope": scope} if scope else {}
                with self.subTest(provider=provider.slug, scope=scope):
                    [read] = _reads_of_the_searched_table(
                        lambda search=provider.search_fn, options=options: search(
                            "treasurer", self.user, 10, **options
                        )
                    )
                    self.assertRegex(read, _BY_MATCH)

    def test_no_fulltext_provider_is_left_out(self):
        searching = {
            provider.slug
            for provider in registry.search_providers()
            if _reads_of_the_searched_table(
                lambda search=provider.search_fn: search("treasurer", self.user, 10)
            )
        }
        self.assertEqual(searching, PROVIDERS | {"projects"})

    # Only the index of the conversation, the folder or the account alone holds
    # the rowid next to it: the wider ones that start with the same column read
    # the whole of it.

    def _read_of_a_mail_search(self, place):
        account = MailAccount.objects.create(
            owner=self.user,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice@example.com",
        )
        folder = MailFolder.objects.create(
            account=account, name="INBOX", display_name="Inbox"
        )
        client = APIClient()
        client.force_authenticate(self.user)
        places = {"account": account.pk, "folder": folder.pk}
        query = {"q": "treasurer", place: places[place]}
        [read] = _reads_of_the_searched_table(
            lambda: client.get("/api/v1/mail/messages", query)
        )
        return read

    def test_a_search_in_one_conversation(self):
        [read] = _reads_of_the_searched_table(
            lambda: list(
                search_messages_qs(self.user, "treasurer", conversation_id=uuid4())
            )
        )
        self.assertIn("(conversation_id=? AND rowid=?)", read)

    def test_a_search_in_one_folder(self):
        self.assertIn(
            "(folder_id=? AND rowid=?)", self._read_of_a_mail_search("folder")
        )

    @skipIf(
        sqlite_version_info < (3, 49),
        "SQLite before 3.49 reads the whole account, whatever its indexes",
    )
    def test_a_search_in_one_account(self):
        self.assertIn(
            "(account_id=? AND rowid=?)", self._read_of_a_mail_search("account")
        )

    def test_an_indexed_condition_on_the_files_is_a_worse_start(self):
        # The control: what the notes search must not do, seen by the same check.
        notes = File.objects.filter(mime_type="text/markdown")
        [read] = _reads_of_the_searched_table(
            lambda: list(apply_fulltext(notes, "treasurer", index=FILES_FTS))
        )
        self.assertNotRegex(read, _BY_MATCH)
