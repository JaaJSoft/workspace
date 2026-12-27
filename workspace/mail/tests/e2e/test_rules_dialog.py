"""E2E test: opening an existing mail rule for edit pre-selects the stored
condition field/operator in the Simple-mode form.

The bug this guards against (frontend-only, invisible to backend tests):
the condition ``field`` and ``op`` ``<select>``s are populated by Alpine
``<template x-for>`` loops, while the action-type ``<select>`` uses static
``<option>`` markup. When the edit form opens, Alpine binds ``x-model`` on
the field/op selects *before* it has rendered their ``<option>`` children,
so ``el.value = <stored value>`` silently no-ops and the select falls back
to its first option ("From" / "contains"). The underlying model is correct,
but the user sees the wrong field, so edits appear not to "take".

Only a real browser can prove the rendered ``<select>.value`` matches the
stored rule: the binding race is a DOM/Alpine timing effect that a pure-JS
or Django view test cannot observe (the component data is right either way).
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.mail.models import MailAccount, MailFolder, MailRule


class RulesEditFormPreselectTests(PlaywrightTestCase):
    """Editing a rule must show its stored field/operator, not the defaults."""

    def _make_account(self, user):
        return MailAccount.objects.create(
            owner=user,
            email="alice@example.com",
            display_name="Alice",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice@example.com",
        )

    def test_edit_form_preselects_stored_field_and_op(self):
        user = self.create_user(username="alice")
        account = self._make_account(user)
        # A non-default leaf: field != "from" (first option) and
        # op != "contains" (first compatible op), so a fallback to the
        # first option is unambiguously distinguishable from the real value.
        rule = MailRule.objects.create(
            account=account,
            name="Subject rule",
            position=0,
            conditions={"field": "subject", "op": "equals", "value": "urgent"},
            actions=[{"type": "mark_read"}],
        )

        self.login_as(user)
        self.page.goto(f"{self.live_server_url}/mail")

        # Open the per-account rules dialog through the same entry point the
        # account context menu uses (``showRules``). Driving the Alpine
        # method directly avoids the fixed-position context-menu hit-testing
        # without changing the code path under test, which is the edit-form
        # render triggered by the click below.
        self.page.wait_for_function(
            "() => window.Alpine && document.querySelector('[x-data=\"mailApp()\"]')"
        )
        self.page.evaluate(
            """async (uuid) => {
              const root = document.querySelector('[x-data="mailApp()"]');
              const app = Alpine.$data(root);
              const acc = app.accounts.find(a => a.uuid === uuid);
              await app.showRules(acc);
            }""",
            str(account.uuid),
        )

        # Click the real "Edit" button on the rule row -> rulesOpenForm(rule).
        edit_btn = self.page.get_by_role("button", name="Edit rule")
        expect(edit_btn).to_be_visible()
        edit_btn.click()

        # The form's condition selects must reflect the stored rule. On the
        # buggy code these resolve to "from"/"contains" (first option).
        field_select = self.page.locator(
            'select[x-model="rulesForm.simpleCondition.field"]'
        )
        op_select = self.page.locator('select[x-model="rulesForm.simpleCondition.op"]')
        expect(field_select).to_be_visible()
        expect(field_select).to_have_value("subject")
        expect(op_select).to_have_value("equals")

        # Saving without touching the field must keep it as "subject":
        # proves the displayed value and the persisted value agree. Scope the
        # locator to the rules dialog: other always-in-DOM dialogs (e.g. the
        # signature dialog) also expose a "Save" button, so an unscoped
        # get_by_role would violate strict mode.
        self.page.locator("#mail-rules-dialog").get_by_role(
            "button", name="Save"
        ).click()
        self.page.wait_for_function(
            """(uuid) => {
              const root = document.querySelector('[x-data="mailApp()"]');
              const app = Alpine.$data(root);
              const r = (app.rulesList || []).find(x => x.uuid === uuid);
              return r && r.conditions && r.conditions.field === 'subject';
            }""",
            arg=str(rule.uuid),
        )


class RulesFormShowsWhatItSavesTests(PlaywrightTestCase):
    """What the simple form displays is what its Save stores."""

    FIELD = 'select[x-model="rulesForm.simpleCondition.field"]'
    OP = 'select[x-model="rulesForm.simpleCondition.op"]'
    VALUE = 'input[x-model="rulesForm.simpleCondition.value"]'
    ACTION = 'select[x-model="rulesForm.simpleAction.type"]'
    LABEL = 'select[x-model="rulesForm.simpleAction.label_id"]'

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice@example.com",
        )

    def _open(self):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/mail")
        self.page.wait_for_function(
            "() => window.Alpine && document.querySelector('[x-data=\"mailApp()\"]')"
        )
        self.page.evaluate(
            """async (uuid) => {
              const app = Alpine.$data(document.querySelector('[x-data="mailApp()"]'));
              await app.showRules(app.accounts.find(a => a.uuid === uuid));
            }""",
            str(self.account.uuid),
        )
        return self.page.locator("#mail-rules-dialog")

    def _save(self, dialog):
        dialog.get_by_role("button", name="Save").click()
        expect(dialog.get_by_role("button", name="Edit rule")).to_be_visible()
        return MailRule.objects.get()

    def test_the_label_shown_first_is_the_one_saved(self):
        dialog = self._open()
        dialog.get_by_role("button", name="New rule").click()
        dialog.get_by_placeholder("Rule name").fill("Label it")
        dialog.locator(self.VALUE).fill("news@example.com")
        dialog.locator(self.ACTION).select_option("add_label")

        label = self.user.mail_labels.order_by("position", "name").first()
        expect(dialog.locator(self.LABEL)).to_have_value(str(label.uuid))
        rule = self._save(dialog)

        self.assertEqual(
            rule.actions, [{"type": "add_label", "label_id": str(label.uuid)}]
        )

    def test_the_simple_form_opens_on_what_the_json_says(self):
        MailRule.objects.create(
            account=self.account,
            name="Case",
            conditions={
                "field": "subject",
                "op": "ends_with",
                "value": "Now",
                "case_sensitive": True,
            },
            actions=[{"type": "star"}],
        )
        dialog = self._open()
        dialog.get_by_role("button", name="Edit rule").click()
        simple = dialog.get_by_role("button", name="Simple", exact=True)
        conditions = dialog.locator(
            'textarea[x-model="rulesForm.advancedConditionsText"]'
        )

        simple.click()
        expect(dialog.get_by_text("Simple mode cannot show")).to_be_visible()
        expect(conditions).to_be_visible()

        conditions.fill('{"field": "date", "op": "less_than", "value": "2026-01-01"}')
        simple.click()

        expect(dialog.locator(self.FIELD)).to_have_value("date")
        expect(dialog.locator(self.OP)).to_have_value("less_than")
        expect(dialog.locator(self.VALUE)).to_have_value("2026-01-01")
        expect(dialog.locator(self.ACTION)).to_have_value("star")


class RulesApplyLeftRunningTests(PlaywrightTestCase):
    """The dialog closed and opened again while a rule runs on a folder."""

    def test_the_run_stays_the_only_one_and_its_outcome_is_told(self):
        user = self.create_user(username="alice")
        account = MailAccount.objects.create(
            owner=user,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice@example.com",
        )
        MailFolder.objects.create(account=account, name="INBOX", folder_type="inbox")
        MailRule.objects.create(
            account=account,
            name="Newsletters",
            conditions={"field": "from", "op": "contains", "value": "news"},
            actions=[{"type": "mark_read"}],
        )
        held = []
        self.page.route("**/api/v1/mail/rules/*/apply", held.append)

        self.login_as(user)
        self.page.goto(f"{self.live_server_url}/mail")
        self.page.wait_for_function(
            "() => window.Alpine && document.querySelector('[x-data=\"mailApp()\"]')"
        )
        dialog = self.page.locator("#mail-rules-dialog")
        run = dialog.locator("button.btn-warning")

        self._open_apply(account)
        run.click()
        with self.page.expect_request("**/api/v1/mail/rules/*/apply"):
            self.page.get_by_role("button", name="Apply", exact=True).click()
        self.page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()

        self._open_apply(account)
        expect(run).to_be_visible()
        expect(run).to_be_disabled()

        held[0].fulfill(
            json={
                "scanned": 9,
                "matched": 7,
                "applied": 7,
                "imap_failed": 0,
                "total": 9,
                "is_capped": False,
            }
        )
        expect(run).to_be_enabled()
        toast = self.page.locator("#app-alerts-container")
        expect(toast).to_contain_text("Newsletters")
        expect(toast).to_contain_text("Applied to 7 messages.")

    def _open_apply(self, account):
        self.page.evaluate(
            """async (uuid) => {
              const app = Alpine.$data(document.querySelector('[x-data="mailApp()"]'));
              await app.showRules(app.accounts.find(a => a.uuid === uuid));
              app.rulesOpenApply(app.rulesList[0]);
            }""",
            str(account.uuid),
        )
