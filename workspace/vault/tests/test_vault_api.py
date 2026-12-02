"""The vault collection and its members.

Every test that needs a signature makes one: the account's Ed25519 key is
generated in setUp and the payload is signed with the same builder the view
verifies against, so a change to the signed key set fails here rather than in
a browser.
"""

import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from workspace.vault.actions import VaultTargetActionRegistry
from workspace.vault.models import (
    AccountIdentity,
    EntryType,
    Vault,
    VaultEntry,
    VaultKeyWrap,
)
from workspace.vault.services import vaults as vault_service
from workspace.vault.services.metadata import vault_metadata_payload
from workspace.vault.tests.factories import (
    HPKE_SUITE,
    make_account,
    make_key_wrap,
    make_vault,
    sealed,
    sign,
    signed_update,
    vault_signature,
)
from workspace.vault.tests.reference.encoding import to_base64url
from workspace.vault.views import vaults as vault_views

User = get_user_model()

VAULT_UUID = "0192f3a4-2222-7d8e-9f01-23456789abcd"
LIST_URL = "/api/v1/vault/vaults"
JSON = "application/json"

VAULT_KEYS = {
    "uuid",
    "owner_account_uuid",
    "encrypted_name",
    "encrypted_description",
    "icon",
    "color",
    "key_version",
    "is_favorite",
    "metadata_sig",
    "wrapped_key",
    "hpke_suite",
    "entry_count",
    "created_at",
    "updated_at",
}


def stored(vault):
    """Every column of *vault* as the database holds it now."""
    return Vault.objects.filter(pk=vault.pk).values().get()


