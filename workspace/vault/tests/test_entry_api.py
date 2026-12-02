"""Entries: creating, reading, replacing, changing, trashing and restoring one.

Five of these tests are the five authorization holes the design doc names, and
each is written so that deleting the guard it covers makes it fail - a refusal
issued *after* the row was created returns the right status and leaves the
wrong database, so the status code is never asserted alone.
"""

import uuid
from datetime import timedelta
from unittest import mock

from django.db import IntegrityError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from workspace.common.serializers import UNREACHABLE
from workspace.vault.models import (
    AccountIdentity,
    EntryField,
    EntryType,
    VaultEntry,
    VaultFolder,
    VaultTag,
)
from workspace.vault.services import entries as entry_service
from workspace.vault.services.entries import (
    entry_queryset,
    entry_signature_payload,
    required_entry_actions,
)
from workspace.vault.services.metadata import verify_record
from workspace.vault.tests.api import JSON
from workspace.vault.tests.factories import (
    entry_signature,
    make_account,
    make_key_wrap,
    make_vault,
    sealed,
    sign,
    signed_update,
)
from workspace.vault.views import context as view_context
from workspace.vault.views import entries as entry_views

LIST_URL = "/api/v1/vault/entries"
NAME = sealed("AQID")
# One more than this when the registry gate fetches entry.vault on its own.
QUERIES_FOR_A_MOVE = 25

ENTRY_KEYS = {
    "uuid",
    "vault",
    "type",
    "folder",
    "tags",
    "is_favorite",
    "encrypted_name",
    "encrypted_notes",
    "fields",
    "key_version",
    "entry_version",
    "metadata_sig",
    "deleted_at",
    "last_used_at",
    "created_at",
    "updated_at",
}


def snapshot(entry_uuid):
    """Everything an entry stores: its columns, its tags and its fields."""
    entry = VaultEntry.objects.get(pk=entry_uuid)
    return {
        "columns": VaultEntry.objects.filter(pk=entry_uuid).values().get(),
        "tags": sorted(entry.tags.values_list("uuid", flat=True)),
        "fields": dict(entry.fields.values_list("field_id", "encrypted_value")),
    }


class EntryApiCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.folder = VaultFolder.objects.create(
            vault=self.vault, encrypted_name=sealed("AQID"), metadata_sig="AQ"
        )
        self.tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name=sealed("AQID"), metadata_sig="AQ"
        )
        self.entry = VaultEntry.objects.create(
            vault=self.vault,
            type=EntryType.LOGIN,
            encrypted_name=sealed("AQID"),
            metadata_sig="AQ",
        )

        self.other_user, self.other_signer, self.other_identity = make_account(
            "stranger"
        )
        self.other_vault = make_vault(self.other_user)
        self.other_vault_folder = VaultFolder.objects.create(
            vault=self.other_vault, encrypted_name=sealed("AQID"), metadata_sig="AQ"
        )
        self.other_vault_tag = VaultTag.objects.create(
            vault=self.other_vault, encrypted_name=sealed("AQID"), metadata_sig="AQ"
        )
        self.other_entry_name = "AQEBAAEFb3RoZXI"
        self.other_entry = VaultEntry.objects.create(
            vault=self.other_vault,
            type=EntryType.LOGIN,
            encrypted_name=self.other_entry_name,
            metadata_sig="AXNpZ25hdHVyZQ",
        )

    def signed_entry(
        self,
        *,
        entry_uuid=None,
        vault=None,
        folder=None,
        tags=(),
        fields=None,
        encrypted_name=NAME,
        encrypted_notes="",
        is_favorite=False,
        entry_type=EntryType.LOGIN,
        signer=None,
        identity=None,
        key_version=1,
        entry_version=1,
    ):
        """A whole entry and its signature: the body of a creation, and with
        `uuid` and `vault` left unread, of a replacement."""
        vault = vault or self.vault
        fields = {"password": sealed("Ag")} if fields is None else fields
        body = {
            "uuid": str(entry_uuid or uuid.uuid4()),
            "vault": str(vault.uuid),
            "type": entry_type,
            "folder": str(folder.uuid) if folder is not None else None,
            "tags": [str(tag.uuid) for tag in tags],
            "is_favorite": is_favorite,
            "encrypted_name": encrypted_name,
            "encrypted_notes": encrypted_notes,
            "fields": dict(fields),
        }
        unsaved = VaultEntry(
            uuid=body["uuid"],
            vault=vault,
            type=entry_type,
            folder=folder,
            is_favorite=is_favorite,
            encrypted_name=encrypted_name,
            encrypted_notes=encrypted_notes,
            key_version=key_version,
            entry_version=entry_version,
        )
        payload = entry_signature_payload(
            unsaved,
            signer_account_uuid=(identity or self.identity).uuid,
            tag_uuids=[tag.uuid for tag in tags],
            fields=body["fields"],
        )
        body["metadata_sig"] = sign(signer or self.signer, payload)
        return body

    def signed_change(self, entry, *, signer=None, identity=None, **changes):
        """*changes*, the signature the entry was read with and its
        signature once they land: the body of a partial update."""
        signature = entry_signature(
            signer or self.signer, identity or self.identity, entry, **changes
        )
        body = dict(changes)
        if body.get("folder") is not None:
            body["folder"] = str(body["folder"])
        if "tags" in body:
            body["tags"] = [str(tag) for tag in body["tags"]]
        return signed_update(entry, signature, **body)

    def _create(self, body):
        return self.client.post(LIST_URL, body, JSON)

    def _created(self, **kwargs):
        """A stored entry, written through the API so its signature is real."""
        response = self._create(self.signed_entry(**kwargs))
        self.assertEqual(response.status_code, 201, response.content)
        return VaultEntry.objects.get(uuid=response.json()["uuid"])

    def _put(self, entry_uuid, body):
        return self.client.put(f"{LIST_URL}/{entry_uuid}", body, JSON)

    def _patch(self, entry_uuid, body):
        return self.client.patch(f"{LIST_URL}/{entry_uuid}", body, JSON)

    def _trash(self, entry_uuid):
        self.assertEqual(
            self.client.delete(f"{LIST_URL}/{entry_uuid}").status_code, 204
        )

    def _trashed_entry(self, **kwargs):
        entry = self._created(**kwargs)
        self._trash(entry.uuid)
        return VaultEntry.objects.get(uuid=entry.uuid)

    def assertVerifies(self, entry_uuid):
        entry = VaultEntry.objects.get(pk=entry_uuid)
        verify_record(
            entry_signature_payload(
                entry,
                signer_account_uuid=self.identity.uuid,
                tag_uuids=list(entry.tags.values_list("uuid", flat=True)),
                fields=dict(entry.fields.values_list("field_id", "encrypted_value")),
            ),
            self.identity.sig_public,
            entry.metadata_sig,
        )


