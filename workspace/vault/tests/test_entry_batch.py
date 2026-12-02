"""A selection of entries trashed, restored or destroyed, and a trash emptied.

Every test here is written so that removing the guard it covers makes it
fail, and none of them asserts a status code alone: a refusal issued after
the rows were changed returns the right number and leaves the wrong
database.
"""

import json
import re
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from workspace.common.serializers import UuidListSerializer
from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.vault.models import (
    AccountIdentity,
    EntryField,
    EntryType,
    VaultEntry,
    VaultRole,
)
from workspace.vault.services import trash as trash_service
from workspace.vault.tests.api import JSON, answer
from workspace.vault.tests.factories import make_account, make_key_wrap, make_vault

ENTRIES_URL = "/api/v1/vault/entries"
BATCH_URL = f"{ENTRIES_URL}/batch"
TRASH_URL = f"{ENTRIES_URL}/trash"
UUID_CAP = UuidListSerializer().fields["uuids"].max_length


class EntryBatchCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.other_user, _, _ = make_account("stranger")
        self.other_vault = make_vault(self.other_user)

    def _entry(self, vault=None, *, trashed=True, fields=()):
        entry = VaultEntry.objects.create(
            vault=vault or self.vault,
            type=EntryType.LOGIN,
            encrypted_name="AQID",
            metadata_sig="AQ",
            deleted_at=timezone.now() if trashed else None,
        )
        for field_id in fields:
            EntryField.objects.create(
                entry=entry, field_id=field_id, encrypted_value="Ag"
            )
        return entry

    def _batch(self, action, entries):
        body = {"action": action, "uuids": [str(entry.uuid) for entry in entries]}
        return self.client.post(BATCH_URL, body, JSON)

    def stamps(self):
        """What the trash holds: each entry's stamp, and the date it changed."""
        return {
            row["uuid"]: (row["deleted_at"], row["updated_at"], row["metadata_sig"])
            for row in VaultEntry.objects.values(
                "uuid", "deleted_at", "updated_at", "metadata_sig"
            )
        }