class VaultCreateTests(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.client.force_login(self.user)
        self.url = reverse("vault-list")

    def _body(self, *, signer=None, identity=None, **overrides):
        fields = {
            "vault_uuid": VAULT_UUID,
            "owner_account_uuid": str((identity or self.identity).uuid),
            "encrypted_name": sealed("sealed"),
            "encrypted_description": "",
            "icon": "lock",
            "color": "primary",
            "key_version": 1,
            "is_favorite": False,
        }
        fields.update(overrides)
        signature = sign(signer or self.signer, vault_metadata_payload(**fields))
        return {
            "uuid": fields["vault_uuid"],
            "encrypted_name": fields["encrypted_name"],
            "encrypted_description": fields["encrypted_description"],
            "icon": fields["icon"],
            "color": fields["color"],
            "metadata_sig": signature,
            "wrapped_key": to_base64url(bytes(range(64))),
            "hpke_suite": HPKE_SUITE,
        }

    def test_a_signed_vault_is_created_with_its_key_wrap(self):
        response = self.client.post(self.url, self._body(), JSON)
        self.assertEqual(response.status_code, 201)
        vault = Vault.objects.get(uuid=VAULT_UUID)
        self.assertEqual(vault.owner, self.user)
        self.assertEqual(vault.key_version, 1)
        wrap = VaultKeyWrap.objects.get(vault=vault)
        self.assertEqual(wrap.recipient, self.user)
        self.assertEqual(wrap.hpke_suite, HPKE_SUITE)

    def test_the_response_carries_the_wrap_the_caller_needs_to_open_it(self):
        body = self._body()
        response = self.client.post(self.url, body, JSON)
        self.assertEqual(response.json()["wrapped_key"], body["wrapped_key"])

    def test_the_answer_is_the_vault_as_a_read_returns_it(self):
        created = self.client.post(self.url, self._body(), JSON).json()
        self.assertEqual(set(created), VAULT_KEYS)
        self.assertEqual(created["entry_count"], 0)
        self.assertEqual(created["owner_account_uuid"], str(self.identity.uuid))
        self.assertEqual(created, self.client.get(f"{LIST_URL}/{VAULT_UUID}").json())

    def test_an_instant_is_utc_with_a_z(self):
        created = self.client.post(self.url, self._body(), JSON).json()
        self.assertTrue(created["created_at"].endswith("Z"), created["created_at"])
        self.assertTrue(created["updated_at"].endswith("Z"), created["updated_at"])

    def test_an_unsigned_vault_is_refused(self):
        body = self._body()
        body["metadata_sig"] = ""
        response = self.client.post(self.url, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(Vault.objects.exists())

    def test_a_vault_without_a_signature_is_refused(self):
        body = self._body()
        del body["metadata_sig"]
        response = self.client.post(self.url, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(Vault.objects.exists())

    def test_a_signature_over_another_name_is_refused(self):
        body = self._body()
        body["encrypted_name"] = sealed("tampered")
        response = self.client.post(self.url, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(Vault.objects.exists())

    def test_a_signature_by_another_account_is_refused(self):
        signer, identity = make_account("stranger")[1:]
        response = self.client.post(
            self.url, self._body(signer=signer, identity=identity), JSON
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertFalse(Vault.objects.exists())

    def test_a_vault_signed_as_a_favourite_is_refused(self):
        """is_favorite is the server's at creation and inside the signature."""
        response = self.client.post(self.url, self._body(is_favorite=True), JSON)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Vault.objects.exists())

    def test_nothing_is_written_when_the_signature_fails(self):
        """The vault and its wrap go in one transaction: a half-created vault
        is one nobody can open and nobody can delete from the interface."""
        body = self._body()
        body["icon"] = "star"
        self.client.post(self.url, body, JSON)
        self.assertFalse(Vault.objects.exists())
        self.assertFalse(VaultKeyWrap.objects.exists())

    def test_a_second_vault_on_the_same_uuid_is_refused(self):
        self.client.post(self.url, self._body(), JSON)
        before = stored(Vault.objects.get())
        response = self.client.post(
            self.url, self._body(encrypted_name=sealed("again")), JSON
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(Vault.objects.count(), 1)
        self.assertEqual(stored(Vault.objects.get()), before)
        self.assertEqual(VaultKeyWrap.objects.count(), 1)

    def test_a_client_uuid_never_takes_over_someone_elses_vault(self):
        stranger = User.objects.create_user(username="stranger", password="pw")
        theirs = make_vault(stranger)
        before = stored(theirs)
        response = self.client.post(
            self.url, self._body(vault_uuid=str(theirs.uuid)), JSON
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(stored(theirs), before)
        self.assertFalse(VaultKeyWrap.objects.exists())

    def test_an_unknown_hpke_suite_is_refused(self):
        body = self._body()
        body["hpke_suite"] = {"kem_id": 16, "kdf_id": 1, "aead_id": 2, "mode": 0}
        response = self.client.post(self.url, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["hpke_suite"])
        self.assertFalse(Vault.objects.exists())

    def test_an_icon_outside_the_allowed_shape_is_refused(self):
        body = self._body(icon="lock'; DROP")
        response = self.client.post(self.url, body, JSON)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["icon"])

    def test_an_account_without_an_active_identity_cannot_create_a_vault(self):
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self.client.post(self.url, self._body(), JSON)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertFalse(Vault.objects.exists())

    def test_a_caller_with_no_account_at_all_gets_the_same_refusal(self):
        pending = self._body()
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        while_pending = self.client.post(self.url, pending, JSON)
        AccountIdentity.objects.all().delete()
        without = self.client.post(self.url, pending, JSON)
        self.assertEqual(
            (without.status_code, without.content),
            (while_pending.status_code, while_pending.content),
        )
        self.assertFalse(Vault.objects.exists())

    def test_the_endpoint_requires_authentication(self):
        self.client.logout()
        self.assertIn(
            self.client.post(self.url, self._body(), JSON).status_code,
            (401, 403),
        )
        self.assertFalse(Vault.objects.exists())

    def test_the_response_is_never_cached(self):
        response = self.client.post(self.url, self._body(), JSON)
        self.assertIn("no-store", response["Cache-Control"])


class VaultListTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")
        self.client.force_login(self.user)
        self.url = reverse("vault-list")

    def _vault(self, owner, **overrides):
        fields = {"encrypted_name": "AQ", "metadata_sig": "AQ"}
        fields.update(overrides)
        return Vault.objects.create(owner=owner, **fields)

    def test_only_the_callers_vaults_come_back(self):
        mine = self._vault(self.user)
        self._vault(self.other)
        response = self.client.get(self.url)
        self.assertEqual([item["uuid"] for item in response.json()], [str(mine.uuid)])

    def test_a_vault_reached_through_a_key_wrap_is_listed(self):
        shared = self._vault(self.other)
        VaultKeyWrap.objects.create(
            vault=shared, recipient=self.user, wrapped_key="AQ", hpke_suite=HPKE_SUITE
        )
        response = self.client.get(self.url)
        self.assertEqual([item["uuid"] for item in response.json()], [str(shared.uuid)])

    def test_a_member_reads_their_own_wrap_never_the_owners(self):
        shared = self._vault(self.other)
        make_key_wrap(shared, self.other, wrapped_key="T1dORVI")
        make_key_wrap(shared, self.user, wrapped_key="TUVNQkVS")
        [listed] = self.client.get(self.url).json()
        self.assertEqual(listed["wrapped_key"], "TUVNQkVS")

    def test_a_vault_with_no_wrap_for_the_caller_reports_it_rather_than_hiding(self):
        """An owner whose wrap is missing cannot open their own vault. Saying
        so is the only way the interface can explain the failure."""
        self._vault(self.user)
        self.assertIsNone(self.client.get(self.url).json()[0]["wrapped_key"])

    def test_a_caller_with_no_account_reads_an_empty_list(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_the_list_is_not_paged(self):
        """Small by nature: every vault comes back, whatever `limit` says."""
        for _ in range(55):
            self._vault(self.user)
        response = self.client.get(f"{self.url}?limit=2&offset=3")
        self.assertEqual(len(response.json()), 55)
        self.assertNotIn("X-Has-More", response)

    def _seed(self, count):
        for _ in range(count):
            vault = self._vault(self.user)
            VaultKeyWrap.objects.create(
                vault=vault,
                recipient=self.user,
                wrapped_key="AQ",
                hpke_suite=HPKE_SUITE,
            )

    def test_listing_costs_the_same_whatever_the_number_of_vaults(self):
        """The absolute count depends on the session backend, so what is
        pinned is the shape: it must not grow with the collection."""
        # A presence-tracking middleware writes a UserPresence row (plus a
        # couple of reads) only on the first request this process ever sees
        # for the user, then relies on a process-global cache to skip it on
        # every later one. Spend that one-time cost here, outside both
        # captures, so neither measurement absorbs it.
        self.client.get(self.url)
        self._seed(1)
        with CaptureQueriesContext(connection) as one:
            self.client.get(self.url)
        Vault.objects.all().delete()
        self._seed(10)
        with CaptureQueriesContext(connection) as ten:
            self.client.get(self.url)
        self.assertEqual(len(ten), len(one))

    def test_the_listing_is_never_cached(self):
        self.assertIn("no-store", self.client.get(self.url)["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        self.assertIn(self.client.get(self.url).status_code, (401, 403))


class VaultReadTests(TestCase):
    def setUp(self):
        self.user, _, self.identity = make_account("owner")
        self.other, _, self.other_identity = make_account("other")
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)

    def _get(self, vault_uuid):
        return self.client.get(f"{LIST_URL}/{vault_uuid}")

    def test_the_owner_reads_their_vault(self):
        make_key_wrap(self.vault, self.user)
        response = self._get(self.vault.uuid)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), VAULT_KEYS)
        self.assertEqual(body["uuid"], str(self.vault.uuid))
        self.assertEqual(body["owner_account_uuid"], str(self.identity.uuid))
        self.assertEqual(body["wrapped_key"], "ZW5jfHdyYXA")
        self.assertEqual(body["hpke_suite"], HPKE_SUITE)
        self.assertEqual(body, self.client.get(LIST_URL).json()[0])

    def test_a_member_reads_a_vault_shared_with_them(self):
        theirs = make_vault(self.other)
        make_key_wrap(theirs, self.user)
        response = self._get(theirs.uuid)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["owner_account_uuid"], str(self.other_identity.uuid)
        )

    def test_a_vault_out_of_reach_answers_like_one_that_does_not_exist(self):
        theirs = make_vault(self.other)
        hidden = self._get(theirs.uuid)
        absent = self._get(uuid.uuid4())
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(list(hidden.json()), ["detail"])
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_malformed_uuid_in_the_path_answers_404(self):
        self.assertEqual(self._get("not-a-uuid").status_code, 404)

    def test_the_read_is_never_cached(self):
        self.assertIn("no-store", self._get(self.vault.uuid)["Cache-Control"])

    def test_an_anonymous_caller_is_refused(self):
        self.client.logout()
        self.assertIn(self._get(self.vault.uuid).status_code, (401, 403))


class VaultUpdateTests(TestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.other, self.other_signer, self.other_identity = make_account("other")
        self.client.force_login(self.user)
        self.vault = Vault.objects.create(
            uuid=VAULT_UUID,
            owner=self.user,
            encrypted_name=sealed("name"),
            encrypted_description=sealed("about"),
            icon="lock",
            color="primary",
            metadata_sig="AQ",
        )
        self.url = reverse("vault-detail", args=[VAULT_UUID])

    def _signed(self, vault=None, *, signer=None, identity=None, **changes):
        """*changes*, the signature the vault was read with and its
        signature once they land."""
        vault = vault or self.vault
        signature = vault_signature(
            signer or self.signer, identity or self.identity, vault, **changes
        )
        return signed_update(vault, signature, **changes)

    def _signed_by_its_owner(self, theirs, **changes):
        """A change of *theirs* its owner would be allowed: sent by a member,
        only the role is left to refuse it."""
        return self._signed(
            theirs, signer=self.other_signer, identity=self.other_identity, **changes
        )

    def _patch(self, body, url=None):
        return self.client.patch(url or self.url, body, JSON)

    # --- partial updates --------------------------------------------------

    def test_a_signed_rename_lands(self):
        body = self._signed(encrypted_name=sealed("renamed"))
        response = self._patch(body)
        self.assertEqual(response.status_code, 200)
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.encrypted_name, sealed("renamed"))
        self.assertEqual(response.json()["encrypted_name"], sealed("renamed"))

    def test_one_field_leaves_the_other_columns_alone(self):
        before = stored(self.vault)
        body = self._signed(icon="key")
        self.assertEqual(self._patch(body).status_code, 200)
        after = stored(self.vault)
        changed = {name for name in before if before[name] != after[name]}
        self.assertEqual(changed, {"icon", "metadata_sig", "updated_at"})
        self.assertEqual(after["icon"], "key")
        self.assertEqual(after["metadata_sig"], body["metadata_sig"])

    def test_every_field_can_change_alone(self):
        for changes in (
            {"encrypted_name": sealed("n2")},
            {"encrypted_description": sealed("d2")},
            {"encrypted_description": ""},
            {"icon": "star"},
            {"color": "accent"},
            {"is_favorite": True},
        ):
            with self.subTest(changes=changes):
                self.vault.refresh_from_db()
                response = self._patch(self._signed(**changes))
                self.assertEqual(response.status_code, 200, response.content)
                [(name, value)] = changes.items()
                self.assertEqual(stored(self.vault)[name], value)
                self.assertEqual(response.json()[name], value)

    def test_several_fields_land_in_one_write(self):
        body = self._signed(icon="star", color="accent", is_favorite=True)
        self.assertEqual(self._patch(body).status_code, 200)
        self.vault.refresh_from_db()
        self.assertEqual(
            (self.vault.icon, self.vault.color, self.vault.is_favorite),
            ("star", "accent", True),
        )
        self.assertEqual(self.vault.encrypted_name, sealed("name"))

    def test_the_new_signature_replaces_the_old_one(self):
        body = self._signed(encrypted_name=sealed("renamed"))
        self._patch(body)
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.metadata_sig, body["metadata_sig"])

    def test_a_favourite_is_re_signed_like_any_other_field(self):
        response = self._patch(self._signed(is_favorite=True))
        self.assertEqual(response.status_code, 200)
        self.vault.refresh_from_db()
        self.assertTrue(self.vault.is_favorite)

    def test_a_patch_without_a_signature_is_refused(self):
        before = stored(self.vault)
        body = self._signed(icon="key")
        del body["metadata_sig"]
        response = self._patch(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.vault), before)

    def test_a_patch_without_the_signature_it_read_is_refused(self):
        before = stored(self.vault)
        body = self._signed(icon="key")
        del body["expected_sig"]
        response = self._patch(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"expected_sig": ["This field is required."]})
        self.assertEqual(stored(self.vault), before)

    def test_a_patch_with_neither_signature_names_both(self):
        before = stored(self.vault)
        response = self._patch({"icon": "key"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {"expected_sig", "metadata_sig"})
        self.assertEqual(stored(self.vault), before)

    def test_a_malformed_expected_signature_is_refused_under_its_name(self):
        before = stored(self.vault)
        for value in ("", "not base64url!", None):
            with self.subTest(value=value):
                body = self._signed(icon="key") | {"expected_sig": value}
                response = self._patch(body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["expected_sig"])
        self.assertEqual(stored(self.vault), before)

    def test_an_unsigned_rename_leaves_the_vault_alone(self):
        before = stored(self.vault)
        body = self._signed(encrypted_name=sealed("renamed"))
        body["encrypted_name"] = sealed("tampered")
        response = self._patch(body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.vault), before)

    def test_a_signature_over_the_stored_vault_does_not_cover_a_change(self):
        """The signature is over the vault as it will be stored: one made
        over what is stored now cannot carry another icon in."""
        before = stored(self.vault)
        response = self._patch(self._signed() | {"icon": "key"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.vault), before)

    def test_a_signature_by_another_account_is_refused(self):
        before = stored(self.vault)
        signature = vault_signature(
            self.other_signer, self.other_identity, self.vault, icon="key"
        )
        response = self._patch(signed_update(self.vault, signature, icon="key"))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.vault), before)

    def test_a_signature_from_another_key_version_is_refused(self):
        """key_version is inside the payload and the server takes it from the
        row: a client signing a version it invented cannot rewrite the vault."""
        before = stored(self.vault)
        body = self._signed(encrypted_name=sealed("renamed"), key_version=2)
        self.assertEqual(self._patch(body).status_code, 400)
        self.assertEqual(stored(self.vault), before)

    def test_a_body_cannot_name_another_key_version_or_owner(self):
        """Keys the update does not take are not read: the row keeps its own."""
        body = self._signed(icon="key")
        body |= {"key_version": 7, "uuid": str(uuid.uuid4()), "owner": self.other.pk}
        self.assertEqual(self._patch(body).status_code, 200)
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.key_version, 1)
        self.assertEqual(str(self.vault.uuid), VAULT_UUID)
        self.assertEqual(self.vault.owner_id, self.user.pk)

    def test_a_field_of_the_wrong_shape_is_refused_under_its_name(self):
        before = stored(self.vault)
        for name, value in (
            ("icon", "lock'; DROP"),
            ("color", "#ff0000"),
            ("is_favorite", "maybe"),
            ("encrypted_name", ""),
            ("encrypted_name", "not base64url!"),
        ):
            with self.subTest(name=name, value=value):
                response = self._patch(self._signed() | {name: value})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), [name])
        self.assertEqual(stored(self.vault), before)

    def test_a_put_is_not_offered(self):
        before = stored(self.vault)
        response = self.client.put(self.url, self._signed(icon="key"), JSON)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(stored(self.vault), before)

    def test_the_answer_is_never_cached(self):
        response = self._patch(self._signed(icon="key"))
        self.assertIn("no-store", response["Cache-Control"])

    # --- a stale tab and a race ---------------------------------------------

    def test_a_patch_made_before_another_write_is_409(self):
        """A stale tab sends the signature it read: the vault no longer
        carries it, whatever the other write changed."""
        stale = Vault.objects.get(pk=self.vault.pk)
        first = self._signed(is_favorite=True)
        self.assertEqual(self._patch(first).status_code, 200)
        landed = stored(self.vault)

        response = self._patch(self._signed(stale, icon="key"))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.vault), landed)

    def test_two_tabs_changing_the_same_field_keep_the_first_write(self):
        """The second body, laid over the vault as it is now, gives the very
        record its tab signed: the signature verifies, and only the one it
        read says the vault moved."""
        stale = Vault.objects.get(pk=self.vault.pk)
        self.assertEqual(self._patch(self._signed(icon="key")).status_code, 200)
        landed = stored(self.vault)

        response = self._patch(self._signed(stale, icon="star"))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.vault), landed)
        self.assertEqual(landed["icon"], "key")

    def test_the_current_signature_does_not_carry_a_stale_one_in(self):
        """Naming the signature the vault carries now is half of it: the new
        one still has to cover the vault as it will be stored."""
        stale = Vault.objects.get(pk=self.vault.pk)
        first = self._signed(is_favorite=True)
        self.assertEqual(self._patch(first).status_code, 200)
        landed = stored(self.vault)

        body = self._signed(stale, icon="key")
        body["expected_sig"] = landed["metadata_sig"]
        response = self._patch(body)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["metadata_sig"])
        self.assertEqual(stored(self.vault), landed)

    def test_a_vault_that_moved_is_409_before_the_signature_is_judged(self):
        Vault.objects.filter(pk=self.vault.pk).update(metadata_sig="TU9WRUQ")
        landed = stored(self.vault)
        body = self._signed(icon="key") | {"metadata_sig": "AXNpZ25hdHVyZQ"}
        response = self._patch(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.vault), landed)

    def test_a_write_landing_while_this_one_is_checked_is_409(self):
        """The check and the write are two steps: the write only lands on the
        signature that was read."""
        body = self._signed(icon="key")
        verify = vault_service.verify_signature

        def verify_then_race(*args, **kwargs):
            verify(*args, **kwargs)
            Vault.objects.filter(pk=self.vault.pk).update(
                metadata_sig="UkFDRUQ", color="accent"
            )

        with mock.patch.object(vault_service, "verify_signature", verify_then_race):
            response = self._patch(body)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.metadata_sig, "UkFDRUQ")
        self.assertEqual(self.vault.color, "accent")
        self.assertEqual(self.vault.icon, "lock")

    def _absent(self, body):
        return self._patch(body, reverse("vault-detail", args=[uuid.uuid4()]))

    def test_a_vault_deleted_while_it_is_checked_answers_like_one_never_there(self):
        body = self._signed(icon="key")
        verify = vault_service.verify_signature

        def verify_then_delete(*args, **kwargs):
            verify(*args, **kwargs)
            Vault.objects.filter(pk=self.vault.pk).delete()

        with mock.patch.object(vault_service, "verify_signature", verify_then_delete):
            response = self._patch(body)
        absent = self._absent(body)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            (response.status_code, response.content),
            (absent.status_code, absent.content),
        )

    def test_a_vault_deleted_once_it_was_written_answers_404(self):
        """The answer reads the vault again: gone by then, it is a vault that
        is not there."""
        body = self._signed(icon="key")
        update = vault_views.update_vault

        def update_then_delete(*args, **kwargs):
            update(*args, **kwargs)
            Vault.objects.filter(pk=self.vault.pk).delete()

        with mock.patch.object(vault_views, "update_vault", update_then_delete):
            response = self._patch(body)
        absent = self._absent(body)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            (response.status_code, response.content),
            (absent.status_code, absent.content),
        )

    # --- who may ----------------------------------------------------------

    def test_someone_elses_vault_answers_like_one_that_does_not_exist(self):
        theirs = make_vault(self.other)
        before = stored(theirs)
        body = self._signed(encrypted_name=sealed("renamed"))
        hidden = self._patch(body, reverse("vault-detail", args=[theirs.uuid]))
        absent = self._patch(body, reverse("vault-detail", args=[uuid.uuid4()]))
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(stored(theirs), before)

    def _shared_with_me(self):
        theirs = make_vault(self.other)
        make_key_wrap(theirs, self.user)
        return theirs

    def test_a_member_cannot_change_a_vault_they_do_not_own(self):
        theirs = self._shared_with_me()
        before = stored(theirs)
        for changes in (
            {"encrypted_name": sealed("renamed")},
            {"icon": "key"},
            {"is_favorite": True},
            {},
        ):
            with self.subTest(changes=changes):
                body = self._signed_by_its_owner(theirs, **changes)
                response = self._patch(
                    body, reverse("vault-detail", args=[theirs.uuid])
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(theirs), before)

    def test_a_member_is_refused_before_the_body_is_judged(self):
        """A signature that does not verify must not answer a member 400
        where a good one answers 403: the role decides, not the bytes."""
        theirs = self._shared_with_me()
        before = stored(theirs)
        url = reverse("vault-detail", args=[theirs.uuid])
        good = self._patch(self._signed_by_its_owner(theirs, icon="key"), url)
        self.assertEqual(good.status_code, 403)
        for label, body in (
            ("a signature that does not verify", {"metadata_sig": "AXNpZ25hdHVyZQ"}),
            ("a signature it did not read", {"expected_sig": "TU9WRUQ"}),
            ("a field of the wrong shape", {"icon": "lock'; DROP"}),
        ):
            with self.subTest(body=label):
                bad = self._patch(self._signed(theirs, icon="key") | body, url)
                self.assertEqual(
                    (bad.status_code, bad.content), (good.status_code, good.content)
                )
        for label, body in (
            ("no signature", {"icon": "key", "expected_sig": theirs.metadata_sig}),
            ("neither signature", {"icon": "key"}),
            ("nothing", {}),
        ):
            with self.subTest(body=label):
                bad = self._patch(body, url)
                self.assertEqual(
                    (bad.status_code, bad.content), (good.status_code, good.content)
                )
        self.assertEqual(stored(theirs), before)

    def test_an_owner_is_told_which_field_of_the_body_is_missing(self):
        """The other side of the refusal above: the role lets the owner in,
        so the body is what answers."""
        response = self._patch({"icon": "key", "expected_sig": "AQ"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"metadata_sig": ["This field is required."]})

    def _withdrawn(self, action_id):
        action = VaultTargetActionRegistry.get(action_id)
        return mock.patch.object(type(action), "is_available", return_value=False)

    def test_a_withdrawn_rename_is_refused(self):
        before = stored(self.vault)
        with self._withdrawn("rename"):
            response = self._patch(self._signed(encrypted_name=sealed("renamed")))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(stored(self.vault), before)

    def test_a_withdrawn_appearance_change_is_refused(self):
        before = stored(self.vault)
        with self._withdrawn("set_appearance"):
            response = self._patch(self._signed(icon="key"))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(stored(self.vault), before)

    def test_a_favourite_needs_only_the_favourite_action(self):
        with self._withdrawn("rename"), self._withdrawn("set_appearance"):
            response = self._patch(self._signed(is_favorite=True))

        self.assertEqual(response.status_code, 200)
        self.vault.refresh_from_db()
        self.assertTrue(self.vault.is_favorite)

    def test_a_field_sent_unchanged_asks_for_no_action(self):
        """What counts is what differs from the stored vault, not which keys
        the body carries."""
        body = self._signed(encrypted_name=self.vault.encrypted_name, is_favorite=True)
        with self._withdrawn("rename"):
            response = self._patch(body)

        self.assertEqual(response.status_code, 200)

    def test_a_patch_that_changes_nothing_still_counts_as_a_rename(self):
        """It re-signs the metadata, so it is not free."""
        before = stored(self.vault)
        with self._withdrawn("rename"):
            response = self._patch(self._signed())

        self.assertEqual(response.status_code, 403)
        self.assertEqual(stored(self.vault), before)

    def test_an_account_no_longer_active_cannot_change_a_vault(self):
        before = stored(self.vault)
        body = self._signed(icon="key")
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._patch(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(stored(self.vault), before)

    # --- deletion ---------------------------------------------------------

    def test_a_withdrawn_delete_is_refused(self):
        with self._withdrawn("delete"):
            response = self.client.delete(self.url)

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Vault.objects.filter(uuid=VAULT_UUID).exists())

    def test_the_owner_can_delete_their_vault(self):
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(Vault.objects.filter(uuid=VAULT_UUID).exists())
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_a_deletion_holds_what_the_vault_contains(self):
        """A cascade deletes the entries before the vault, where every other
        write takes the vault first."""
        with mock.patch.object(vault_service, "lock_contents") as lock:
            self.assertEqual(self.client.delete(self.url).status_code, 204)
        held = [set(call.args[0]) for call in lock.call_args_list]
        self.assertEqual(held, [{uuid.UUID(VAULT_UUID)}])

    def test_a_vault_whose_uuid_now_names_someone_elses_is_absent(self):
        """Deleted and minted again by another account between the lookup and
        the deletion, the uuid names a vault this request was never allowed
        to delete."""
        absent = self.client.delete(reverse("vault-detail", args=[uuid.uuid4()]))

        def reappear_as_someone_elses(vault_ids):
            Vault.objects.filter(pk=self.vault.pk).update(owner=self.other)

        with mock.patch.object(
            vault_service, "lock_contents", reappear_as_someone_elses
        ):
            response = self.client.delete(self.url)

        self.assertEqual(
            (response.status_code, response.content),
            (absent.status_code, absent.content),
        )
        self.assertEqual(Vault.objects.get(pk=self.vault.pk).owner, self.other)

    def test_deleting_a_vault_takes_its_key_wraps_with_it(self):
        VaultKeyWrap.objects.create(
            vault=self.vault,
            recipient=self.user,
            wrapped_key="AQ",
            hpke_suite=HPKE_SUITE,
        )
        self.client.delete(self.url)
        self.assertFalse(VaultKeyWrap.objects.exists())

    def test_a_member_cannot_delete_a_vault_they_do_not_own(self):
        theirs = self._shared_with_me()
        response = self.client.delete(reverse("vault-detail", args=[theirs.uuid]))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertTrue(Vault.objects.filter(uuid=theirs.uuid).exists())
        self.assertTrue(VaultKeyWrap.objects.filter(vault=theirs).exists())

    def test_deleting_someone_elses_vault_answers_404_and_changes_nothing(self):
        theirs = make_vault(self.other)
        hidden = self.client.delete(reverse("vault-detail", args=[theirs.uuid]))
        absent = self.client.delete(reverse("vault-detail", args=[uuid.uuid4()]))
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertTrue(Vault.objects.filter(uuid=theirs.uuid).exists())


