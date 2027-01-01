"""The browser screen, driven the way a person drives it.

Everything else in this module tests a layer: the crypto against vectors, the
API against a client, the reader against stubs. This walks the page - create,
browse, open, copy, lock - because the properties worth the most here are the
ones no layer can see on its own:

  - a listing decrypts a name and a login and no secret, which is a claim
    about what the page holds while it sits open;
  - a copy puts a real plaintext on a real clipboard and takes it back;
  - a row whose signature was forged behind the client disappears, and its
    name never renders.

The forged row is written straight into the database on purpose. The API
verifies every signature it is handed, so there is no way to produce one
through it - which is exactly what makes the database the right place to
imitate a hostile server.
"""

import re
import time

from django.core.cache import cache
from django.utils import timezone
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.vault.models import VaultEntry, VaultTag
from workspace.vault.tests.reference import totp
from workspace.vault.tests.reference.encoding import from_base64url, to_base64url

GOOD_PASSWORD = "correct-horse-battery-staple-42"
CORPUS_ROUTE = "https://api.pwnedpasswords.com/range/*"
# The properties panel, named by its own close button: the page holds two
# other <aside> elements, and "the one with a Username label" would match the
# sidebar the moment a tag is called that.
PANEL = "aside:has(button[aria-label='Close the panel'])"
# The drawer the views live in. Scoping to it is not tidiness: Playwright
# matches an accessible name by substring, so a bare "Trash" also matches the
# panel's "Move to trash" button, and which one `.first` picks depends on what
# is on screen. Under load that resolved to the panel's hidden button and the
# click waited out its timeout.
SIDEBAR = ".drawer-side"


