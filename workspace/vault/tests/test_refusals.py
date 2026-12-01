"""What a refusal looks like, whatever refused.

Every error of the module has a JSON body: ``detail`` for the request as a
whole, the name of a field for what that field holds. A client relies on the
status code; the text is for a person, in their language.
"""

import uuid

from django.core.cache import cache
from django.test import TestCase

from workspace.users.services.settings import set_setting
from workspace.vault.models import AccountIdentity, EntryType, VaultEntry
from workspace.vault.tests.api import JSON
from workspace.vault.tests.factories import (
    make_account,
    make_key_wrap,
    make_vault,
    vault_signature,
)

V = "/api/v1/vault"


class RefusalCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.stranger, _signer, _identity = make_account("stranger")
        self.shared = make_vault(self.stranger)
        make_key_wrap(self.shared, self.user)

    def tearDown(self):
        cache.clear()

    def refusals(self):
        """One request per kind of refusal: what it is, what it answers, and
        the key its body carries."""
        entry = VaultEntry.objects.create(
            vault=self.vault,
            type=EntryType.LOGIN,
            encrypted_name="AQ",
            metadata_sig="AQ",
        )
        client = self.client
        return (
            (
                "a row that does not exist",
                client.get(f"{V}/vaults/{uuid.uuid4()}"),
                404,
                "detail",
            ),
            (
                "a role that may not",
                client.delete(f"{V}/vaults/{self.shared.uuid}"),
                403,
                "detail",
            ),
            (
                "a state that stands in the way",
                client.post(
                    f"{V}/entries/batch",
                    {"action": "delete", "uuids": [str(entry.uuid)]},
                    JSON,
                ),
                409,
                "detail",
            ),
            (
                "a signature that does not verify",
                client.patch(
                    f"{V}/vaults/{self.vault.uuid}",
                    {"icon": "key", "metadata_sig": "AXNpZ25hdHVyZQ"},
                    JSON,
                ),
                400,
                "metadata_sig",
            ),
            (
                "a field left out",
                client.patch(f"{V}/vaults/{self.vault.uuid}", {"icon": "key"}, JSON),
                400,
                "metadata_sig",
            ),
            (
                "a filter that cannot be read",
                client.get(f"{V}/entries?favorite=maybe"),
                400,
                "favorite",
            ),
            (
                "a row a body names and the caller cannot reach",
                client.post(
                    f"{V}/entries/batch",
                    {"action": "trash", "uuids": [str(uuid.uuid4())]},
                    JSON,
                ),
                400,
                "uuids",
            ),
            (
                "an action the batch does not have",
                client.post(f"{V}/entries/batch", {"action": "burn"}, JSON),
                400,
                "action",
            ),
            (
                "a method the path does not take",
                client.put(f"{V}/vaults/{self.vault.uuid}", {}, JSON),
                405,
                "detail",
            ),
        )


class RefusalBodyTests(RefusalCase):
    def test_every_refusal_has_a_body_keyed_by_what_refused(self):
        for label, response, status, key in self.refusals():
            with self.subTest(refusal=label):
                self.assertEqual(response.status_code, status, response.content)
                self.assertEqual(response["Content-Type"], "application/json")
                body = response.json()
                self.assertEqual(list(body), [key])
                messages = [body[key]] if key == "detail" else body[key]
                self.assertTrue(messages)
                for message in messages:
                    self.assertIsInstance(message, str)
                    self.assertTrue(message.strip())

    def test_no_account_is_one_refusal_whatever_was_asked(self):
        """The same status and the same words on every signed write."""
        signature = vault_signature(self.signer, self.identity, self.vault, icon="key")
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        client = self.client
        answers = [
            client.post(f"{V}/vaults", {}, JSON),
            client.post(f"{V}/folders", {}, JSON),
            client.post(f"{V}/tags", {}, JSON),
            client.post(f"{V}/entries", {}, JSON),
            client.patch(
                f"{V}/vaults/{self.vault.uuid}",
                {"icon": "key", "metadata_sig": signature},
                JSON,
            ),
            client.post(f"{V}/vaults/{self.vault.uuid}/migrate", {}, JSON),
        ]
        for response in answers:
            self.assertEqual(response.status_code, 409, response.content)
            self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(len({response.content for response in answers}), 1)

    def test_a_refusal_never_quotes_what_the_body_carried(self):
        """A value the caller chose must not travel back out in an error:
        the body may be a signature, a ciphertext or a key."""
        marker = "TUFSS0VSTUFSS0VS"
        for body in (
            {"icon": "key", "metadata_sig": marker},
            {"encrypted_name": f"{marker}!", "metadata_sig": marker},
        ):
            response = self.client.patch(f"{V}/vaults/{self.vault.uuid}", body, JSON)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn(marker, response.content.decode())


class RefusalLanguageTests(RefusalCase):
    def test_a_french_speaking_caller_is_refused_in_french(self):
        english = {
            label: response.content
            for label, response, _status, _key in self.refusals()
        }
        set_setting(self.user, "core", "language", "fr")
        for label, response, status, key in self.refusals():
            with self.subTest(refusal=label):
                self.assertEqual(response.status_code, status)
                self.assertEqual(list(response.json()), [key])
                self.assertNotEqual(response.content, english[label])

    def test_the_words_of_the_module_are_in_the_catalogue(self):
        set_setting(self.user, "core", "language", "fr")
        forbidden = self.client.delete(f"{V}/vaults/{self.shared.uuid}")
        self.assertEqual(
            forbidden.json(),
            {"detail": "Seul le propriétaire du coffre-fort peut faire cela."},
        )
        unsigned = self.client.patch(
            f"{V}/vaults/{self.vault.uuid}",
            {"icon": "key", "metadata_sig": "AXNpZ25hdHVyZQ"},
            JSON,
        )
        self.assertEqual(
            unsigned.json(), {"metadata_sig": ["La signature n’est pas valide."]}
        )
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        no_account = self.client.post(f"{V}/vaults", {}, JSON)
        self.assertEqual(
            no_account.json(),
            {"detail": "Configurez d’abord votre compte de coffre-fort."},
        )