class VaultEntryCountTests(TestCase):
    """What the listing shows about a vault it has not opened.

    The count is metadata the server already holds - it stores the rows - so
    answering it reveals nothing a listing request did not already imply. It
    is also the one thing about a vault's contents the client cannot work out
    without opening it.
    """

    def setUp(self):
        self.user, self.signer, self.identity = make_account()
        self.client.force_login(self.user)
        self.vault = make_vault(self.user)

    def _entry(self, vault, **overrides):
        return VaultEntry.objects.create(
            vault=vault,
            type=EntryType.LOGIN,
            encrypted_name="ct",
            encrypted_notes="",
            metadata_sig="sig",
            **overrides,
        )

    def test_an_empty_vault_counts_zero(self):
        response = self.client.get(LIST_URL)
        self.assertEqual(response.data[0]["entry_count"], 0)

    def test_entries_are_counted(self):
        for _ in range(3):
            self._entry(self.vault)
        response = self.client.get(LIST_URL)
        self.assertEqual(response.data[0]["entry_count"], 3)

    def test_a_trashed_entry_is_not_counted(self):
        """The listing says how much is in the vault, and the trash is not."""
        self._entry(self.vault)
        self._entry(self.vault, deleted_at=timezone.now())
        response = self.client.get(LIST_URL)
        self.assertEqual(response.data[0]["entry_count"], 1)

    def test_each_vault_counts_its_own_entries(self):
        other = make_vault(self.user)
        self._entry(self.vault)
        for _ in range(2):
            self._entry(other)
        counts = {
            row["uuid"]: row["entry_count"] for row in self.client.get(LIST_URL).json()
        }
        self.assertEqual(counts, {str(self.vault.uuid): 1, str(other.uuid): 2})

    def test_the_single_read_counts_too(self):
        self._entry(self.vault)
        self._entry(self.vault, deleted_at=timezone.now())
        response = self.client.get(f"{LIST_URL}/{self.vault.uuid}")
        self.assertEqual(response.json()["entry_count"], 1)

    def test_the_answer_to_a_change_carries_the_count(self):
        for _ in range(2):
            self._entry(self.vault)
        self._entry(self.vault, deleted_at=timezone.now())
        signature = vault_signature(
            self.signer, self.identity, self.vault, is_favorite=True
        )
        response = self.client.patch(
            f"{LIST_URL}/{self.vault.uuid}",
            signed_update(self.vault, signature, is_favorite=True),
            JSON,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["entry_count"], 2)

    def test_the_count_costs_no_query_per_vault(self):
        """Counting per row would put the listing back on one query per vault,
        which is the shape the listing's prefetch exists to avoid."""
        for _ in range(2):
            self._entry(self.vault)
        # A user's first request also records their presence: measure from
        # the second, the one every later request looks like.
        self.client.get(LIST_URL)
        with CaptureQueriesContext(connection) as few:
            self.client.get(LIST_URL)

        for _ in range(6):
            other = make_vault(self.user)
            self._entry(other)
        with CaptureQueriesContext(connection) as many:
            response = self.client.get(LIST_URL)

        self.assertEqual(len(response.data), 7)
        self.assertEqual(len(many), len(few))
