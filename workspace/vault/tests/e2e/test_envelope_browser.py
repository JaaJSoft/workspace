"""The account envelope in a real browser: the derivation switch, the
fallback to the previous envelope, the master password change and the
recovery key replacement.

The derivation switch runs under the test bundle with lighter Argon2
parameters than production, so the account onboards under the production
parameters first and unlocks under the switched ones.
"""

import re

from django.contrib.auth import get_user_model
from django.test import override_settings

from workspace.common.tests.e2e.base import stub_global_sse
from workspace.vault.models import AccountIdentity, Vault
from workspace.vault.services import suites
from workspace.vault.tests.factories import sealed_envelope

from .test_browser import CORPUS_ROUTE, GOOD_PASSWORD, SIDEBAR, VaultBrowserCase

LIGHT_PARAMS = {"v": "1.3", "m": 16384, "t": 1, "p": 1}
LIGHT_KDF = {"kdf": {"argon2id": {"params": LIGHT_PARAMS}}}
PREVIOUS_PASSWORD_NOTICE = "text=Unlocked with your previous password"
ENVELOPE_COLUMNS = (
    "kdf_algo",
    "kdf_params",
    "wrapped_kex_priv",
    "wrapped_sig_priv",
    "previous_kdf_algo",
    "previous_kdf_params",
    "previous_wrapped_kex_priv",
    "previous_wrapped_sig_priv",
)
ROTATE_ROUTE = "**/api/v1/vault/account/rotate"
ENVELOPE_ROUTE = "**/api/v1/vault/account"
# The start of what the unlock form and the two dialogs say when the account
# did not open with a key the device remembers: the password or that key.
REMEMBERED_KEY_REFUSED = "text=That did not open this account"


def _envelope(user):
    return AccountIdentity.objects.filter(user=user).values(*ENVELOPE_COLUMNS).get()


class EnvelopeBrowserCase(VaultBrowserCase):
    def _unlock_and_settle(self, page=None):
        page = page or self.page
        page.reload()
        self._unlock_on(page)
        self._wait_unlocked(page)
        page.evaluate("() => window.vaultSession.envelopeWrites()")

    def _unlock_on(self, page, password=GOOD_PASSWORD):
        """Unlock *page*, typing the recovery key only where the device does
        not remember it - a second browser context never does."""
        page.wait_for_selector("input[autocomplete='current-password']")
        page.fill("input[autocomplete='current-password']", password)
        secret = page.locator("input[spellcheck='false']")
        if (
            secret.count()
            and secret.first.is_visible()
            and not secret.first.input_value()
        ):
            secret.first.fill(self.secret)
        page.click("button:has-text('Unlock')")

    def _wait_unlocked(self, page):
        page.wait_for_function(
            "() => window.vaultSession && window.vaultSession.isUnlocked()",
            timeout=60000,
        )

    def _wait_locked(self, page):
        page.wait_for_function(
            "() => window.vaultSession && !window.vaultSession.isUnlocked()",
            timeout=60000,
        )

    def _remembered(self, page=None):
        return (page or self.page).evaluate(
            "() => window.vaultSession.rememberedSecret()"
        )

    def _remember_a_stale_key(self):
        """What a device holds once the key was replaced from another one: a
        well-formed key that no longer opens the account."""
        return self.page.evaluate(
            """() => {
                const stale = window.vaultCrypto.crockfordEncode(new Uint8Array(32).fill(7));
                window.vaultSession.rememberDevice(stale);
                return stale;
            }"""
        )

    def _rotate_requests(self):
        seen = []
        self.page.on(
            "request",
            lambda request: (
                seen.append(request.url)
                if request.method == "POST" and request.url.endswith("/account/rotate")
                else None
            ),
        )
        return seen

    def _second_page(self):
        """The same account, signed in on another device."""
        context = self.browser.new_context()
        context.add_cookies(self.context.cookies())
        stub_global_sse(context)
        page = context.new_page()
        page.route(
            CORPUS_ROUTE,
            lambda route: route.fulfill(
                status=200, body="0000000000000000000000000000000000000:1\n"
            ),
        )
        self.addCleanup(context.close)
        page.goto(f"{self.live_server_url}/vault")
        return page


