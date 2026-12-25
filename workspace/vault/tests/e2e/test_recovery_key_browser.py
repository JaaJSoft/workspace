"""The recovery key replacement in a real browser: the dialog, the key it
draws, and what every device asks for afterwards.

A rotation left without an answer is in ``test_unanswered_rotation_browser``.
"""

import re

from .test_browser import GOOD_PASSWORD, SIDEBAR
from .test_envelope_browser import (
    PREVIOUS_PASSWORD_NOTICE,
    REMEMBERED_KEY_REFUSED,
    ROTATE_ROUTE,
    WRONG_PASSWORD_MESSAGE,
    EnvelopeBrowserCase,
    _envelope,
)

RECOVERY_KEY = "[data-recovery-key]"
KEY_REPLACED_NOTICE = "text=Recovery key replaced"
KEY_DISCARDED_NOTICE = "[data-testid=recovery-notice][data-notice=discarded]"


class RecoveryKeyBrowserCase(EnvelopeBrowserCase):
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


class RecoveryKeyBrowserTests(RecoveryKeyBrowserCase):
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
