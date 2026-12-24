"""The nightly purge of the trash, for the owners who chose a retention."""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from workspace.users.models import UserSetting
from workspace.users.services.settings import delete_setting, set_setting
from workspace.vault.models import EntryField, EntryType, VaultEntry, VaultTag
from workspace.vault.services import trash
from workspace.vault.tasks import purge_trash
from workspace.vault.tests.factories import make_account, make_key_wrap, make_vault

KEY = "trash_retention_days"


class TrashRetentionTests(TestCase):
    def setUp(self):
        self.user = make_account("owner")[0]
        self.vault = make_vault(self.user)

    def _entry(self, vault=None, *, days=None):
        """An entry trashed *days* ago, or out of the trash."""
        return VaultEntry.objects.create(
            vault=vault or self.vault,
            type=EntryType.LOGIN,
            encrypted_name="AQ",
            metadata_sig="SIG",
            deleted_at=None if days is None else timezone.now() - timedelta(days=days),
        )

    def _kept(self):
        return set(VaultEntry.objects.all())

    def test_nothing_is_purged_without_a_retention(self):
        old = self._entry(days=4000)
        self.assertEqual(purge_trash(), {"entries_deleted": 0})
        self.assertEqual(self._kept(), {old})

    def test_nothing_is_purged_once_the_retention_is_taken_back(self):
        set_setting(self.user, "vault", KEY, 7)
        delete_setting(self.user, "vault", KEY)
        old = self._entry(days=4000)
        purge_trash()
        self.assertEqual(self._kept(), {old})

    def test_only_the_entries_past_the_retention_go(self):
        set_setting(self.user, "vault", KEY, 30)
        live, recent = self._entry(), self._entry(days=29)
        expired = self._entry(days=31)
        EntryField.objects.create(
            entry=expired, field_id="password", encrypted_value="Ag"
        )
        tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="AQ"
        )
        expired.tags.add(tag)
        self.assertEqual(purge_trash(), {"entries_deleted": 1})
        self.assertEqual(self._kept(), {live, recent})
        self.assertFalse(EntryField.objects.exists())
        self.assertTrue(VaultTag.objects.filter(pk=tag.pk).exists())

    def test_every_vault_goes_by_the_retention_of_its_owner(self):
        """Holding a key to someone's vault gives no say over its trash."""
        other = make_account("other")[0]
        theirs, second = make_vault(other), make_vault(self.user)
        make_key_wrap(theirs, self.user)
        set_setting(self.user, "vault", KEY, 7)
        set_setting(other, "vault", KEY, 90)
        self._entry(days=8)
        self._entry(second, days=8)
        kept = self._entry(theirs, days=8)
        self._entry(theirs, days=91)
        self.assertEqual(purge_trash(), {"entries_deleted": 3})
        self.assertEqual(self._kept(), {kept})

    def test_the_trash_of_a_deactivated_account_is_left_alone(self):
        set_setting(self.user, "vault", KEY, 7)
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        old = self._entry(days=100)
        purge_trash()
        self.assertEqual(self._kept(), {old})

    def test_a_stored_value_nobody_offers_purges_nothing(self):
        old = self._entry(days=100)
        for value in (0, -1, 1, "7", None, [7]):
            UserSetting.objects.update_or_create(
                user=self.user, module="vault", key=KEY, defaults={"value": value}
            )
            with self.subTest(value=value):
                purge_trash()
                self.assertEqual(self._kept(), {old})

    def test_an_entry_that_left_the_trash_since_it_was_listed_is_kept(self):
        """Restored, or restored and trashed anew: neither is expired any
        more when its batch comes."""
        set_setting(self.user, "vault", KEY, 7)
        restored, anew, expired = (self._entry(days=8) for _ in range(3))

        def moved_meanwhile(listed, size, *, strict):
            trash.restore([restored.pk, anew.pk])
            trash.trash([anew.pk])
            return [tuple(listed)]

        with patch("workspace.vault.services.trash.batched", moved_meanwhile):
            self.assertEqual(purge_trash(), {"entries_deleted": 1})
        self.assertEqual(self._kept(), {restored, anew})
        self.assertNotIn(expired, self._kept())

    @patch("workspace.vault.services.trash._PURGE_BATCH", 2)
    def test_a_backlog_longer_than_a_batch_goes_whole(self):
        set_setting(self.user, "vault", KEY, 7)
        for _ in range(5):
            self._entry(days=8)
        self.assertEqual(purge_trash(), {"entries_deleted": 5})
        self.assertFalse(VaultEntry.objects.exists())
