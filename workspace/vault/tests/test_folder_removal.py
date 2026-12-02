"""Deleting folders, which is a plain DELETE only while no entry sits in them.

``VaultEntry.folder`` is RESTRICT, so the entries have to move first - and they
cannot move without being re-signed, because folder_uuid is inside the entry
signature. Both halves therefore travel in one batch and commit or roll back
together.
"""

import uuid
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from workspace.vault.models import (
    AccountIdentity,
    EntryField,
    EntryType,
    VaultEntry,
    VaultFolder,
)
from workspace.vault.services import folders as folder_service
from workspace.vault.services import removals
from workspace.vault.services.entries import entry_signature_payload
from workspace.vault.services.metadata import verify_record
from workspace.vault.tests.api import JSON, answer
from workspace.vault.tests.factories import (
    entry_signature,
    make_account,
    make_key_wrap,
    make_vault,
    sign,
)
from workspace.vault.views import folders as folder_views

FOLDERS_URL = "/api/v1/vault/folders"
BATCH_URL = f"{FOLDERS_URL}/batch"


class FolderRemovalCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.folder = VaultFolder.objects.create(
            vault=self.vault, encrypted_name="AQID", metadata_sig="AQ"
        )
        self.empty_folder = VaultFolder.objects.create(
            vault=self.vault, encrypted_name="AQIE", metadata_sig="AQ"
        )
        self.entries = [self._entry(self.folder, index) for index in range(3)]
        self.entry_elsewhere = self._entry(None, 9)

        self.other_user, self.other_signer, self.other_identity = make_account(
            "stranger"
        )
        self.other_vault = make_vault(self.other_user)
        self.other_folder = VaultFolder.objects.create(
            vault=self.other_vault, encrypted_name="AQID", metadata_sig="AQ"
        )
        # A well-formed signature made by the wrong key: refused for the right
        # reason, unlike a string of garbage the serializer would reject first.
        self.some_other_signature = sign(self.other_signer, {"v": 1, "type": "x"})

    def _entry(self, folder, index, vault=None):
        entry = VaultEntry.objects.create(
            vault=vault or self.vault,
            type=EntryType.LOGIN,
            folder=folder,
            encrypted_name=f"AQID{index}",
            metadata_sig="AQ",
        )
        EntryField.objects.create(
            entry=entry, field_id="password", encrypted_value="Ag"
        )
        return entry

    def _child(self, parent, name="AQIF"):
        return VaultFolder.objects.create(
            vault=self.vault, parent=parent, encrypted_name=name, metadata_sig="AQ"
        )

    def resigned(self, entry, *, signer=None, identity=None):
        """The entry as it will be stored: same everything, no folder."""
        signature = entry_signature(
            signer or self.signer,
            identity or self.identity,
            VaultEntry.objects.get(pk=entry.pk),
            folder=None,
        )
        return {"uuid": str(entry.uuid), "metadata_sig": signature}

    def _batch(self, folders, entries, **extra):
        body = {
            "action": "delete",
            "uuids": [str(folder.uuid) for folder in folders],
            "data": {"entries": entries},
        }
        body.update(extra)
        return self.client.post(BATCH_URL, body, JSON)

    def assertNothingMoved(self):
        self.assertEqual(VaultFolder.objects.filter(vault=self.vault).count(), 2)
        for entry in self.entries:
            entry.refresh_from_db()
            self.assertEqual(entry.folder_id, self.folder.pk)
            self.assertEqual(entry.metadata_sig, "AQ")