class EntryCreateTests(EntryApiCase):
    # --- the five authorization holes -------------------------------------

    def test_writing_an_entry_in_a_vault_the_caller_cannot_open_is_refused(self):
        """Hole 1 - writing an entry with no right to the vault."""
        body = self.signed_entry(vault=self.other_vault)
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["vault"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())
        self.assertEqual(VaultEntry.objects.filter(vault=self.other_vault).count(), 1)

    def test_a_vault_out_of_reach_is_refused_like_one_that_does_not_exist(self):
        absent_vault = make_vault(self.other_user)
        hidden_body = self.signed_entry(vault=self.other_vault)
        absent_body = self.signed_entry(vault=absent_vault)
        absent_vault.delete()
        entries = VaultEntry.objects.count()

        hidden = self._create(hidden_body)
        absent = self._create(absent_body)

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(hidden.json(), {"vault": [str(UNREACHABLE)]})
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(VaultEntry.objects.count(), entries)
        self.assertFalse(EntryField.objects.exists())

    def test_a_creation_holds_what_its_vault_contains(self):
        with mock.patch.object(entry_service, "lock_contents") as lock:
            response = self._create(self.signed_entry(folder=self.folder))
        self.assertEqual(response.status_code, 201)
        held = [set(call.args[0]) for call in lock.call_args_list]
        self.assertEqual(held, [{self.vault.pk}])

    def test_a_folder_from_another_vault_is_refused(self):
        """Hole 2 - a folder belonging to a different vault."""
        body = self.signed_entry(folder=self.other_vault_folder)
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["folder"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_a_folder_out_of_reach_is_refused_like_an_unknown_one(self):
        hidden = self._create(self.signed_entry(folder=self.other_vault_folder))
        gone = VaultFolder.objects.create(
            vault=self.vault, encrypted_name=NAME, metadata_sig="AQ"
        )
        absent_body = self.signed_entry(folder=gone)
        gone.delete()
        absent = self._create(absent_body)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_client_uuid_never_takes_over_an_existing_entry(self):
        """Hole 3 - the client-supplied identifier."""
        before = snapshot(self.other_entry.uuid)
        body = self.signed_entry(entry_uuid=self.other_entry.uuid)
        response = self._create(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(self.other_entry.uuid), before)
        self.assertFalse(EntryField.objects.exists())

    def test_a_uuid_taken_in_reach_answers_like_one_taken_out_of_reach(self):
        own = self._create(self.signed_entry(entry_uuid=self.entry.uuid))
        theirs = self._create(self.signed_entry(entry_uuid=self.other_entry.uuid))
        self.assertEqual(
            (own.status_code, own.content), (theirs.status_code, theirs.content)
        )
        self.assertEqual(self.entry.fields.count(), 0)

    def test_a_tag_from_another_vault_is_refused(self):
        """Hole 5, this project's own: VaultEntry.clean() cannot see it,
        because Django validates a many-to-many only once the row exists."""
        body = self.signed_entry(tags=[self.other_vault_tag])
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["tags"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())
        self.assertEqual(self.other_vault_tag.entries.count(), 0)

    def test_a_tag_out_of_reach_is_refused_like_an_unknown_one(self):
        hidden = self._create(self.signed_entry(tags=[self.tag, self.other_vault_tag]))
        gone = VaultTag.objects.create(
            vault=self.vault, encrypted_name=NAME, metadata_sig="AQ"
        )
        absent_body = self.signed_entry(tags=[self.tag, gone])
        gone.delete()
        absent = self._create(absent_body)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    # --- the field catalogue ----------------------------------------------

    def test_a_field_outside_the_catalogue_is_refused(self):
        body = self.signed_entry(fields={"pin": sealed("Ag")})
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["fields"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_a_prefixed_field_is_accepted(self):
        body = self.signed_entry(fields={"custom:pin": sealed("Ag")})
        response = self._create(body)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["fields"], {"custom:pin": sealed("Ag")})

    def test_a_field_named_like_an_entry_column_is_refused(self):
        for field_id in ("name", "notes"):
            body = self.signed_entry(fields={field_id: sealed("Ag")})
            self.assertEqual(self._create(body).status_code, 400, field_id)

    def test_an_over_long_custom_field_id_is_refused_not_stored(self):
        """It would outgrow EntryField.field_id: silently truncated by SQLite,
        a DataError on PostgreSQL, which is where this runs in production."""
        body = self.signed_entry(fields={f"custom:{'x' * 200}": sealed("Ag")})
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_an_over_long_field_value_is_refused(self):
        """Every other opaque value in this module is capped at 4096; a field
        ciphertext is the one that travels inside a JSON object rather than as
        a serializer field, and it must not escape the cap by doing so."""
        fits, too_long = sealed("x" * 3000), sealed("x" * 3200)
        self.assertLessEqual(len(fits), 4096)
        self.assertGreater(len(too_long), 4096)
        accepted = self.signed_entry(fields={"password": fits})
        self.assertEqual(self._create(accepted).status_code, 201)
        body = self.signed_entry(fields={"password": too_long})
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    # --- the signature over the tag and field sets ------------------------

    def test_a_signed_entry_is_created_with_its_fields_and_tags(self):
        body = self.signed_entry(
            folder=self.folder,
            tags=[self.tag],
            fields={"password": sealed("Ag"), "totp": sealed("Aw")},
        )
        response = self._create(body)
        self.assertEqual(response.status_code, 201)
        entry = VaultEntry.objects.get(uuid=body["uuid"])
        self.assertEqual(entry.folder_id, self.folder.pk)
        self.assertEqual(list(entry.tags.all()), [self.tag])
        self.assertEqual(
            {field.field_id: field.encrypted_value for field in entry.fields.all()},
            {"password": sealed("Ag"), "totp": sealed("Aw")},
        )
        self.assertEqual(entry.metadata_sig, body["metadata_sig"])

    def test_the_answer_is_the_entry_as_a_read_returns_it(self):
        second = VaultTag.objects.create(
            vault=self.vault, encrypted_name=NAME, metadata_sig="AQ"
        )
        body = self.signed_entry(
            folder=self.folder,
            tags=[self.tag, second],
            fields={"password": sealed("Ag"), "totp": sealed("Aw")},
        )
        created = self._create(body).json()
        self.assertEqual(set(created), ENTRY_KEYS)
        self.assertEqual(created["vault"], str(self.vault.uuid))
        self.assertEqual(created["folder"], str(self.folder.uuid))
        self.assertEqual(
            created["tags"], sorted([str(self.tag.uuid), str(second.uuid)])
        )
        self.assertEqual(
            created["fields"], {"password": sealed("Ag"), "totp": sealed("Aw")}
        )
        self.assertIsNone(created["deleted_at"])
        self.assertTrue(created["created_at"].endswith("Z"), created["created_at"])
        self.assertTrue(created["updated_at"].endswith("Z"), created["updated_at"])
        self.assertEqual(created, self.client.get(f"{LIST_URL}/{body['uuid']}").json())

    def test_an_entry_signed_over_a_shorter_field_set_is_refused(self):
        body = self.signed_entry(
            fields={"password": sealed("Ag"), "totp": sealed("Aw")}
        )
        del body["fields"]["totp"]
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_a_replayed_field_ciphertext_is_refused(self):
        body = self.signed_entry(fields={"password": sealed("Ag")})
        body["fields"]["password"] = sealed("Bg")
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_an_entry_signed_over_a_different_tag_set_is_refused(self):
        body = self.signed_entry(tags=[self.tag])
        body["tags"] = []
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_an_entry_signed_over_another_folder_is_refused(self):
        body = self.signed_entry(folder=self.folder)
        body["folder"] = None
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_an_entry_signed_by_another_account_is_refused(self):
        body = self.signed_entry(signer=self.other_signer, identity=self.other_identity)
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_an_unsigned_entry_is_refused(self):
        body = self.signed_entry()
        body["metadata_sig"] = ""
        response = self._create(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_a_new_entry_takes_its_key_generation_from_the_vault(self):
        """key_version is inside the signature, so a column default would make
        a rotated vault's first entry claim a generation it was never
        encrypted under."""
        rotated = make_vault(self.user, key_version=3)
        body = self.signed_entry(vault=rotated, key_version=3)
        response = self._create(body)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(VaultEntry.objects.get(uuid=body["uuid"]).key_version, 3)

    def test_an_entry_signed_over_the_wrong_key_generation_is_refused(self):
        rotated = make_vault(self.user, key_version=3)
        body = self.signed_entry(vault=rotated, key_version=1)
        self.assertEqual(self._create(body).status_code, 400)
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_a_member_creates_an_entry_in_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        body = self.signed_entry(vault=self.other_vault)
        self.assertEqual(self._create(body).status_code, 201)
        self.assertEqual(
            VaultEntry.objects.get(uuid=body["uuid"]).vault_id, self.other_vault.pk
        )

    def test_an_account_without_an_active_identity_cannot_create_an_entry(self):
        body = self.signed_entry()
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._create(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertFalse(VaultEntry.objects.filter(uuid=body["uuid"]).exists())

    def test_the_answer_is_never_cached(self):
        response = self._create(self.signed_entry())
        self.assertIn("no-store", response["Cache-Control"])


class EntryReadTests(EntryApiCase):
    def test_an_entry_reads_with_its_fields_as_a_map(self):
        entry = self._created(
            tags=[self.tag], fields={"password": sealed("Ag"), "totp": sealed("Aw")}
        )
        response = self.client.get(f"{LIST_URL}/{entry.uuid}")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), ENTRY_KEYS)
        self.assertEqual(
            body["fields"], {"password": sealed("Ag"), "totp": sealed("Aw")}
        )
        self.assertEqual(body["tags"], [str(self.tag.uuid)])
        self.assertIn("no-store", response["Cache-Control"])

    def test_an_entry_without_a_field_reads_an_empty_map(self):
        body = self.client.get(f"{LIST_URL}/{self.entry.uuid}").json()
        self.assertEqual(body["fields"], {})
        self.assertEqual(body["tags"], [])
        self.assertIsNone(body["folder"])

    def test_a_trashed_entry_is_still_read(self):
        entry = self._trashed_entry()
        response = self.client.get(f"{LIST_URL}/{entry.uuid}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["deleted_at"].endswith("Z"))

    def test_reading_an_entry_of_another_vault_answers_like_a_missing_one(self):
        hidden = self.client.get(f"{LIST_URL}/{self.other_entry.uuid}")
        absent = self.client.get(f"{LIST_URL}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(list(hidden.json()), ["detail"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_malformed_entry_uuid_in_the_path_answers_404(self):
        response = self.client.get(f"{LIST_URL}/not-a-uuid")
        self.assertEqual(response.status_code, 404)

    def test_a_member_reads_an_entry_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        response = self.client.get(f"{LIST_URL}/{self.other_entry.uuid}")
        self.assertEqual(response.status_code, 200)

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self.client.get(f"{LIST_URL}/{self.entry.uuid}")
        self.assertIn(response.status_code, (302, 401, 403))


class EntryCreateAnswerTests(EntryApiCase):
    def test_an_entry_trashed_before_the_answer_is_still_answered(self):
        """It was created and the caller can read it: the trash it went to
        meanwhile is no reason to answer that it is not there."""
        create = entry_views.create_entry

        def create_then_trash(*args, **kwargs):
            entry = create(*args, **kwargs)
            VaultEntry.objects.filter(pk=entry.pk).update(deleted_at=timezone.now())
            return entry

        with mock.patch.object(entry_views, "create_entry", create_then_trash):
            response = self._create(self.signed_entry())

        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNotNone(response.json()["deleted_at"])


class EntryReplaceTests(EntryApiCase):
    """``PUT``: every signed attribute, whatever the entry held."""

    def _body(self, entry, **kwargs):
        """Every signed attribute, and the signature *entry* was read with."""
        body = self.signed_entry(entry_uuid=entry.uuid, **kwargs)
        del body["uuid"]
        del body["vault"]
        body["expected_sig"] = entry.metadata_sig
        return body

    def test_a_put_replaces_the_field_set(self):
        entry = self._created(fields={"password": sealed("Ag"), "totp": sealed("Aw")})
        body = self._body(entry, fields={"password": sealed("Bg")})
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fields"], {"password": sealed("Bg")})
        self.assertEqual(
            dict(entry.fields.values_list("field_id", "encrypted_value")),
            {"password": sealed("Bg")},
        )

    def test_a_put_replaces_everything_it_does_not_repeat(self):
        entry = self._created(
            folder=self.folder,
            tags=[self.tag],
            is_favorite=True,
            encrypted_notes=sealed("notes"),
            fields={"password": sealed("Ag"), "totp": sealed("Aw")},
        )
        body = self._body(entry, encrypted_name=sealed("BAUG"), fields={})
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 200)
        entry.refresh_from_db()
        self.assertIsNone(entry.folder_id)
        self.assertEqual(entry.tags.count(), 0)
        self.assertFalse(entry.is_favorite)
        self.assertEqual(entry.encrypted_notes, "")
        self.assertEqual(entry.fields.count(), 0)
        self.assertEqual(entry.encrypted_name, sealed("BAUG"))
        self.assertEqual(entry.metadata_sig, body["metadata_sig"])

    def test_a_put_missing_a_signed_attribute_is_refused_under_its_name(self):
        entry = self._created()
        before = snapshot(entry.uuid)
        for name in (
            "type",
            "is_favorite",
            "encrypted_name",
            "encrypted_notes",
            "fields",
            "metadata_sig",
            "expected_sig",
        ):
            with self.subTest(name=name):
                body = self._body(entry, encrypted_name=sealed("BAUG"))
                del body[name]
                response = self._put(entry.uuid, body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), [name])
        self.assertEqual(snapshot(entry.uuid), before)

    def test_the_uuid_and_the_vault_of_a_body_are_not_read(self):
        entry = self._created()
        body = self._body(entry, is_favorite=True)
        body["uuid"] = str(self.other_entry.uuid)
        body["vault"] = str(self.other_vault.uuid)
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["uuid"], str(entry.uuid))
        self.assertEqual(response.json()["vault"], str(self.vault.uuid))
        self.other_entry.refresh_from_db()
        self.assertEqual(self.other_entry.encrypted_name, self.other_entry_name)

    def test_a_put_signed_for_another_entry_is_refused(self):
        before = snapshot(self.entry.uuid)
        body = self.signed_entry() | {"expected_sig": self.entry.metadata_sig}
        response = self._put(self.entry.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(snapshot(self.entry.uuid), before)

    def test_a_put_signed_into_another_vault_is_refused(self):
        entry = self._created()
        before = snapshot(entry.uuid)
        mine = make_vault(self.user)
        body = self._body(entry, vault=mine, is_favorite=True)
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(snapshot(entry.uuid), before)

    def test_updating_an_entry_the_caller_cannot_reach_answers_404(self):
        """Hole 4 - writing to an entry with no right to it."""
        before = snapshot(self.other_entry.uuid)
        body = self._body(self.other_entry)
        hidden = self._put(self.other_entry.uuid, body)
        absent = self._put(uuid.uuid4(), body)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(snapshot(self.other_entry.uuid), before)

    def test_a_folder_from_another_vault_is_refused_on_a_replacement(self):
        entry = self._created()
        before = snapshot(entry.uuid)
        body = self._body(entry, folder=self.other_vault_folder)
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["folder"])
        self.assertEqual(snapshot(entry.uuid), before)

    def test_a_tag_from_another_vault_is_refused_on_a_replacement(self):
        entry = self._created()
        before = snapshot(entry.uuid)
        body = self._body(entry, tags=[self.other_vault_tag])
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["tags"])
        self.assertEqual(snapshot(entry.uuid), before)
        self.assertEqual(self.other_vault_tag.entries.count(), 0)

    def test_unfavoriting_an_active_entry_is_accepted(self):
        entry = self._created(is_favorite=True)
        body = self._body(entry, is_favorite=False)
        self.assertEqual(self._put(entry.uuid, body).status_code, 200)
        self.assertFalse(VaultEntry.objects.get(uuid=entry.uuid).is_favorite)

    def test_moving_and_retagging_an_active_entry_is_accepted(self):
        entry = self._created()
        body = self._body(entry, folder=self.folder, tags=[self.tag])
        self.assertEqual(self._put(entry.uuid, body).status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.folder_id, self.folder.uuid)
        self.assertEqual([tag.uuid for tag in entry.tags.all()], [self.tag.uuid])

    def test_a_member_replaces_an_entry_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        body = self._body(self.other_entry, vault=self.other_vault, is_favorite=True)
        self.assertEqual(self._put(self.other_entry.uuid, body).status_code, 200)
        self.other_entry.refresh_from_db()
        self.assertTrue(self.other_entry.is_favorite)

    # --- the trash --------------------------------------------------------

    def test_moving_a_trashed_entry_answers_409(self):
        entry = self._trashed_entry()
        body = self._body(entry, folder=self.folder)
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        entry.refresh_from_db()
        self.assertIsNone(entry.folder_id)

    def test_retagging_a_trashed_entry_answers_409(self):
        entry = self._trashed_entry()
        body = self._body(entry, tags=[self.tag])
        self.assertEqual(self._put(entry.uuid, body).status_code, 409)
        self.assertEqual(entry.tags.count(), 0)

    def test_editing_a_trashed_entry_answers_409(self):
        entry = self._trashed_entry()
        body = self._body(entry, encrypted_name=sealed("BAUG"))
        self.assertEqual(self._put(entry.uuid, body).status_code, 409)
        entry.refresh_from_db()
        self.assertEqual(entry.encrypted_name, NAME)

    def test_favoriting_a_trashed_entry_answers_409(self):
        entry = self._trashed_entry()
        body = self._body(entry, is_favorite=True)
        self.assertEqual(self._put(entry.uuid, body).status_code, 409)
        entry.refresh_from_db()
        self.assertFalse(entry.is_favorite)

    def test_a_put_that_changes_nothing_is_accepted_on_a_trashed_entry(self):
        entry = self._trashed_entry()
        response = self._put(entry.uuid, self._body(entry))
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(VaultEntry.objects.get(pk=entry.pk).deleted_at)

    # --- the entry the client read -----------------------------------------

    def test_a_put_made_before_another_write_is_409(self):
        """A replacement names every attribute, so its signature verifies
        over whatever the entry holds: only the signature it read says the
        entry moved since."""
        entry = self._created(tags=[self.tag], fields={"password": sealed("Ag")})
        stale = self._body(entry, encrypted_name=sealed("BAUG"), fields={})
        first = self._body(entry, encrypted_name=sealed("first"), tags=[self.tag])
        self.assertEqual(self._put(entry.uuid, first).status_code, 200)
        landed = snapshot(entry.uuid)

        response = self._put(entry.uuid, stale)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(entry.uuid), landed)
        self.assertEqual(landed["columns"]["encrypted_name"], sealed("first"))

    def test_a_put_without_the_signature_it_read_is_refused(self):
        entry = self._created()
        before = snapshot(entry.uuid)
        body = self._body(entry, encrypted_name=sealed("BAUG"))
        del body["expected_sig"]
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"expected_sig": ["This field is required."]})
        self.assertEqual(snapshot(entry.uuid), before)

    def test_an_entry_that_moved_is_409_before_the_signature_is_judged(self):
        entry = self._created()
        body = self._body(entry, encrypted_name=sealed("BAUG"))
        body["metadata_sig"] = "AXNpZ25hdHVyZQ"
        VaultEntry.objects.filter(pk=entry.pk).update(metadata_sig="TU9WRUQ")
        landed = snapshot(entry.uuid)
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(entry.uuid), landed)

    # --- races ------------------------------------------------------------

    def _while_the_signature_is_checked(self, concurrent_write):
        """Someone else writes once the entry was compared with what the
        caller read, before the transaction that stores it opens: a write
        made inside it would be undone with it."""
        expect = entry_service.expect_signature

        def expect_then_write(*args, **kwargs):
            expect(*args, **kwargs)
            concurrent_write()

        return mock.patch.object(entry_service, "expect_signature", expect_then_write)

    def test_an_edit_keeps_a_trash_landed_while_it_ran(self):
        """The trash stamp is outside the signature, so an edit has no business
        writing it - least of all the value it read before someone trashed the
        entry from another device."""
        entry = self._created()
        body = self._body(entry, encrypted_name=sealed("BAUG"))
        trashed_at = timezone.now()

        def trash_elsewhere():
            VaultEntry.objects.filter(uuid=entry.uuid).update(deleted_at=trashed_at)

        with self._while_the_signature_is_checked(trash_elsewhere):
            self.assertEqual(self._put(entry.uuid, body).status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.encrypted_name, sealed("BAUG"))
        self.assertEqual(entry.deleted_at, trashed_at)

    def test_an_edit_of_an_entry_purged_while_it_ran_answers_like_a_missing_one(
        self,
    ):
        entry = self._created()
        body = self._body(entry, encrypted_name=sealed("BAUG"))

        def purge_elsewhere():
            VaultEntry.objects.filter(uuid=entry.uuid).delete()

        with self._while_the_signature_is_checked(purge_elsewhere):
            response = self._put(entry.uuid, body)
        missing = self._put(uuid.uuid4(), body)
        self.assertFalse(VaultEntry.objects.filter(uuid=entry.uuid).exists())
        self.assertFalse(EntryField.objects.filter(entry_id=entry.uuid).exists())
        self.assertEqual(
            (response.status_code, response.content),
            (missing.status_code, missing.content),
        )

    def test_a_write_landing_while_this_one_is_checked_is_409(self):
        """The check and the write are two steps: the write only lands on the
        signature that was read, and neither a tag nor a field moves."""
        entry = self._created(tags=[self.tag], fields={"password": sealed("Ag")})
        body = self._body(entry, encrypted_name=sealed("BAUG"), fields={})

        def write_elsewhere():
            VaultEntry.objects.filter(uuid=entry.uuid).update(
                metadata_sig="UkFDRUQ", encrypted_notes=sealed("raced")
            )

        with self._while_the_signature_is_checked(write_elsewhere):
            response = self._put(entry.uuid, body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        entry.refresh_from_db()
        self.assertEqual(entry.metadata_sig, "UkFDRUQ")
        self.assertEqual(entry.encrypted_notes, sealed("raced"))
        self.assertEqual(entry.encrypted_name, NAME)
        self.assertEqual(list(entry.tags.all()), [self.tag])
        self.assertEqual(
            dict(entry.fields.values_list("field_id", "encrypted_value")),
            {"password": sealed("Ag")},
        )

    def test_a_replacement_holds_what_its_vault_contains(self):
        entry = self._created()
        body = self._body(entry, folder=self.folder)
        with mock.patch.object(entry_service, "lock_contents") as lock:
            self.assertEqual(self._put(entry.uuid, body).status_code, 200)
        held = [set(call.args[0]) for call in lock.call_args_list]
        self.assertEqual(held, [{self.vault.pk}])

    def test_a_folder_deleted_while_the_write_waited_for_its_vault_is_refused(self):
        """The folder is looked up once the vault is held: one found before
        the wait may be gone by the time the entry is filed in it."""
        entry = self._created()
        before = snapshot(entry.uuid)
        body = self._body(entry, folder=self.folder)

        def hold(vault_ids):
            VaultFolder.objects.filter(pk=self.folder.pk).delete()

        with mock.patch.object(entry_service, "lock_contents", hold):
            response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["folder"])
        self.assertEqual(snapshot(entry.uuid), before)

    def test_an_entry_re_signed_while_the_write_waited_for_its_vault_is_409(self):
        """A folder deleted meanwhile took the entry out of it and re-signed
        it: the entry changed, which the caller mends by reading it again,
        where a 400 on the folder would blame a value they never chose."""
        entry = self._created(folder=self.folder)
        body = self._body(entry, folder=self.folder, encrypted_name=sealed("BAUG"))

        def hold(vault_ids):
            VaultEntry.objects.filter(pk=entry.pk).update(
                folder=None, metadata_sig="UkVTSUdORUQ"
            )
            VaultFolder.objects.filter(pk=self.folder.pk).delete()

        with mock.patch.object(entry_service, "lock_contents", hold):
            response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])

    def test_a_folder_or_a_tag_deleted_while_it_is_written_is_409(self):
        """A foreign key checked when the transaction ends: the write is
        refused there, and answered like any entry that changed meanwhile."""
        entry = self._created()
        before = snapshot(entry.uuid)
        body = self._body(entry, folder=self.folder, tags=[self.tag])
        with mock.patch.object(
            entry_service, "write_entry", side_effect=IntegrityError
        ) as write:
            response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        write.assert_called_once()
        self.assertEqual(snapshot(entry.uuid), before)

    def test_a_write_the_database_refuses_halfway_leaves_the_entry_as_it_was(self):
        """The row and the tags are written, then the fields are refused:
        one signature covers all three, so none of them may stay."""
        entry = self._created()
        before = snapshot(entry.uuid)
        body = self._body(
            entry,
            folder=self.folder,
            tags=[self.tag],
            encrypted_name=sealed("BAUG"),
            fields={"password": sealed("Bg")},
        )
        with mock.patch.object(
            EntryField.objects, "bulk_create", side_effect=IntegrityError
        ) as fields:
            response = self._put(entry.uuid, body)
        fields.assert_called_once()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(snapshot(entry.uuid), before)

    def test_an_entry_destroyed_once_it_was_written_answers_404(self):
        """The answer reads the entry again: gone by then, it is an entry
        that is not there."""
        entry = self._created()
        body = self._body(entry, encrypted_name=sealed("BAUG"))
        update = entry_views.update_entry

        def update_then_destroy(*args, **kwargs):
            update(*args, **kwargs)
            VaultEntry.objects.filter(pk=entry.pk).delete()

        with mock.patch.object(entry_views, "update_entry", update_then_destroy):
            response = self._put(entry.uuid, body)
        missing = self._put(uuid.uuid4(), body)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            (response.status_code, response.content),
            (missing.status_code, missing.content),
        )

    def test_required_actions_compare_tags_as_a_set(self):
        second = VaultTag.objects.create(
            vault=self.vault, encrypted_name=sealed("AQID"), metadata_sig="AQ"
        )
        created = self._created(tags=[self.tag, second])
        entry = entry_queryset().get(uuid=created.uuid)
        data = {
            "type": entry.type,
            "folder": None,
            "tags": [second.uuid, self.tag.uuid],
            "is_favorite": False,
            "encrypted_name": entry.encrypted_name,
            "encrypted_notes": entry.encrypted_notes,
            "fields": {"password": sealed("Ag")},
        }
        self.assertEqual(required_entry_actions(entry, data), [])

    def test_a_move_reads_the_entry_vault_in_the_entry_query(self):
        entry = self._created()
        body = self._body(entry, folder=self.folder)
        # Warms whatever the first request caches, and files the entry: the
        # request measured below must have a folder to take it out of.
        self.assertEqual(self._put(entry.uuid, body).status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.folder_id, self.folder.pk)
        body = self._body(entry, folder=None)
        with CaptureQueriesContext(connection) as captured:
            response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(captured.captured_queries), QUERIES_FOR_A_MOVE)

    def test_an_account_no_longer_active_cannot_replace_an_entry(self):
        entry = self._created()
        before = snapshot(entry.uuid)
        body = self._body(entry, encrypted_name=sealed("BAUG"))
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._put(entry.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(entry.uuid), before)