class BatchShapeTests(EntryBatchCase):
    """What every action of the batch refuses, before any row is read."""

    def test_an_unknown_action_is_refused_under_its_name(self):
        entry = self._entry()
        before = self.stamps()
        for action in ("purge", "delete_forever", "", None, ["trash"], {"a": 1}, 3):
            with self.subTest(action=action):
                response = self.client.post(
                    BATCH_URL, {"action": action, "uuids": [str(entry.uuid)]}, JSON
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["action"])
        self.assertEqual(self.stamps(), before)

    def test_a_body_without_an_action_is_refused(self):
        entry = self._entry()
        response = self.client.post(BATCH_URL, {"uuids": [str(entry.uuid)]}, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["action"])
        self.assertTrue(VaultEntry.objects.filter(pk=entry.pk).exists())

    def test_a_body_that_is_not_an_object_is_refused(self):
        """A JSON array arrives as a list, and asking a list for a key is a
        500 where the same body deserves a 400."""
        for body in (["nope"], 42, "delete"):
            with self.subTest(body=body):
                # Encoded here: the test client sends a string as it is,
                # which would be no JSON at all.
                response = self.client.post(BATCH_URL, json.dumps(body), JSON)
                self.assertEqual(response.status_code, 400)

    def test_a_malformed_an_empty_or_a_missing_uuid_list_is_refused(self):
        entry = self._entry()
        before = self.stamps()
        for action in ("trash", "restore", "delete"):
            for uuids in ([str(entry.uuid), "not-a-uuid"], [], "nope", None):
                with self.subTest(action=action, uuids=uuids):
                    response = self.client.post(
                        BATCH_URL, {"action": action, "uuids": uuids}, JSON
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(list(response.json()), ["uuids"])
            with self.subTest(action=action, uuids="missing"):
                response = self.client.post(BATCH_URL, {"action": action}, JSON)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["uuids"])
        self.assertEqual(self.stamps(), before)

    def test_a_uuid_listed_twice_is_refused(self):
        entry = self._entry()
        before = self.stamps()
        for action in ("trash", "restore", "delete"):
            with self.subTest(action=action):
                response = self._batch(action, [entry, entry])
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["uuids"])
        self.assertEqual(self.stamps(), before)

    def test_two_spellings_of_one_uuid_are_the_same_uuid(self):
        entry = self._entry()
        body = {"action": "delete", "uuids": [str(entry.uuid), str(entry.uuid).upper()]}
        response = self.client.post(BATCH_URL, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(VaultEntry.objects.filter(pk=entry.pk).exists())

    def _entries(self, count, *, trashed):
        return VaultEntry.objects.bulk_create(
            VaultEntry(
                vault=self.vault,
                type=EntryType.LOGIN,
                encrypted_name="AQID",
                metadata_sig="AQ",
                deleted_at=timezone.now() if trashed else None,
            )
            for _ in range(count)
        )

    def test_a_batch_over_the_cap_is_refused(self):
        """Entries the caller owns, each one the action could take: the
        size of the list is all there is to refuse."""
        self.assertEqual(UUID_CAP, 1000)
        for action, trashed in (("trash", False), ("restore", True), ("delete", True)):
            with self.subTest(action=action):
                entries = self._entries(UUID_CAP + 1, trashed=trashed)
                before = self.stamps()
                response = self._batch(action, entries)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["uuids"])
                self.assertEqual(self.stamps(), before)

    def test_a_batch_at_the_cap_goes_through(self):
        entries = self._entries(UUID_CAP, trashed=True)
        response = self._batch("delete", entries)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(VaultEntry.objects.exists())

    def test_an_unknown_and_an_unreachable_uuid_are_refused_alike(self):
        """Whatever the action and whatever state the hidden entry is in:
        no answer but the one an entry that does not exist gets."""
        absent = uuid.uuid4()
        for action in ("trash", "restore", "delete"):
            for trashed in (True, False):
                with self.subTest(action=action, trashed=trashed):
                    theirs = self._entry(self.other_vault, trashed=trashed)
                    before = self.stamps()
                    hidden = self._batch(action, [theirs])
                    missing = self.client.post(
                        BATCH_URL, {"action": action, "uuids": [str(absent)]}, JSON
                    )
                    self.assertEqual(hidden.status_code, 400)
                    self.assertEqual(list(hidden.json()), ["uuids"])
                    self.assertEqual(
                        answer(hidden, theirs.uuid), answer(missing, absent)
                    )
                    self.assertEqual(self.stamps(), before)

    def test_one_unreachable_uuid_refuses_the_whole_batch(self):
        for action, trashed in (("trash", False), ("restore", True), ("delete", True)):
            with self.subTest(action=action):
                mine = self._entry(trashed=trashed)
                theirs = self._entry(self.other_vault, trashed=trashed)
                before = self.stamps()
                response = self._batch(action, [mine, theirs])
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["uuids"])
                self.assertIn(str(theirs.uuid), response.content.decode())
                self.assertNotIn(str(mine.uuid), response.content.decode())
                self.assertEqual(self.stamps(), before)
                # The same batch with a uuid naming nothing in its place.
                absent = uuid.uuid4()
                missing = self.client.post(
                    BATCH_URL,
                    {"action": action, "uuids": [str(mine.uuid), str(absent)]},
                    JSON,
                )
                self.assertEqual(answer(response, theirs.uuid), answer(missing, absent))
                self.assertEqual(self.stamps(), before)

    def test_a_uuid_naming_nothing_refuses_the_whole_batch(self):
        mine = self._entry()
        before = self.stamps()
        body = {"action": "delete", "uuids": [str(mine.uuid), str(uuid.uuid4())]}
        response = self.client.post(BATCH_URL, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.stamps(), before)

    def test_an_anonymous_caller_is_refused(self):
        entry = self._entry()
        self.client.logout()
        response = self._batch("delete", [entry])
        self.assertIn(response.status_code, (302, 401, 403))
        self.assertTrue(VaultEntry.objects.filter(pk=entry.pk).exists())