class FolderDeleteTests(FolderRemovalCase):
    """``DELETE /folders/{uuid}``: a folder nothing sits under."""

    def _delete(self, folder_uuid):
        return self.client.delete(f"{FOLDERS_URL}/{folder_uuid}")

    def test_an_empty_folder_is_deleted(self):
        response = self._delete(self.empty_folder.uuid)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(
            VaultFolder.objects.filter(uuid=self.empty_folder.uuid).exists()
        )
        self.assertTrue(VaultFolder.objects.filter(uuid=self.folder.uuid).exists())
        self.assertEqual(VaultEntry.objects.count(), 4)

    def test_its_subfolders_go_with_it(self):
        child = self._child(self.empty_folder)
        grandchild = self._child(child, "AQIG")
        self.assertEqual(self._delete(self.empty_folder.uuid).status_code, 204)
        self.assertFalse(
            VaultFolder.objects.filter(
                uuid__in=[self.empty_folder.uuid, child.uuid, grandchild.uuid]
            ).exists()
        )
        self.assertTrue(VaultFolder.objects.filter(uuid=self.folder.uuid).exists())

    def test_a_folder_whose_uuid_now_names_one_of_another_vault_is_absent(self):
        """A uuid is the client's and unique across vaults: deleted here and
        minted again elsewhere between the lookup and the deletion, it names
        a folder that is not the caller's to delete."""
        absent = self._delete(uuid.uuid4())
        delete = folder_views.delete_unused_folder
        named = self.empty_folder.uuid

        def reappear_elsewhere_then_delete(folder):
            VaultFolder.objects.filter(pk=named).delete()
            VaultFolder.objects.create(
                uuid=named,
                vault=self.other_vault,
                encrypted_name="AQID",
                metadata_sig="AQ",
            )
            return delete(folder)

        with mock.patch.object(
            folder_views, "delete_unused_folder", reappear_elsewhere_then_delete
        ):
            response = self._delete(named)

        self.assertEqual(
            (response.status_code, response.content),
            (absent.status_code, absent.content),
        )
        self.assertEqual(
            VaultFolder.objects.get(pk=named).vault_id, self.other_vault.pk
        )

    def test_a_folder_holding_an_entry_is_refused(self):
        response = self._delete(self.folder.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingMoved()

    def test_a_trashed_entry_holds_its_folder_too(self):
        """deleted_at is a view: a trashed entry still names the folder, in
        its row and in its signature."""
        holder = self._entry(self.empty_folder, 7)
        VaultEntry.objects.filter(pk=holder.pk).update(deleted_at=timezone.now())
        response = self._delete(self.empty_folder.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.empty_folder.uuid).exists()
        )
        holder.refresh_from_db()
        self.assertEqual(holder.folder_id, self.empty_folder.pk)

    def test_an_entry_deep_in_the_subtree_holds_the_whole_of_it(self):
        child = self._child(self.empty_folder)
        grandchild = self._child(child, "AQIG")
        holder = self._entry(grandchild, 7)
        response = self._delete(self.empty_folder.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            VaultFolder.objects.filter(
                uuid__in=[self.empty_folder.uuid, child.uuid, grandchild.uuid]
            ).count(),
            3,
        )
        holder.refresh_from_db()
        self.assertEqual(holder.folder_id, grandchild.pk)

    def test_a_folder_out_of_reach_answers_like_one_that_does_not_exist(self):
        hidden = self._delete(self.other_folder.uuid)
        absent = self._delete(uuid.uuid4())
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.other_folder.uuid).exists()
        )

    def test_a_held_folder_out_of_reach_answers_404_not_409(self):
        """409 is an answer only an existing folder can earn."""
        self._entry(self.other_folder, 7, vault=self.other_vault)
        hidden = self._delete(self.other_folder.uuid)
        absent = self._delete(uuid.uuid4())
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def _without_an_account(self):
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )

    def test_an_account_without_an_active_identity_cannot_delete(self):
        self._without_an_account()
        response = self._delete(self.empty_folder.uuid)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingMoved()

    def test_no_account_is_one_refusal_whatever_the_folder_holds(self):
        self._without_an_account()
        empty = self._delete(self.empty_folder.uuid)
        held = self._delete(self.folder.uuid)
        self.assertEqual(
            (held.status_code, held.content), (empty.status_code, empty.content)
        )
        self.assertNothingMoved()

    def test_without_an_account_a_folder_out_of_reach_still_answers_404(self):
        self._without_an_account()
        hidden = self._delete(self.other_folder.uuid)
        absent = self._delete(uuid.uuid4())
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.other_folder.uuid).exists()
        )

    def test_a_member_deletes_an_empty_folder_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        response = self._delete(self.other_folder.uuid)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            VaultFolder.objects.filter(uuid=self.other_folder.uuid).exists()
        )

    def test_the_subtree_is_read_once_the_tree_is_held(self):
        """A subfolder that arrived while the request waited for the tree
        goes with its parent: a subtree read before the wait would leave it
        out, and refuse a deletion nothing stands in the way of."""
        late = []

        def hold(vault_ids):
            if not late:
                late.append(self._child(self.empty_folder))

        with mock.patch.object(removals, "lock_contents", hold):
            response = self._delete(self.empty_folder.uuid)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            VaultFolder.objects.filter(
                uuid__in=[self.empty_folder.uuid, late[0].uuid]
            ).exists()
        )

    def test_an_entry_filed_while_the_request_waited_holds_the_folder(self):
        late = []

        def hold(vault_ids):
            if not late:
                late.append(self._entry(self._child(self.empty_folder), 7))

        with mock.patch.object(removals, "lock_contents", hold):
            response = self._delete(self.empty_folder.uuid)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.empty_folder.uuid).exists()
        )

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self._delete(self.empty_folder.uuid)
        self.assertIn(response.status_code, (302, 401, 403))
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.empty_folder.uuid).exists()
        )