class EntryChangeTests(EntryApiCase):
    """``PATCH``: the attributes that change, laid over what is stored."""

    def setUp(self):
        super().setUp()
        self.second_tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name=sealed("AQID"), metadata_sig="AQ"
        )
        self.full = self._created(
            folder=self.folder,
            tags=[self.tag],
            encrypted_notes=sealed("notes"),
            fields={"password": sealed("Ag"), "totp": sealed("Aw")},
        )

    def test_one_field_leaves_everything_else_alone(self):
        before = snapshot(self.full.uuid)
        body = self.signed_change(self.full, is_favorite=True)
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 200)
        after = snapshot(self.full.uuid)
        changed = {
            name
            for name in before["columns"]
            if before["columns"][name] != after["columns"][name]
        }
        self.assertEqual(changed, {"is_favorite", "metadata_sig", "updated_at"})
        self.assertEqual(after["tags"], before["tags"])
        self.assertEqual(after["fields"], before["fields"])
        self.assertEqual(after["columns"]["metadata_sig"], body["metadata_sig"])
        self.assertVerifies(self.full.uuid)

    def test_the_answer_is_the_whole_entry(self):
        body = self.signed_change(self.full, is_favorite=True)
        answered = self._patch(self.full.uuid, body).json()
        self.assertEqual(set(answered), ENTRY_KEYS)
        self.assertTrue(answered["is_favorite"])
        self.assertEqual(answered["tags"], [str(self.tag.uuid)])
        self.assertEqual(answered["folder"], str(self.folder.uuid))
        self.assertEqual(
            answered["fields"], {"password": sealed("Ag"), "totp": sealed("Aw")}
        )
        self.assertEqual(answered["metadata_sig"], body["metadata_sig"])
        self.assertEqual(
            answered, self.client.get(f"{LIST_URL}/{self.full.uuid}").json()
        )

    def test_every_attribute_can_change_alone(self):
        for changes in (
            {"encrypted_name": sealed("BAUG")},
            {"encrypted_notes": sealed("other")},
            {"encrypted_notes": ""},
            {"is_favorite": True},
            {"folder": None},
            {"tags": []},
            {"fields": {"password": sealed("Bg")}},
            {"type": EntryType.LOGIN},
        ):
            with self.subTest(changes=list(changes)):
                entry = VaultEntry.objects.get(pk=self.full.pk)
                response = self._patch(entry.uuid, self.signed_change(entry, **changes))
                self.assertEqual(response.status_code, 200, response.content)
                [(name, value)] = changes.items()
                self.assertEqual(response.json()[name], value)
                self.assertVerifies(entry.uuid)

    def test_tags_replace_the_whole_set(self):
        body = self.signed_change(self.full, tags=[self.second_tag.uuid])
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["tags"], [str(self.second_tag.uuid)])
        self.assertEqual(list(self.full.tags.all()), [self.second_tag])
        self.assertEqual(self.full.fields.count(), 2)

    def test_fields_replace_the_whole_set(self):
        """Not merged: a field the body leaves out is a field removed."""
        body = self.signed_change(self.full, fields={"username": sealed("Cg")})
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fields"], {"username": sealed("Cg")})
        self.assertEqual(
            dict(self.full.fields.values_list("field_id", "encrypted_value")),
            {"username": sealed("Cg")},
        )
        self.assertEqual(list(self.full.tags.all()), [self.tag])

    def test_an_entry_moves_to_another_folder_and_to_the_root(self):
        elsewhere = VaultFolder.objects.create(
            vault=self.vault, encrypted_name=NAME, metadata_sig="AQ"
        )
        body = self.signed_change(self.full, folder=elsewhere.uuid)
        self.assertEqual(self._patch(self.full.uuid, body).status_code, 200)
        self.full.refresh_from_db()
        self.assertEqual(self.full.folder_id, elsewhere.pk)

        body = self.signed_change(self.full, folder=None)
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["folder"])
        self.full.refresh_from_db()
        self.assertIsNone(self.full.folder_id)
        self.assertEqual(list(self.full.tags.all()), [self.tag])

    def test_a_patch_without_a_signature_is_refused(self):
        before = snapshot(self.full.uuid)
        body = self.signed_change(self.full, is_favorite=True)
        del body["metadata_sig"]
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_patch_without_the_signature_it_read_is_refused(self):
        before = snapshot(self.full.uuid)
        body = self.signed_change(self.full, is_favorite=True)
        del body["expected_sig"]
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"expected_sig": ["This field is required."]})
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_patch_with_neither_signature_names_both(self):
        before = snapshot(self.full.uuid)
        response = self._patch(self.full.uuid, {"is_favorite": True})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {"expected_sig", "metadata_sig"})
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_malformed_expected_signature_is_refused_under_its_name(self):
        before = snapshot(self.full.uuid)
        for value in ("", "not base64url!", None):
            with self.subTest(value=value):
                body = self.signed_change(self.full, is_favorite=True)
                body["expected_sig"] = value
                response = self._patch(self.full.uuid, body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["expected_sig"])
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_signature_over_another_value_is_refused(self):
        before = snapshot(self.full.uuid)
        for tamper in (
            {"encrypted_name": sealed("tampered")},
            {"folder": None},
            {"tags": []},
            {"fields": {"password": sealed("Bg"), "totp": sealed("Aw")}},
            {"is_favorite": True},
        ):
            with self.subTest(tamper=list(tamper)):
                body = self.signed_change(self.full, encrypted_notes=sealed("x"))
                response = self._patch(self.full.uuid, body | tamper)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_signature_by_another_account_is_refused(self):
        before = snapshot(self.full.uuid)
        body = self.signed_change(
            self.full,
            signer=self.other_signer,
            identity=self.other_identity,
            is_favorite=True,
        )
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_patch_made_before_another_write_is_409(self):
        """A stale tab sends the signature it read: the entry no longer
        carries it, whatever the other write changed."""
        stale = self.signed_change(self.full, is_favorite=True)
        first = self.signed_change(
            self.full, tags=[self.second_tag.uuid], encrypted_name=sealed("BAUG")
        )
        self.assertEqual(self._patch(self.full.uuid, first).status_code, 200)
        landed = snapshot(self.full.uuid)

        response = self._patch(self.full.uuid, stale)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(self.full.uuid), landed)

    def test_two_tabs_changing_the_same_attribute_keep_the_first_write(self):
        """The second body, laid over the entry as it is now, gives the very
        record its tab signed: only the signature it read says the entry
        moved. Each attribute in turn, the two sets included."""
        elsewhere = VaultFolder.objects.create(
            vault=self.vault, encrypted_name=NAME, metadata_sig="AQ"
        )
        for first, second in (
            ({"encrypted_name": sealed("BAUG")}, {"encrypted_name": sealed("BAUH")}),
            ({"encrypted_notes": sealed("one")}, {"encrypted_notes": ""}),
            ({"folder": elsewhere.uuid}, {"folder": None}),
            ({"tags": [self.second_tag.uuid]}, {"tags": []}),
            (
                {"fields": {"password": sealed("Bg")}},
                {"fields": {"password": sealed("Cg")}},
            ),
        ):
            with self.subTest(attribute=list(first)):
                read = VaultEntry.objects.get(pk=self.full.pk)
                stale = self.signed_change(read, **second)
                landing = self.signed_change(read, **first)
                self.assertEqual(self._patch(read.uuid, landing).status_code, 200)
                landed = snapshot(read.uuid)

                response = self._patch(read.uuid, stale)

                self.assertEqual(response.status_code, 409)
                self.assertEqual(list(response.json()), ["detail"])
                self.assertEqual(snapshot(read.uuid), landed)
                self.assertVerifies(read.uuid)

    def test_the_current_signature_does_not_carry_a_stale_one_in(self):
        """Naming the signature the entry carries now is half of it: the new
        one still has to cover the entry as it will be stored."""
        stale = self.signed_change(self.full, is_favorite=True)
        first = self.signed_change(
            self.full, tags=[self.second_tag.uuid], encrypted_name=sealed("BAUG")
        )
        self.assertEqual(self._patch(self.full.uuid, first).status_code, 200)
        landed = snapshot(self.full.uuid)

        stale["expected_sig"] = landed["columns"]["metadata_sig"]
        response = self._patch(self.full.uuid, stale)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(snapshot(self.full.uuid), landed)

    def test_an_entry_that_moved_is_409_before_the_signature_is_judged(self):
        body = self.signed_change(self.full, is_favorite=True)
        body["metadata_sig"] = "AXNpZ25hdHVyZQ"
        VaultEntry.objects.filter(pk=self.full.pk).update(metadata_sig="TU9WRUQ")
        landed = snapshot(self.full.uuid)
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(self.full.uuid), landed)

    def test_a_write_landing_while_this_one_is_checked_is_409(self):
        before = snapshot(self.full.uuid)
        body = self.signed_change(self.full, tags=[], fields={}, is_favorite=True)
        expect = entry_service.expect_signature

        def expect_then_race(*args, **kwargs):
            expect(*args, **kwargs)
            VaultEntry.objects.filter(pk=self.full.pk).update(metadata_sig="UkFDRUQ")

        with mock.patch.object(entry_service, "expect_signature", expect_then_race):
            response = self._patch(self.full.uuid, body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        after = snapshot(self.full.uuid)
        self.assertEqual(after["columns"]["metadata_sig"], "UkFDRUQ")
        self.assertFalse(after["columns"]["is_favorite"])
        self.assertEqual(after["tags"], before["tags"])
        self.assertEqual(after["fields"], before["fields"])

    def test_an_entry_out_of_reach_answers_like_one_that_does_not_exist(self):
        before = snapshot(self.other_entry.uuid)
        body = self.signed_change(self.other_entry, is_favorite=True)
        hidden = self._patch(self.other_entry.uuid, body)
        absent = self._patch(uuid.uuid4(), body)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(snapshot(self.other_entry.uuid), before)

    def test_a_folder_from_another_vault_is_refused_like_an_unknown_one(self):
        before = snapshot(self.full.uuid)
        hidden = self._patch(
            self.full.uuid,
            self.signed_change(self.full, folder=self.other_vault_folder.uuid),
        )
        absent = self._patch(
            self.full.uuid, self.signed_change(self.full, folder=uuid.uuid4())
        )
        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(list(hidden.json()), ["folder"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_tag_from_another_vault_is_refused_like_an_unknown_one(self):
        before = snapshot(self.full.uuid)
        hidden = self._patch(
            self.full.uuid,
            self.signed_change(
                self.full, tags=[self.tag.uuid, self.other_vault_tag.uuid]
            ),
        )
        absent = self._patch(
            self.full.uuid,
            self.signed_change(self.full, tags=[self.tag.uuid, uuid.uuid4()]),
        )
        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(list(hidden.json()), ["tags"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(snapshot(self.full.uuid), before)
        self.assertEqual(self.other_vault_tag.entries.count(), 0)

    def test_a_field_outside_the_catalogue_is_refused_on_a_change(self):
        before = snapshot(self.full.uuid)
        body = self.signed_change(self.full, fields={"pin": sealed("Ag")})
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["fields"])
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_change_on_a_trashed_entry_answers_409(self):
        self._trash(self.full.uuid)
        before = snapshot(self.full.uuid)
        for changes in (
            {"is_favorite": True},
            {"folder": None},
            {"tags": []},
            {"encrypted_name": sealed("BAUG")},
            {"fields": {}},
        ):
            with self.subTest(changes=list(changes)):
                response = self._patch(
                    self.full.uuid, self.signed_change(self.full, **changes)
                )
                self.assertEqual(response.status_code, 409)
                self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_a_patch_that_changes_nothing_is_accepted_on_a_trashed_entry(self):
        self._trash(self.full.uuid)
        response = self._patch(self.full.uuid, self.signed_change(self.full))
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(VaultEntry.objects.get(pk=self.full.pk).deleted_at)

    def test_a_member_changes_an_entry_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        body = self.signed_change(self.other_entry, is_favorite=True)
        self.assertEqual(self._patch(self.other_entry.uuid, body).status_code, 200)
        self.other_entry.refresh_from_db()
        self.assertTrue(self.other_entry.is_favorite)

    def test_an_account_no_longer_active_cannot_change_an_entry(self):
        before = snapshot(self.full.uuid)
        body = self.signed_change(self.full, is_favorite=True)
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._patch(self.full.uuid, body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(snapshot(self.full.uuid), before)

    def test_the_answer_is_never_cached(self):
        response = self._patch(
            self.full.uuid, self.signed_change(self.full, is_favorite=True)
        )
        self.assertIn("no-store", response["Cache-Control"])


class EntryTrashTests(EntryApiCase):
    """``DELETE /entries/{uuid}`` and ``POST /entries/{uuid}/restore``."""

    def _while_the_registry_answers(self, concurrent_write):
        """Run *concurrent_write* once the view has read the entry and asked
        the registry, before it writes anything."""
        offers = view_context.offers

        def offers_then_write(*args, **kwargs):
            offered = offers(*args, **kwargs)
            concurrent_write()
            return offered

        return mock.patch.object(view_context, "offers", offers_then_write)

    def test_deleting_an_entry_is_soft_and_leaves_the_signature_alone(self):
        entry = self._created()
        response = self.client.delete(f"{LIST_URL}/{entry.uuid}")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertIn("no-store", response["Cache-Control"])
        stored = VaultEntry.objects.get(uuid=entry.uuid)
        self.assertIsNotNone(stored.deleted_at)
        self.assertEqual(stored.metadata_sig, entry.metadata_sig)
        self.assertEqual(stored.fields.count(), 1)

    def test_trashing_a_trashed_entry_is_refused_and_keeps_the_first_stamp(self):
        entry = self._trashed_entry()
        first_stamp = entry.deleted_at
        response = self.client.delete(f"{LIST_URL}/{entry.uuid}")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(
            VaultEntry.objects.get(uuid=entry.uuid).deleted_at, first_stamp
        )

    def test_a_trash_landed_after_the_check_keeps_its_stamp(self):
        entry = self._created()
        first_stamp = timezone.now() - timedelta(minutes=5)

        def trash_elsewhere():
            VaultEntry.objects.filter(uuid=entry.uuid).update(deleted_at=first_stamp)

        with self._while_the_registry_answers(trash_elsewhere):
            response = self.client.delete(f"{LIST_URL}/{entry.uuid}")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            VaultEntry.objects.get(uuid=entry.uuid).deleted_at, first_stamp
        )

    def test_a_trash_landed_after_the_check_answers_like_one_landed_before(self):
        raced = self._created()
        already = self._trashed_entry()

        def trash_elsewhere():
            VaultEntry.objects.filter(uuid=raced.uuid).update(deleted_at=timezone.now())

        with self._while_the_registry_answers(trash_elsewhere):
            late = self.client.delete(f"{LIST_URL}/{raced.uuid}")
        early = self.client.delete(f"{LIST_URL}/{already.uuid}")
        self.assertEqual(
            (late.status_code, late.content), (early.status_code, early.content)
        )

    def test_trashing_an_entry_purged_after_the_check_answers_like_a_missing_one(
        self,
    ):
        entry = self._created()

        def purge_elsewhere():
            VaultEntry.objects.filter(uuid=entry.uuid).delete()

        with self._while_the_registry_answers(purge_elsewhere):
            response = self.client.delete(f"{LIST_URL}/{entry.uuid}")
        missing = self.client.delete(f"{LIST_URL}/{uuid.uuid4()}")
        self.assertEqual(
            (response.status_code, response.content),
            (missing.status_code, missing.content),
        )

    def test_deleting_an_entry_of_another_vault_answers_like_a_missing_one(self):
        hidden = self.client.delete(f"{LIST_URL}/{self.other_entry.uuid}")
        absent = self.client.delete(f"{LIST_URL}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.other_entry.refresh_from_db()
        self.assertIsNone(self.other_entry.deleted_at)

    def test_a_trashed_entry_out_of_reach_answers_404_not_409(self):
        """409 is an answer only an existing entry can earn."""
        VaultEntry.objects.filter(pk=self.other_entry.pk).update(
            deleted_at=timezone.now()
        )
        hidden = self.client.delete(f"{LIST_URL}/{self.other_entry.uuid}")
        absent = self.client.delete(f"{LIST_URL}/{uuid.uuid4()}")
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_member_trashes_an_entry_of_a_shared_vault(self):
        make_key_wrap(self.other_vault, self.user)
        response = self.client.delete(f"{LIST_URL}/{self.other_entry.uuid}")
        self.assertEqual(response.status_code, 204)
        self.other_entry.refresh_from_db()
        self.assertIsNotNone(self.other_entry.deleted_at)

    # --- restore ----------------------------------------------------------

    def test_restoring_brings_an_entry_back_without_touching_its_signature(self):
        """deleted_at is outside the signed payload, so the round trip through
        the trash must leave metadata_sig exactly as the client wrote it."""
        entry = self._trashed_entry()
        response = self.client.post(f"{LIST_URL}/{entry.uuid}/restore")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), ENTRY_KEYS)
        self.assertIsNone(response.json()["deleted_at"])
        self.assertIn("no-store", response["Cache-Control"])
        stored = VaultEntry.objects.get(uuid=entry.uuid)
        self.assertIsNone(stored.deleted_at)
        self.assertEqual(stored.metadata_sig, entry.metadata_sig)

    def test_a_restored_entry_is_listed_again(self):
        entry = self._trashed_entry()
        self.client.post(f"{LIST_URL}/{entry.uuid}/restore")
        listed = self.client.get(f"{LIST_URL}?vault={self.vault.uuid}").json()
        self.assertIn(str(entry.uuid), [row["uuid"] for row in listed])

    def test_restoring_an_entry_that_was_never_trashed_is_harmless(self):
        """Idempotent on purpose: a client that retries a lost answer must not
        be told it did something wrong."""
        entry = self._created()
        before = snapshot(entry.uuid)
        response = self.client.post(f"{LIST_URL}/{entry.uuid}/restore")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(snapshot(entry.uuid), before)

    def test_restoring_an_entry_of_another_vault_answers_like_a_missing_one(self):
        VaultEntry.objects.filter(pk=self.other_entry.pk).update(
            deleted_at=timezone.now()
        )
        hidden = self.client.post(f"{LIST_URL}/{self.other_entry.uuid}/restore")
        absent = self.client.post(f"{LIST_URL}/{uuid.uuid4()}/restore")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.other_entry.refresh_from_db()
        self.assertIsNotNone(self.other_entry.deleted_at)

    def test_restoring_an_entry_purged_after_the_check_answers_like_a_missing_one(
        self,
    ):
        entry = self._trashed_entry()

        def purge_elsewhere():
            VaultEntry.objects.filter(uuid=entry.uuid).delete()

        with self._while_the_registry_answers(purge_elsewhere):
            response = self.client.post(f"{LIST_URL}/{entry.uuid}/restore")
        missing = self.client.post(f"{LIST_URL}/{uuid.uuid4()}/restore")
        self.assertEqual(
            (response.status_code, response.content),
            (missing.status_code, missing.content),
        )

    def test_restoring_an_entry_restored_after_the_check_is_harmless(self):
        entry = self._trashed_entry()

        def restore_elsewhere():
            VaultEntry.objects.filter(uuid=entry.uuid).update(deleted_at=None)

        with self._while_the_registry_answers(restore_elsewhere):
            response = self.client.post(f"{LIST_URL}/{entry.uuid}/restore")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["deleted_at"])
        self.assertIsNone(VaultEntry.objects.get(uuid=entry.uuid).deleted_at)

    def test_restoring_stays_open_to_a_member(self):
        """The other direction of the claim the batch's own tests make:
        destroying for good is owner-only, and a test that proved the refusal
        alone would also pass if the whole trash had been locked to owners."""
        make_key_wrap(self.other_vault, self.user)
        VaultEntry.objects.filter(pk=self.other_entry.pk).update(
            deleted_at=timezone.now()
        )

        response = self.client.post(f"{LIST_URL}/{self.other_entry.uuid}/restore")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(VaultEntry.objects.get(uuid=self.other_entry.uuid).deleted_at)

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        response = self.client.delete(f"{LIST_URL}/{self.entry.uuid}")
        self.assertIn(response.status_code, (302, 401, 403))
        self.entry.refresh_from_db()
        self.assertIsNone(self.entry.deleted_at)