@override_settings(VAULT_TEST_MANIFEST=LIGHT_KDF)
class KdfParamsSwitchBrowserTests(EnvelopeBrowserCase):
    def setUp(self):
        super().setUp()
        with override_settings(VAULT_TEST_MANIFEST=None):
            self._open_vault()
            self.production_params = suites.current_kdf()[1]

    def test_nothing_changes_before_an_unlock(self):
        before = _envelope(self.user)
        self.page.reload()
        self.page.wait_for_selector("input[autocomplete='current-password']")
        self.assertEqual(_envelope(self.user), before)

    def test_one_unlock_rewraps_under_the_new_params_and_keeps_the_old_envelope(self):
        before = _envelope(self.user)
        self._unlock_and_settle()
        after = _envelope(self.user)
        self.assertEqual(after["kdf_params"], LIGHT_PARAMS)
        self.assertNotEqual(after["wrapped_kex_priv"], before["wrapped_kex_priv"])
        self.assertEqual(after["previous_kdf_params"], self.production_params)
        self.assertEqual(after["previous_wrapped_kex_priv"], before["wrapped_kex_priv"])
        self.assertEqual(after["previous_wrapped_sig_priv"], before["wrapped_sig_priv"])

    def test_the_next_unlock_confirms_with_the_same_password(self):
        self._unlock_and_settle()
        rewrapped = _envelope(self.user)
        self._unlock_and_settle()
        confirmed = _envelope(self.user)
        self.assertEqual(confirmed["wrapped_kex_priv"], rewrapped["wrapped_kex_priv"])
        self.assertIsNone(confirmed["previous_wrapped_kex_priv"])
        self.assertIsNone(confirmed["previous_kdf_params"])

    def test_a_broken_current_envelope_falls_back_and_writes_nothing(self):
        self._unlock_and_settle()
        AccountIdentity.objects.filter(user=self.user).update(
            wrapped_kex_priv=sealed_envelope("written-by-a-faulty-client")
        )
        broken = _envelope(self.user)
        self._unlock_and_settle()
        self.assertTrue(
            self.page.evaluate("() => window.vaultSession.openedWithPrevious()")
        )
        self.page.wait_for_selector(PREVIOUS_PASSWORD_NOTICE)
        self.assertEqual(_envelope(self.user), broken)

    def test_an_account_that_never_unlocks_stays_byte_for_byte(self):
        """A second identity row: it never opens, so its keys need not be
        real - only that nothing touched it."""
        other = get_user_model().objects.create_user(username="away", password="pw")
        AccountIdentity.objects.create(
            user=other,
            kdf_algo="argon2id",
            kdf_params=self.production_params,
            kdf_salt="U0FMVA",
            kex_public="KEX",
            sig_public="SIG",
            wrapped_kex_priv=sealed_envelope("away-kex", 1),
            wrapped_sig_priv=sealed_envelope("away-sig", 1),
            sig_over_kex_pub="ATTEST",
            state=AccountIdentity.State.ACTIVE,
        )
        away_before = _envelope(other)
        self._unlock_and_settle()
        self.assertEqual(_envelope(self.user)["kdf_params"], LIGHT_PARAMS)
        self.assertEqual(_envelope(other), away_before)

    def test_a_cut_rewrap_leaves_the_envelope_and_the_next_unlock_finishes(self):
        before = _envelope(self.user)
        self.page.route(ROTATE_ROUTE, lambda route: route.abort())
        self._unlock_and_settle()
        self.assertEqual(_envelope(self.user), before)
        self.page.unroute(ROTATE_ROUTE)
        self._unlock_and_settle()
        self.assertEqual(_envelope(self.user)["kdf_params"], LIGHT_PARAMS)


NEW_PASSWORD = "orbit-lantern-pebble-quartz-71"
# The start of the wrong-password reason the unlock screen reports.
WRONG_PASSWORD_MESSAGE = "text=That master password does not open this account"


class PasswordChangeBrowserTests(EnvelopeBrowserCase):
    def setUp(self):
        super().setUp()
        self._open_vault()

    def _fill_dialog(self, current=GOOD_PASSWORD, new=NEW_PASSWORD):
        self.page.click(".drawer-side >> text=Change password")
        self.page.fill("[data-testid=password-current]", current)
        self.page.fill("[data-testid=password-new]", new)
        self.page.fill("[data-testid=password-confirm]", new)
        self.page.wait_for_selector(
            "[data-testid=password-submit]:not([disabled])", timeout=15000
        )

    def test_the_old_password_works_until_the_new_one_unlocks(self):
        before = _envelope(self.user)
        self._fill_dialog()
        self.page.click("[data-testid=password-submit]")
        self.page.wait_for_selector("text=Password changed", timeout=60000)
        changed = _envelope(self.user)
        self.assertNotEqual(changed["wrapped_kex_priv"], before["wrapped_kex_priv"])
        self.assertEqual(
            changed["previous_wrapped_kex_priv"], before["wrapped_kex_priv"]
        )
        self.assertEqual(
            changed["previous_wrapped_sig_priv"], before["wrapped_sig_priv"]
        )
        self.assertFalse(self.page.evaluate("() => window.vaultSession.isUnlocked()"))

        # Before the confirmation: the old password still opens, from another
        # device, and writes nothing.
        elsewhere = self._second_page()
        self._unlock_on(elsewhere, GOOD_PASSWORD)
        self._wait_unlocked(elsewhere)
        elsewhere.wait_for_selector(PREVIOUS_PASSWORD_NOTICE)
        elsewhere.evaluate("() => window.vaultSession.envelopeWrites()")
        self.assertEqual(_envelope(self.user), changed)

        # The new password opens and confirms.
        self._unlock_on(self.page, NEW_PASSWORD)
        self._wait_unlocked(self.page)
        self.page.evaluate("() => window.vaultSession.envelopeWrites()")
        confirmed = _envelope(self.user)
        self.assertEqual(confirmed["wrapped_kex_priv"], changed["wrapped_kex_priv"])
        self.assertIsNone(confirmed["previous_wrapped_kex_priv"])

        # After it, the old password is only a wrong password.
        later = self._second_page()
        self._unlock_on(later, GOOD_PASSWORD)
        later.wait_for_selector(WRONG_PASSWORD_MESSAGE, timeout=60000)
        self.assertFalse(later.evaluate("() => window.vaultSession.isUnlocked()"))

    def test_a_reseal_that_does_not_reread_sends_nothing(self):
        seen = self._rotate_requests()
        self._fill_dialog()
        # From now on every seal encrypts its plaintext with one bit flipped.
        # The ciphertext is valid and opens - to another key than the one
        # handed in - so only comparing the reread with the original catches
        # it, and that must happen before any request leaves. A flipped
        # ciphertext byte would not do: it fails the open itself.
        self.page.evaluate(
            """() => {
                const real = window.vaultCrypto.seal;
                window.vaultCrypto.seal = (key, plaintext, ...rest) => {
                    const altered = new Uint8Array(plaintext);
                    altered[0] ^= 1;
                    return real(key, altered, ...rest);
                };
            }"""
        )
        before = _envelope(self.user)
        self.page.click("[data-testid=password-submit]")
        # Either outcome ends the wait, so a rotation that did go out is
        # reported as one rather than as a timeout.
        refused = self.page.get_by_text("The new password could not be applied")
        refused.or_(self.page.get_by_text("Password changed")).first.wait_for(
            timeout=60000
        )
        self.assertEqual(seen, [])
        self.assertTrue(refused.is_visible())
        self.assertEqual(_envelope(self.user), before)

    def test_a_wrong_current_password_sends_nothing(self):
        seen = self._rotate_requests()
        before = _envelope(self.user)
        self._fill_dialog(current="not-the-password-at-all")
        self.page.click("[data-testid=password-submit]")
        # The device remembers the key, which the user cannot see: the dialog
        # cannot say which of the two failed.
        self.page.wait_for_selector(REMEMBERED_KEY_REFUSED, timeout=60000)
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)

    def test_a_change_made_with_a_typed_key_drops_the_stale_one_the_device_held(self):
        stale = self._remember_a_stale_key()
        self._fill_dialog()
        self.assertEqual(self.page.locator("[data-testid=password-secret]").count(), 0)
        self.page.click("[data-testid=password-submit]")
        self.page.wait_for_selector(REMEMBERED_KEY_REFUSED, timeout=60000)
        self.assertEqual(self._remembered(), stale)

        # The device's key is set aside, not printed, and stays where it is
        # until a key is proved right.
        self.page.click("[data-testid=password-another-key]")
        field = self.page.locator("[data-testid=password-secret]")
        field.wait_for()
        self.assertEqual(field.input_value(), "")
        self.page.wait_for_function(
            "() => document.activeElement.matches('[data-testid=password-secret]')"
        )
        self.assertEqual(self._remembered(), stale)
        field.fill(self.secret)
        self.page.click("[data-testid=password-submit]:not([disabled])")
        self.page.wait_for_selector("text=Password changed", timeout=60000)

        # The gate that follows asks for the key, empty, instead of offering
        # the stale one with the new password.
        self.assertIsNone(self._remembered())
        gate_field = self.page.locator("input[spellcheck='false']")
        gate_field.wait_for()
        self.assertEqual(gate_field.input_value(), "")
        self._unlock_on(self.page, NEW_PASSWORD)
        self._wait_unlocked(self.page)