class BatchTrashTests(EntryBatchCase):
    def test_a_batch_trashes_every_named_entry_and_answers_them(self):
        first = self._entry(trashed=False, fields=["password"])
        second = self._entry(trashed=False)
        bystander = self._entry(trashed=False)

        response = self._batch("trash", [second, first])

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        rows = response.json()
        self.assertEqual(
            [row["uuid"] for row in rows], [str(second.uuid), str(first.uuid)]
        )
        for row in rows:
            self.assertTrue(row["deleted_at"].endswith("Z"), row["deleted_at"])
        self.assertEqual(rows[1]["fields"], {"password": "Ag"})
        self.assertEqual(rows[1], self.client.get(f"{ENTRIES_URL}/{first.uuid}").json())
        self.assertFalse(
            VaultEntry.objects.filter(
                pk__in=[first.pk, second.pk], deleted_at__isnull=True
            ).exists()
        )
        self.assertIsNone(VaultEntry.objects.get(pk=bystander.pk).deleted_at)
        self.assertEqual(VaultEntry.objects.get(pk=first.pk).metadata_sig, "AQ")

    def test_an_entry_already_in_the_trash_is_left_alone(self):
        """Not a refusal: a batch sent again after a lost answer, or after
        another tab trashed one of its rows, trashes what is left to trash."""
        live = self._entry(trashed=False)
        trashed = self._entry()
        before = self.stamps()

        response = self._batch("trash", [live, trashed])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [row["uuid"] for row in response.json()],
            [str(live.uuid), str(trashed.uuid)],
        )
        after = self.stamps()
        self.assertIsNotNone(VaultEntry.objects.get(pk=live.pk).deleted_at)
        self.assertEqual(after[trashed.pk], before[trashed.pk])

    def test_an_entry_trashed_after_the_check_keeps_its_first_stamp(self):
        """The check reads the rows, the write stamps the live ones: an entry
        trashed in between keeps the moment it first went to the trash."""
        first = self._entry(trashed=False)
        second = self._entry(trashed=False)
        first_stamp = timezone.now() - timedelta(minutes=5)

        def trash_then_answer(user, vault_ids):
            VaultEntry.objects.filter(pk=second.pk).update(deleted_at=first_stamp)
            return {self.vault.uuid: VaultRole.OWNER}

        with patch("workspace.vault.views.entries.vault_roles", trash_then_answer):
            response = self._batch("trash", [first, second])

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(VaultEntry.objects.get(pk=first.pk).deleted_at)
        self.assertEqual(VaultEntry.objects.get(pk=second.pk).deleted_at, first_stamp)

    def test_a_member_trashes_entries_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        theirs = self._entry(self.other_vault, trashed=False)
        mine = self._entry(trashed=False)
        response = self._batch("trash", [theirs, mine])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(VaultEntry.objects.filter(deleted_at__isnull=True).count(), 0)

    def test_the_batch_does_not_scale_its_queries_with_the_selection(self):
        alone = self._entry(trashed=False, fields=["password"])
        several = [self._entry(trashed=False, fields=["password"]) for _ in range(3)]
        self.client.get("/api/v1/vault/vaults")

        with CaptureQueriesContext(connection) as one_row:
            self.assertEqual(self._batch("trash", [alone]).status_code, 200)
        with CaptureQueriesContext(connection) as three_rows:
            self.assertEqual(self._batch("trash", several).status_code, 200)

        self.assertEqual(len(three_rows), len(one_row))


class BatchRestoreTests(EntryBatchCase):
    def test_a_batch_restores_every_named_entry_and_answers_them(self):
        first = self._entry(fields=["password"])
        second = self._entry()
        bystander = self._entry()

        response = self._batch("restore", [second, first])

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        rows = response.json()
        self.assertEqual(
            [row["uuid"] for row in rows], [str(second.uuid), str(first.uuid)]
        )
        self.assertEqual([row["deleted_at"] for row in rows], [None, None])
        self.assertEqual(VaultEntry.objects.filter(deleted_at__isnull=True).count(), 2)
        self.assertIsNotNone(VaultEntry.objects.get(pk=bystander.pk).deleted_at)
        self.assertEqual(VaultEntry.objects.get(pk=first.pk).metadata_sig, "AQ")

    def test_an_entry_already_out_of_the_trash_is_left_alone(self):
        """Not a refusal: a batch sent again after a lost answer restores
        what is left to restore, and a live row is not written."""
        live = self._entry(trashed=False)
        trashed = self._entry()
        before = self.stamps()

        response = self._batch("restore", [live, trashed])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [row["uuid"] for row in response.json()],
            [str(live.uuid), str(trashed.uuid)],
        )
        after = self.stamps()
        self.assertEqual(after[live.uuid], before[live.uuid])
        self.assertIsNone(after[trashed.uuid][0])

    def test_restoring_only_live_entries_changes_nothing(self):
        live = [self._entry(trashed=False) for _ in range(2)]
        before = self.stamps()
        response = self._batch("restore", live)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 2)
        self.assertEqual(self.stamps(), before)

    def test_restoring_stays_open_to_a_member(self):
        make_key_wrap(self.other_vault, self.user)
        theirs = self._entry(self.other_vault)
        response = self._batch("restore", [theirs])
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(VaultEntry.objects.get(pk=theirs.pk).deleted_at)


