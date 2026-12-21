"""No index is the start of another one, short of the ones listed here.

An index on ``(a)`` next to one on ``(a, b)`` is a second b-tree to write on
every insert, for reads the other one mostly serves. A foreign key brings its
own, and the index that starts with it comes later: ``db_index=False`` on the
foreign key spares it.

"Mostly", because on SQLite every index ends with the rowid: ``(a)`` is really
``(a, rowid)``, which the start of ``(a, b)`` is not. It looks a full-text
match up within its conversation or its folder, and it reads the rows in the
order the table stores them, where the other one jumps around the table unless
``b`` grows with the insertions too. That second cost shows in the pages read,
never in the plan. So an index leaves after both were compared, with the
statistics of ``ANALYZE`` and without.
"""

from collections import Counter
from unittest import skipUnless

from django.apps import apps
from django.db import connection
from django.db.models import ForeignKey
from django.test import SimpleTestCase, TestCase

# The large tables. Each of these was tried without: what got slower is why it
# stays.
NEEDED = {
    "chat_message": {"conversation_id": "search in a conversation, by rowid"},
    "files_file": {
        "group_id": "personal files of the instance, trash included",
        "owner_id": "files a user created over a year, in table order",
        "owner_id, deleted_at": "listings and trash of a user, in table order",
        "parent_id": "the page of a folder, sorted by type and name",
    },
    "mail_mailmessage": {
        "account_id": "search in an account, by rowid",
        "folder_id": "search in a folder, by rowid",
    },
}

# Tables that are small or seldom written, where the second index costs too
# little to have been looked at.
SMALL = {
    "ai_aitask": {"owner_id"},
    "ai_usermemory": {"user_id"},
    "calendar_calendar": {"owner_id"},
    "calendar_calendarobjectchange": {"calendar_id"},
    "calendar_calendarsubscription": {"user_id"},
    "calendar_event": {"calendar_id", "owner_id", "recurrence_parent_id"},
    "calendar_eventmember": {"event_id", "user_id"},
    "calendar_poll": {"created_by_id"},
    "calendar_pollinvitee": {"poll_id", "user_id"},
    "calendar_pollslot": {"poll_id"},
    "calendar_pollvote": {"slot_id"},
    "chat_callparticipant": {"session_id"},
    "chat_callsession": {"conversation_id"},
    "chat_conversationmember": {"conversation_id", "user_id"},
    "chat_messageattachment": {"message_id"},
    "chat_messagelinkpreview": {"message_id"},
    "chat_pinnedconversation": {"owner_id"},
    "chat_pinnedmessage": {"conversation_id"},
    "chat_reaction": {"message_id", "user_id"},
    "chat_threadparticipant": {"root_message_id", "user_id"},
    "files_filecomment": {"file_id"},
    "files_filefavorite": {"owner_id"},
    "files_filelink": {"source_id", "target_id"},
    "files_fileoperation": {"owner_id"},
    "files_filescan": {"status"},
    "files_fileshare": {
        "shared_by_id",
        "shared_with_group_id",
        "shared_with_id",
        "shared_with_project_id",
    },
    "files_filetag": {"file_id", "file_id, tag_id"},
    "files_pinnedfolder": {"owner_id"},
    "files_processingfailure": {"file_id"},
    "files_tag": {"owner_id", "owner_id, name"},
    "imports_importconnection": {"owner_id"},
    "imports_importjob": {"connection_id"},
    "imports_importjobitem": {"job_id"},
    "mail_mailcorrespondent": {"account_id"},
    "mail_mailextraction": {"mail_message_id", "target_content_type_id"},
    "mail_mailfolder": {"account_id"},
    "mail_maillabel": {"owner_id"},
    "mail_mailmessagelabel": {"label_id", "message_id"},
    "mail_mailrule": {"account_id"},
    "mail_mailrulelog": {"message_id", "rule_id"},
    "mail_mailtrustedsender": {"owner_id"},
    "people_addressbookchange": {"address_book_id"},
    "people_person": {"group_id", "owner_id"},
    "photos_album": {"group_id", "owner_id"},
    "photos_albumitem": {"album_id"},
    "photos_albumlink": {"album_id"},
    "photos_albumshare": {
        "shared_with_group_id",
        "shared_with_id",
        "shared_with_project_id",
    },
    "photos_appearance": {"owner_id"},
    "photos_classictagmapping": {"owner_id"},
    "photos_face": {"file_id", "owner_id"},
    "photos_facecluster": {"owner_id"},
    "photos_hiddenfile": {"owner_id"},
    "projects_epic": {"project_id"},
    "projects_label": {"project_id"},
    "projects_projectmember": {"project_id", "user_id"},
    "projects_projectnotificationlevel": {"project_id"},
    "projects_sprint": {"project_id"},
    "projects_task": {"project_id"},
    "projects_taskcomment": {"task_id"},
    "projects_taskevent": {"actor_id", "project_id"},
    "projects_taskfilelink": {"task_id"},
    "projects_tasklink": {"source_id"},
    "projects_taskreminder": {"task_id"},
    "projects_taskstatus": {"project_id"},
    "projects_taskwatcher": {"task_id"},
    "users_usersetting": {"user_id"},
    "vault_entryfield": {"entry_id"},
    "vault_vault": {"owner_id"},
    "vault_vaultentry": {"vault_id"},
    "vault_vaultfolder": {"vault_id"},
    "vault_vaultkeywrap": {"recipient_id", "vault_id"},
}

