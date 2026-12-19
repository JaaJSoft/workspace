import uuid
from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailMessage,
    MailMessageLabel,
    MailRule,
    MailRuleLog,
)
from workspace.mail.services.rules.engine import (
    apply_rule_to_folder,
    run_rules_for_messages,
)
from workspace.mail.tests.imap_fake import fake_imap
from workspace.mail.tests.test_batch_cost import statements_without_savepoints

User = get_user_model()


class EngineTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="eu", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="e@x.com",
            imap_host="x",
            smtp_host="x",
            username="e@x.com",
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.label = self.account.owner.mail_labels.first()  # auto-seeded
        self.msg = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            from_name="",
            from_email="newsletter@news.com",
            subject="Daily news",
        )

    def _rule(self, **kw):
        kw.setdefault("account", self.account)
        kw.setdefault("name", "r")
        kw.setdefault(
            "conditions",
            {
                "field": "from",
                "op": "contains",
                "value": "@news.com",
            },
        )
        kw.setdefault(
            "actions",
            [
                {"type": "add_label", "label_id": str(self.label.uuid)},
            ],
        )
        return MailRule.objects.create(**kw)

    def test_takes_more_messages_than_a_statement_binds(self):
        rule = self._rule()
        limit = 50
        uuids = [str(uuid.uuid4()) for _ in range(limit * 2)]
        uuids.append(str(self.msg.uuid))
        with sqlite_parameter_limit(limit):
            summary = run_rules_for_messages(self.account, uuids)
        self.assertEqual(summary, {str(self.msg.uuid): [str(rule.uuid)]})

    def test_match_runs_action_and_writes_log(self):
        rule = self._rule()
        summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
        self.assertEqual(summary[str(self.msg.uuid)], [str(rule.uuid)])
        self.assertTrue(
            MailMessageLabel.objects.filter(
                message=self.msg, label=self.label
            ).exists(),
        )
        log = MailRuleLog.objects.get(rule=rule, message=self.msg)
        self.assertEqual(log.rule_name_snapshot, rule.name)
        self.assertEqual(len(log.actions_applied), 1)
        rule.refresh_from_db()
        self.assertEqual(rule.match_count, 1)
        self.assertIsNotNone(rule.last_matched_at)

    def test_naive_date_rule_costs_no_query_per_message(self):
        # A date without an offset is read in the account owner's zone; the
        # owner comes with the messages instead of one query each.
        from django.core.cache import cache
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.addCleanup(cache.clear)
        rule = self._rule(
            conditions={"field": "date", "op": "greater_than", "value": "2000-01-01"}
        )

        from datetime import UTC, datetime

        sent = datetime(2026, 5, 1, tzinfo=UTC)
        MailMessage.objects.filter(pk=self.msg.pk).update(date=sent)

        def queries_for(count):
            for uid in range(MailMessage.objects.count() + 1, count + 1):
                MailMessage.objects.create(
                    account=self.account, folder=self.folder, imap_uid=uid, date=sent
                )
            cache.clear()
            with CaptureQueriesContext(connection) as ctx:
                apply_rule_to_folder(rule, self.folder, dry_run=True)
            return len(ctx.captured_queries)

        self.assertEqual(queries_for(1), queries_for(4))

    def test_disabled_rule_skipped(self):
        self._rule(is_enabled=False)
        summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
        self.assertEqual(summary, {})
        self.assertEqual(MailRuleLog.objects.count(), 0)

    def test_no_match_no_log(self):
        self._rule(
            conditions={"field": "from", "op": "contains", "value": "@other.com"}
        )
        summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
        self.assertEqual(summary, {})

    def test_position_ordering(self):
        # Rule with higher position runs LATER (position 0 first).
        first = self._rule(name="first", position=0)
        second = self._rule(name="second", position=1)
        summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
        self.assertEqual(
            summary[str(self.msg.uuid)], [str(first.uuid), str(second.uuid)]
        )

    def test_stop_processing_halts_chain(self):
        first = self._rule(name="first", position=0, stop_processing=True)
        self._rule(name="second", position=1)
        summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
        self.assertEqual(summary[str(self.msg.uuid)], [str(first.uuid)])

    def test_delete_action_halts_chain_for_message(self):
        MailFolder.objects.create(
            account=self.account,
            name="Trash",
            display_name="Trash",
            folder_type="trash",
        )
        with patch(
            "workspace.mail.services.imap_messages.move_message", return_value=900
        ):
            self._rule(name="delrule", position=0, actions=[{"type": "delete"}])
            self._rule(name="afterdel", position=1)
            summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
            self.assertEqual(len(summary[str(self.msg.uuid)]), 1)

    def test_rule_failure_does_not_break_other_rules(self):
        # First rule has a valid action but we'll force it to crash; second rule still runs.
        bad = self._rule(
            name="bad",
            position=0,
            actions=[
                {
                    "type": "add_label",
                    "label_id": "00000000-0000-0000-0000-000000000000",
                }
            ],
        )
        good = self._rule(name="good", position=1)
        summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
        # The 'bad' rule "matched" (conditions match) but its action failed.
        # Engine still records both rules as having matched.
        self.assertEqual(summary[str(self.msg.uuid)], [str(bad.uuid), str(good.uuid)])

    def test_no_messages_no_rules_returns_empty(self):
        self.assertEqual(run_rules_for_messages(self.account, []), {})
        self.assertEqual(run_rules_for_messages(self.account, [str(self.msg.uuid)]), {})

    def test_other_account_rule_does_not_apply(self):
        other = User.objects.create_user(username="oth", password="p")
        other_account = MailAccount.objects.create(
            owner=other,
            email="o@x.com",
            imap_host="x",
            smtp_host="x",
            username="o@x.com",
        )
        MailRule.objects.create(
            account=other_account,
            name="leak",
            conditions={"field": "from", "op": "contains", "value": "@news.com"},
            actions=[{"type": "mark_read"}],
        )
        summary = run_rules_for_messages(self.account, [str(self.msg.uuid)])
        self.assertEqual(summary, {})


class ApplyRuleToFolderTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="af", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="a@x.com",
            imap_host="x",
            smtp_host="x",
            username="a@x.com",
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.label = self.account.owner.mail_labels.first()

    def _msg(self, **kw):
        kw.setdefault("account", self.account)
        kw.setdefault("folder", self.folder)
        kw.setdefault("from_email", "newsletter@news.com")
        kw.setdefault("subject", "Daily news")
        return MailMessage.objects.create(**kw)

    def _rule(self, **kw):
        kw.setdefault("account", self.account)
        kw.setdefault("name", "r")
        kw.setdefault(
            "conditions", {"field": "from", "op": "contains", "value": "@news.com"}
        )
        kw.setdefault(
            "actions", [{"type": "add_label", "label_id": str(self.label.uuid)}]
        )
        return MailRule.objects.create(**kw)

    def test_dry_run_counts_without_applying(self):
        self._msg(imap_uid=1)
        self._msg(imap_uid=2, from_name="", from_email="x@other.com")
        rule = self._rule()
        result = apply_rule_to_folder(rule, self.folder, dry_run=True)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["applied"], 0)
        self.assertEqual(result["scanned"], 2)
        self.assertEqual(result["total"], 2)
        self.assertFalse(result["capped"])
        self.assertEqual(MailMessageLabel.objects.count(), 0)
        self.assertEqual(MailRuleLog.objects.count(), 0)
        rule.refresh_from_db()
        self.assertEqual(rule.match_count, 0)

    def test_real_apply_runs_actions_logs_and_stats(self):
        m = self._msg(imap_uid=1)
        rule = self._rule()
        result = apply_rule_to_folder(rule, self.folder, dry_run=False)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["applied"], 1)
        self.assertEqual(result["imap_failed"], 0)
        self.assertTrue(
            MailMessageLabel.objects.filter(message=m, label=self.label).exists()
        )
        self.assertEqual(MailRuleLog.objects.filter(rule=rule, message=m).count(), 1)
        rule.refresh_from_db()
        self.assertEqual(rule.match_count, 1)
        self.assertIsNotNone(rule.last_matched_at)

    def test_cap_limits_scan(self):
        for i in range(3):
            self._msg(imap_uid=i + 1)
        rule = self._rule()
        result = apply_rule_to_folder(rule, self.folder, dry_run=True, limit=2)
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["scanned"], 2)
        self.assertTrue(result["capped"])

    def test_scans_alias_folder_too(self):
        alias = MailFolder.objects.create(
            account=self.account,
            name="Corbeille",
            display_name="Corbeille",
            folder_type="other",
            alias_of=self.folder,
        )
        self._msg(imap_uid=1)
        self._msg(imap_uid=2, folder=alias)
        rule = self._rule()
        result = apply_rule_to_folder(rule, self.folder, dry_run=True)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["matched"], 2)

    def test_disabled_rule_still_applies(self):
        self._msg(imap_uid=1)
        rule = self._rule(is_enabled=False)
        result = apply_rule_to_folder(rule, self.folder, dry_run=False)
        self.assertEqual(result["applied"], 1)

    def test_stats_not_advanced_when_log_write_fails(self):
        self._msg(imap_uid=1)
        rule = self._rule()
        with patch.object(
            MailRuleLog.objects, "bulk_create", side_effect=Exception("db down")
        ):
            result = apply_rule_to_folder(rule, self.folder, dry_run=False)
        self.assertEqual(result["applied"], 1)
        rule.refresh_from_db()
        self.assertEqual(rule.match_count, 0)
        self.assertIsNone(rule.last_matched_at)

    def test_the_audit_survives_a_settle_that_fails(self):
        m = self._msg(imap_uid=1)
        rule = self._rule()
        with patch(
            "workspace.mail.services.rules.engine.ActionBatch.finish",
            side_effect=Exception("db down"),
        ):
            result = apply_rule_to_folder(rule, self.folder, dry_run=False)
        self.assertEqual(result["applied"], 1)
        self.assertEqual(MailRuleLog.objects.filter(rule=rule, message=m).count(), 1)
        rule.refresh_from_db()
        self.assertEqual(rule.match_count, 1)

    def test_delete_action_clears_an_existing_unread_notification(self):
        """apply_rule_to_folder runs against existing messages, unlike the
        sync path, so a message it deletes can already carry a notification
        (e.g. delivered earlier under notify mode "all"). Soft delete never
        cascades that row - it must be marked read explicitly; the same holds
        for a message moved to Trash."""
        from workspace.notifications.models import Notification

        m = self._msg(imap_uid=1)
        notif = Notification.objects.create(
            recipient=self.user,
            origin="mail",
            icon="",
            title="Hi",
            mail_message=m,
        )
        rule = self._rule(actions=[{"type": "delete"}])
        MailFolder.objects.create(
            account=self.account,
            name="Trash",
            display_name="Trash",
            folder_type="trash",
        )

        with patch(
            "workspace.mail.services.imap_messages.move_message", return_value=900
        ):
            result = apply_rule_to_folder(rule, self.folder, dry_run=False)

        self.assertEqual(result["applied"], 1)
        notif.refresh_from_db()
        self.assertIsNotNone(notif.read_at)

    def test_imap_failure_counted(self):
        self._msg(imap_uid=1)
        target = MailFolder.objects.create(
            account=self.account,
            name="Archive",
            display_name="Archive",
            folder_type="archive",
        )
        rule = self._rule(
            actions=[{"type": "move_to_folder", "folder_id": str(target.uuid)}]
        )
        with patch(
            "workspace.mail.services.imap_messages.move_message",
            side_effect=Exception("boom"),
        ):
            result = apply_rule_to_folder(rule, self.folder, dry_run=False)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["imap_failed"], 1)


