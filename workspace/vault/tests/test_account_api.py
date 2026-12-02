import base64
import logging
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models.query import QuerySet
from django.test import TestCase, override_settings

from workspace.common.redaction import REDACTED, SecretRedactingFilter
from workspace.vault.models import AccountIdentity, Vault, VaultKeyWrap
from workspace.vault.services import suites
from workspace.vault.tests.factories import sealed, sealed_envelope
from workspace.vault.tests.reference import ad, primitives
from workspace.vault.tests.reference.encoding import to_base64url

User = get_user_model()

ACCOUNT_URL = "/api/v1/vault/account"
FINALIZE_URL = "/api/v1/vault/account/finalize"
ROTATE_URL = "/api/v1/vault/account/rotate"


def build_identity_payload(account_uuid):
    """The body the browser posts at the end of onboarding."""
    kex = primitives.generate_kex_keypair()
    sig = primitives.generate_sig_keypair()
    kex_public = to_base64url(
        primitives.encode_public_key(kex.public_key(), primitives.PUBKEY_ALG_X25519)
    )
    sig_public = to_base64url(
        primitives.encode_public_key(sig.public_key(), primitives.PUBKEY_ALG_ED25519)
    )
    return {
        "kdf_algo": "argon2id",
        "kdf_params": {"v": "1.3", "m": 65536, "t": 3, "p": 2},
        "kex_public": kex_public,
        "sig_public": sig_public,
        "wrapped_kex_priv": sealed("wkex"),
        "wrapped_sig_priv": sealed("wsig"),
        "sig_over_kex_pub": to_base64url(
            primitives.sign_bytes(sig, ad.kex_pub_payload(account_uuid, kex_public))
        ),
    }


class AccountStartTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def _post(self):
        return self.client.post(ACCOUNT_URL, data={}, content_type="application/json")

    def test_creates_a_pending_identity_and_returns_the_salt(self):
        response = self._post()
        self.assertEqual(response.status_code, 201)
        identity = AccountIdentity.objects.get(user=self.user)
        self.assertEqual(identity.state, AccountIdentity.State.PENDING)
        self.assertEqual(response.json()["kdf_salt"], identity.kdf_salt)
        self.assertEqual(response.json()["state"], "pending")

    def test_answers_the_account_as_a_read_returns_it(self):
        created = self._post()
        read = self.client.get(ACCOUNT_URL)
        self.assertEqual(read.status_code, 200)
        self.assertEqual(created.json(), read.json())

    def test_a_pending_account_carries_no_key(self):
        body = self._post().json()
        for key in (
            "kex_public",
            "sig_public",
            "wrapped_kex_priv",
            "wrapped_sig_priv",
            "sig_over_kex_pub",
        ):
            self.assertEqual(body[key], "", key)
        self.assertIsNone(body["previous_wrapped_kex_priv"])
        self.assertIsNone(body["previous_wrapped_sig_priv"])

    def test_takes_no_body(self):
        response = self.client.post(ACCOUNT_URL)
        self.assertEqual(response.status_code, 201)

    def test_a_body_chooses_nothing(self):
        """The salt and the state are the server's: a body naming them is
        not read."""
        chosen = uuid.uuid4()
        response = self.client.post(
            ACCOUNT_URL,
            data={"kdf_salt": "CHOSEN", "state": "active", "uuid": str(chosen)},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        identity = AccountIdentity.objects.get(user=self.user)
        self.assertNotEqual(identity.uuid, chosen)
        self.assertNotEqual(identity.kdf_salt, "CHOSEN")
        self.assertEqual(identity.state, AccountIdentity.State.PENDING)

    def test_is_never_cached(self):
        self.assertEqual(self._post()["Cache-Control"], "no-store")
        self.assertEqual(self._post()["Cache-Control"], "no-store")

    def test_returns_the_identity_uuid_as_the_account_identifier(self):
        """Every associated data string the browser builds is bound to this
        value. It is the identity row's UUID, not a user id: Django's user
        primary key is an integer another account could inherit."""
        response = self._post()
        identity = AccountIdentity.objects.get(user=self.user)
        self.assertEqual(response.json()["uuid"], str(identity.uuid))

    def test_the_salt_is_thirty_two_bytes_of_base64url(self):
        self._post()
        salt = AccountIdentity.objects.get(user=self.user).kdf_salt
        raw = base64.urlsafe_b64decode(salt + "=" * (-len(salt) % 4))
        self.assertEqual(len(raw), 32)

    def test_two_accounts_do_not_share_a_salt(self):
        self._post()
        other = User.objects.create_user(username="other", password="pw")
        self.client.force_login(other)
        self._post()
        salts = set(AccountIdentity.objects.values_list("kdf_salt", flat=True))
        self.assertEqual(len(salts), 2)

    def test_is_idempotent_while_pending(self):
        """An onboarding interrupted after init has to be resumable: a second
        call returns the same salt rather than orphaning the first."""
        first = self._post()
        second = self._post()
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json(), first.json())
        self.assertEqual(second.json()["state"], "pending")
        self.assertEqual(AccountIdentity.objects.filter(user=self.user).count(), 1)

    def test_refuses_once_the_identity_is_active(self):
        """Regenerating the salt of an active account is as destructive as
        recreating the identity: the stored envelope stops being derivable and
        nothing says so until the next unlock."""
        identity = AccountIdentity.objects.create(
            user=self.user, kdf_salt="original", state=AccountIdentity.State.ACTIVE
        )
        response = self._post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        identity.refresh_from_db()
        self.assertEqual(identity.kdf_salt, "original")

    def test_a_refusal_answers_none_of_the_account(self):
        """Only the read answers the sealed keys of an account that has some."""
        AccountIdentity.objects.create(
            user=self.user,
            kdf_salt="original",
            wrapped_kex_priv="WKEX",
            state=AccountIdentity.State.ACTIVE,
        )
        page = self._post().content.decode()
        self.assertNotIn("WKEX", page)
        self.assertNotIn("original", page)

    def test_survives_a_concurrent_first_call(self):
        """`user` is a OneToOneField, so two calls that both find no identity
        and both insert make the loser raise IntegrityError - a 500 earned by
        double-clicking an onboarding button.

        The window is between the lookup and the insert, so that is where the
        competitor has to land: written from `defaults`, it would already exist
        when the lookup runs, and the retry this pins - the one inside
        get_or_create - would never be reached. It also has to land outside the
        atomic block that wraps the insert, or the savepoint rollback would
        take it back down with the losing insert.
        """
        raced = []
        original_get = QuerySet.get

        def racing_get(queryset, *args, **kwargs):
            if queryset.model is AccountIdentity and not raced:
                raced.append(True)
                try:
                    return original_get(queryset, *args, **kwargs)
                finally:
                    # bulk_create, not create: the latter would call save().
                    AccountIdentity.objects.bulk_create(
                        [AccountIdentity(user=self.user, kdf_salt="COMPETITOR")]
                    )
            return original_get(queryset, *args, **kwargs)

        with patch.object(QuerySet, "get", racing_get):
            response = self._post()

        self.assertTrue(raced)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["kdf_salt"], "COMPETITOR")
        self.assertEqual(AccountIdentity.objects.filter(user=self.user).count(), 1)

    def test_requires_authentication(self):
        self.client.logout()
        response = self._post()
        self.assertIn(response.status_code, (401, 403))
        self.assertFalse(AccountIdentity.objects.exists())


class AccountReadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def _identity(self, user):
        return AccountIdentity.objects.create(
            user=user,
            kdf_params={"m": 65536, "t": 3, "p": 2},
            kdf_salt="SALT",
            kex_public="KEX",
            sig_public="SIG",
            wrapped_kex_priv="WKEX",
            wrapped_sig_priv="WSIG",
            sig_over_kex_pub="ATTEST",
            state=AccountIdentity.State.ACTIVE,
        )

    def test_returns_an_empty_previous_envelope_as_nulls(self):
        self._identity(self.user)
        body = self.client.get(ACCOUNT_URL).json()
        for key in (
            "previous_kdf_algo",
            "previous_kdf_params",
            "previous_wrapped_kex_priv",
            "previous_wrapped_sig_priv",
        ):
            self.assertIn(key, body)
            self.assertIsNone(body[key])

    def test_returns_a_pending_previous_envelope(self):
        self._identity(self.user)
        AccountIdentity.objects.filter(user=self.user).update(
            previous_kdf_algo="argon2id",
            previous_kdf_params={"v": "1.3", "m": 65536, "t": 3, "p": 2},
            previous_wrapped_kex_priv="PREV-KEX",
            previous_wrapped_sig_priv="PREV-SIG",
        )
        body = self.client.get(ACCOUNT_URL).json()
        self.assertEqual(body["previous_wrapped_kex_priv"], "PREV-KEX")
        self.assertEqual(body["previous_wrapped_sig_priv"], "PREV-SIG")

    def test_returns_the_callers_envelope(self):
        identity = self._identity(self.user)
        response = self.client.get(ACCOUNT_URL)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["wrapped_kex_priv"], "WKEX")
        self.assertEqual(body["uuid"], str(identity.uuid))
        self.assertEqual(body["state"], "active")

    def test_is_never_cached(self):
        self._identity(self.user)
        self.assertEqual(self.client.get(ACCOUNT_URL)["Cache-Control"], "no-store")

    def test_answers_the_fifteen_keys_of_an_account(self):
        self._identity(self.user)
        self.assertEqual(
            set(self.client.get(ACCOUNT_URL).json()),
            {
                "uuid",
                "kdf_algo",
                "kdf_params",
                "kdf_salt",
                "kex_public",
                "sig_public",
                "wrapped_kex_priv",
                "wrapped_sig_priv",
                "sig_over_kex_pub",
                "previous_kdf_algo",
                "previous_kdf_params",
                "previous_wrapped_kex_priv",
                "previous_wrapped_sig_priv",
                "state",
                "updated_at",
            },
        )

    def test_an_instant_is_utc_with_a_z(self):
        self._identity(self.user)
        self.assertTrue(self.client.get(ACCOUNT_URL).json()["updated_at"].endswith("Z"))

    def test_answers_404_with_a_body_when_no_identity_exists(self):
        response = self.client.get(ACCOUNT_URL)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(list(response.json()), ["detail"])

    def test_never_returns_another_users_envelope(self):
        """Somebody else's account answers exactly like none at all."""
        nobody = self.client.get(ACCOUNT_URL)
        self._identity(self.other)
        somebody = self.client.get(ACCOUNT_URL)
        self.assertEqual(somebody.status_code, 404)
        self.assertEqual(
            (somebody.status_code, somebody.content),
            (nobody.status_code, nobody.content),
        )

    def test_ignores_an_unknown_or_malformed_query_parameter(self):
        """These endpoints route on request.user alone, so a stray parameter
        is ignored rather than parsed - and never a 500. The posture PR 6
        inherits, when vault UUIDs start appearing in query strings."""
        self._identity(self.user)
        response = self.client.get(ACCOUNT_URL + "?user=not-a-uuid&page=%00")
        self.assertEqual(response.status_code, 200)

    @override_settings(DEBUG=True)
    def test_a_crash_renders_no_secret_on_the_technical_500_page(self):
        """A traceback renders every frame's locals, and this response is
        nothing but key material. Pinned at the two places it can break: here,
        where the view's own locals hold the identity row, and below, inside
        the serializer where the assembled envelope lives."""
        self._identity(self.user)
        self.client.raise_request_exception = False
        with patch(
            "workspace.vault.views.account.AccountSerializer",
            side_effect=RuntimeError("boom"),
        ):
            response = self.client.get(ACCOUNT_URL)

        self.assertEqual(response.status_code, 500)
        self.assertNotIn("WKEX", response.content.decode())

    @override_settings(DEBUG=True)
    def test_a_crash_inside_the_serializer_renders_no_secret_either(self):
        """The frames under .data are DRF's own, and they hold the assembled
        dict of wrapped keys under names - ret, attribute, value - that name
        matching cannot flag. Only the decorator reaches them."""
        self._identity(self.user)
        self.client.raise_request_exception = False
        with patch(
            "workspace.common.serializers.InstantField.to_representation",
            side_effect=RuntimeError("boom"),
        ):
            response = self.client.get(ACCOUNT_URL)

        self.assertEqual(response.status_code, 500)
        self.assertNotIn("WKEX", response.content.decode())

    def test_requires_authentication(self):
        self._identity(self.user)
        self.client.logout()
        self.assertIn(self.client.get(ACCOUNT_URL).status_code, (401, 403))


class AccountFinalizeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        self.client.force_login(self.user)
        self.identity = AccountIdentity.objects.create(user=self.user, kdf_salt="SALT")
        self.payload = build_identity_payload(str(self.identity.uuid))

    def tearDown(self):
        cache.clear()

    def _post(self, payload=None):
        return self.client.post(
            FINALIZE_URL,
            data=self.payload if payload is None else payload,
            content_type="application/json",
        )

    def test_activates_the_identity(self):
        response = self._post()
        self.assertEqual(response.status_code, 204)
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.state, AccountIdentity.State.ACTIVE)
        self.assertEqual(self.identity.kex_public, self.payload["kex_public"])
        self.assertEqual(
            self.identity.wrapped_sig_priv, self.payload["wrapped_sig_priv"]
        )

    def test_answers_nothing(self):
        """An action is never a second way to read the sealed keys."""
        response = self._post()
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_keeps_the_same_row_and_the_same_salt(self):
        original_pk = self.identity.pk
        self._post()
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.pk, original_pk)
        self.assertEqual(self.identity.kdf_salt, "SALT")
        self.assertEqual(AccountIdentity.objects.filter(user=self.user).count(), 1)

    def test_refuses_an_attestation_bound_to_another_account(self):
        payload = build_identity_payload("0192f3a4-9999-7d8e-9f01-23456789abcd")
        response = self._post(payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["sig_over_kex_pub"])
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.state, AccountIdentity.State.PENDING)
        self.assertEqual(self.identity.kex_public, "")

    def test_refuses_a_signature_that_does_not_verify(self):
        payload = dict(self.payload)
        payload["sig_over_kex_pub"] = build_identity_payload(str(self.identity.uuid))[
            "sig_over_kex_pub"
        ]
        response = self._post(payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["sig_over_kex_pub"])
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.state, AccountIdentity.State.PENDING)

    def test_refuses_an_unsigned_payload(self):
        payload = dict(self.payload)
        payload["sig_over_kex_pub"] = ""
        response = self._post(payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["sig_over_kex_pub"])
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.state, AccountIdentity.State.PENDING)

    def test_refuses_a_sig_public_labelled_as_a_kex_key(self):
        payload = dict(self.payload)
        sig = primitives.generate_sig_keypair()
        payload["sig_public"] = to_base64url(
            bytes([primitives.PUBKEY_ALG_X25519])
            + primitives.public_bytes(sig.public_key())
        )
        self.assertEqual(self._post(payload).status_code, 400)

    def test_refuses_a_second_finalize(self):
        """Re-finalizing would overwrite the sealed private keys with a fresh
        pair, and every existing key wrap points at the old one."""
        self._post()
        response = self._post(build_identity_payload(str(self.identity.uuid)))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.kex_public, self.payload["kex_public"])

    def test_refuses_a_finalize_that_lost_a_race(self):
        """The state check and the write are not one step. Attestation
        verification sits in the window between them, so activating the row
        from there reproduces the interleaving deterministically: without an
        atomic guard the loser overwrites the winner's sealed private keys,
        and every key wrap the winner made is orphaned."""
        winner = build_identity_payload(str(self.identity.uuid))

        def activate_meanwhile(*args, **kwargs):
            AccountIdentity.objects.filter(pk=self.identity.pk).update(
                state=AccountIdentity.State.ACTIVE, **winner
            )

        with patch(
            "workspace.vault.views.account.verify_kex_pub_attestation",
            side_effect=activate_meanwhile,
        ):
            response = self._post()

        self.assertEqual(response.status_code, 409)
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.kex_public, winner["kex_public"])
        self.assertEqual(self.identity.wrapped_kex_priv, winner["wrapped_kex_priv"])

    def test_answers_404_without_an_account(self):
        AccountIdentity.objects.all().delete()
        response = self._post()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertFalse(AccountIdentity.objects.exists())

    def test_requires_authentication(self):
        self.client.logout()
        self.assertIn(self._post().status_code, (401, 403))
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.state, AccountIdentity.State.PENDING)

    @override_settings(DEBUG=True)
    def test_a_crash_renders_no_secret_on_the_technical_500_page(self):
        """The body reaches this view as request.data, so it lives in the
        frame's locals rather than in request.POST - and a traceback renders
        every frame's locals."""
        self.client.raise_request_exception = False
        with patch(
            "workspace.vault.views.account.verify_kex_pub_attestation",
            side_effect=RuntimeError("boom"),
        ):
            response = self._post()

        self.assertEqual(response.status_code, 500)
        page = response.content.decode()
        for value in (
            self.payload["wrapped_kex_priv"],
            self.payload["wrapped_sig_priv"],
        ):
            self.assertNotIn(value, page)

    def test_the_request_itself_writes_no_wrapped_key_to_a_logger(self):
        """No redaction involved: assertLogs swaps the logger's handlers, and
        the filter lives on the console handler, so nothing here runs it. What
        this pins is that the endpoint never hands the body to a logger at all
        - the case the filter exists to survive, not to excuse."""
        with self.assertLogs("django", level="DEBUG") as captured:
            self._post()
            logging.getLogger("django").debug("finalize done")
        blob = str(captured.output)
        for value in (
            self.payload["wrapped_kex_priv"],
            self.payload["wrapped_sig_priv"],
        ):
            self.assertNotIn(value, blob)

    def test_the_filter_hides_a_wrapped_key_that_does_reach_a_log_line(self):
        """The other half, and the one that needs the filter put back onto the
        handler assertLogs installs in place of the console one."""
        logger = logging.getLogger("django")
        with self.assertLogs(logger, level="DEBUG") as captured:
            logger.handlers[0].addFilter(SecretRedactingFilter())
            logger.debug("finalize body %s", self.payload)
        blob = str(captured.output)
        self.assertNotIn(self.payload["wrapped_kex_priv"], blob)
        self.assertIn(REDACTED, blob)


class AccountRotateTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        self.client.force_login(self.user)
        _, self.params = suites.current_kdf()
        self.identity = AccountIdentity.objects.create(
            user=self.user,
            kdf_algo="argon2id",
            kdf_params=self.params,
            kdf_salt="SALT",
            kex_public="KEX",
            sig_public="SIG",
            wrapped_kex_priv=sealed_envelope("old-kex", 1),
            wrapped_sig_priv=sealed_envelope("old-sig", 1),
            sig_over_kex_pub="ATTEST",
            state=AccountIdentity.State.ACTIVE,
        )
        self.vault = Vault.objects.create(
            owner=self.user, encrypted_name="NAME", metadata_sig="SIG"
        )
        self.wrap = VaultKeyWrap.objects.create(
            vault=self.vault,
            recipient=self.user,
            wrapped_key="WRAPPED",
            key_version=1,
            hpke_suite={"kem_id": 32, "kdf_id": 1, "aead_id": 2, "mode": 0},
        )
        self.body = self._body("new")

    def tearDown(self):
        cache.clear()

    def _body(self, label, expected=None):
        return {
            "kdf_algo": "argon2id",
            "kdf_params": dict(self.params),
            "wrapped_kex_priv": sealed_envelope(f"{label}-kex"),
            "wrapped_sig_priv": sealed_envelope(f"{label}-sig"),
            "expected_wrapped_kex_priv": expected
            or AccountIdentity.objects.get(pk=self.identity.pk).wrapped_kex_priv,
        }

    def _post(self, body=None):
        return self.client.post(
            ROTATE_URL,
            data=self.body if body is None else body,
            content_type="application/json",
        )

    def test_a_proven_envelope_becomes_the_previous_one(self):
        old_kex = self.identity.wrapped_kex_priv
        old_sig = self.identity.wrapped_sig_priv
        self.assertEqual(self._post().status_code, 204)
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.wrapped_kex_priv, self.body["wrapped_kex_priv"])
        self.assertEqual(self.identity.wrapped_sig_priv, self.body["wrapped_sig_priv"])
        self.assertEqual(self.identity.previous_wrapped_kex_priv, old_kex)
        self.assertEqual(self.identity.previous_wrapped_sig_priv, old_sig)
        self.assertEqual(self.identity.previous_kdf_algo, "argon2id")
        self.assertEqual(self.identity.previous_kdf_params, self.params)

    def _age_the_envelope(self):
        """Gives the stored envelope a kdf that no rotation can write, so every
        one of the four previous columns tells the original envelope apart from
        a rotated one."""
        older = {**self.params, "m": self.params["m"] // 4}
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            kdf_algo="argon2i", kdf_params=older
        )
        return AccountIdentity.objects.get(pk=self.identity.pk)

    def _assert_previous_is(self, original):
        self.identity.refresh_from_db()
        self.assertEqual(
            self.identity.previous_wrapped_kex_priv, original.wrapped_kex_priv
        )
        self.assertEqual(
            self.identity.previous_wrapped_sig_priv, original.wrapped_sig_priv
        )
        self.assertEqual(self.identity.previous_kdf_algo, original.kdf_algo)
        self.assertEqual(self.identity.previous_kdf_params, original.kdf_params)

    def test_an_unproven_envelope_never_replaces_the_previous_one(self):
        """The previous slot holds the last envelope an unlock opened. A second
        rotation before any unlock replaces the unproven current one only."""
        original = self._age_the_envelope()
        self.assertEqual(self._post(self._body("first")).status_code, 204)
        second = self._body("second")
        self.assertEqual(self._post(second).status_code, 204)
        self._assert_previous_is(original)
        self.assertEqual(self.identity.wrapped_kex_priv, second["wrapped_kex_priv"])

    def test_a_stale_expected_envelope_is_409_and_writes_nothing(self):
        before = AccountIdentity.objects.filter(pk=self.identity.pk).values().get()
        body = self._body("late", expected=sealed_envelope("someone-else"))
        response = self._post(body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(
            AccountIdentity.objects.filter(pk=self.identity.pk).values().get(), before
        )

    def test_two_rotations_from_the_same_read_land_once(self):
        original = self._age_the_envelope()
        first = self._body("tab-a")
        second = self._body("tab-b", expected=first["expected_wrapped_kex_priv"])
        self.assertEqual(self._post(first).status_code, 204)
        self.assertEqual(self._post(second).status_code, 409)
        self._assert_previous_is(original)
        self.assertEqual(self.identity.wrapped_kex_priv, first["wrapped_kex_priv"])

    def test_refuses_params_other_than_the_current_ones(self):
        for params in (
            {**self.params, "m": self.params["m"] * 2},
            {**self.params, "p": float(self.params["p"])},
            {**self.params, "t": True}
            if self.params["t"] == 1
            else {**self.params, "t": str(self.params["t"])},
            {**self.params, "extra": 1},
        ):
            with self.subTest(params=params):
                response = self._post({**self.body, "kdf_params": params})
                self.assertEqual(response.status_code, 400)
        self.identity.refresh_from_db()
        self.assertIsNone(self.identity.previous_wrapped_kex_priv)

    def test_refuses_a_kdf_that_is_not_the_current_one(self):
        self.assertEqual(
            self._post({**self.body, "kdf_algo": "scrypt"}).status_code, 400
        )

    def test_refuses_an_envelope_ciphertext_not_under_the_current_suite(self):
        for name, value in (
            ("wrapped_kex_priv", sealed_envelope("x", 1)),
            ("wrapped_sig_priv", sealed("x")),  # hkdf byte, key version 1
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self._post({**self.body, name: value}).status_code, 400
                )
        self.identity.refresh_from_db()
        self.assertIsNone(self.identity.previous_wrapped_kex_priv)

    def test_updates_the_row_in_place_rather_than_recreating_it(self):
        original_uuid = self.identity.uuid
        self.assertEqual(self._post().status_code, 204)
        identities = AccountIdentity.objects.filter(user=self.user)
        self.assertEqual(identities.count(), 1)
        self.assertEqual(identities.get().uuid, original_uuid)

    def test_answers_nothing(self):
        """Neither the envelope written nor the one it replaced."""
        response = self._post()
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")

    def test_keeps_every_key_wrap(self):
        self.assertEqual(self._post().status_code, 204)
        self.wrap.refresh_from_db()
        self.assertEqual(self.wrap.wrapped_key, "WRAPPED")

    def test_never_touches_the_public_keys_or_the_salt(self):
        response = self._post(
            {
                **self.body,
                "kex_public": "ATTACKER-KEX",
                "sig_public": "ATTACKER-SIG",
                "kdf_salt": "ATTACKER-SALT",
                "sig_over_kex_pub": "ATTACKER-ATTEST",
                "state": "pending",
            }
        )
        self.assertEqual(response.status_code, 204)
        self.identity.refresh_from_db()
        self.assertEqual(self.identity.kex_public, "KEX")
        self.assertEqual(self.identity.sig_public, "SIG")
        self.assertEqual(self.identity.kdf_salt, "SALT")
        self.assertEqual(self.identity.sig_over_kex_pub, "ATTEST")
        self.assertEqual(self.identity.state, AccountIdentity.State.ACTIVE)

    def test_refuses_a_body_missing_the_expected_envelope(self):
        body = dict(self.body)
        del body["expected_wrapped_kex_priv"]
        self.assertEqual(self._post(body).status_code, 400)

    def test_answers_409_when_the_identity_is_still_pending(self):
        AccountIdentity.objects.filter(user=self.user).update(
            state=AccountIdentity.State.PENDING
        )
        before = AccountIdentity.objects.filter(pk=self.identity.pk).values().get()
        response = self._post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(
            AccountIdentity.objects.filter(pk=self.identity.pk).values().get(), before
        )

    def test_answers_404_without_an_identity(self):
        VaultKeyWrap.objects.all().delete()
        Vault.objects.all().delete()
        AccountIdentity.objects.all().delete()
        response = self._post()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(list(response.json()), ["detail"])

    def test_refuses_a_pending_account_before_validating_the_body(self):
        AccountIdentity.objects.filter(user=self.user).update(
            state=AccountIdentity.State.PENDING
        )
        self.assertEqual(
            self._post({**self.body, "kdf_algo": "scrypt"}).status_code, 409
        )

    def test_never_touches_another_users_identity(self):
        before = AccountIdentity.objects.filter(pk=self.identity.pk).values().get()
        other = User.objects.create_user(username="other", password="pw")
        self.client.force_login(other)
        self.assertEqual(self._post().status_code, 404)
        self.assertEqual(
            AccountIdentity.objects.filter(pk=self.identity.pk).values().get(), before
        )

    def test_the_response_is_never_cached(self):
        self.assertEqual(self._post()["Cache-Control"], "no-store")

    def test_requires_authentication(self):
        self.client.logout()
        self.assertIn(self._post().status_code, (401, 403))


CONFIRM_URL = "/api/v1/vault/account/confirm"


class AccountConfirmTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        self.client.force_login(self.user)
        _, params = suites.current_kdf()
        self.identity = AccountIdentity.objects.create(
            user=self.user,
            kdf_algo="argon2id",
            kdf_params=params,
            kdf_salt="SALT",
            kex_public="KEX",
            sig_public="SIG",
            wrapped_kex_priv=sealed_envelope("new-kex"),
            wrapped_sig_priv=sealed_envelope("new-sig"),
            sig_over_kex_pub="ATTEST",
            state=AccountIdentity.State.ACTIVE,
            previous_kdf_algo="argon2id",
            previous_kdf_params=params,
            previous_wrapped_kex_priv=sealed_envelope("old-kex", 1),
            previous_wrapped_sig_priv=sealed_envelope("old-sig", 1),
        )

    def tearDown(self):
        cache.clear()

    def _post(self, value):
        return self.client.post(
            CONFIRM_URL,
            data={"wrapped_kex_priv": value},
            content_type="application/json",
        )

    def test_clears_the_previous_envelope_once_the_current_one_opened(self):
        response = self._post(self.identity.wrapped_kex_priv)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.identity.refresh_from_db()
        self.assertIsNone(self.identity.previous_kdf_algo)
        self.assertIsNone(self.identity.previous_kdf_params)
        self.assertIsNone(self.identity.previous_wrapped_kex_priv)
        self.assertIsNone(self.identity.previous_wrapped_sig_priv)
        self.assertEqual(self.identity.wrapped_kex_priv, sealed_envelope("new-kex"))

    def test_keeps_it_when_the_current_one_moved_since(self):
        response = self._post(sealed_envelope("what-another-tab-opened"))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.identity.refresh_from_db()
        self.assertEqual(
            self.identity.previous_wrapped_kex_priv, sealed_envelope("old-kex", 1)
        )

    def test_is_idempotent(self):
        self._post(self.identity.wrapped_kex_priv)
        self.assertEqual(self._post(self.identity.wrapped_kex_priv).status_code, 204)

    def test_answers_409_while_the_identity_is_pending(self):
        AccountIdentity.objects.filter(pk=self.identity.pk).update(
            state=AccountIdentity.State.PENDING
        )
        response = self._post(self.identity.wrapped_kex_priv)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.json()), ["detail"])
        self.identity.refresh_from_db()
        self.assertIsNotNone(self.identity.previous_wrapped_kex_priv)

    def test_answers_404_without_an_identity(self):
        AccountIdentity.objects.all().delete()
        response = self._post(sealed_envelope("new-kex"))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(list(response.json()), ["detail"])

    def test_refuses_a_body_without_the_envelope_opened(self):
        response = self.client.post(
            CONFIRM_URL, data={}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["wrapped_kex_priv"])
        self.identity.refresh_from_db()
        self.assertIsNotNone(self.identity.previous_wrapped_kex_priv)

    def test_never_touches_another_users_identity(self):
        other = User.objects.create_user(username="other", password="pw")
        self.client.force_login(other)
        self.assertEqual(self._post(self.identity.wrapped_kex_priv).status_code, 404)
        self.identity.refresh_from_db()
        self.assertIsNotNone(self.identity.previous_wrapped_kex_priv)

    def test_the_response_is_never_cached(self):
        self.assertEqual(
            self._post(self.identity.wrapped_kex_priv)["Cache-Control"], "no-store"
        )

    def test_requires_authentication(self):
        self.client.logout()
        self.assertIn(
            self._post(self.identity.wrapped_kex_priv).status_code, (401, 403)
        )
