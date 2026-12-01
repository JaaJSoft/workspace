"""The trash of a vault: a stamp on the entry, outside its signature."""

from datetime import timedelta

from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from workspace.vault.models import EntryField, EntryType, VaultEntry
from workspace.vault.services import trash
from workspace.vault.tests.factories import make_account, make_vault


class TrashServiceTests(TestCase):
    def setUp(self):
        self.user, _signer, _identity = make_account("owner")
        self.vault = make_vault(self.user)
        self.long_ago = timezone.now() - timedelta(days=30)

    def _entry(self, *, trashed=False):
        entry = VaultEntry.objects.create(
            vault=self.vault,
            type=EntryType.LOGIN,
            encrypted_name="AQ",
            metadata_sig="SIG",
        )
        VaultEntry.objects.filter(pk=entry.pk).update(
            updated_at=self.long_ago, deleted_at=self.long_ago if trashed else None
        )
        EntryField.objects.create(
            entry=entry, field_id="password", encrypted_value="Ag"
        )
        return entry

    def _stored(self, entry):
        return VaultEntry.objects.get(pk=entry.pk)

    def test_trash_stamps_the_live_entries_and_counts_them(self):
        live, already = self._entry(), self._entry(trashed=True)
        self.assertEqual(trash.trash([live.pk, already.pk]), 1)
        self.assertIsNotNone(self._stored(live).deleted_at)
        self.assertGreater(self._stored(live).updated_at, self.long_ago)

    def test_an_entry_keeps_the_moment_it_first_went_to_the_trash(self):
        already = self._entry(trashed=True)
        self.assertEqual(trash.trash([already.pk]), 0)
        self.assertEqual(self._stored(already).deleted_at, self.long_ago)
        self.assertEqual(self._stored(already).updated_at, self.long_ago)

    def test_restore_takes_the_trashed_entries_out_and_counts_them(self):
        live, trashed = self._entry(), self._entry(trashed=True)
        self.assertEqual(trash.restore([live.pk, trashed.pk]), 1)
        self.assertIsNone(self._stored(trashed).deleted_at)
        self.assertEqual(self._stored(live).updated_at, self.long_ago)

    def test_neither_touches_a_signature(self):
        """deleted_at is outside the signed payload, and the server may not
        re-sign."""
        entry = self._entry()
        trash.trash([entry.pk])
        self.assertEqual(self._stored(entry).metadata_sig, "SIG")
        trash.restore([entry.pk])
        self.assertEqual(self._stored(entry).metadata_sig, "SIG")

    def test_destroy_deletes_the_entries_and_their_fields(self):
        doomed = [self._entry(trashed=True) for _ in range(2)]
        kept = self._entry(trashed=True)
        named = VaultEntry.objects.filter(pk__in=[entry.pk for entry in doomed])
        trash.destroy(named, 2)
        self.assertEqual(list(VaultEntry.objects.all()), [kept])
        self.assertEqual(EntryField.objects.count(), 1)

    def test_destroy_refuses_when_fewer_entries_went_than_were_checked(self):
        """An entry restored since it was checked is no longer in the
        queryset: the count is what tells, and the caller's transaction
        takes the others back."""
        first, second = self._entry(trashed=True), self._entry(trashed=True)
        VaultEntry.objects.filter(pk=second.pk).update(deleted_at=None)
        still_trashed = VaultEntry.objects.filter(
            pk__in=[first.pk, second.pk], deleted_at__isnull=False
        )
        with self.assertRaises(trash.TrashChanged), transaction.atomic():
            trash.destroy(still_trashed, 2)
        self.assertEqual(VaultEntry.objects.count(), 2)

    def test_destroy_takes_more_than_was_checked(self):
        for _ in range(3):
            self._entry(trashed=True)
        trash.destroy(VaultEntry.objects.filter(deleted_at__isnull=False), 2)
        self.assertFalse(VaultEntry.objects.exists())
