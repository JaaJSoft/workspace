"""The vault speaks the reader's language: the setup page, the browser and the
labels of its actions. What its scripts write is in test_script_translations."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.users.services.settings import set_setting
from workspace.vault.models import EntryType, VaultEntry
from workspace.vault.tests.api import JSON
from workspace.vault.tests.factories import make_account, make_vault

User = get_user_model()


class SetupPageLanguageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="camille", password="p")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def test_the_setup_page_renders_in_french(self):
        set_setting(self.user, "core", "language", "fr")
        response = self.client.get("/vault/onboarding")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Configurez votre coffre")
        self.assertContains(response, "Mot de passe principal")
        self.assertNotContains(response, "Set up your vault")
        self.assertNotContains(response, "Master password")

    def test_the_setup_page_stays_english_by_default(self):
        response = self.client.get("/vault/onboarding")
        self.assertContains(response, "Set up your vault")
        self.assertNotContains(response, "Configurez votre coffre")


class BrowserPageLanguageTests(TestCase):
    def setUp(self):
        self.user = make_account("camille")[0]
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def test_the_browser_renders_in_french(self):
        set_setting(self.user, "core", "language", "fr")
        response = self.client.get("/vault")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Déverrouillez vos coffres")
        self.assertContains(response, "Tous les éléments")
        self.assertNotContains(response, "Unlock your vaults")
        self.assertNotContains(response, "All entries")

    def test_the_browser_stays_english_by_default(self):
        response = self.client.get("/vault")
        self.assertContains(response, "Unlock your vaults")
        self.assertNotContains(response, "Déverrouillez vos coffres")


class ActionLabelLanguageTests(TestCase):
    def setUp(self):
        self.user = make_account("camille")[0]
        self.entry = VaultEntry.objects.create(
            vault=make_vault(self.user),
            type=EntryType.LOGIN,
            encrypted_name="AQ",
            metadata_sig="AQ",
        )
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def _labels(self):
        response = self.client.post(
            "/api/v1/vault/entries/available-actions",
            {"uuids": [str(self.entry.uuid)]},
            JSON,
        )
        self.assertEqual(response.status_code, 200)
        return [action["label"] for action in response.json()[str(self.entry.uuid)]]

    def test_the_labels_follow_the_user_language(self):
        set_setting(self.user, "core", "language", "fr")
        labels = self._labels()
        self.assertIn("Gérer les étiquettes", labels)
        self.assertNotIn("Edit tags", labels)

    def test_the_labels_default_to_english(self):
        self.assertIn("Edit tags", self._labels())
