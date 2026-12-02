"""The entry write service.

The payload builder is the whole trust chain in one function: what the server
verifies has to be what the server stores, never what the request said it was
storing.
"""

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from workspace.vault.models import (
    EntryField,
    EntryType,
    VaultEntry,
    VaultFolder,
    VaultTag,
)
from workspace.vault.services.entries import (
    EntryWriteError,
    entry_queryset,
    entry_signature_payload,
    resolve_tags,
    stored_entry_data,
    write_entry,
)
from workspace.vault.services.records import RecordChanged
from workspace.vault.tests.factories import make_account, make_vault


class EntrySignaturePayloadTests(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.vault = make_vault(self.user)
        self.tag_a = VaultTag.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="AQ"
        )
        self.tag_b = VaultTag.objects.create(
            vault=self.vault, encrypted_name="Ag", metadata_sig="AQ"
        )

    def make_entry(self, **overrides):
        fields = {
            "vault": self.vault,
            "type": EntryType.LOGIN,
            "encrypted_name": "AQ",
            "metadata_sig": "AQ",
        }
        fields.update(overrides)
        return VaultEntry.objects.create(**fields)

    def test_the_columns_come_from_the_row(self):
        """The entry's own columns are read off the instance about to be
        saved, so a request that claimed otherwise cannot reach the payload."""
        entry = self.make_entry(encrypted_name="AQ", is_favorite=True)
        payload = entry_signature_payload(
            entry,
            signer_account_uuid=self.identity.uuid,
            tag_uuids=[],
            fields={},
        )
        self.assertEqual(payload["encrypted_name"], "AQ")
        self.assertEqual(payload["entry_uuid"], str(entry.uuid).lower())
        self.assertTrue(payload["is_favorite"])

    def test_the_tag_and_field_sets_come_from_the_arguments(self):
        """Deliberately the other way round, and worth stating: the caller
        passes the set it is *about to write*, which is not yet what the row
        holds. The stored rows below are the previous state, and they must not
        leak into the payload."""
        entry = self.make_entry()
        entry.tags.set([self.tag_a])
        EntryField.objects.create(entry=entry, field_id="totp", encrypted_value="Zz")

        payload = entry_signature_payload(
            entry,
            signer_account_uuid=self.identity.uuid,
            tag_uuids=[self.tag_b.uuid],
            fields={"password": "Ag", "username": "Aw"},
        )
        self.assertEqual(payload["tags"], [str(self.tag_b.uuid)])
        self.assertEqual(payload["fields"], [["password", "Ag"], ["username", "Aw"]])

    def test_the_payload_holds_no_timestamp(self):
        payload = entry_signature_payload(
            self.make_entry(),
            signer_account_uuid=self.identity.uuid,
            tag_uuids=[],
            fields={},
        )
        self.assertFalse([key for key in payload if key.endswith("_at")])


class ResolveTagsTests(TestCase):
    def setUp(self):
        self.user, _, self.identity = make_account("owner")
        self.vault = make_vault(self.user)
        self.tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="AQ"
        )
        self.other_user, _, _ = make_account("stranger")
        self.other_vault = make_vault(self.other_user)
        self.other_tag = VaultTag.objects.create(
            vault=self.other_vault, encrypted_name="AQ", metadata_sig="AQ"
        )

    def test_a_tag_of_the_vault_resolves(self):
        self.assertEqual(
            resolve_tags(self.user, self.vault, [self.tag.uuid]), [self.tag]
        )

    def test_a_tag_from_another_vault_is_refused(self):
        with self.assertRaises(EntryWriteError):
            resolve_tags(self.user, self.vault, [self.other_tag.uuid])

    def test_a_tag_that_does_not_exist_is_refused_the_same_way(self):
        with self.assertRaises(EntryWriteError):
            resolve_tags(
                self.user, self.vault, ["0192f3a4-9999-7d8e-9f01-23456789abcd"]
            )


