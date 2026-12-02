"""Folders: the list, one folder, creating and changing one.

A folder's parent and its position are plaintext, so the signature is the only
thing covering them: every test that changes one of those without re-signing
must be refused, and that is what most of this file asserts.
"""

import uuid
from unittest import mock

from django.test import TestCase

from workspace.common.serializers import UNREACHABLE
from workspace.vault.models import AccountIdentity, VaultFolder
from workspace.vault.services import folders as folder_service
from workspace.vault.services.metadata import folder_metadata_payload
from workspace.vault.services.records import RecordChanged
from workspace.vault.tests.api import JSON
from workspace.vault.tests.factories import (
    folder_signature,
    make_account,
    make_key_wrap,
    make_vault,
    sealed,
    sign,
    signed_update,
)
from workspace.vault.views import folders as folder_views

LIST_URL = "/api/v1/vault/folders"
NAME = sealed("AQID")

FOLDER_KEYS = {
    "uuid",
    "vault",
    "parent",
    "encrypted_name",
    "position",
    "metadata_sig",
    "created_at",
    "updated_at",
}


def stored(folder):
    """Every column of *folder* as the database holds it now."""
    return VaultFolder.objects.filter(pk=folder.pk).values().get()


class FolderApiCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)

        self.other_user, self.other_signer, self.other_identity = make_account(
            "stranger"
        )
        self.other_vault = make_vault(self.other_user)
        self.other_vault_folder = VaultFolder.objects.create(
            vault=self.other_vault,
            encrypted_name="AQEBAAEGb3RoZXI",
            metadata_sig="AXNpZ25hdHVyZQ",
        )

    def _folder(self, vault=None, **overrides):
        fields = {"encrypted_name": NAME, "metadata_sig": "AQ"}
        fields.update(overrides)
        return VaultFolder.objects.create(vault=vault or self.vault, **fields)

    def sign_folder(self, body, *, vault=None, signer=None, identity=None):
        """The signature over the payload the server will rebuild from *body*."""
        payload = folder_metadata_payload(
            folder_uuid=body["uuid"],
            vault_uuid=(vault or self.vault).uuid,
            signer_account_uuid=(identity or self.identity).uuid,
            parent_uuid=body["parent"],
            position=body["position"],
            encrypted_name=body["encrypted_name"],
        )
        return sign(signer or self.signer, payload)

    def signed_folder(
        self,
        *,
        encrypted_name=NAME,
        position=0,
        parent=None,
        vault=None,
        signer=None,
        identity=None,
        folder_uuid=None,
    ):
        body = {
            "uuid": str(folder_uuid or uuid.uuid4()),
            "vault": str((vault or self.vault).uuid),
            "parent": str(parent.uuid) if parent is not None else None,
            "encrypted_name": encrypted_name,
            "position": position,
        }
        body["metadata_sig"] = self.sign_folder(
            body, vault=vault, signer=signer, identity=identity
        )
        return body

    def _create(self, body):
        return self.client.post(LIST_URL, body, JSON)

    def signed_change(self, folder, **changes):
        """*changes*, the signature the folder was read with and its
        signature once they land."""
        signature = folder_signature(self.signer, self.identity, folder, **changes)
        body = dict(changes)
        if body.get("parent") is not None:
            body["parent"] = str(body["parent"])
        return signed_update(folder, signature, **body)

    def _patch(self, folder_uuid, body):
        return self.client.patch(f"{LIST_URL}/{folder_uuid}", body, JSON)