class EngineBatchingTests(TestCase):
    """Regression tests for the per-message query/parse fan-out in
    run_rules_for_messages."""

    def setUp(self):
        self.user = User.objects.create_user(username="ebu", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="eb@x.com",
            imap_host="x",
            smtp_host="x",
            username="eb@x.com",
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.label = self.account.owner.mail_labels.first()
        self.messages = [
            MailMessage.objects.create(
                account=self.account,
                folder=self.folder,
                imap_uid=i,
                from_name="",
                from_email="newsletter@news.com",
                subject=f"News {i}",
            )
            for i in range(1, 4)
        ]
        self.uuids = [str(m.uuid) for m in self.messages]

    def _rule(self, **kw):
        kw.setdefault("account", self.account)
        kw.setdefault("name", "r")
        kw.setdefault(
            "conditions",
            {"field": "from", "op": "contains", "value": "@news.com"},
        )
        kw.setdefault(
            "actions",
            [{"type": "add_label", "label_id": str(self.label.uuid)}],
        )
        return MailRule.objects.create(**kw)

    def test_conditions_parsed_once_per_rule(self):
        from workspace.mail.services.rules import engine as engine_mod

        self._rule(name="a", position=0)
        self._rule(name="b", position=1)
        with patch.object(
            engine_mod,
            "parse_conditions",
            wraps=engine_mod.parse_conditions,
        ) as mock_parse:
            run_rules_for_messages(self.account, self.uuids)
        self.assertEqual(
            mock_parse.call_count,
            2,
            "conditions must be parsed once per rule, not per (rule x message)",
        )

    def test_logs_and_stats_batched(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        rule = self._rule()
        with CaptureQueriesContext(connection) as ctx:
            run_rules_for_messages(self.account, self.uuids)

        log_inserts = [
            q
            for q in ctx.captured_queries
            if "INSERT INTO" in q["sql"] and "mailrulelog" in q["sql"]
        ]
        self.assertEqual(len(log_inserts), 1, "rule logs must be bulk-inserted")

        stat_updates = [
            q
            for q in ctx.captured_queries
            if q["sql"].startswith("UPDATE") and "match_count" in q["sql"]
        ]
        self.assertEqual(
            len(stat_updates), 1, "match counts must be updated once per rule"
        )

        # Aggregation correctness: one log per message, count reflects all.
        self.assertEqual(MailRuleLog.objects.filter(rule=rule).count(), 3)
        rule.refresh_from_db()
        self.assertEqual(rule.match_count, 3)
        self.assertIsNotNone(rule.last_matched_at)

    def test_stats_not_advanced_when_log_write_fails(self):
        """match_count/last_matched_at must stay consistent with the audit
        trail: when the MailRuleLog bulk insert fails, the counters must
        not advance past the logs that were never written."""
        rule = self._rule()
        with patch.object(
            MailRuleLog.objects, "bulk_create", side_effect=Exception("db down")
        ):
            summary = run_rules_for_messages(self.account, self.uuids)
        # Matches are still reported to the caller (actions did run) ...
        self.assertEqual(len(summary), 3)
        # ... but neither logs nor counters were persisted.
        self.assertEqual(MailRuleLog.objects.count(), 0)
        rule.refresh_from_db()
        self.assertEqual(rule.match_count, 0)
        self.assertIsNone(rule.last_matched_at)


class ApplyRuleCostTests(TestCase):
    """Applying a rule to a folder runs the same statements whatever the
    folder holds, but for what its action writes on each message, stated per
    test. Each run scans a folder of its own, every message carrying a label
    so that the label counters have something to count."""

    NEWS = {"field": "from", "op": "contains", "value": "@news.com"}

    def setUp(self):
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="cost", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="cost@x.com",
            imap_host="x",
            smtp_host="x",
            username="cost@x.com",
        )
        self.server = self.enterContext(fake_imap())
        for name, folder_type in (("Projects", "other"), ("Trash", "trash")):
            MailFolder.objects.create(
                account=self.account,
                name=name,
                display_name=name,
                folder_type=folder_type,
            )
            self.server.mailbox(name)
        self.label, self.other_label = self.account.owner.mail_labels.all()[:2]
        self.runs = 0

    def run_rule(self, count, actions, conditions=NEWS, dry_run=False):
        self.runs += 1
        name = f"Run{self.runs}"
        folder = MailFolder.objects.create(
            account=self.account, name=name, display_name=name, folder_type="other"
        )
        for _ in range(count):
            message = MailMessage.objects.create(
                account=self.account,
                folder=folder,
                imap_uid=self.server.deliver(name),
                from_email="newsletter@news.com",
                date=datetime(2026, 5, 1, tzinfo=UTC),
            )
            MailMessageLabel.objects.create(message=message, label=self.label)
        rule = MailRule.objects.create(
            account=self.account, name=name, conditions=conditions, actions=actions
        )
        with CaptureQueriesContext(connection) as captured:
            result = apply_rule_to_folder(rule, folder, dry_run=dry_run)
        self.assertEqual(result["matched"], count)
        self.assertEqual(result["imap_failed"], 0)
        return len(statements_without_savepoints(captured))

    def assertCostPerMessage(self, per_message, actions):
        self.run_rule(1, actions)
        small = self.run_rule(3, actions)
        large = self.run_rule(6, actions)
        self.assertEqual(large - small, 3 * per_message, (small, large))

    def test_add_label(self):
        # The link's lookup and its INSERT.
        self.assertCostPerMessage(
            2, [{"type": "add_label", "label_id": str(self.other_label.uuid)}]
        )

    def test_remove_label(self):
        # The DELETE of the link.
        self.assertCostPerMessage(
            1, [{"type": "remove_label", "label_id": str(self.label.uuid)}]
        )

    def test_mark_read(self):
        # The UPDATE of the flag.
        self.assertCostPerMessage(1, [{"type": "mark_read"}])

    def test_move_to_folder(self):
        # The check that the copy's UID is free and the UPDATE re-pointing.
        projects = MailFolder.objects.get(account=self.account, name="Projects")
        self.assertCostPerMessage(
            2, [{"type": "move_to_folder", "folder_id": str(projects.uuid)}]
        )

    def test_delete(self):
        # The same, into the Trash.
        self.assertCostPerMessage(2, [{"type": "delete"}])

    def test_a_naive_date_reads_the_owner_timezone_once(self):
        from workspace.users.services import settings as user_settings

        conditions = {"field": "date", "op": "greater_than", "value": "2000-01-01"}
        with patch.object(
            user_settings,
            "get_user_timezone",
            wraps=user_settings.get_user_timezone,
        ) as zone:
            self.run_rule(4, [{"type": "mark_read"}], conditions, dry_run=True)

        self.assertEqual(zone.call_count, 1)
