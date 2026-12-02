"""What a refusal looks like, whatever refused.

Every error of the module has a JSON body: ``detail`` for the request as a
whole, the name of a field for what that field holds. A client relies on the
status code; the text is for a person, in their language.
"""

import uuid

from django.core.cache import cache
from django.test import TestCase

from workspace.users.services.settings import set_setting
from workspace.vault.models import (
    AccountIdentity,
    EntryType,
    VaultEntry,
    VaultFolder,
    VaultTag,
)
from workspace.vault.tests.api import JSON
from workspace.vault.tests.factories import (
    make_account,
    make_key_wrap,
    make_vault,
    signed_update,
    vault_signature,
)

V = "/api/v1/vault"
# One uuid no row holds, the same on every call: a refusal that quotes it
# then differs from one language to the next by its words alone.
ABSENT = "0192f3a4-0000-7000-8000-00000000dead"


class RefusalCase(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)
        self.stranger = make_account("stranger")[0]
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
        # Well formed, and the signature of nothing.
        unverified = "AXNpZ25hdHVyZVg"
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
                    signed_update(self.vault, unverified, icon="key"),
                    JSON,
                ),
                400,
                "metadata_sig",
            ),
            (
                "a record that changed since it was read",
                client.patch(
                    f"{V}/vaults/{self.vault.uuid}",
                    {
                        "icon": "key",
                        "expected_sig": "TU9WRUQ",
                        "metadata_sig": unverified,
                    },
                    JSON,
                ),
                409,
                "detail",
            ),
            (
                "a field left out",
                client.patch(
                    f"{V}/vaults/{self.vault.uuid}",
                    {"icon": "key", "expected_sig": self.vault.metadata_sig},
                    JSON,
                ),
                400,
                "metadata_sig",
            ),
            (
                "a vault a body names and the caller cannot open",
                client.post(
                    f"{V}/tags",
                    {
                        "uuid": str(uuid.uuid4()),
                        "vault": str(uuid.uuid4()),
                        "encrypted_name": self.vault.encrypted_name,
                        "color": "neutral",
                        "metadata_sig": unverified,
                    },
                    JSON,
                ),
                400,
                "vault",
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
                    {"action": "trash", "uuids": [ABSENT]},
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
                if key != "detail":
                    self.assertIsInstance(body[key], list)
                messages = [body[key]] if key == "detail" else body[key]
                self.assertTrue(messages)
                for message in messages:
                    self.assertIsInstance(message, str)
                    self.assertTrue(message.strip())

    def test_no_account_is_one_refusal_whatever_was_asked(self):
        """The same status and the same words on every signed write."""
        signature = vault_signature(self.signer, self.identity, self.vault, icon="key")
        folder = VaultFolder.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="AQ"
        )
        tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name="AQ", metadata_sig="AQ"
        )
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
                signed_update(self.vault, signature, icon="key"),
                JSON,
            ),
            client.delete(f"{V}/folders/{folder.uuid}"),
            client.delete(f"{V}/tags/{tag.uuid}"),
            client.post(f"{V}/vaults/{self.vault.uuid}/migrate", {}, JSON),
        ]
        for response in answers:
            self.assertEqual(response.status_code, 409, response.content)
            self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(len({response.content for response in answers}), 1)
        self.assertTrue(VaultFolder.objects.filter(pk=folder.pk).exists())
        self.assertTrue(VaultTag.objects.filter(pk=tag.pk).exists())

    def test_a_refusal_never_quotes_what_the_body_carried(self):
        """A value the caller chose must not travel back out in an error:
        the body may be a signature, a ciphertext or a key."""
        marker = "TUFSS0VSTUFSS0VS"
        read = self.vault.metadata_sig
        for status, body in (
            (400, {"icon": "key", "expected_sig": read, "metadata_sig": marker}),
            (400, {"encrypted_name": f"{marker}!", "metadata_sig": marker}),
            (400, {"icon": "key", "expected_sig": f"{marker}!"}),
            (409, {"icon": "key", "expected_sig": marker, "metadata_sig": read}),
        ):
            with self.subTest(body=list(body)):
                response = self.client.patch(
                    f"{V}/vaults/{self.vault.uuid}", body, JSON
                )
                self.assertEqual(response.status_code, status)
                self.assertNotIn(marker, response.content.decode())

    def test_a_vault_a_body_names_is_never_quoted_back(self):
        """The uuid of a vault out of reach and one of no vault at all get
        the same words, with neither uuid in them."""
        cases = (("hidden", make_vault(self.stranger).uuid), ("absent", uuid.uuid4()))
        for label, named in cases:
            for path in ("folders", "tags", "entries"):
                with self.subTest(vault=label, path=path):
                    body = {
                        "uuid": str(uuid.uuid4()),
                        "vault": str(named),
                        "type": "login",
                        "is_favorite": False,
                        "encrypted_name": self.vault.encrypted_name,
                        "encrypted_notes": "",
                        "fields": {},
                        "color": "neutral",
                        "position": 0,
                        "metadata_sig": "AXNpZ25hdHVyZQ",
                    }
                    response = self.client.post(f"{V}/{path}", body, JSON)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json(), {"vault": ["This vault does not exist."]}
                    )


class RefusalLanguageTests(RefusalCase):
    def test_a_french_speaking_caller_is_refused_in_french(self):
        english = {label: response.content for label, response, *_ in self.refusals()}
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
            signed_update(self.vault, "AXNpZ25hdHVyZVg", icon="key"),
            JSON,
        )
        self.assertEqual(
            unsigned.json(), {"metadata_sig": ["La signature n’est pas valide."]}
        )
        stale = self.client.patch(
            f"{V}/vaults/{self.vault.uuid}",
            {
                "icon": "key",
                "expected_sig": "TU9WRUQ",
                "metadata_sig": "AXNpZ25hdHVyZVg",
            },
            JSON,
        )
        self.assertEqual(
            stale.json(),
            {"detail": "Cet élément a changé depuis sa lecture. Relisez-le."},
        )
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        no_account = self.client.post(f"{V}/vaults", {}, JSON)
        self.assertEqual(
            no_account.json(),
            {"detail": "Configurez d’abord votre compte de coffre-fort."},
        )