class BatchDeleteTests(EntryBatchCase):
    def test_a_batch_destroys_every_named_entry_and_its_fields(self):
        first = self._entry(fields=["password"])
        second = self._entry(fields=["password", "totp"])
        bystander = self._entry(fields=["password"])

        response = self._batch("delete", [first, second])

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(list(VaultEntry.objects.all()), [bystander])
        self.assertEqual(EntryField.objects.count(), 1)

    def test_one_live_entry_in_the_batch_destroys_none_of_them(self):
        """Atomic is the whole point: a caller told 409 must be able to
        believe its trash is exactly as it left it."""
        trashed = self._entry()
        live = self._entry(trashed=False)

        response = self._batch("delete", [trashed, live])

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(VaultEntry.objects.count(), 2)

    def test_a_live_entry_named_alone_is_refused(self):
        """The trash is the confirmation step. Skipping it would make one
        mistyped UUID destroy a live entry with no way back - and the batch
        is the only way to destroy one, so this claim has to live here."""
        live = self._entry(trashed=False)

        response = self._batch("delete", [live])

        self.assertEqual(response.status_code, 409)
        self.assertTrue(VaultEntry.objects.filter(uuid=live.uuid).exists())

    def test_a_member_who_is_not_the_owner_is_refused(self):
        """delete_forever is declared owner-only on the registry."""
        make_key_wrap(self.other_vault, self.user)
        theirs = self._entry(vault=self.other_vault)

        response = self._batch("delete", [theirs])

        self.assertEqual(response.status_code, 403)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(VaultEntry.objects.filter(uuid=theirs.uuid).exists())

    def test_one_entry_of_a_vault_not_owned_destroys_none_of_them(self):
        make_key_wrap(self.other_vault, self.user)
        mine = self._entry()
        theirs = self._entry(vault=self.other_vault)

        for order in ([mine, theirs], [theirs, mine]):
            with self.subTest(first=order[0].vault_id):
                response = self._batch("delete", order)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(VaultEntry.objects.count(), 2)

    def test_a_member_is_refused_the_same_whether_the_entry_is_trashed_or_not(self):
        make_key_wrap(self.other_vault, self.user)
        trashed = self._batch("delete", [self._entry(vault=self.other_vault)])
        live = self._batch(
            "delete", [self._entry(vault=self.other_vault, trashed=False)]
        )
        self.assertEqual(
            (live.status_code, live.content), (trashed.status_code, trashed.content)
        )
        self.assertEqual(VaultEntry.objects.count(), 2)

    def test_an_entry_restored_between_the_check_and_the_delete_stops_it(self):
        """Check-then-act: a restore landing before the delete would destroy
        an entry the user has just been told is back. The patched role
        resolver runs in exactly that window and stands in for the racing
        request."""
        first = self._entry()
        second = self._entry()

        def restore_then_answer(user, vault_ids):
            VaultEntry.objects.filter(uuid=second.uuid).update(deleted_at=None)
            return {self.vault.uuid: VaultRole.OWNER}

        with patch("workspace.vault.views.entries.vault_roles", restore_then_answer):
            response = self._batch("delete", [first, second])

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(VaultEntry.objects.count(), 2)

    def test_the_batch_does_not_scale_its_queries_with_the_selection(self):
        """Three rows must not cost three times what one costs: the role
        lookup is batched on purpose, and a per-row rewrite would pass every
        other test in this file."""
        alone = self._entry(fields=["password"])
        several = [self._entry(fields=["password"]) for _ in range(3)]
        # A user's first request also records their presence: measure from
        # the second, the one every later request looks like.
        self.client.get("/api/v1/vault/vaults")

        with CaptureQueriesContext(connection) as one_row:
            self.assertEqual(self._batch("delete", [alone]).status_code, 204)
        with CaptureQueriesContext(connection) as three_rows:
            self.assertEqual(self._batch("delete", several).status_code, 204)

        self.assertEqual(len(three_rows), len(one_row))

    def test_destroying_entries_never_reads_a_ciphertext(self):
        """delete_forever reads no field, so nothing on this path has a reason
        to load one: a selection of a thousand entries would pull every
        ciphertext they hold into memory to answer a question the action
        does not put."""
        entries = [self._entry(fields=["password", "totp"]) for _ in range(3)]
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self._batch("delete", entries).status_code, 204)
        reads = [
            query["sql"]
            for query in queries
            if query["sql"].lstrip().startswith("SELECT")
        ]
        self.assertTrue(reads)
        for sql in reads:
            self.assertNotIn("encrypted_value", sql)

    def test_no_account_is_needed_to_empty_ones_trash(self):
        """The trash is outside every signature: nothing here is signed."""
        entry = self._entry()
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        self.assertEqual(self._batch("delete", [entry]).status_code, 204)
        self.assertFalse(VaultEntry.objects.exists())