class FolderBatchDeleteTests(FolderRemovalCase):
    """``POST /folders/batch``: folders and the entries they leave behind."""

    # --- the happy path ---------------------------------------------------

    def test_the_batch_empties_the_folder_and_removes_it(self):
        response = self._batch(
            [self.folder], [self.resigned(entry) for entry in self.entries]
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(VaultFolder.objects.filter(uuid=self.folder.uuid).exists())
        for entry in self.entries:
            entry.refresh_from_db()
            self.assertIsNone(entry.folder_id)
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.empty_folder.uuid).exists()
        )
        self.entry_elsewhere.refresh_from_db()
        self.assertEqual(self.entry_elsewhere.metadata_sig, "AQ")

    def test_every_entry_signature_still_verifies_afterwards(self):
        """The acceptance criterion of the issue: a legitimate deletion must
        not leave one row the client will read as tampered."""
        self._batch([self.folder], [self.resigned(entry) for entry in self.entries])
        for entry in self.entries:
            entry.refresh_from_db()
            verify_record(
                entry_signature_payload(
                    entry,
                    signer_account_uuid=self.identity.uuid,
                    tag_uuids=list(entry.tags.values_list("uuid", flat=True)),
                    fields=dict(
                        entry.fields.values_list("field_id", "encrypted_value")
                    ),
                ),
                self.identity.sig_public,
                entry.metadata_sig,
            )

    def test_deleting_an_empty_folder_needs_no_entries(self):
        response = self._batch([self.empty_folder], [])
        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            VaultFolder.objects.filter(uuid=self.empty_folder.uuid).exists()
        )

    def test_several_folders_go_in_one_batch(self):
        response = self._batch(
            [self.folder, self.empty_folder],
            [self.resigned(entry) for entry in self.entries],
        )
        self.assertEqual(response.status_code, 204)
        self.assertFalse(VaultFolder.objects.filter(vault=self.vault).exists())
        for entry in self.entries:
            entry.refresh_from_db()
            self.assertIsNone(entry.folder_id)

    def test_a_trashed_entry_is_re_signed_and_stays_in_the_trash(self):
        stamp = timezone.now()
        VaultEntry.objects.filter(pk=self.entries[0].pk).update(deleted_at=stamp)
        response = self._batch(
            [self.folder], [self.resigned(entry) for entry in self.entries]
        )
        self.assertEqual(response.status_code, 204)
        self.entries[0].refresh_from_db()
        self.assertIsNone(self.entries[0].folder_id)
        self.assertEqual(self.entries[0].deleted_at, stamp)

    # --- refusals ---------------------------------------------------------

    def test_deleting_a_populated_folder_without_its_entries_is_refused(self):
        response = self._batch([self.folder], [])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingMoved()

    def test_one_entry_left_out_is_refused(self):
        response = self._batch(
            [self.folder], [self.resigned(entry) for entry in self.entries[1:]]
        )
        self.assertEqual(response.status_code, 409)
        self.assertNothingMoved()

    def test_one_bad_signature_rolls_the_whole_thing_back(self):
        """Every position in turn, because the endpoint decides its own order.

        Tampering one fixed entry proves nothing on its own: if that one
        happens to be verified first, no write precedes the refusal and a
        `return` from inside the atomic block - which commits, where a raise
        rolls back - would pass just as well.
        """
        for tampered in range(len(self.entries)):
            with self.subTest(tampered=tampered):
                entries = [self.resigned(entry) for entry in self.entries]
                entries[tampered]["metadata_sig"] = self.some_other_signature
                response = self._batch([self.folder], entries)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["data"])
                self.assertEqual(list(response.json()["data"]), ["entries"])
                self.assertNothingMoved()

    def test_an_entry_signed_with_its_folder_still_on_is_refused(self):
        """The signature sent is the one of the entry as it will be stored."""
        entries = [self.resigned(entry) for entry in self.entries]
        entries[0]["metadata_sig"] = entry_signature(
            self.signer, self.identity, self.entries[0]
        )
        self.assertEqual(self._batch([self.folder], entries).status_code, 400)
        self.assertNothingMoved()

    def test_entries_signed_by_another_account_are_refused(self):
        entries = [
            self.resigned(entry, signer=self.other_signer, identity=self.other_identity)
            for entry in self.entries
        ]
        response = self._batch([self.folder], entries)
        self.assertEqual(response.status_code, 400)
        self.assertNothingMoved()

    def test_an_entry_from_another_folder_is_refused(self):
        response = self._batch(
            [self.folder],
            [self.resigned(entry) for entry in [*self.entries, self.entry_elsewhere]],
        )
        self.assertEqual(response.status_code, 409)
        self.assertNothingMoved()
        self.entry_elsewhere.refresh_from_db()
        self.assertEqual(self.entry_elsewhere.metadata_sig, "AQ")

    def test_an_entry_of_another_vault_is_refused_like_one_from_elsewhere(self):
        foreign = self._entry(self.other_folder, 7, vault=self.other_vault)
        entries = [self.resigned(entry) for entry in self.entries]
        hidden = self._batch(
            [self.folder], [*entries, {"uuid": str(foreign.uuid), "metadata_sig": "AQ"}]
        )
        absent = self._batch(
            [self.folder],
            [*entries, {"uuid": str(uuid.uuid4()), "metadata_sig": "AQ"}],
        )
        self.assertEqual(hidden.status_code, 409)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertNothingMoved()
        foreign.refresh_from_db()
        self.assertEqual(foreign.folder_id, self.other_folder.pk)
        self.assertEqual(foreign.metadata_sig, "AQ")

    def test_a_trashed_entry_counts_too(self):
        """A soft-deleted entry still holds folder_id under RESTRICT, so a
        client that skipped the trash would hit a 409 it cannot explain."""
        VaultEntry.objects.filter(pk=self.entries[0].pk).update(
            deleted_at=timezone.now()
        )
        response = self._batch(
            [self.folder], [self.resigned(entry) for entry in self.entries[1:]]
        )
        self.assertEqual(response.status_code, 409)
        self.assertNothingMoved()

    def test_more_entries_than_the_cap_are_refused_not_truncated(self):
        entries = [
            {"uuid": f"00000000-0000-7000-8000-{index:012d}", "metadata_sig": "AQ"}
            for index in range(501)
        ]
        response = self._batch([self.folder], entries)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["data"])
        self.assertNothingMoved()

    def test_an_entry_listed_twice_is_refused(self):
        entries = [self.resigned(entry) for entry in self.entries]
        response = self._batch([self.folder], [*entries, entries[0]])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["data"])
        self.assertNothingMoved()

    def test_a_batch_without_its_data_is_refused(self):
        response = self.client.post(
            BATCH_URL,
            {"action": "delete", "uuids": [str(self.empty_folder.uuid)]},
            JSON,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["data"])
        self.assertNothingMoved()

    def test_a_folder_out_of_reach_answers_like_one_that_does_not_exist(self):
        absent_uuid = uuid.uuid4()
        hidden = self._batch([self.other_folder], [])
        absent = self.client.post(
            BATCH_URL,
            {"action": "delete", "uuids": [str(absent_uuid)], "data": {"entries": []}},
            JSON,
        )
        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(list(hidden.json()), ["uuids"])
        self.assertEqual(
            answer(hidden, self.other_folder.uuid), answer(absent, absent_uuid)
        )
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.other_folder.uuid).exists()
        )

    def test_one_folder_out_of_reach_deletes_none_of_them(self):
        response = self._batch(
            [self.folder, self.other_folder],
            [self.resigned(entry) for entry in self.entries],
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])
        self.assertNothingMoved()
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.other_folder.uuid).exists()
        )

    def test_a_folder_listed_twice_is_refused(self):
        response = self._batch([self.empty_folder, self.empty_folder], [])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])
        self.assertNothingMoved()

    def test_more_folders_than_the_cap_are_refused(self):
        body = {
            "action": "delete",
            "uuids": [str(uuid.uuid4()) for _ in range(1001)],
            "data": {"entries": []},
        }
        response = self.client.post(BATCH_URL, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["uuids"])
        # The list is refused once, for its length: folders that are not
        # there are refused one message each.
        self.assertEqual(len(response.json()["uuids"]), 1)

    def test_an_unknown_action_is_refused_under_its_name(self):
        for action in ("trash", "", None, ["delete"], {"delete": 1}):
            with self.subTest(action=action):
                response = self._batch([self.empty_folder], [], action=action)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["action"])
        self.assertNothingMoved()

    def test_a_body_that_is_not_an_object_is_refused(self):
        response = self.client.post(BATCH_URL, ["delete"], JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["action"])

    def test_an_account_without_an_active_identity_cannot_delete(self):
        entries = [self.resigned(entry) for entry in self.entries]
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._batch([self.folder], entries)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingMoved()

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self._batch([self.empty_folder], [])
        self.assertIn(response.status_code, (302, 401, 403))
        self.assertNothingMoved()

    def test_a_member_deletes_a_folder_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        moved = self._entry(self.other_folder, 7, vault=self.other_vault)
        response = self._batch([self.other_folder], [self.resigned(moved)])
        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            VaultFolder.objects.filter(uuid=self.other_folder.uuid).exists()
        )
        moved.refresh_from_db()
        self.assertIsNone(moved.folder_id)

    # --- subfolders -------------------------------------------------------

    def test_a_whole_subtree_goes_in_one_request(self):
        child = self._child(self.folder)
        grandchild = self._child(child, "AQIG")
        deeper = [self._entry(child, 5), self._entry(grandchild, 6)]
        moved = self.entries + deeper
        response = self._batch(
            [self.folder, child, grandchild],
            [self.resigned(entry) for entry in moved],
        )
        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            VaultFolder.objects.filter(
                uuid__in=[self.folder.uuid, child.uuid, grandchild.uuid]
            ).exists()
        )
        self.assertTrue(
            VaultFolder.objects.filter(uuid=self.empty_folder.uuid).exists()
        )
        for entry in moved:
            entry.refresh_from_db()
            self.assertIsNone(entry.folder_id)

    def test_one_bad_signature_deep_in_the_subtree_leaves_every_level_untouched(self):
        """A failure on the deepest level must not leave the levels above it
        deleted, nor the levels below it emptied."""
        child = self._child(self.folder)
        grandchild = self._child(child, "AQIG")
        deep_entry = self._entry(grandchild, 6)
        entries = [self.resigned(entry) for entry in self.entries] + [
            {"uuid": str(deep_entry.uuid), "metadata_sig": self.some_other_signature}
        ]
        response = self._batch([self.folder, child, grandchild], entries)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            VaultFolder.objects.filter(
                uuid__in=[self.folder.uuid, child.uuid, grandchild.uuid]
            ).count(),
            3,
        )
        for entry in [*self.entries, deep_entry]:
            entry.refresh_from_db()
            self.assertIsNotNone(entry.folder_id)
            self.assertEqual(entry.metadata_sig, "AQ")

    def test_a_subfolder_the_client_did_not_name_is_refused(self):
        """Deleting the folder would CASCADE the child away - a folder the
        client was never shown, whose own signature would vanish with it."""
        child = self._child(self.folder)
        response = self._batch(
            [self.folder], [self.resigned(entry) for entry in self.entries]
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(VaultFolder.objects.filter(uuid=child.uuid).exists())
        self.assertTrue(VaultFolder.objects.filter(uuid=self.folder.uuid).exists())
        for entry in self.entries:
            entry.refresh_from_db()
            self.assertEqual(entry.folder_id, self.folder.pk)
            self.assertEqual(entry.metadata_sig, "AQ")

    def test_a_subfolder_two_levels_down_left_out_is_refused(self):
        child = self._child(self.empty_folder)
        grandchild = self._child(child, "AQIG")
        response = self._batch([self.empty_folder, child], [])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            VaultFolder.objects.filter(
                uuid__in=[self.empty_folder.uuid, child.uuid, grandchild.uuid]
            ).count(),
            3,
        )

    def test_a_subfolder_named_without_its_parent_goes_alone(self):
        child = self._child(self.folder)
        moved = self._entry(child, 5)
        response = self._batch([child], [self.resigned(moved)])
        self.assertEqual(response.status_code, 204)
        self.assertFalse(VaultFolder.objects.filter(uuid=child.uuid).exists())
        self.assertNothingMoved()

    def test_a_subfolder_entry_left_out_is_refused_rather_than_raising(self):
        child = self._child(self.folder)
        self._entry(child, 7)
        response = self._batch(
            [self.folder, child], [self.resigned(entry) for entry in self.entries]
        )
        self.assertEqual(response.status_code, 409)
        self.assertTrue(VaultFolder.objects.filter(uuid=child.uuid).exists())
        self.assertTrue(VaultFolder.objects.filter(uuid=self.folder.uuid).exists())

    # --- races ------------------------------------------------------------

    def _after_the_last_check(self, concurrent_write):
        """Run *concurrent_write* once every signature has been verified,
        before the folders are deleted."""
        verify = removals.verify_signature
        left = [len(self.entries)]

        def verify_then_write(*args, **kwargs):
            verify(*args, **kwargs)
            left[0] -= 1
            if not left[0]:
                concurrent_write()

        return mock.patch.object(removals, "verify_signature", verify_then_write)

    def test_an_entry_that_arrives_after_the_check_answers_409_not_500(self):
        """The occupants are read inside the transaction, but a concurrent
        write can still land between that read and the delete. RESTRICT then
        surfaces as an IntegrityError where the same state, seen in time, is a
        409 - and the caller must not be able to tell the two apart."""
        entries = [self.resigned(entry) for entry in self.entries]
        with self._after_the_last_check(lambda: self._entry(self.folder, 8)):
            response = self._batch([self.folder], entries)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNothingMoved()

    def test_an_entry_rewritten_after_it_was_read_is_409_and_changes_nothing(self):
        """A migration batch re-sealing an occupant between the read and the
        write leaves a signature over ciphertexts the row no longer holds."""
        entries = [self.resigned(entry) for entry in self.entries]
        verify = removals.verify_signature
        raced = []

        def verify_then_race(payload, identity, signature):
            verify(payload, identity, signature)
            if not raced:
                raced.append(payload["entry_uuid"])
                VaultEntry.objects.filter(uuid=raced[0]).update(metadata_sig="ZZ")

        with mock.patch.object(removals, "verify_signature", verify_then_race):
            response = self._batch([self.folder], entries)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(raced)
        self.assertTrue(VaultFolder.objects.filter(uuid=self.folder.uuid).exists())
        submitted = {item["metadata_sig"] for item in entries}
        for entry in self.entries:
            entry.refresh_from_db()
            self.assertEqual(entry.folder_id, self.folder.pk)
            self.assertNotIn(entry.metadata_sig, submitted)