class VaultBrowserCase(PlaywrightTestCase):
    """The harness the vault walks share: an account, an open vault, an entry.

    Split from the walks below so a second file can drive the same screen
    without a second onboarding sequence drifting from this one. It carries no
    test of its own on purpose - a harness that also asserts gets run twice,
    once per importer.
    """

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="owner", email="owner@example.com")
        self.login_as(self.user)
        # On the context, not the page: the lookup leaves through the service
        # worker base.html registers, and page.route never sees it.
        self.context.route(
            CORPUS_ROUTE,
            lambda route: route.fulfill(
                status=200, body="0000000000000000000000000000000000000:1\n"
            ),
        )
        self.context.grant_permissions(["clipboard-read", "clipboard-write"])

    def tearDown(self):
        cache.clear()
        super().tearDown()

    # ---- getting to an open vault ----------------------------------------

    def _onboard(self):
        self.page.goto(f"{self.live_server_url}/vault")
        self.page.wait_for_url("**/vault/onboarding")
        self.page.click("button:has-text('I understand')")
        self.page.fill("input[autocomplete='new-password'] >> nth=0", GOOD_PASSWORD)
        self.page.fill("input[autocomplete='new-password'] >> nth=1", GOOD_PASSWORD)
        self.page.wait_for_selector(
            "button:has-text('Set my master password'):not([disabled])", timeout=15000
        )
        self.page.click("button:has-text('Set my master password')")
        self.page.wait_for_selector("#recovery-key-acknowledged", timeout=60000)
        self.secret = self.page.inner_text("[data-recovery-key]")
        self.page.check("#recovery-key-acknowledged")
        # Remembered on this device, so every later unlock in this walk needs
        # the master password alone - as it does for a real user who ticked it.
        self.page.check("input.checkbox.checkbox-sm")
        self.page.click("button:has-text('Create my first vault')")
        self.page.wait_for_url("**/vault")

    def _unlock(self):
        self.page.wait_for_selector("input[autocomplete='current-password']")
        self.page.fill("input[autocomplete='current-password']", GOOD_PASSWORD)
        self.page.click("button:has-text('Unlock')")
        self.page.wait_for_function(
            "() => window.vaultSession && window.vaultSession.isUnlocked()",
            timeout=60000,
        )

    def _open_vault(self):
        """Onboard, then land in the vault it created.

        One unlock, not two. Choosing a vault from a listing used to sit
        between them, and crossing to it was a navigation - which took the
        closure holding the keys with it and asked for the master password
        again.
        """
        self._onboard()
        self._unlock()
        self.page.wait_for_selector("text=All entries", timeout=30000)
        # Put there by a history rewrite once the session opened, so the vault
        # is named in the URL without the page having been loaded twice.
        self.page.wait_for_url("**/vault/*", timeout=30000)
        self.vault_uuid = self.page.url.rstrip("/").rsplit("/", 1)[1]

    def _wait_for_switcher_named(self, name):
        """Wait for the switcher to name the open vault.

        The postcondition worth waiting on: the URL changes first, because the
        history entry is written before the load it precedes, and "All entries"
        is on screen throughout since the previous vault had it too.
        """
        self.page.get_by_test_id("vault-switcher").get_by_text(
            name, exact=True
        ).wait_for(timeout=30000)

    def _create_entry(self, name, username, password):
        # get_by_role with exact=True: the navbar carries a "What's new"
        # control, and a substring match reaches it first.
        self.page.get_by_role("button", name="New", exact=True).click()
        # .first: the same rows are offered by the listing's own context menu,
        # which is in the DOM whether or not it is on screen.
        self.page.get_by_role("button", name="New login").first.click()
        self.page.wait_for_selector(".modal-box input[type=text]")
        self.page.fill(".modal-box input[type=text] >> nth=0", name)
        self.page.fill(".modal-box input[type=text] >> nth=1", username)
        self.page.fill(".modal-box input[type=password]", password)
        self.page.click(".modal-box button:has-text('Save')")
        self.page.wait_for_selector(f"tbody tr:has-text('{name}')", timeout=30000)

    # The key the RFC 4648 examples use, and the one the browser tests read
    # back through the reference implementation.
    TOTP_SECRET = "JBSWY3DPEHPK3PXP"

    def _add_totp_key(self, name):
        """Open an entry's dialog and put an authenticator key in it.

        Through the control rather than through the API: what this test is for
        is that a key can be entered at all, which was impossible before this
        change - the form dropped the field on its way in and on its way out.
        """
        self.page.click(f"tbody tr:has-text('{name}')")
        self.page.locator(PANEL).get_by_role("button", name="Edit").click()
        self.page.wait_for_selector(".modal-box:has-text('Save')")
        self.page.get_by_role("button", name="Add").click()
        self.page.fill(
            ".modal-box input[placeholder='Key or otpauth:// address']",
            self.TOTP_SECRET,
        )
        self.page.click(".modal-box button:has-text('Save')")
        # Scoped to the entry dialog itself: the page carries several other
        # ``.modal-box`` elements (help, prompts, the file picker) that stay
        # in the DOM the whole time, so a bare ``.modal-box`` names whichever
        # comes first, not the dialog this step opened.
        self.page.wait_for_selector(
            ".modal-box:has-text('Save')", state="hidden", timeout=30000
        )
        # The dialog closes on a write that carried no key just as readily as
        # on one that did - saveEntry only keeps it open when sealing raised.
        # Without this the panel assertions downstream blame the panel for a
        # key the form never sent.
        written = set(
            VaultEntry.objects.get().fields.values_list("field_id", flat=True)
        )
        self.assertIn("totp", written, f"the key was not written, fields are {written}")

    # The dialog, named by the one control every one of its states carries.
    # "the modal with a Passphrase field" would miss the interchange format,
    # which renders no passphrase at all.
    EXPORT_BOX = ".modal-box:has([data-testid='export-run'])"

    def _open_export(self):
        """Open the export dialog from the sidebar, the way a user reaches it.

        By the row's own name, not by a testid: drawer_item.html is shared by
        six modules and exposes no parameter for one. Scoped to the drawer
        because an accessible name matches by substring, and the dialog this
        opens carries an "Export" button of its own.

        Either name, because the row has two. Collapsed, the label is
        display:none and drops out of the accessible name, which falls back to
        the title the same partial only fills in while collapsed - so a walk
        pinned to one of the two forms passes today and breaks the day the
        sidebar preference arrives collapsed.
        """
        self.page.locator(SIDEBAR).get_by_role(
            "button", name=re.compile(r"^Export(?: this account)?$")
        ).click()
        self.page.wait_for_selector(
            "[data-testid='export-run']", state="attached", timeout=15000
        )

    def _audit_autofill(self, scope, declined=("off",)):
        """Read every text field under ``scope`` off the rendered page.

        Returns the fields it saw and the ones a browser would still offer to
        fill or to spell-check. ``declined`` names the autocomplete values that
        keep a field out of that second list, and it is a parameter rather
        than a constant because the two scopes are not held to the same bar: a
        field holding an entry's content has nothing to do with any credential
        the browser knows and says ``off``, while a field where the user is
        choosing a new secret says ``new-password``, the token that tells a
        password manager this is not one of its stored credentials. Widening
        the set for the second scope would quietly widen it for the first.
        """
        return self.page.eval_on_selector_all(
            f"{scope} input, {scope} textarea",
            """(nodes, declined) => {
                const identify = (node) => {
                    // Both ways a field carries a label: wrapped in one, or
                    // named by one through `for`. A control with a button
                    // beside it has to use the second - a label around a
                    // button steals its click.
                    const explicit = node.id && document.querySelector(
                        `label[for="${CSS.escape(node.id)}"]`
                    );
                    const label = explicit || node.closest('label');
                    const labelText = label && label.textContent.trim();
                    return labelText || node.placeholder || node.name || node.outerHTML.slice(0, 90);
                };
                return {
                    audited: nodes.map(identify),
                    offenders: nodes
                        // A slider holds no text: it has nothing to autofill
                        // and nothing to spell-check, and the attributes were
                        // only ever there to satisfy this scan.
                        .filter((node) => !['checkbox', 'radio', 'hidden', 'range'].includes(node.type))
                        // The IDL property, not the attribute: an unknown
                        // token reads back as the empty string, so a typo
                        // lands here rather than passing as itself.
                        .filter((node) => !declined.includes(node.autocomplete) || node.spellcheck !== false)
                        .map(identify),
                };
            }""",
            arg=list(declined),
        )

    def _wait_for_totp_section(self, panel):
        """The section, before the code inside it.

        Three faults share one symptom - the row carrying no key, the registry
        withholding copy_totp, and the derivation failing - and waiting on the
        section first tells the last one apart from the other two.
        """
        panel.get_by_text("Authenticator code", exact=True).wait_for(timeout=15000)