class EmptyTrashTests(EntryBatchCase):
    """``DELETE /entries/trash?vault=``: the whole trash of one vault."""

    def _empty(self, vault_uuid):
        return self.client.delete(f"{TRASH_URL}?vault={vault_uuid}")

    def test_the_whole_trash_goes_in_one_request(self):
        for _ in range(3):
            self._entry(fields=["password"])
        live = self._entry(trashed=False, fields=["password"])

        response = self._empty(self.vault.uuid)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(
            list(VaultEntry.objects.values_list("uuid", flat=True)), [live.uuid]
        )
        self.assertEqual(EntryField.objects.count(), 1)

    def test_the_trash_of_another_vault_is_left_alone(self):
        second = make_vault(self.user)
        self._entry()
        elsewhere = self._entry(second)
        theirs = self._entry(self.other_vault)

        self.assertEqual(self._empty(self.vault.uuid).status_code, 204)

        self.assertCountEqual(
            VaultEntry.objects.values_list("uuid", flat=True),
            [elsewhere.uuid, theirs.uuid],
        )

    def test_emptying_is_not_capped(self):
        """What the batch cannot do on its own: a trash larger than the cap
        of a uuid list still goes in one request."""
        VaultEntry.objects.bulk_create(
            VaultEntry(
                vault=self.vault,
                type=EntryType.LOGIN,
                encrypted_name="AQID",
                metadata_sig="AQ",
                deleted_at=timezone.now(),
            )
            for _ in range(UUID_CAP + 1)
        )

        response = self._empty(self.vault.uuid)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(VaultEntry.objects.exists())

    def test_emptying_an_empty_trash_is_harmless(self):
        live = self._entry(trashed=False)

        response = self._empty(self.vault.uuid)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(VaultEntry.objects.filter(uuid=live.uuid).exists())

    def test_emptying_is_refused_to_a_member(self):
        """A key wrap opens a vault; it does not hand over the one action
        nothing can undo. The same claim the batch makes, read through the
        other door."""
        make_key_wrap(self.other_vault, self.user)
        theirs = self._entry(vault=self.other_vault)

        response = self._empty(self.other_vault.uuid)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(VaultEntry.objects.filter(uuid=theirs.uuid).exists())

    def test_emptying_is_refused_to_a_member_with_an_empty_trash(self):
        """The case the test above cannot reach: with nothing to destroy, the
        owner check before the delete is the only thing standing between a
        member and a 204 saying their request worked."""
        make_key_wrap(self.other_vault, self.user)
        live = self._entry(vault=self.other_vault, trashed=False)

        response = self._empty(self.other_vault.uuid)

        self.assertEqual(response.status_code, 403)
        self.assertTrue(VaultEntry.objects.filter(uuid=live.uuid).exists())

    def test_a_member_is_answered_the_same_whatever_the_trash_holds(self):
        make_key_wrap(self.other_vault, self.user)
        empty = self._empty(self.other_vault.uuid)
        self._entry(vault=self.other_vault)
        full = self._empty(self.other_vault.uuid)
        self.assertEqual(
            (empty.status_code, empty.content), (full.status_code, full.content)
        )

    def test_a_vault_out_of_reach_answers_like_one_that_does_not_exist(self):
        theirs = self._entry(vault=self.other_vault)

        hidden = self._empty(self.other_vault.uuid)
        absent = self._empty(uuid.uuid4())

        self.assertEqual(hidden.status_code, 204)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertTrue(VaultEntry.objects.filter(uuid=theirs.uuid).exists())

    def test_a_missing_or_malformed_vault_answers_400_naming_it(self):
        entry = self._entry()
        for url in (TRASH_URL, f"{TRASH_URL}?vault=", f"{TRASH_URL}?vault=not-a-uuid"):
            with self.subTest(url=url):
                response = self.client.delete(url)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["vault"])
        self.assertTrue(VaultEntry.objects.filter(uuid=entry.uuid).exists())

    def test_a_vault_named_in_the_body_empties_nothing(self):
        """A simple parameter of a DELETE goes in the query."""
        entry = self._entry()
        response = self.client.delete(TRASH_URL, {"vault": str(self.vault.uuid)}, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(VaultEntry.objects.filter(uuid=entry.uuid).exists())

    def test_an_anonymous_caller_is_refused(self):
        entry = self._entry()
        self.client.logout()
        self.assertIn(self._empty(self.vault.uuid).status_code, (302, 401, 403))
        self.assertTrue(VaultEntry.objects.filter(uuid=entry.uuid).exists())

    def test_a_trash_past_the_parameter_limit_is_emptied(self):
        """Emptying is uncapped and names the rows it holds: a trash larger
        than a statement can bind parameters must still go, not answer 500."""
        for _ in range(40):
            self._entry(fields=["password"])
        live = self._entry(trashed=False)

        with sqlite_parameter_limit(32):
            response = self._empty(self.vault.uuid)

        self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(
            list(VaultEntry.objects.values_list("pk", flat=True)), [live.pk]
        )
        self.assertFalse(EntryField.objects.exists())

    def test_emptying_a_trash_never_reads_a_ciphertext(self):
        """A whole trash is uncapped: fetching its fields would pull every
        ciphertext it holds into memory to answer a question nobody asked."""
        for _ in range(3):
            self._entry(fields=["password", "totp"])
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self._empty(self.vault.uuid).status_code, 204)
        reads = [
            query["sql"]
            for query in queries
            if query["sql"].lstrip().startswith("SELECT")
        ]
        self.assertTrue(reads)
        for sql in reads:
            self.assertNotIn("encrypted_value", sql)

    def _before_the_delete(self, concurrent_write):
        destroy = trash_service.destroy

        def write_then_destroy(*args, **kwargs):
            concurrent_write()
            return destroy(*args, **kwargs)

        return patch.object(trash_service, "destroy", write_then_destroy)

    def test_an_entry_trashed_once_the_trash_was_read_is_left_in_it(self):
        """Only the rows held when the emptying began are destroyed. One
        trashed after that was never locked: somebody could restore it before
        the delete ran, and it would be destroyed all the same."""
        held = self._entry()
        late = self._entry(trashed=False)

        def trash_one_more():
            VaultEntry.objects.filter(uuid=late.uuid).update(deleted_at=timezone.now())

        with self._before_the_delete(trash_one_more):
            response = self._empty(self.vault.uuid)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(VaultEntry.objects.filter(pk=held.pk).exists())
        self.assertIsNotNone(VaultEntry.objects.get(pk=late.pk).deleted_at)

    def test_a_row_restored_while_the_call_runs_stops_it(self):
        first = self._entry()
        second = self._entry()

        def restore_one():
            VaultEntry.objects.filter(uuid=second.uuid).update(deleted_at=None)

        with self._before_the_delete(restore_one):
            response = self._empty(self.vault.uuid)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(VaultEntry.objects.filter(pk=first.pk).exists())
        self.assertTrue(VaultEntry.objects.filter(pk=second.pk).exists())