class WriteEntryTests(TestCase):
    def setUp(self):
        self.user, _, self.identity = make_account("owner")
        self.vault = make_vault(self.user)

    def _entry(self):
        return VaultEntry(
            vault=self.vault,
            type=EntryType.LOGIN,
            encrypted_name="AQ",
            metadata_sig="AQ",
        )

    def test_the_field_set_is_replaced_wholesale(self):
        entry = write_entry(
            self._entry(), tags=[], fields={"password": "Ag", "totp": "Aw"}
        )
        write_entry(entry, tags=[], fields={"password": "Bg"}, read_signature="AQ")
        self.assertEqual(
            {field.field_id: field.encrypted_value for field in entry.fields.all()},
            {"password": "Bg"},
        )

    def test_an_existing_entry_is_written_only_where_its_signature_stands(self):
        """The signature sent was checked against the row as it was read: a
        write that landed since changed both, and nothing is stored over it."""
        entry = write_entry(self._entry(), tags=[], fields={"password": "Ag"})
        VaultEntry.objects.filter(pk=entry.pk).update(metadata_sig="Zz")
        entry.encrypted_name = "Bg"
        with self.assertRaises(RecordChanged):
            write_entry(entry, tags=[], fields={}, read_signature="AQ")
        stored = VaultEntry.objects.get(pk=entry.pk)
        self.assertEqual(stored.encrypted_name, "AQ")
        self.assertEqual(stored.metadata_sig, "Zz")
        self.assertEqual(
            dict(stored.fields.values_list("field_id", "encrypted_value")),
            {"password": "Ag"},
        )

    def test_a_new_entry_never_overwrites_the_row_holding_its_uuid(self):
        first = write_entry(self._entry(), tags=[], fields={"password": "Ag"})
        twin = self._entry()
        twin.uuid = first.uuid
        twin.encrypted_name = "Bg"
        with self.assertRaises(IntegrityError), transaction.atomic():
            write_entry(twin, tags=[], fields={})
        stored = VaultEntry.objects.get(pk=first.pk)
        self.assertEqual(stored.encrypted_name, "AQ")
        self.assertEqual(stored.fields.count(), 1)

    def test_a_write_leaves_the_trash_stamp_to_its_own_writers(self):
        entry = write_entry(self._entry(), tags=[], fields={})
        stamp = timezone.now()
        VaultEntry.objects.filter(pk=entry.pk).update(deleted_at=stamp)
        entry.encrypted_name = "Bg"
        write_entry(entry, tags=[], fields={}, read_signature="AQ")
        stored = VaultEntry.objects.get(pk=entry.pk)
        self.assertEqual(stored.encrypted_name, "Bg")
        self.assertEqual(stored.deleted_at, stamp)


class StoredEntryDataTests(TestCase):
    def test_reads_every_signed_attribute_in_the_words_of_a_write(self):
        user, _, _ = make_account("owner")
        vault = make_vault(user)
        folder = VaultFolder.objects.create(
            vault=vault, encrypted_name="AQ", metadata_sig="AQ"
        )
        tag = VaultTag.objects.create(
            vault=vault, encrypted_name="AQ", metadata_sig="AQ"
        )
        entry = VaultEntry.objects.create(
            vault=vault,
            type=EntryType.LOGIN,
            folder=folder,
            is_favorite=True,
            encrypted_name="AQ",
            encrypted_notes="Ag",
            metadata_sig="AQ",
        )
        entry.tags.add(tag)
        EntryField.objects.create(
            entry=entry, field_id="password", encrypted_value="Aw"
        )
        self.assertEqual(
            stored_entry_data(entry_queryset().get(pk=entry.pk)),
            {
                "type": "login",
                "folder": folder.uuid,
                "tags": [tag.uuid],
                "is_favorite": True,
                "encrypted_name": "AQ",
                "encrypted_notes": "Ag",
                "fields": {"password": "Aw"},
            },
        )