# Small tables again, where a foreign key has its own index and a declared one on
# the same column: one of the two serves nothing.
COPIES = {
    "files_filelink": {"target_id"},
    "mail_mailmessagelabel": {"label_id"},
    "photos_album": {"group_id"},
    "photos_albumshare": {
        "shared_with_group_id",
        "shared_with_id",
        "shared_with_project_id",
    },
    "vault_vaultkeywrap": {"recipient_id"},
}


def _is_start_of(columns, others):
    """Whether *others* starts with *columns*, a b-tree reading both ways."""
    start = others[: len(columns)]
    return columns in (start, [(name, not desc) for name, desc in start])


def _redundant(indexes):
    """The columns of each of *indexes* that another one starts with, once per
    index: a second copy of one that is listed is one more.

    A unique index is a rule on the rows and a partial one is smaller than any
    whole one, so neither is there twice, and a partial one stands in for none.
    """
    whole = {name: index for name, index in indexes.items() if not index["partial"]}
    return [
        ", ".join(column for column, _desc in index["columns"])
        for name, index in whole.items()
        if not index["unique"]
        and all(column for column, _desc in index["columns"])
        and any(
            _is_start_of(index["columns"], other["columns"])
            for other_name, other in whole.items()
            if other_name != name
        )
    ]


def _indexes(table):
    """The indexes SQLite holds on *table*. A column is its name, None for an
    expression, and whether it is descending."""
    quote = connection.ops.quote_name
    indexes = {}
    with connection.cursor() as cursor:
        cursor.execute(f"PRAGMA index_list({quote(table)})")
        for _seq, name, unique, _origin, partial in cursor.fetchall():
            cursor.execute(f"PRAGMA index_xinfo({quote(name)})")
            indexes[name] = {
                "columns": [
                    (column, bool(desc))
                    for _seq, _cid, column, desc, _coll, is_key in cursor.fetchall()
                    if is_key
                ],
                "unique": bool(unique),
                "partial": bool(partial),
            }
    return indexes


def _own_models():
    """The models whose indexes are the project's to choose: not Django's, nor
    the tables of a ``ManyToManyField``. A proxy has no table of its own."""
    return [
        model
        for model in apps.get_models()
        if model._meta.app_config.name.startswith("workspace.")
        and not model._meta.proxy
    ]


@skipUnless(connection.vendor == "sqlite", "Reads the indexes SQLite holds")
class IndexTests(TestCase):
    def test_no_index_is_the_start_of_another_one(self):
        found, listed = Counter(), Counter()
        for model in _own_models():
            table = model._meta.db_table
            found.update(
                f"{table} ({columns})" for columns in _redundant(_indexes(table))
            )
        for tables in (NEEDED, SMALL, COPIES):
            for table, kept in tables.items():
                listed.update(f"{table} ({columns})" for columns in kept)

        self.assertEqual(
            found - listed,
            Counter(),
            "Another index starts with these columns. Pass db_index=False to "
            "the foreign key, or list the index above with what needs it.",
        )
        self.assertEqual(
            listed - found,
            Counter(),
            "Gone, or alone now: take them off the lists.",
        )

    def test_a_foreign_key_without_its_index_is_served_by_another_one(self):
        # Deleting a row looks its references up by that column alone: with
        # no index to start from, each deletion scans the table.
        unindexed = [
            field
            for model in _own_models()
            for field in model._meta.local_fields
            if isinstance(field, ForeignKey) and not field.db_index and not field.unique
        ]
        self.assertTrue(unindexed)
        for field in unindexed:
            table, column = field.model._meta.db_table, field.column
            with self.subTest(column=f"{table}.{column}"):
                with connection.cursor() as cursor:
                    cursor.execute(
                        f'EXPLAIN QUERY PLAN SELECT * FROM "{table}" '
                        f'WHERE "{column}" = %s',
                        ["1"],
                    )
                    [(*_ids, step)] = cursor.fetchall()
                self.assertRegex(step, rf"^SEARCH .* INDEX .*\({column}=\?\)$")


class RedundancyTests(SimpleTestCase):
    def _found(self, *others):
        """What repeats among an index on ``a`` and *others*."""
        indexes = [{"columns": [("a", False)]}, *others]
        return _redundant(
            {
                str(number): {"unique": False, "partial": False, **index}
                for number, index in enumerate(indexes)
            }
        )

    def test_the_start_of_a_wider_index(self):
        self.assertEqual(self._found({"columns": [("a", True), ("b", True)]}), ["a"])

    def test_two_copies_count_twice(self):
        self.assertEqual(self._found({"columns": [("a", False)]}), ["a", "a"])

    def test_a_column_further_down_is_no_start(self):
        self.assertEqual(self._found({"columns": [("b", False), ("a", False)]}), [])

    def test_a_partial_index_stands_in_for_nothing(self):
        wider = {"columns": [("a", False), ("b", False)], "partial": True}
        self.assertEqual(self._found(wider), [])

    def test_a_unique_index_stands_in_and_is_never_redundant(self):
        pair = {"columns": [("a", False), ("b", False)], "unique": True}
        triple = {"columns": [("a", False), ("b", False), ("c", False)]}
        self.assertEqual(self._found(pair, triple), ["a"])

    def test_two_columns_read_in_opposite_ways(self):
        pair = {"columns": [("a", False), ("b", False)]}
        mixed = {"columns": [("a", False), ("b", True), ("c", False)]}
        self.assertEqual(self._found(pair, mixed), ["a"])