RECOVERY_KEY = "[data-recovery-key]"
KEY_REPLACED_NOTICE = "text=Recovery key replaced"
KEY_DISCARDED_NOTICE = "[data-testid=recovery-notice][data-notice=discarded]"
KEY_UNSETTLED_NOTICE = "[data-testid=recovery-notice][data-notice=unsettled]"
KEY_LANDED_NOTICE = "[data-testid=recovery-notice][data-notice=landed]"
KEY_SUPERSEDED_NOTICE = "[data-testid=recovery-notice][data-notice=superseded]"


class RecoveryKeyBrowserTests(EnvelopeBrowserCase):
    """The device remembers the key onboarding drew (``_onboard`` ticks the
    box), so the dialog asks for the master password alone unless a test
    makes the device forget."""

    def setUp(self):
        super().setUp()
        self._open_vault()

    def _ask_for_the_dialog(self):
        # By role and whole name: the Preferences panel of the same sidebar
        # has a paragraph about the recovery key, and a text match finds it
        # first. The second name is the row's tooltip, on the collapsed rail.
        self.page.locator(SIDEBAR).get_by_role(
            "button", name=re.compile(r"^(?:Recovery key|Replace your recovery key)$")
        ).click()

    def _open_dialog(self):
        self._ask_for_the_dialog()
        self.page.wait_for_selector("[data-testid=recovery-password]")

    def _draw_a_new_key(self, password=GOOD_PASSWORD):
        """Walk the first step and return the key the second one shows."""
        self._open_dialog()
        self.page.fill("[data-testid=recovery-password]", password)
        self.page.click("[data-testid=recovery-prepare]")
        self.page.wait_for_selector(RECOVERY_KEY, timeout=60000)
        return self.page.inner_text(RECOVERY_KEY)

    def _confirm(self):
        self.page.check("[data-testid=recovery-acknowledged]")
        self.page.click("[data-testid=recovery-replace]")

    def _unlock_with(self, page, secret, password=GOOD_PASSWORD):
        """Unlock *page* with a key typed by hand, whatever the field held."""
        page.wait_for_selector("input[autocomplete='current-password']")
        page.fill("input[autocomplete='current-password']", password)
        page.fill("input[spellcheck='false']", secret)
        page.click("button:has-text('Unlock')")

    def test_the_old_key_works_until_the_new_one_unlocks(self):
        before = _envelope(self.user)
        seen = self._rotate_requests()
        new_secret = self._draw_a_new_key()
        self.assertNotEqual(new_secret, self.secret)
        # The step that held the focus is gone; the key takes it, inside the
        # dialog, rather than leaving it on the page behind.
        self.page.wait_for_function(
            "() => document.activeElement.matches('[data-recovery-key]')"
        )

        # The key is on screen and its kit can be saved, and nothing has been
        # sent: a page lost here must leave the account as it was.
        with self.page.expect_download(timeout=60000) as download:
            self.page.click("[data-testid=recovery-kit]")
        self.assertEqual(download.value.suggested_filename, "vault-emergency-kit.pdf")
        self.assertIn(new_secret.encode(), download.value.path().read_bytes())
        self.assertTrue(self.page.is_disabled("[data-testid=recovery-replace]"))
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)

        self._confirm()
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=60000)
        replaced = _envelope(self.user)
        self.assertNotEqual(replaced["wrapped_kex_priv"], before["wrapped_kex_priv"])
        self.assertEqual(
            replaced["previous_wrapped_kex_priv"], before["wrapped_kex_priv"]
        )
        self.assertEqual(
            replaced["previous_wrapped_sig_priv"], before["wrapped_sig_priv"]
        )
        self.assertFalse(self.page.evaluate("() => window.vaultSession.isUnlocked()"))
        self.assertEqual(self._remembered(), new_secret)

        # Before the confirmation: the old key still opens, from another
        # device, and writes nothing.
        elsewhere = self._second_page()
        self._unlock_on(elsewhere)
        self._wait_unlocked(elsewhere)
        elsewhere.wait_for_selector(PREVIOUS_PASSWORD_NOTICE)
        elsewhere.evaluate("() => window.vaultSession.envelopeWrites()")
        self.assertEqual(_envelope(self.user), replaced)

        # The new key opens, from the device that now remembers it, and
        # confirms.
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)
        self.page.evaluate("() => window.vaultSession.envelopeWrites()")
        confirmed = _envelope(self.user)
        self.assertEqual(confirmed["wrapped_kex_priv"], replaced["wrapped_kex_priv"])
        self.assertIsNone(confirmed["previous_wrapped_kex_priv"])

        # After it, the old key opens nothing, and the new one typed from the
        # kit opens the account on a device that never saw it.
        later = self._second_page()
        self._unlock_on(later)
        later.wait_for_selector(WRONG_PASSWORD_MESSAGE, timeout=60000)
        self.assertFalse(later.evaluate("() => window.vaultSession.isUnlocked()"))
        self._unlock_with(later, new_secret)
        self._wait_unlocked(later)

    def test_a_device_told_not_to_remember_asks_for_the_new_key(self):
        new_secret = self._draw_a_new_key()
        self.page.uncheck("[data-testid=recovery-remember]")
        self._confirm()
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=60000)
        self.assertIsNone(self._remembered())

        # The gate asks for the key, empty: the one this page loaded with is
        # neither offered nor used.
        field = self.page.locator("input[spellcheck='false']")
        field.wait_for()
        self.assertEqual(field.input_value(), "")
        self._unlock_with(self.page, new_secret)
        self._wait_unlocked(self.page)
        self.page.evaluate("() => window.vaultSession.envelopeWrites()")
        self.assertIsNone(_envelope(self.user)["previous_wrapped_kex_priv"])

    def test_a_device_that_forgot_the_key_is_asked_for_the_current_one(self):
        seen = self._rotate_requests()
        before = _envelope(self.user)
        self.page.evaluate("() => window.vaultSession.forgetDevice()")
        self._open_dialog()
        self.page.fill("[data-testid=recovery-password]", GOOD_PASSWORD)

        # A well-formed key that is not this account's: the check symbol
        # passes, the envelope does not open, and no key is drawn.
        other_key = self.page.evaluate(
            "() => window.vaultCrypto.crockfordEncode(new Uint8Array(32).fill(7))"
        )
        self.page.fill("[data-testid=recovery-secret]", other_key)
        self.page.click("[data-testid=recovery-prepare]")
        self.page.wait_for_selector(
            "text=Master password or recovery key is incorrect", timeout=60000
        )
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 0)

        self.page.fill("[data-testid=recovery-secret]", self.secret)
        self.page.click("[data-testid=recovery-prepare]")
        self.page.wait_for_selector(RECOVERY_KEY, timeout=60000)
        # The device did not remember the old key, so the new one is not
        # remembered behind its owner's back either.
        self.assertFalse(self.page.is_checked("[data-testid=recovery-remember]"))
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)

    def test_a_wrong_password_shows_no_key_and_sends_nothing(self):
        seen = self._rotate_requests()
        before = _envelope(self.user)
        self._open_dialog()
        self.page.fill("[data-testid=recovery-password]", "not-the-password-at-all")
        self.page.click("[data-testid=recovery-prepare]")
        # The device remembers the key, which the user cannot see: the dialog
        # cannot say which of the two failed.
        self.page.wait_for_selector(REMEMBERED_KEY_REFUSED, timeout=60000)
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 0)
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)

    def test_a_remembered_key_replaced_elsewhere_gives_way_to_the_one_typed(self):
        seen = self._rotate_requests()
        before = _envelope(self.user)
        stale = self._remember_a_stale_key()
        self._open_dialog()
        self.assertEqual(self.page.locator("[data-testid=recovery-secret]").count(), 0)
        self.page.fill("[data-testid=recovery-password]", GOOD_PASSWORD)
        self.page.click("[data-testid=recovery-prepare]")
        self.page.wait_for_selector(REMEMBERED_KEY_REFUSED, timeout=60000)
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 0)

        # The device's key is set aside, not printed, and stays where it is
        # until a key is proved right.
        self.page.click("[data-testid=recovery-another-key]")
        field = self.page.locator("[data-testid=recovery-secret]")
        field.wait_for()
        self.assertEqual(field.input_value(), "")
        self.page.wait_for_function(
            "() => document.activeElement.matches('[data-testid=recovery-secret]')"
        )
        self.assertEqual(self._remembered(), stale)
        field.fill(self.secret)
        self.page.click("[data-testid=recovery-prepare]")
        self.page.wait_for_selector(RECOVERY_KEY, timeout=60000)
        new_secret = self.page.inner_text(RECOVERY_KEY)
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)

        # The device remembered a key when the dialog came up: it is handed
        # the new one, and the stale one is gone.
        self.assertTrue(self.page.is_checked("[data-testid=recovery-remember]"))
        self._confirm()
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=60000)
        self.assertEqual(self._remembered(), new_secret)
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)

    def test_cancelling_once_the_key_is_shown_changes_nothing_and_says_so(self):
        seen = self._rotate_requests()
        before = _envelope(self.user)
        self._draw_a_new_key()
        self.page.click("[data-testid=recovery-cancel]")
        self.page.wait_for_selector(KEY_DISCARDED_NOTICE)
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)
        self.assertEqual(self._remembered(), self.secret)

    def test_a_lock_once_the_key_is_shown_changes_nothing_and_says_so(self):
        """The vault locks when its tab is hidden, which is where saving a
        kit can take a phone: the dialog goes without a word of its own."""
        seen = self._rotate_requests()
        before = _envelope(self.user)
        self._draw_a_new_key()
        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_DISCARDED_NOTICE)
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 0)
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)

        # The old key still opens, and the notice has had its say.
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)
        self.assertEqual(self.page.locator(KEY_DISCARDED_NOTICE).count(), 0)

    def test_a_conflict_keeps_the_old_key_and_says_why(self):
        before = _envelope(self.user)
        self._draw_a_new_key()
        self.page.route(ROTATE_ROUTE, lambda route: route.fulfill(status=409))
        self._confirm()
        self.page.wait_for_selector(
            "text=this attempt replaced nothing and left your recovery key as it was",
            timeout=60000,
        )
        # The key that was shown is void, so it leaves the screen.
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 0)
        # The button that had the focus left with the second step: the first
        # one takes it back, or the keyboard would be on the page behind.
        self.page.wait_for_function(
            "() => document.activeElement"
            " === document.querySelector('[data-testid=recovery-password]')",
            timeout=5000,
        )
        self.assertTrue(self.page.evaluate("() => window.vaultSession.isUnlocked()"))
        self.assertEqual(_envelope(self.user), before)
        self.assertEqual(self._remembered(), self.secret)

        self._unlock_and_settle()
        self.assertEqual(_envelope(self.user), before)

    def test_a_rotation_whose_answer_was_lost_is_still_a_replacement(self):
        """The server applied it and the page never heard: calling the key
        void then would have its owner discard the one that opens the
        account."""
        before = _envelope(self.user)
        new_secret = self._draw_a_new_key()

        def lose_the_answer(route):
            route.fetch()
            route.abort()

        self.page.route(ROTATE_ROUTE, lose_the_answer)
        self._confirm()
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=60000)
        self.assertNotEqual(
            _envelope(self.user)["wrapped_kex_priv"], before["wrapped_kex_priv"]
        )
        self.assertEqual(self._remembered(), new_secret)

    def _lose_the_connection(self, rotation_reaches_the_server):
        """From here the rotation gets no answer, and neither does the read
        that would say what became of it."""

        def rotate(route):
            if rotation_reaches_the_server:
                route.fetch()
            route.abort()

        self.page.route(ROTATE_ROUTE, rotate)
        self.page.route(ENVELOPE_ROUTE, lambda route: route.abort())

    def _restore_the_connection(self):
        self.page.unroute(ROTATE_ROUTE)
        self.page.unroute(ENVELOPE_ROUTE)

    def _wait_for_the_warning_to_go(self):
        # Waited for, not read at once: x-show hides on the next animation
        # frame, which a request already on the wire does not wait for.
        self.page.get_by_text("Nothing has changed yet").wait_for(state="hidden")

    def _confirm_with_no_answer(self):
        self._confirm()
        self.page.wait_for_selector(
            "text=could not check whether your recovery key was replaced",
            timeout=60000,
        )
        # Nothing is known, so nothing is claimed: the key stays on screen for
        # another attempt, the step stops saying that nothing has changed, and
        # the session stays open.
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 1)
        self._wait_for_the_warning_to_go()
        self.assertTrue(self.page.evaluate("() => window.vaultSession.isUnlocked()"))

    def test_an_unanswered_rotation_that_landed_is_found_by_the_next_unlock(self):
        before = _envelope(self.user)
        new_secret = self._draw_a_new_key()
        self._lose_the_connection(rotation_reaches_the_server=True)
        self._confirm_with_no_answer()
        self.assertNotEqual(
            _envelope(self.user)["wrapped_kex_priv"], before["wrapped_kex_priv"]
        )

        # The lock takes the dialog. The gate must not say the key opens
        # nothing: it is the one in place.
        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.assertEqual(self.page.locator(KEY_DISCARDED_NOTICE).count(), 0)

        # The device still holds the old key, which opens through the previous
        # envelope. With the server back in reach the page finds its rotation
        # in place, says so, and stops the device offering the old key.
        self._restore_the_connection()
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)
        self.page.wait_for_selector(KEY_LANDED_NOTICE, timeout=30000)
        self.assertIsNone(self._remembered())

        # The new key, typed from the kit, opens and retires the old one.
        self.page.evaluate("() => window.vaultSession.lock()")
        self._unlock_with(self.page, new_secret)
        self._wait_unlocked(self.page)
        self.page.evaluate("() => window.vaultSession.envelopeWrites()")
        self.assertIsNone(_envelope(self.user)["previous_wrapped_kex_priv"])

    def test_an_unanswered_rotation_that_never_arrived_is_sent_again_by_the_next_unlock(
        self,
    ):
        """The envelope the rotation names is still in place, which proves
        nothing: a copy held on its way could be committed at any time. The
        page asks the only way that settles it, by sending once more the
        rotation its owner confirmed."""
        before = _envelope(self.user)
        new_secret = self._draw_a_new_key()
        self._lose_the_connection(rotation_reaches_the_server=False)
        self._confirm_with_no_answer()
        self.assertEqual(_envelope(self.user), before)

        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)

        self._restore_the_connection()
        self._unlock_on(self.page)
        self.page.wait_for_selector(KEY_LANDED_NOTICE, timeout=60000)
        self.assertEqual(self.page.locator(KEY_DISCARDED_NOTICE).count(), 0)
        after = _envelope(self.user)
        self.assertNotEqual(after["wrapped_kex_priv"], before["wrapped_kex_priv"])
        # The old key opened this session, and goes on opening the account
        # until the new one does; the device must stop offering it.
        self.assertEqual(after["previous_wrapped_kex_priv"], before["wrapped_kex_priv"])
        self.assertIsNone(self._remembered())

        # The session the old key opened is locked, as after any replacement:
        # the gate asks for the key that was just put in place.
        self._wait_locked(self.page)
        self._unlock_with(self.page, new_secret)
        self._wait_unlocked(self.page)
        self.page.evaluate("() => window.vaultSession.envelopeWrites()")
        self.assertIsNone(_envelope(self.user)["previous_wrapped_kex_priv"])

    def _replay(self, held):
        """Deliver to the server a request the page was refused an answer to."""
        url, headers, body = held
        return self.context.request.post(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-CSRFToken": headers["x-csrftoken"],
            },
        )

    def test_no_wait_rules_out_a_rotation_held_on_its_way(self):
        """A request nobody answered is committed whenever what holds it lets
        go. An hour on, with the old envelope still in place and a second copy
        unanswered too, the page still cannot call the key void - and the
        first copy then lands."""
        before = _envelope(self.user)
        self._draw_a_new_key()
        held = []

        def hold(route):
            request = route.request
            held.append((request.url, request.headers, request.post_data))
            route.abort()

        self.page.route(ROTATE_ROUTE, hold)
        self._confirm_with_no_answer()

        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.page.evaluate(
            "() => { const real = Date.now; Date.now = () => real() + 60 * 60 * 1000; }"
        )
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)
        # The page sent its own copy, which met the same silence.
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE, timeout=30000)
        self.assertEqual(len(held), 2)
        self.assertEqual(self.page.locator(KEY_DISCARDED_NOTICE).count(), 0)
        self.assertEqual(_envelope(self.user), before)

        self.assertEqual(self._replay(held[0]).status, 204)
        landed = _envelope(self.user)
        self.assertNotEqual(landed["wrapped_kex_priv"], before["wrapped_kex_priv"])

        # The device still holds the old key, which opens through the
        # previous envelope: the next unlock finds the rotation in place.
        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.unroute(ROTATE_ROUTE)
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)
        self.page.wait_for_selector(KEY_LANDED_NOTICE, timeout=30000)
        self.assertIsNone(self._remembered())

        # The second copy names an envelope that is gone: let go of in its
        # turn, it changes nothing.
        self.assertEqual(self._replay(held[1]).status, 409)
        self.assertEqual(_envelope(self.user), landed)

    def test_the_session_that_sent_a_rotation_finds_it_in_place_and_drops_the_old_key(
        self,
    ):
        """No lock in between. The old key opened this session while its
        envelope was the current one, so nothing about that unlock says
        "previous" - and it is the replaced key all the same."""
        before = _envelope(self.user)
        self._draw_a_new_key()
        self._lose_the_connection(rotation_reaches_the_server=True)
        self._confirm_with_no_answer()
        self.assertNotEqual(
            _envelope(self.user)["wrapped_kex_priv"], before["wrapped_kex_priv"]
        )
        self.page.click("[data-testid=recovery-cancel]")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.assertEqual(self._remembered(), self.secret)

        self._restore_the_connection()
        self._ask_for_the_dialog()
        self.page.wait_for_selector(KEY_LANDED_NOTICE, timeout=30000)
        self.assertEqual(
            self.page.locator("[data-testid=recovery-password]").count(), 0
        )
        # The next gate asks for the key in place instead of offering the old one.
        self.assertIsNone(self._remembered())
        self.assertTrue(self.page.evaluate("() => window.vaultSession.isUnlocked()"))

    def test_an_answer_that_comes_after_another_unlock_leaves_that_session_alone(self):
        """The rotation is in place and its answer held on the way back. The
        user locks, unlocks with the new key and has nothing remembered. The
        dialog that sent it ticked "remember": its answer, when it comes, must
        not put the key on the device, nor lock the session the new key opened."""
        before = _envelope(self.user)
        new_secret = self._draw_a_new_key()
        self.assertTrue(self.page.is_checked("[data-testid=recovery-remember]"))
        held = []

        def hold(route):
            # The server applies the rotation, and its answer waits here.
            held.append((route, route.fetch()))

        self.page.route(ROTATE_ROUTE, hold)
        self._confirm()
        self._wait_for_the_warning_to_go()
        for _ in range(100):
            if held:
                break
            self.page.wait_for_timeout(100)
        self.assertEqual(len(held), 1)
        self.assertNotEqual(
            _envelope(self.user)["wrapped_kex_priv"], before["wrapped_kex_priv"]
        )

        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        # The device holds the old key: it is replaced by hand with the new
        # one, typed from the kit, and the box is left unticked.
        self.page.locator("details > summary").click()
        self.page.get_by_role("button", name="Replace", exact=True).click()
        self.page.fill("input[spellcheck='false']", new_secret)
        self.page.locator("details input[type=checkbox]").uncheck()
        self.page.fill("input[autocomplete='current-password']", GOOD_PASSWORD)
        self.page.click("button:has-text('Unlock')")
        self._wait_unlocked(self.page)
        self.assertIsNone(self._remembered())

        route, response = held[0]
        route.fulfill(response=response)
        self.page.wait_for_selector(KEY_LANDED_NOTICE, timeout=30000)
        self.assertIsNone(self._remembered())
        self.assertTrue(self.page.evaluate("() => window.vaultSession.isUnlocked()"))

    def test_an_answer_that_comes_while_the_new_key_is_typed_at_the_gate_leaves_it_there(
        self,
    ):
        """The answer is held and a lock takes the dialog. At the gate the
        user sets the remembered key aside and types the new one; the answer
        that then tells the device to forget must not empty that field."""
        new_secret = self._draw_a_new_key()
        self.page.uncheck("[data-testid=recovery-remember]")
        held = []

        def hold(route):
            # The server applies the rotation, and its answer waits here.
            held.append((route, route.fetch()))

        self.page.route(ROTATE_ROUTE, hold)
        self._confirm()
        self._wait_for_the_warning_to_go()
        for _ in range(100):
            if held:
                break
            self.page.wait_for_timeout(100)
        self.assertEqual(len(held), 1)

        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.page.locator("details > summary").click()
        self.page.get_by_role("button", name="Replace", exact=True).click()
        self.page.fill("input[spellcheck='false']", new_secret)

        route, response = held[0]
        route.fulfill(response=response)
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=30000)
        self.assertIsNone(self._remembered())
        self.assertEqual(self.page.input_value("input[spellcheck='false']"), new_secret)
        self.page.fill("input[autocomplete='current-password']", GOOD_PASSWORD)
        self.page.click("button:has-text('Unlock')")
        self._wait_unlocked(self.page)

    def test_the_first_step_can_be_left_while_it_reads_the_account(self):
        """The first step sends nothing. A read that stalls must not hold its
        user in the dialog: Cancel takes it, and the key that read would have
        led to is never shown."""
        seen = self._rotate_requests()
        before = _envelope(self.user)
        self._open_dialog()
        held = []
        self.page.route(ENVELOPE_ROUTE, held.append)
        self.page.fill("[data-testid=recovery-password]", GOOD_PASSWORD)
        self.page.click("[data-testid=recovery-prepare]")
        for _ in range(100):
            if held:
                break
            self.page.wait_for_timeout(100)
        self.assertEqual(len(held), 1)

        self.page.click("[data-testid=recovery-cancel]")
        self.page.wait_for_selector("[data-testid=recovery-password]", state="detached")
        with self.page.expect_response(ENVELOPE_ROUTE):
            held[0].continue_()
        self.page.unroute(ENVELOPE_ROUTE)

        # The read came back to a dialog that had left: no key was shown, so
        # opening the dialog again and leaving it has nothing to call void.
        self._open_dialog()
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 0)
        self.page.keyboard.press("Escape")
        self.page.wait_for_selector("[data-testid=recovery-password]", state="detached")
        self.assertEqual(self.page.locator("[data-testid=recovery-notice]").count(), 0)
        self.assertEqual(seen, [])
        self.assertEqual(_envelope(self.user), before)
        self.assertTrue(self.page.evaluate("() => window.vaultSession.isUnlocked()"))

    def test_an_account_with_no_vault_is_told_what_became_of_a_key_too(self):
        """The sidebar offers the recovery key to an account whose last vault
        was deleted, so the empty state has to carry what the page says of it."""
        Vault.objects.all().delete()
        # Not the address of the vault that is gone: that one is out of reach,
        # which is another state than an account holding none.
        self.page.goto(f"{self.live_server_url}/vault")
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)
        self.page.wait_for_selector("text=No vault yet")
        self._draw_a_new_key()
        self.page.click("[data-testid=recovery-cancel]")
        self.page.wait_for_selector(KEY_DISCARDED_NOTICE, timeout=5000)

    def test_a_second_replacement_waits_until_the_first_is_settled(self):
        """Two keys in doubt at once could not both be answered for: asking
        for the dialog over an unsettled rotation settles that one instead."""
        before = _envelope(self.user)
        new_secret = self._draw_a_new_key()
        self._lose_the_connection(rotation_reaches_the_server=False)
        self._confirm_with_no_answer()
        self.page.click("[data-testid=recovery-cancel]")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.page.locator("inline-alert").filter(
            has=self.page.locator(KEY_UNSETTLED_NOTICE)
        ).get_by_role("button", name="Dismiss").click()
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE, state="detached")

        # Still out of reach: no dialog, and the notice is back to say why.
        self._ask_for_the_dialog()
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.assertEqual(
            self.page.locator("[data-testid=recovery-password]").count(), 0
        )
        self.assertEqual(_envelope(self.user), before)

        # In reach again: the same request settles the first rotation, which
        # is sent once more and lands. Still no second dialog.
        self._restore_the_connection()
        self._ask_for_the_dialog()
        self.page.wait_for_selector(KEY_LANDED_NOTICE, timeout=30000)
        self.assertEqual(
            self.page.locator("[data-testid=recovery-password]").count(), 0
        )
        self.assertNotEqual(
            _envelope(self.user)["wrapped_kex_priv"], before["wrapped_kex_priv"]
        )
        self.assertIsNone(self._remembered())

        # The key is in place and the vault locked on it. Nothing is in doubt
        # any more: once unlocked with the new key, the dialog opens.
        self._wait_locked(self.page)
        self._unlock_with(self.page, new_secret)
        self._wait_unlocked(self.page)
        self._open_dialog()

    def test_a_key_put_in_place_and_then_used_elsewhere_is_not_called_void(self):
        """The rotation landed unheard, and the account then moved on under
        the new key: another device unlocked with it and changed the master
        password. The third envelope this page finds was sealed with the key
        it showed, so telling its owner to discard that key would leave them
        with none that opens the account."""
        new_secret = self._draw_a_new_key()
        self._lose_the_connection(rotation_reaches_the_server=True)
        self._confirm_with_no_answer()
        landed = _envelope(self.user)
        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)

        elsewhere = self._second_page()
        self._unlock_with(elsewhere, new_secret)
        self._wait_unlocked(elsewhere)
        elsewhere.evaluate("() => window.vaultSession.envelopeWrites()")
        elsewhere.click(".drawer-side >> text=Change password")
        elsewhere.fill("[data-testid=password-current]", GOOD_PASSWORD)
        elsewhere.fill("[data-testid=password-secret]", new_secret)
        elsewhere.fill("[data-testid=password-new]", NEW_PASSWORD)
        elsewhere.fill("[data-testid=password-confirm]", NEW_PASSWORD)
        elsewhere.wait_for_selector(
            "[data-testid=password-submit]:not([disabled])", timeout=15000
        )
        elsewhere.click("[data-testid=password-submit]")
        elsewhere.wait_for_selector("text=Password changed", timeout=60000)
        moved_on = _envelope(self.user)
        self.assertNotEqual(moved_on["wrapped_kex_priv"], landed["wrapped_kex_priv"])

        # Back on the first page, the key it showed is the one that opens the
        # account, under the new password. The page can only see that the
        # envelope is neither the one it sent nor the one it replaced.
        self._restore_the_connection()
        # This device still offers the old key, which now opens nothing: its
        # owner has it replaced by the one that does.
        self.page.click("details > summary")
        self.page.click("button:has-text('Replace')")
        self._unlock_with(self.page, new_secret, password=NEW_PASSWORD)
        self._wait_unlocked(self.page)
        self.page.wait_for_selector(KEY_SUPERSEDED_NOTICE, timeout=30000)
        self.assertEqual(self.page.locator(KEY_DISCARDED_NOTICE).count(), 0)
        notice = self.page.inner_text(KEY_SUPERSEDED_NOTICE)
        self.assertIn("Keep that key", notice)
        self.assertNotIn("opens nothing", notice)

    def test_trying_again_completes_an_unanswered_rotation_that_landed(self):
        new_secret = self._draw_a_new_key()
        self._lose_the_connection(rotation_reaches_the_server=True)
        self._confirm_with_no_answer()

        # The second attempt meets a conflict - the envelope it names is no
        # longer the current one - and reads back its own rotation.
        self._restore_the_connection()
        self.page.click("[data-testid=recovery-replace]")
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=60000)
        self.assertEqual(self._remembered(), new_secret)

    def test_a_lock_while_the_rotation_is_out_does_not_call_the_key_void(self):
        """The request is on its way and the vault locks, as a hidden tab makes
        it: the gate cannot know yet, and must not say the key opens nothing."""
        new_secret = self._draw_a_new_key()
        held = []
        self.page.route(ROTATE_ROUTE, lambda route: held.append(route))
        with self.page.expect_request(ROTATE_ROUTE):
            self._confirm()
        # The request is out: the server may be committing it, so the step no
        # longer says that nothing has changed.
        self._wait_for_the_warning_to_go()

        self.page.evaluate("() => window.vaultSession.lock()")
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.assertEqual(self.page.locator(KEY_DISCARDED_NOTICE).count(), 0)

        # Unlocking does not settle it either: the envelope that unlock read
        # is the old one, and the request is still on its way.
        self._unlock_on(self.page)
        self._wait_unlocked(self.page)
        self.page.wait_for_selector(KEY_UNSETTLED_NOTICE)
        self.assertEqual(self.page.locator(KEY_DISCARDED_NOTICE).count(), 0)

        # The answer arrives at last: the key is in place, so the vault locks
        # and asks for it.
        held[0].continue_()
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=60000)
        self.assertFalse(self.page.evaluate("() => window.vaultSession.isUnlocked()"))
        self.assertEqual(self._remembered(), new_secret)

    def test_a_rotation_committed_after_the_envelope_was_read_back_is_not_a_failure(
        self,
    ):
        """The page gets no answer, reads the envelope back and finds the old
        one - and the server commits the rotation after that. Calling it a
        failure on that read would have the key's owner discard the one in
        place."""
        before = _envelope(self.user)
        new_secret = self._draw_a_new_key()
        lost = []

        def lose(route):
            request = route.request
            lost.append((request.url, request.headers, request.post_data))
            route.abort()

        self.page.route(ROTATE_ROUTE, lose)
        self._confirm()
        # The envelope read is answered, with the envelope still in place.
        self.page.wait_for_selector(
            "text=could not check whether your recovery key was replaced",
            timeout=60000,
        )
        self.assertEqual(self.page.locator(RECOVERY_KEY).count(), 1)
        self.assertEqual(_envelope(self.user), before)

        # The request the page gave up on reaches the server after all.
        self.assertEqual(self._replay(lost[0]).status, 204)
        self.assertNotEqual(
            _envelope(self.user)["wrapped_kex_priv"], before["wrapped_kex_priv"]
        )

        # Trying again meets its own rotation and completes.
        self.page.unroute(ROTATE_ROUTE)
        self.page.click("[data-testid=recovery-replace]")
        self.page.wait_for_selector(KEY_REPLACED_NOTICE, timeout=60000)
        self.assertEqual(self._remembered(), new_secret)