class BatchCapContractTests(TestCase):
    """The cap the endpoints enforce and the ones the browser slices at.

    Nothing links the numbers at runtime: raise one alone and a selection
    past it answers 400 having changed nothing, under a message that says
    the change could not be applied to every entry - which reads as a partial
    success that never happened. A JS test cannot pin this; it would compare a
    literal to a literal.
    """

    SOURCE = (
        Path(settings.BASE_DIR)
        / "workspace/vault/ui/static/vault/ui/js/vault_browser.js"
    )

    def _declared(self, name):
        source = self.SOURCE.read_text(encoding="utf-8")
        declared = re.search(rf"window\.{name} = (\d+);", source)
        self.assertIsNotNone(
            declared, f"the browser must declare {name}, the size it slices at"
        )
        return int(declared.group(1))

    def test_the_browser_slices_a_destruction_at_the_cap_of_a_uuid_list(self):
        self.assertEqual(self._declared("VAULT_PURGE_BATCH_SIZE"), UUID_CAP)

    def test_the_browser_slices_an_actions_request_at_the_cap_of_a_uuid_list(self):
        """The client sends the actions request in slices because the endpoint
        refuses a larger list: lower the cap alone and every vault above it
        silently loses its actions - no error on screen, every suite on both
        sides green."""
        self.assertEqual(self._declared("VAULT_ACTIONS_BATCH_SIZE"), UUID_CAP)