class FolderRemovalLockTests(FolderRemovalCase):
    """A deletion holds the tree of every vault it takes folders from.

    SQLite locks nothing on `select_for_update`, so what is pinned here is
    that the lock is asked for, and for which vaults.
    """

    def _watched(self):
        return mock.patch.object(removals, "lock_contents")

    def assertHeld(self, lock, *vaults):
        held = [set(call.args[0]) for call in lock.call_args_list]
        self.assertTrue(held)
        for vault_ids in held:
            self.assertEqual(vault_ids, {vault.pk for vault in vaults})

    def test_the_tree_removals_hold_is_the_one_folder_writes_hold(self):
        self.assertIs(removals.lock_contents, folder_service.lock_contents)

    def test_deleting_one_folder_holds_the_tree_of_its_vault(self):
        with self._watched() as lock:
            response = self.client.delete(f"{FOLDERS_URL}/{self.empty_folder.uuid}")
        self.assertEqual(response.status_code, 204)
        self.assertHeld(lock, self.vault)

    def test_a_batch_holds_the_tree_of_its_vault(self):
        entries = [self.resigned(entry) for entry in self.entries]
        with self._watched() as lock:
            response = self._batch([self.folder], entries)
        self.assertEqual(response.status_code, 204)
        self.assertHeld(lock, self.vault)

    def test_a_batch_over_two_vaults_holds_both_trees_at_once(self):
        make_key_wrap(self.other_vault, self.user)
        with self._watched() as lock:
            response = self._batch([self.empty_folder, self.other_folder], [])
        self.assertEqual(response.status_code, 204)
        self.assertHeld(lock, self.vault, self.other_vault)

    def test_a_batch_reads_the_occupants_once_the_tree_is_held(self):
        """An entry filed while the batch waited for the tree is one the
        caller did not re-sign: read before the wait, it would be missed and
        the folder deleted from under it."""
        late = []

        def hold(vault_ids):
            if not late:
                late.append(self._entry(self.empty_folder, 7))

        with mock.patch.object(removals, "lock_contents", hold):
            response = self._batch([self.empty_folder], [])

        self.assertEqual(response.status_code, 409)
        # Refused for the entries that differ, as a folder that held one all
        # along: not by the database, once the delete was attempted.
        self.assertEqual(response.content, self._batch([self.folder], []).content)
        self.assertTrue(VaultFolder.objects.filter(pk=self.empty_folder.pk).exists())

    def test_a_refused_deletion_held_the_tree_before_it_read_it(self):
        with self._watched() as lock:
            response = self._batch([self.folder], [])
        self.assertEqual(response.status_code, 409)
        self.assertHeld(lock, self.vault)
        self.assertNothingMoved()
