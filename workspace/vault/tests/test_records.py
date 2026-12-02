"""Storing a signed record: only what was verified, only where it was read."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from workspace.vault.models import Vault, VaultFolder, VaultTag
from workspace.vault.services.records import (
    RecordChanged,
    SignatureRefused,
    UuidTaken,
    expect_signature,
    minting,
    store_signed,
    verify_signature,
)
from workspace.vault.tests.factories import make_account, make_vault, sign


class VerifySignatureTests(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.payload = {"v": 1, "type": "x", "name": "AQ"}

    def test_the_accounts_own_signature_over_the_payload_passes(self):
        verify_signature(self.payload, self.identity, sign(self.signer, self.payload))

    def test_a_signature_over_other_values_is_refused(self):
        signature = sign(self.signer, {**self.payload, "name": "Ag"})
        with self.assertRaises(SignatureRefused):
            verify_signature(self.payload, self.identity, signature)

    def test_a_signature_by_another_account_is_refused(self):
        signer = make_account("stranger")[1]
        with self.assertRaises(SignatureRefused):
            verify_signature(self.payload, self.identity, sign(signer, self.payload))

    def test_text_that_is_no_signature_is_refused_the_same_way(self):
        for signature in ("", "AQ", "not base64url!"):
            with self.subTest(signature=signature):
                with self.assertRaises(SignatureRefused):
                    verify_signature(self.payload, self.identity, signature)


class ExpectSignatureTests(TestCase):
    def setUp(self):
        self.user = make_account("owner")[0]
        self.vault = make_vault(self.user, metadata_sig="READ")

    def test_a_row_carrying_the_signature_it_was_read_with_passes(self):
        expect_signature(self.vault, "READ")

    def test_a_row_that_carries_another_signature_has_changed(self):
        for expected in ("MOVED", "read", "READ ", ""):
            with self.subTest(expected=expected):
                with self.assertRaises(RecordChanged):
                    expect_signature(self.vault, expected)

    def test_it_judges_the_row_it_is_handed_and_writes_nothing(self):
        """The comparison that counts is the one the write makes in the
        database: this one only spares a signature check on a row already
        known to have moved."""
        Vault.objects.filter(pk=self.vault.pk).update(metadata_sig="MOVED")
        expect_signature(self.vault, "READ")
        self.assertEqual(Vault.objects.get(pk=self.vault.pk).metadata_sig, "MOVED")


class StoreSignedTests(TestCase):
    def setUp(self):
        self.user = make_account("owner")[0]
        self.vault = make_vault(self.user, metadata_sig="READ")

    def _stored(self):
        return Vault.objects.filter(pk=self.vault.pk).values().get()

    def test_writes_the_columns_named_and_no_other(self):
        """The instance carries every column it was loaded with: writing
        them all would undo whatever another writer changed meanwhile."""
        Vault.objects.filter(pk=self.vault.pk).update(color="accent")
        self.vault.icon = "key"
        self.vault.metadata_sig = "NEW"
        store_signed(self.vault, ("icon", "metadata_sig"), read_signature="READ")
        stored = self._stored()
        self.assertEqual(stored["icon"], "key")
        self.assertEqual(stored["metadata_sig"], "NEW")
        self.assertEqual(stored["color"], "accent")

    def test_refuses_a_row_whose_signature_moved_since_it_was_read(self):
        Vault.objects.filter(pk=self.vault.pk).update(metadata_sig="MOVED")
        before = self._stored()
        self.vault.icon = "key"
        self.vault.metadata_sig = "NEW"
        with self.assertRaises(RecordChanged):
            store_signed(self.vault, ("icon", "metadata_sig"), read_signature="READ")
        self.assertEqual(self._stored(), before)

    def test_refuses_a_row_deleted_since_it_was_read(self):
        Vault.objects.filter(pk=self.vault.pk).delete()
        self.vault.metadata_sig = "NEW"
        with self.assertRaises(RecordChanged):
            store_signed(self.vault, ("metadata_sig",), read_signature="READ")
        self.assertFalse(Vault.objects.filter(pk=self.vault.pk).exists())

    def test_a_write_dates_the_row(self):
        long_ago = timezone.now() - timedelta(days=30)
        Vault.objects.filter(pk=self.vault.pk).update(updated_at=long_ago)
        self.vault.metadata_sig = "NEW"
        store_signed(self.vault, ("metadata_sig",), read_signature="READ")
        self.assertGreater(self._stored()["updated_at"], long_ago)
        self.assertEqual(self.vault.updated_at, self._stored()["updated_at"])

    def test_a_relation_is_written_by_its_column(self):
        parent = VaultFolder.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="AQ"
        )
        folder = VaultFolder.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="READ"
        )
        folder.parent = parent
        folder.metadata_sig = "NEW"
        store_signed(folder, ("parent", "metadata_sig"), read_signature="READ")
        self.assertEqual(VaultFolder.objects.get(pk=folder.pk).parent_id, parent.pk)

    def test_a_model_without_an_edit_date_is_written_all_the_same(self):
        tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="READ"
        )
        tag.color = "error"
        tag.metadata_sig = "NEW"
        store_signed(tag, ("color", "metadata_sig"), read_signature="READ")
        stored = VaultTag.objects.get(pk=tag.pk)
        self.assertEqual((stored.color, stored.metadata_sig), ("error", "NEW"))


class MintingTests(TestCase):
    def setUp(self):
        self.user = make_account("owner")[0]
        self.vault = make_vault(self.user)

    def test_a_uuid_already_held_is_refused_and_its_row_left_alone(self):
        twin = Vault(
            uuid=self.vault.uuid,
            owner=self.user,
            encrypted_name="TWIN",
            metadata_sig="AQ",
        )
        with self.assertRaises(UuidTaken), minting():
            twin.save(force_insert=True)
        self.assertEqual(
            Vault.objects.get(pk=self.vault.pk).encrypted_name,
            self.vault.encrypted_name,
        )

    def test_nothing_of_a_refused_insert_stays(self):
        """Two rows go in together: the second one failing takes the first
        back out, and the transaction around stays usable."""
        with self.assertRaises(UuidTaken), minting():
            Vault.objects.create(
                owner=self.user, encrypted_name="FIRST", metadata_sig="AQ"
            )
            Vault(
                uuid=self.vault.uuid,
                owner=self.user,
                encrypted_name="TWIN",
                metadata_sig="AQ",
            ).save(force_insert=True)
        self.assertEqual(Vault.objects.count(), 1)