class FolderListTests(FolderApiCase):
    def _listed(self, query=""):
        response = self.client.get(f"{LIST_URL}{query}")
        self.assertEqual(response.status_code, 200, response.content)
        return [row["uuid"] for row in response.json()]

    def test_listing_returns_the_folders_of_a_vault_the_caller_can_open(self):
        folder = self._folder()
        response = self.client.get(f"{LIST_URL}?vault={self.vault.uuid}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["uuid"] for row in response.json()], [str(folder.uuid)])
        self.assertEqual(set(response.json()[0]), FOLDER_KEYS)

    def test_without_a_vault_every_reachable_folder_comes_back(self):
        mine = self._folder()
        second = self._folder(make_vault(self.user))
        shared_vault = make_vault(self.other_user)
        make_key_wrap(shared_vault, self.user)
        shared = self._folder(shared_vault)
        self.assertCountEqual(
            self._listed(), [str(mine.uuid), str(second.uuid), str(shared.uuid)]
        )

    def test_several_vaults_are_named_repeated_or_separated_by_commas(self):
        first = self._folder()
        second_vault = make_vault(self.user)
        second = self._folder(second_vault)
        self._folder(make_vault(self.user))
        wanted = [str(first.uuid), str(second.uuid)]
        repeated = f"?vault={self.vault.uuid}&vault={second_vault.uuid}"
        commas = f"?vault={self.vault.uuid},{second_vault.uuid}"
        self.assertCountEqual(self._listed(repeated), wanted)
        self.assertCountEqual(self._listed(commas), wanted)

    def test_a_vault_out_of_reach_lists_like_one_that_does_not_exist(self):
        self._folder()
        hidden = self.client.get(f"{LIST_URL}?vault={self.other_vault.uuid}")
        absent = self.client.get(f"{LIST_URL}?vault={uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_vault_out_of_reach_named_with_one_in_reach_adds_nothing(self):
        mine = self._folder()
        query = f"?vault={self.vault.uuid}&vault={self.other_vault.uuid}"
        self.assertEqual(self._listed(query), [str(mine.uuid)])

    def test_a_malformed_vault_filter_answers_400_naming_it(self):
        response = self.client.get(f"{LIST_URL}?vault=not-a-uuid")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["vault"])

    def test_the_parent_filter_takes_a_folder_or_none(self):
        top = self._folder()
        child = self._folder(parent=top)
        self._folder(parent=child)
        self.assertEqual(self._listed("?parent=none"), [str(top.uuid)])
        self.assertEqual(self._listed(f"?parent={top.uuid}"), [str(child.uuid)])
        self.assertCountEqual(
            self._listed(f"?parent=none,{top.uuid}"), [str(top.uuid), str(child.uuid)]
        )

    def test_a_parent_out_of_reach_lists_nothing(self):
        VaultFolder.objects.create(
            vault=self.other_vault,
            parent=self.other_vault_folder,
            encrypted_name=NAME,
            metadata_sig="AQ",
        )
        self.assertEqual(self._listed(f"?parent={self.other_vault_folder.uuid}"), [])

    def test_a_malformed_parent_filter_answers_400_naming_it(self):
        response = self.client.get(f"{LIST_URL}?parent=nope")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["parent"])

    def test_folders_come_in_the_order_of_their_position(self):
        last = self._folder(position=5)
        first = self._folder(position=1)
        middle = self._folder(position=3)
        self.assertEqual(
            self._listed(), [str(first.uuid), str(middle.uuid), str(last.uuid)]
        )

    def test_the_list_is_not_paged(self):
        """Small by nature: the whole tree comes back, whatever `limit` says."""
        for _ in range(55):
            self._folder()
        response = self.client.get(f"{LIST_URL}?limit=2&offset=3")
        self.assertEqual(len(response.json()), 55)
        self.assertNotIn("X-Has-More", response)

    def test_a_caller_who_opens_no_vault_reads_an_empty_list(self):
        self.vault.delete()
        self.assertEqual(self._listed(), [])

    def test_the_list_is_never_cached(self):
        self.assertIn("no-store", self.client.get(LIST_URL)["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self.client.get(f"{LIST_URL}?vault={self.vault.uuid}")
        self.assertIn(response.status_code, (302, 401, 403))


class FolderReadTests(FolderApiCase):
    def test_a_folder_reads_like_its_row_in_the_list(self):
        top = self._folder()
        child = self._folder(parent=top, position=2)
        response = self.client.get(f"{LIST_URL}/{child.uuid}")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), FOLDER_KEYS)
        self.assertEqual(body["vault"], str(self.vault.uuid))
        self.assertEqual(body["parent"], str(top.uuid))
        self.assertEqual(body["position"], 2)
        self.assertTrue(body["created_at"].endswith("Z"), body["created_at"])
        self.assertTrue(body["updated_at"].endswith("Z"), body["updated_at"])
        self.assertIn(body, self.client.get(LIST_URL).json())
        self.assertIn("no-store", response["Cache-Control"])

    def test_a_member_reads_a_folder_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        response = self.client.get(f"{LIST_URL}/{self.other_vault_folder.uuid}")
        self.assertEqual(response.status_code, 200)

    def test_a_folder_out_of_reach_answers_like_one_that_does_not_exist(self):
        hidden = self.client.get(f"{LIST_URL}/{self.other_vault_folder.uuid}")
        absent = self.client.get(f"{LIST_URL}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(list(hidden.json()), ["detail"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )


class FolderCreateTests(FolderApiCase):
    def test_creating_a_folder_stores_the_signature(self):
        body = self.signed_folder()
        response = self._create(body)
        self.assertEqual(response.status_code, 201)
        folder = VaultFolder.objects.get(uuid=body["uuid"])
        self.assertEqual(folder.metadata_sig, body["metadata_sig"])
        self.assertEqual(folder.vault_id, self.vault.pk)

    def test_the_answer_is_the_folder_as_a_read_returns_it(self):
        body = self.signed_folder(position=4)
        created = self._create(body).json()
        self.assertEqual(set(created), FOLDER_KEYS)
        self.assertEqual(created["position"], 4)
        self.assertIsNone(created["parent"])
        self.assertEqual(created, self.client.get(f"{LIST_URL}/{body['uuid']}").json())

    def test_creating_a_folder_under_a_parent_of_the_same_vault_is_accepted(self):
        created = self._create(self.signed_folder()).json()
        parent = VaultFolder.objects.get(uuid=created["uuid"])
        body = self.signed_folder(parent=parent, position=1)
        self.assertEqual(self._create(body).status_code, 201)
        self.assertEqual(
            VaultFolder.objects.get(uuid=body["uuid"]).parent_id, parent.pk
        )

    def test_a_folder_signed_over_another_position_is_refused(self):
        body = self.signed_folder(position=0)
        body["position"] = 7
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultFolder.objects.filter(uuid=body["uuid"]).exists())

    def test_a_folder_signed_over_another_name_is_refused(self):
        body = self.signed_folder()
        body["encrypted_name"] = sealed("AQIE")
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultFolder.objects.filter(uuid=body["uuid"]).exists())

    def test_a_folder_signed_over_another_parent_is_refused(self):
        parent = self._folder()
        body = self.signed_folder()
        body["parent"] = str(parent.uuid)
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultFolder.objects.filter(uuid=body["uuid"]).exists())

    def test_an_unsigned_folder_is_refused(self):
        body = self.signed_folder()
        body["metadata_sig"] = ""
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultFolder.objects.filter(uuid=body["uuid"]).exists())

    def test_a_folder_signed_by_another_account_is_refused(self):
        """The server names the caller in the payload it rebuilds, so a
        signature made over anyone else's identity simply fails to verify."""
        body = self.signed_folder(
            signer=self.other_signer, identity=self.other_identity
        )
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultFolder.objects.filter(uuid=body["uuid"]).exists())

    def test_a_vault_out_of_reach_is_refused_like_one_that_does_not_exist(self):
        absent_vault = make_vault(self.other_user)
        hidden_body = self.signed_folder(vault=self.other_vault)
        absent_body = self.signed_folder(vault=absent_vault)
        absent_vault.delete()
        folders = VaultFolder.objects.count()

        hidden = self._create(hidden_body)
        absent = self._create(absent_body)

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(hidden.json(), {"vault": [str(UNREACHABLE)]})
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(VaultFolder.objects.count(), folders)
        self.assertEqual(VaultFolder.objects.filter(vault=self.other_vault).count(), 1)

    def test_a_parent_from_another_vault_is_refused_like_an_unknown_one(self):
        hidden_body = self.signed_folder(parent=self.other_vault_folder)
        absent_body = self.signed_folder()
        absent_body["parent"] = str(uuid.uuid4())
        absent_body["metadata_sig"] = self.sign_folder(absent_body)

        hidden = self._create(hidden_body)
        absent = self._create(absent_body)

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(list(hidden.json()), ["parent"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertFalse(VaultFolder.objects.filter(vault=self.vault).exists())

    def test_a_client_supplied_uuid_never_takes_over_an_existing_row(self):
        before = stored(self.other_vault_folder)
        body = self.signed_folder(folder_uuid=self.other_vault_folder.uuid)
        response = self._create(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.other_vault_folder), before)

    def test_a_uuid_taken_in_reach_answers_like_one_taken_out_of_reach(self):
        mine = self._folder()
        own = self._create(self.signed_folder(folder_uuid=mine.uuid))
        theirs = self._create(
            self.signed_folder(folder_uuid=self.other_vault_folder.uuid)
        )
        self.assertEqual(
            (own.status_code, own.content), (theirs.status_code, theirs.content)
        )

    def test_a_position_out_of_range_is_refused_under_its_name(self):
        for position in (-1, 100_001, "first"):
            with self.subTest(position=position):
                body = self.signed_folder()
                body["position"] = position
                response = self._create(body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["position"])
        self.assertFalse(VaultFolder.objects.filter(vault=self.vault).exists())

    def test_an_account_without_an_active_identity_cannot_create_a_folder(self):
        body = self.signed_folder()
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._create(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertFalse(VaultFolder.objects.filter(uuid=body["uuid"]).exists())

    def test_the_answer_is_never_cached(self):
        response = self._create(self.signed_folder())
        self.assertIn("no-store", response["Cache-Control"])


class FolderUpdateTests(FolderApiCase):
    def setUp(self):
        super().setUp()
        self.top = self._folder(position=1)
        self.folder = self._folder(parent=self.top, position=2)

    def test_renaming_a_folder_rewrites_its_signature(self):
        body = self.signed_change(
            self.folder, encrypted_name=sealed("AQIE"), position=3
        )
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 200)
        folder = VaultFolder.objects.get(uuid=self.folder.uuid)
        self.assertEqual(folder.encrypted_name, sealed("AQIE"))
        self.assertEqual(folder.position, 3)
        self.assertEqual(folder.metadata_sig, body["metadata_sig"])
        self.assertEqual(response.json()["encrypted_name"], sealed("AQIE"))
        self.assertEqual(response.json()["metadata_sig"], body["metadata_sig"])

    def test_one_field_leaves_the_other_columns_alone(self):
        before = stored(self.folder)
        body = self.signed_change(self.folder, position=9)
        self.assertEqual(self._patch(self.folder.uuid, body).status_code, 200)
        after = stored(self.folder)
        changed = {name for name in before if before[name] != after[name]}
        self.assertEqual(changed, {"position", "metadata_sig", "updated_at"})
        self.assertEqual(after["parent_id"], self.top.pk)

    def test_a_folder_moves_to_another_parent_and_to_the_root(self):
        elsewhere = self._folder()
        body = self.signed_change(self.folder, parent=elsewhere.uuid)
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["parent"], str(elsewhere.uuid))
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.parent_id, elsewhere.pk)

        body = self.signed_change(self.folder, parent=None)
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["parent"])
        self.folder.refresh_from_db()
        self.assertIsNone(self.folder.parent_id)
        self.assertEqual(self.folder.position, 2)

    def test_a_patch_without_a_signature_is_refused(self):
        before = stored(self.folder)
        body = self.signed_change(self.folder, position=9)
        del body["metadata_sig"]
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.folder), before)

    def test_a_patch_without_the_signature_it_read_is_refused(self):
        before = stored(self.folder)
        body = self.signed_change(self.folder, position=9)
        del body["expected_sig"]
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"expected_sig": ["This field is required."]})
        self.assertEqual(stored(self.folder), before)

    def test_a_patch_with_neither_signature_names_both(self):
        before = stored(self.folder)
        response = self._patch(self.folder.uuid, {"position": 9})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {"expected_sig", "metadata_sig"})
        self.assertEqual(stored(self.folder), before)

    def test_a_malformed_expected_signature_is_refused_under_its_name(self):
        before = stored(self.folder)
        for value in ("", "not base64url!", None):
            with self.subTest(value=value):
                body = self.signed_change(self.folder, position=9)
                body["expected_sig"] = value
                response = self._patch(self.folder.uuid, body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["expected_sig"])
        self.assertEqual(stored(self.folder), before)

    def test_renaming_with_a_signature_over_another_name_is_refused(self):
        before = stored(self.folder)
        body = self.signed_change(self.folder, encrypted_name=sealed("AQIE"))
        body["encrypted_name"] = sealed("AQIF")
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.folder), before)

    def test_a_move_the_signature_does_not_cover_is_refused(self):
        """The parent is plaintext: nothing but the signature covers it."""
        before = stored(self.folder)
        body = self.signed_change(self.folder, position=9)
        body["parent"] = None
        self.assertEqual(self._patch(self.folder.uuid, body).status_code, 400)
        self.assertEqual(stored(self.folder), before)

    def test_a_signature_by_another_account_is_refused(self):
        before = stored(self.folder)
        signature = folder_signature(
            self.other_signer, self.other_identity, self.folder, position=9
        )
        response = self._patch(
            self.folder.uuid, signed_update(self.folder, signature, position=9)
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.folder), before)

    def test_a_patch_made_before_another_write_is_409(self):
        """A stale tab sends the signature it read: the folder no longer
        carries it, whatever the other write changed."""
        stale = VaultFolder.objects.get(pk=self.folder.pk)
        first = self.signed_change(self.folder, encrypted_name=sealed("AQIE"))
        self.assertEqual(self._patch(self.folder.uuid, first).status_code, 200)
        landed = stored(self.folder)

        response = self._patch(self.folder.uuid, self.signed_change(stale, position=9))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.folder), landed)

    def test_two_tabs_changing_the_same_field_keep_the_first_write(self):
        """The second body, laid over the folder as it is now, gives the
        very record its tab signed: only the signature it read says the
        folder moved."""
        stale = VaultFolder.objects.get(pk=self.folder.pk)
        first = self.signed_change(self.folder, position=5)
        self.assertEqual(self._patch(self.folder.uuid, first).status_code, 200)
        landed = stored(self.folder)

        response = self._patch(self.folder.uuid, self.signed_change(stale, position=9))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.folder), landed)
        self.assertEqual(landed["position"], 5)

    def test_two_tabs_moving_the_same_folder_keep_the_first_move(self):
        elsewhere = self._folder()
        stale = VaultFolder.objects.get(pk=self.folder.pk)
        first = self.signed_change(self.folder, parent=elsewhere.uuid)
        self.assertEqual(self._patch(self.folder.uuid, first).status_code, 200)
        landed = stored(self.folder)

        response = self._patch(self.folder.uuid, self.signed_change(stale, parent=None))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(stored(self.folder), landed)
        self.assertEqual(landed["parent_id"], elsewhere.pk)

    def test_the_current_signature_does_not_carry_a_stale_one_in(self):
        """Naming the signature the folder carries now is half of it: the
        new one still has to cover the folder as it will be stored."""
        stale = VaultFolder.objects.get(pk=self.folder.pk)
        first = self.signed_change(self.folder, encrypted_name=sealed("AQIE"))
        self.assertEqual(self._patch(self.folder.uuid, first).status_code, 200)
        landed = stored(self.folder)

        body = self.signed_change(stale, position=9)
        body["expected_sig"] = landed["metadata_sig"]
        response = self._patch(self.folder.uuid, body)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.folder), landed)

    def test_a_folder_that_moved_is_409_before_the_signature_is_judged(self):
        VaultFolder.objects.filter(pk=self.folder.pk).update(metadata_sig="TU9WRUQ")
        landed = stored(self.folder)
        body = self.signed_change(self.folder, position=9)
        body["metadata_sig"] = "AXNpZ25hdHVyZQ"
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.folder), landed)

    def test_a_write_landing_while_this_one_is_checked_is_409(self):
        before = stored(self.folder)
        body = self.signed_change(self.folder, position=9)
        verify = folder_service.verify_signature
        raced = []

        def verify_then_race(*args, **kwargs):
            verify(*args, **kwargs)
            raced.append(
                VaultFolder.objects.filter(pk=self.folder.pk).update(
                    metadata_sig="UkFDRUQ", encrypted_name=sealed("raced")
                )
            )

        with mock.patch.object(folder_service, "verify_signature", verify_then_race):
            response = self._patch(self.folder.uuid, body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(raced, [1])
        # The racing write went through this connection, inside the
        # transaction the refusal rolls back: nothing of either is left.
        self.assertEqual(stored(self.folder), before)

    def test_a_folder_deleted_while_it_is_written_answers_like_one_never_there(self):
        """The service finds no row left to write and says the folder
        changed; the view reads it again before answering 409."""
        body = self.signed_change(self.folder, position=9)

        def deleted_meanwhile(*args, **kwargs):
            VaultFolder.objects.filter(pk=self.folder.pk).delete()
            raise RecordChanged

        with mock.patch.object(folder_views, "update_folder", deleted_meanwhile):
            response = self._patch(self.folder.uuid, body)
        absent = self._patch(uuid.uuid4(), body)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            (response.status_code, response.content),
            (absent.status_code, absent.content),
        )

    def test_a_folder_out_of_reach_answers_like_one_that_does_not_exist(self):
        before = stored(self.other_vault_folder)
        body = self.signed_change(self.other_vault_folder, position=9)
        hidden = self._patch(self.other_vault_folder.uuid, body)
        absent = self._patch(uuid.uuid4(), body)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(stored(self.other_vault_folder), before)

    def test_a_body_naming_another_vault_moves_nothing(self):
        """`vault` and `uuid` are not read on a change: the folder stays
        where it is, under the uuid of its path."""
        body = self.signed_change(self.folder, position=9)
        body |= {"vault": str(self.other_vault.uuid), "uuid": str(uuid.uuid4())}
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["vault"], str(self.vault.uuid))
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.vault_id, self.vault.pk)

    def test_a_folder_signed_into_another_vault_is_refused(self):
        before = stored(self.folder)
        moved = VaultFolder.objects.get(pk=self.folder.pk)
        moved.vault = self.other_vault
        body = self.signed_change(moved, position=9)
        body["vault"] = str(self.other_vault.uuid)
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.folder), before)

    def test_a_parent_from_another_vault_is_refused_like_an_unknown_one(self):
        before = stored(self.folder)
        hidden = self._patch(
            self.folder.uuid,
            self.signed_change(self.folder, parent=self.other_vault_folder.uuid),
        )
        absent = self._patch(
            self.folder.uuid, self.signed_change(self.folder, parent=uuid.uuid4())
        )
        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(list(hidden.json()), ["parent"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(stored(self.folder), before)

    def test_a_folder_cannot_become_its_own_parent(self):
        before = stored(self.folder)
        body = self.signed_change(self.folder, parent=self.folder.uuid)
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["parent"])
        self.assertEqual(stored(self.folder), before)

    def test_a_folder_cannot_move_below_its_own_subfolder(self):
        before = stored(self.top)
        below = self._folder(parent=self.folder)
        body = self.signed_change(self.top, parent=below.uuid)
        response = self._patch(self.top.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["parent"])
        self.assertEqual(stored(self.top), before)

    def test_a_member_changes_a_folder_of_a_shared_vault(self):
        """Folders are the vault's structure, not the owner's alone: whoever
        can open the vault signs its folders."""
        make_key_wrap(self.other_vault, self.user)
        body = self.signed_change(self.other_vault_folder, position=9)
        response = self._patch(self.other_vault_folder.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.other_vault_folder.refresh_from_db()
        self.assertEqual(self.other_vault_folder.position, 9)

    def test_an_account_no_longer_active_cannot_change_a_folder(self):
        before = stored(self.folder)
        body = self.signed_change(self.folder, position=9)
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._patch(self.folder.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.folder), before)

    def test_a_put_is_not_offered(self):
        before = stored(self.folder)
        response = self.client.put(
            f"{LIST_URL}/{self.folder.uuid}",
            self.signed_change(self.folder, position=9),
            JSON,
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(stored(self.folder), before)

    def test_the_answer_is_never_cached(self):
        response = self._patch(
            self.folder.uuid, self.signed_change(self.folder, position=9)
        )
        self.assertIn("no-store", response["Cache-Control"])


class FolderTreeLockTests(FolderApiCase):
    """A change to the shape of a tree holds the tree before it reads it.

    SQLite locks nothing on `select_for_update`, so what is pinned here is
    that the lock is asked for, and for which vault.
    """

    def setUp(self):
        super().setUp()
        self.top = self._folder(position=1)
        self.folder = self._folder(parent=self.top, position=2)

    def _watched(self):
        return mock.patch.object(folder_service, "lock_contents")

    def assertHeld(self, lock, vault):
        held = [set(call.args[0]) for call in lock.call_args_list]
        self.assertEqual(held, [{vault.pk}])

    def test_a_move_holds_the_tree_of_its_vault(self):
        elsewhere = self._folder()
        body = self.signed_change(self.folder, parent=elsewhere.uuid)
        with self._watched() as lock:
            self.assertEqual(self._patch(self.folder.uuid, body).status_code, 200)
        self.assertHeld(lock, self.vault)

    def test_a_move_to_the_root_holds_it_too(self):
        body = self.signed_change(self.folder, parent=None)
        with self._watched() as lock:
            self.assertEqual(self._patch(self.folder.uuid, body).status_code, 200)
        self.assertHeld(lock, self.vault)

    def test_a_folder_created_under_a_parent_holds_the_tree(self):
        body = self.signed_folder(parent=self.top)
        with self._watched() as lock:
            self.assertEqual(self._create(body).status_code, 201)
        self.assertHeld(lock, self.vault)

    def test_a_folder_created_at_the_root_holds_it_too(self):
        """It changes no shape, and still joins what a deletion of the vault
        must have read before it deletes."""
        with self._watched() as lock:
            self.assertEqual(self._create(self.signed_folder()).status_code, 201)
        self.assertHeld(lock, self.vault)

    def test_a_folder_of_a_shared_vault_holds_that_vault(self):
        make_key_wrap(self.other_vault, self.user)
        body = self.signed_folder(
            vault=self.other_vault, parent=self.other_vault_folder
        )
        with self._watched() as lock:
            self.assertEqual(self._create(body).status_code, 201)
        self.assertHeld(lock, self.other_vault)

    def test_a_rename_and_a_new_position_hold_nothing(self):
        """Neither changes which folder sits under which."""
        with self._watched() as lock:
            for changes in ({"encrypted_name": sealed("AQIE")}, {"position": 9}):
                with self.subTest(changes=list(changes)):
                    folder = VaultFolder.objects.get(pk=self.folder.pk)
                    body = self.signed_change(folder, **changes)
                    self.assertEqual(self._patch(folder.uuid, body).status_code, 200)
        lock.assert_not_called()

    def test_a_move_refused_for_a_stale_signature_holds_nothing(self):
        """The signature the client read is compared first: a request
        answered 409 has no tree to check."""
        VaultFolder.objects.filter(pk=self.folder.pk).update(metadata_sig="TU9WRUQ")
        body = self.signed_change(self.folder, parent=None)
        with self._watched() as lock:
            self.assertEqual(self._patch(self.folder.uuid, body).status_code, 409)
        lock.assert_not_called()