class VaultBrowserTests(VaultBrowserCase):
    """The walk itself: create, browse, open, copy, lock."""

    def test_an_entry_is_created_browsed_and_read_back(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")

        # The row shows what the listing is allowed to open, and no more.
        row = self.page.locator("tbody tr:has-text('GitHub')")
        self.assertIn("octocat", row.inner_text())
        self.assertNotIn("hunter2", self.page.locator("body").inner_text())

        self.page.click("tbody tr:has-text('GitHub')")
        panel = self.page.locator(PANEL)
        panel.wait_for(timeout=10000)
        self.assertIn("octocat", panel.inner_text())
        self.assertNotIn("hunter2", panel.inner_text())

    def test_a_password_is_opened_only_when_it_is_copied(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")
        self.page.click("tbody tr:has-text('GitHub')")
        self.page.wait_for_selector("button[aria-label='Copy the password']")
        self.page.click("button[aria-label='Copy the password']")
        self.page.wait_for_selector("text=Password copied", timeout=10000)
        self.assertEqual(
            self.page.evaluate("() => navigator.clipboard.readText()"), "hunter2"
        )

        self.page.click("button:has-text('Clear now')")
        self.page.wait_for_selector("text=Password copied", state="hidden")
        self.assertEqual(self.page.evaluate("() => navigator.clipboard.readText()"), "")

    def test_locking_empties_the_screen_and_the_clipboard(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")
        self.page.click("tbody tr:has-text('GitHub')")
        self.page.click("button[aria-label='Copy the password']")
        self.page.wait_for_selector("text=Password copied", timeout=10000)

        # Not exact: drawer_item renders the countdown as a badge inside the
        # row, so the accessible name carries it too.
        self.page.get_by_role("button", name="Lock").first.click()
        self.page.wait_for_selector("input[autocomplete='current-password']")
        # A secret on the clipboard outlives the keys that opened it, so the
        # lock takes it back rather than leaving it for the next person here.
        # The lock does not wait for the clipboard: the unlock screen can be
        # up before the read-back and the clearing write have both settled.
        # (wait_for_function would not do: it does not await an async
        # predicate, and the pending promise it gets back is truthy.)
        for _ in range(50):
            clipboard = self.page.evaluate("() => navigator.clipboard.readText()")
            if clipboard == "":
                break
            self.page.wait_for_timeout(100)
        else:
            clipboard = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertEqual(clipboard, "")
        self.assertNotIn("octocat", self.page.locator("body").inner_text())

    def test_a_lock_takes_back_a_destructive_question_left_open(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")
        VaultEntry.objects.update(deleted_at=timezone.now())
        question = self.page.locator("#app-dialog-confirm")

        def ask():
            self.page.reload()
            self._unlock()
            self.page.locator(SIDEBAR).get_by_role("button", name="Trash").click()
            self.page.click("tbody tr:has-text('GitHub')")
            self.page.click(f"{PANEL} button:has-text('Delete permanently')")
            expect(question).to_be_visible()

        ask()
        self.page.evaluate("() => window.vaultSession.lock()")
        expect(question).to_be_hidden()
        expect(
            self.page.locator("input[autocomplete='current-password']")
        ).to_be_visible()

        # Back from sleep past the deadline, Enter reaches the page before the
        # first tick. One evaluate, so that no tick can come first.
        ask()
        self.page.evaluate(
            """() => {
                const now = Date.now;
                Date.now = () => now() + 60 * 60 * 1000;
                document.getElementById('app-dialog-confirm-ok').dispatchEvent(
                    new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }),
                );
            }"""
        )
        expect(question).to_be_hidden()
        expect(
            self.page.locator("input[autocomplete='current-password']")
        ).to_be_visible()

        # A barrier: anything the page sent before this has been answered.
        self.page.reload()
        self._unlock()
        self.page.locator(SIDEBAR).get_by_role("button", name="Trash").click()
        expect(self.page.locator("tbody tr:has-text('GitHub')")).to_be_visible()

    def test_a_forged_signature_removes_the_row_and_raises_the_banner(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")

        entry = VaultEntry.objects.get(vault__uuid=self.vault_uuid)
        # The algorithm byte is kept: a prefix nobody declared reads as a row
        # a newer build wrote, never as a forgery.
        signature = from_base64url(entry.metadata_sig)
        forged = signature[:1] + bytes(len(signature) - 1)
        VaultEntry.objects.filter(uuid=entry.uuid).update(
            metadata_sig=to_base64url(forged)
        )

        self.page.reload()
        self._unlock()
        self.page.wait_for_selector("text=removed from the list", timeout=30000)
        body = self.page.locator("body").inner_text()
        # The count is all that survives: the name is not shown "just to help
        # identify it", and neither is the login the listing would have opened.
        self.assertNotIn("GitHub", body)
        self.assertNotIn("octocat", body)

    def test_the_trash_takes_a_row_and_gives_it_back(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")

        self.page.click("tbody tr:has-text('GitHub')")
        self.page.click(f"{PANEL} button[aria-label='Move to trash']")
        self.page.wait_for_selector("tbody tr:has-text('GitHub')", state="detached")

        # Not exact: the sidebar entry carries a count badge, so its
        # accessible name grows a number the moment the trash is not empty.
        self.page.locator(SIDEBAR).get_by_role("button", name="Trash").click()
        self.page.wait_for_selector("tbody tr:has-text('GitHub')", timeout=10000)
        self.page.click("tbody tr:has-text('GitHub')")
        self.page.click(f"{PANEL} button:has-text('Restore')")
        self.page.wait_for_selector("tbody tr:has-text('GitHub')", state="detached")

        self.page.locator(SIDEBAR).get_by_role("button", name="All entries").click()
        self.page.wait_for_selector("tbody tr:has-text('GitHub')", timeout=10000)

    def test_a_folder_is_created_renamed_and_deleted_from_its_menu(self):
        """The folder row's menu, end to end. A rename re-signs the whole
        record, so only a real browser proves the server accepts what the page
        produced - a JS test asserts the call, not the signature."""
        self._open_vault()
        self.page.get_by_role("button", name="New", exact=True).click()
        # .first: the file picker dialog, mounted by the shared layout, carries
        # a "New folder" button of its own.
        self.page.get_by_role("button", name="New folder").first.click()
        self.page.fill(".modal-box input[type=text]", "Banking")
        self.page.click(".modal-box button:has-text('Create')")
        self.page.wait_for_selector("tbody tr:has-text('Banking')", timeout=30000)

        self.page.locator("tbody tr", has_text="Banking").click(button="right")
        self.page.locator("#folder-context-menu").get_by_text("Rename").click()
        self.page.fill(".modal-box input[type=text]", "Money")
        self.page.click(".modal-box button:has-text('Rename')")
        self.page.wait_for_selector("tbody tr:has-text('Money')", timeout=30000)
        self.assertEqual(
            self.page.locator("tbody tr", has_text="Banking").count(),
            0,
            "the folder was renamed, not duplicated",
        )

    def test_the_empty_space_offers_the_listing_its_own_menu(self):
        """Right-clicking a row and right-clicking beside it are two different
        questions. Only a browser settles which one gets answered: the row's
        handler and the pane's are the same event travelling up."""
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")

        self.page.locator("#entry-list-pane").click(
            button="right", position={"x": 400, "y": 400}
        )
        menu = self.page.locator("#entry-listing-menu")
        menu.get_by_text("New folder").wait_for(timeout=5000)
        menu.get_by_text("Select all").click()
        self.page.wait_for_selector("text=1 selected", timeout=10000)

        self.page.locator("tbody tr", has_text="GitHub").click(button="right")
        self.page.locator("#entry-context-menu").wait_for(timeout=5000)
        self.assertFalse(
            self.page.locator("#entry-listing-menu").is_visible(),
            "a right-click on a row must not raise the listing's menu",
        )

    def test_favouriting_an_entry_re_signs_it_and_the_server_accepts_it(self):
        """The one write in the menu that is not an endpoint call: is_favorite
        is inside the signed payload, so the whole record is signed again.
        Only a browser proves the server accepts what the page produced."""
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")

        self.page.locator("tbody tr", has_text="GitHub").click(button="right")
        menu = self.page.locator("#entry-context-menu")
        menu.get_by_text("Add to favourites").click()
        self.page.wait_for_selector(
            "tbody tr:has-text('GitHub') .text-warning", timeout=30000
        )

        # The sidebar view is the other half: a favourite is what it lists.
        self.page.locator(SIDEBAR).get_by_role("button", name="Favorites").click()
        self.page.wait_for_selector("tbody tr:has-text('GitHub')", timeout=10000)

        self.page.locator("tbody tr", has_text="GitHub").click(button="right")
        menu.get_by_text("Remove from favourites").click()
        self.page.wait_for_selector("tbody tr:has-text('GitHub')", state="detached")

    def test_a_tag_is_created_from_the_sidebar_and_can_be_worn(self):
        """The tag section listed tags and could not make one, so a vault that
        had none could never get one. The name is sealed and the record signed
        in the page, so only a browser proves the server takes it."""
        self._open_vault()
        self.page.get_by_role("button", name="New tag").click()
        self.page.fill(".modal-box input[type=text]", "Banking")
        self.page.click(".modal-box button:has-text('Create')")
        self.page.wait_for_selector(
            "aside button[aria-pressed]:has-text('Banking')", timeout=30000
        )

        self.assertNotIn(
            "Banking",
            VaultTag.objects.get().encrypted_name,
            "the tag name must not reach the database in the clear",
        )

        self._create_entry("GitHub", "octocat", "hunter2")
        self.page.click("tbody tr:has-text('GitHub')")
        self.page.click(f"{PANEL} button:has-text('Edit')")
        self.page.locator(".modal-box").get_by_text("Banking").click()
        self.page.click(".modal-box button:has-text('Save')")
        self.page.wait_for_selector(
            "tbody tr:has-text('GitHub') tag-chip", timeout=30000
        )

    def test_vault_lands_in_a_vault_without_choosing_one(self):
        """The whole point of removing the listing.

        Reaching a password used to cost two Argon2id derivations: one to see
        the vaults, one to open the one picked from the list. The second bought
        nothing but the screen it replaced.
        """
        self._open_vault()
        self.page.goto(f"{self.live_server_url}/vault")
        self._unlock()
        # Not "All entries", which the sidebar shows as soon as the account
        # opens - before the vault behind it has been resolved.
        self._wait_for_switcher_named("Personal")
        # The vault is named in the address bar although the page was loaded
        # at /vault: a history rewrite put it there, which is not a navigation.
        self.assertRegex(self.page.url, r"/vault/[0-9a-f-]{36}$")
        self.assertEqual(
            self.page.locator("input[autocomplete='current-password']").count(), 0
        )

    def test_only_the_active_view_is_in_the_dom(self):
        """Both views used to be built on every load, one hidden with CSS, so
        every entry was bound twice. The switch has to instantiate rather than
        reveal - and the rebuilt view has to come back whole, icons included,
        which is the half only a real browser can say: the icons are drawn by
        a MutationObserver watching the document, not by a call in this
        module."""
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")

        list_view = self.page.locator("[data-testid='entry-list']")
        mosaic = self.page.locator("[data-testid='entry-mosaic']")

        list_view.wait_for(timeout=30000)
        self.assertEqual(mosaic.count(), 0, "the mosaic was built behind the list")

        self.page.get_by_role("button", name="Mosaic view").click()
        mosaic.wait_for(timeout=10000)
        self.assertEqual(list_view.count(), 0, "the list stayed behind the mosaic")
        self.assertEqual(mosaic.locator("text=GitHub").count(), 1)
        # Lucide copies data-lucide onto the svg it creates, so this says the
        # placeholders were hydrated without naming which icon a login type
        # happens to draw. state="attached": the first icon in DOM order is
        # the favourite star, which x-show hides on an entry that is not one -
        # the default visibility wait would sit on it until it timed out.
        self.page.wait_for_selector(
            "[data-testid='entry-mosaic'] svg[data-lucide]",
            state="attached",
            timeout=10000,
        )
        # Retried, not counted once: the icon of the entry's type takes its
        # name from a binding, so the observer draws it after the static icons
        # the wait above already saw.
        expect(
            mosaic.locator("i[data-lucide]"),
            "a placeholder was left undrawn in the subtree x-if created",
        ).to_have_count(0, timeout=10000)

        self.page.get_by_role("button", name="List view").click()
        list_view.wait_for(timeout=10000)
        self.assertEqual(mosaic.count(), 0)
        self.assertEqual(list_view.locator("text=GitHub").count(), 1)
        # The same claim on the way back, and the one that matters more: the
        # list is the default view, and a table is not the flat grid the
        # mosaic is - a container choice in the observer that worked for one
        # could miss the other.
        self.page.wait_for_selector(
            "[data-testid='entry-list'] svg[data-lucide]",
            state="attached",
            timeout=10000,
        )
        expect(
            list_view.locator("i[data-lucide]"),
            "a placeholder was left undrawn in the rebuilt table",
        ).to_have_count(0, timeout=10000)

    def test_a_second_vault_is_created_and_switched_to_without_unlocking_again(self):
        """Switching is the gesture the listing used to own, and the one that
        had to stop being a navigation."""
        self._open_vault()

        self.page.click("[data-testid='vault-switcher']")
        self.page.click("text=New vault")
        self.page.wait_for_selector(".modal-box input[type=text]")
        self.page.fill(".modal-box input[type=text] >> nth=0", "Work")
        self.page.click(".modal-box button:has-text('Create')")
        # Named on the switcher, not merely named in the URL: the history entry
        # is written before the load it precedes, so the address bar changes
        # while the contents are still in flight.
        self._wait_for_switcher_named("Work")

        self.page.click("[data-testid='vault-switcher']")
        self.page.wait_for_selector("[data-testid='vault-row'] >> nth=1", timeout=30000)
        self.assertEqual(self.page.locator("[data-testid='vault-row']").count(), 2)

        self.page.locator("[data-testid='vault-row']:not(.active)").first.click()
        self._wait_for_switcher_named("Personal")
        # No gate came back between the two vaults: the closure holding the
        # keys survived, because nothing navigated.
        self.assertEqual(
            self.page.locator("input[autocomplete='current-password']").count(), 0
        )

    def test_a_vault_is_switched_to_from_the_keyboard(self):
        """The switcher is the whole of vault management now, so a row that
        only answers a pointer takes vault switching away from anyone not
        using one."""
        self._open_vault()

        self.page.click("[data-testid='vault-switcher']")
        self.page.click("text=New vault")
        self.page.wait_for_selector(".modal-box input[type=text]")
        self.page.fill(".modal-box input[type=text] >> nth=0", "Work")
        self.page.click(".modal-box button:has-text('Create')")
        self._wait_for_switcher_named("Work")

        self.page.click("[data-testid='vault-switcher']")
        self.page.wait_for_selector("[data-testid='vault-row'] >> nth=1", timeout=30000)
        row = self.page.locator("[data-testid='vault-row']:not(.active)").first
        row.focus()
        self.assertTrue(
            row.evaluate("el => el === document.activeElement"),
            "the row never took focus, so no key could reach it",
        )
        row.press("Enter")
        self._wait_for_switcher_named("Personal")

    def test_the_new_entry_command_opens_the_form(self):
        """Registered on /vault since the module shipped, and dead until now:
        the listing that answered there had no vault to write into."""
        self._open_vault()
        self.page.goto(f"{self.live_server_url}/vault?action=new")
        self._unlock()
        self.page.wait_for_selector(".modal.modal-open", timeout=30000)

    def test_no_vault_content_field_is_eligible_for_autofill(self):
        """The browser's own password manager must not offer to save vault
        entries, and no field content may reach a remote spell checker.

        Read off the rendered page rather than off the templates: a field a
        component inserts at runtime is exactly the one a template scan misses.
        """
        self._open_vault()
        self.page.get_by_role("button", name="New", exact=True).click()
        self.page.get_by_role("button", name="New login").first.click()
        self.page.wait_for_selector(".modal-box input[type=text]")
        # The authenticator key input only exists once its control is opened,
        # so the audit has to open it to see it.
        self.page.get_by_role("button", name="Add").click()
        # And the generator's own controls, which exist only while its panel
        # is open. A component inserting fields at runtime is the case this
        # audit is for; the separator is a <select> and so out of the scan's
        # reach, but the two range inputs are not.
        self.page.click("button[aria-label='Generate a password']")
        self.page.click(".modal-box button:has-text('Passphrase')")
        self.page.wait_for_selector(".modal-box select.select-xs")
        # Scoped to the entry dialog: the shared layout also mounts the help,
        # prompt and file-picker dialogs on this page, and their fields are
        # someone else's surface to harden.
        # ``off`` alone here: none of these fields is a credential the browser
        # could know, so none of them has any business naming one.
        result = self._audit_autofill(".modal-box:has-text('Save')", declined=["off"])
        audited, offenders = result["audited"], result["offenders"]
        # An empty offenders list is also what a selector matching nothing
        # produces - a relabelled Save button or a restructured dialog must
        # fail this test, not pass it vacuously. Naming the three fields the
        # test exists to cover (the name, a secret field, and the
        # authenticator key control only "Add" reveals) makes that failure
        # specific rather than a bare "matched zero".
        self.assertTrue(audited, "the audit selector matched no fields at all")
        for expected in ("Name", "Password", "Authenticator key"):
            self.assertTrue(
                any(expected in identifier for identifier in audited),
                f"expected the audit to see the {expected!r} field, saw {audited!r}",
            )
        self.assertEqual(offenders, [])

        # The export dialog is the other place this screen asks for a secret,
        # and it is reached from the sidebar - which the entry dialog's
        # backdrop covers, so that one has to go first.
        # The dialog's own Cancel, named by the action row it sits in: the
        # authenticator control opened above carries a Cancel too, and it
        # comes first in the document.
        self.page.click(
            ".modal-box:has-text('Save') .modal-action button:has-text('Cancel')"
        )
        self._open_export()
        # The confirmation field is instantiated by the first keystroke in the
        # passphrase field, so the audit has to type to see it.
        self.page.fill("#export-passphrase", "typed")
        self.page.wait_for_selector("#export-confirm", state="attached", timeout=10000)
        # The one scope where ``new-password`` is right: the user is choosing
        # a secret here, not recalling one.
        result = self._audit_autofill(self.EXPORT_BOX, declined=["off", "new-password"])
        audited, offenders = result["audited"], result["offenders"]
        for expected in ("Archive passphrase", "Confirm"):
            self.assertTrue(
                any(expected in identifier for identifier in audited),
                f"expected the audit to see the {expected!r} field, saw {audited!r}",
            )
        self.assertEqual(offenders, [])

    def test_a_revealed_password_is_hidden_again_when_the_panel_closes(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")
        self.page.click("tbody tr:has-text('GitHub')")
        panel = self.page.locator(PANEL)
        panel.wait_for(timeout=10000)
        self.assertNotIn("hunter2", panel.inner_text())

        self.page.click("button[aria-label='Reveal the password']")
        self.page.wait_for_selector("button[aria-label='Hide the password']")
        self.assertIn("hunter2", panel.inner_text())

        self.page.click("button[aria-label='Close the panel']")
        self.page.click("tbody tr:has-text('GitHub')")
        panel.wait_for(timeout=10000)
        # Reopening must not bring the value back: the reveal is per visit.
        self.assertNotIn("hunter2", panel.inner_text())
        self.page.wait_for_selector("button[aria-label='Reveal the password']")

    def test_the_one_time_code_matches_the_reference_implementation(self):
        """The bundle against the Python oracle in a real engine.

        The node:vm parity suite runs the same bundle under another realm, and
        cbor-x already proved that is not the same thing.
        """
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")
        self._add_totp_key("GitHub")
        self.page.click("tbody tr:has-text('GitHub')")
        panel = self.page.locator(PANEL)
        panel.wait_for(timeout=10000)
        # Two gates, one symptom: the section is hidden when the row carries
        # no key or the registry withholds copy_totp, the code is missing when
        # the derivation did not land. Waiting on each in turn says which.
        self._wait_for_totp_section(panel)
        code = panel.locator("[data-totp-code]")
        code.wait_for(timeout=15000)
        shown = code.inner_text().strip()

        secret = totp.base32_decode(self.TOTP_SECRET)
        now = int(time.time())
        # The period may roll over between the render and this line, so the
        # previous window counts as agreement. Widening the product's window
        # to make a test pass would be the wrong repair.
        accepted = {
            totp.totp_code(secret, algorithm="SHA1", digits=6, period=30, at=at)
            for at in (now, now - 30)
        }
        self.assertIn(shown, accepted)

    def test_revealing_the_key_shows_the_key_and_not_the_uri(self):
        """What the row is labelled is what it shows.

        The field is stored as a whole ``otpauth://`` uri, so a reveal that
        printed it verbatim would put the parameters on screen and leave the
        user to pick the secret out of them - which is what they retype into
        another authenticator.
        """
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")
        self._add_totp_key("GitHub")
        self.page.click("tbody tr:has-text('GitHub')")
        panel = self.page.locator(PANEL)
        self._wait_for_totp_section(panel)
        self.assertNotIn(self.TOTP_SECRET, panel.inner_text())

        self.page.click("button[aria-label='Reveal the authenticator key']")
        self.page.wait_for_selector("button[aria-label='Hide the authenticator key']")
        shown = panel.inner_text()
        self.assertIn(self.TOTP_SECRET, shown)
        self.assertNotIn("otpauth://", shown)

    def test_copying_the_one_time_code_never_copies_the_key(self):
        self._open_vault()
        self._create_entry("GitHub", "octocat", "hunter2")
        self._add_totp_key("GitHub")
        self.page.click("tbody tr:has-text('GitHub')")
        panel = self.page.locator(PANEL)
        self._wait_for_totp_section(panel)
        self.page.wait_for_selector("button[aria-label='Copy the authenticator code']")
        self.page.click("button[aria-label='Copy the authenticator code']")
        # The copy opens the field, derives the code and only then writes: the
        # banner is the postcondition, as it is for the password copy above.
        self.page.wait_for_selector("text=Authenticator code copied", timeout=10000)
        copied = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertRegex(copied, r"^[0-9]{6}$")
        self.assertNotIn(self.TOTP_SECRET, copied)
