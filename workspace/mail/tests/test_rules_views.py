import threading
import uuid
from unittest import skipUnless
from unittest.mock import patch

import regex
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from workspace.common.tests.meanwhile import written_meanwhile
from workspace.common.tests.races import another_connection_waits_on_a_lock, in_thread
from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailMessage,
    MailRule,
    MailRuleLog,
)
from workspace.mail.serializers import MailRuleSerializer
from workspace.mail.services.rules.patterns import MAX_PATTERN_LENGTH

User = get_user_model()

FROM_NEWS = {"field": "from", "op": "contains", "value": "@news.com"}


def _account(owner, email):
    return MailAccount.objects.create(
        owner=owner, email=email, imap_host="x", smtp_host="x", username=email
    )


class _Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="vu", password="p")
        self.account = _account(self.user, "v@x.com")
        self.label = self.account.owner.mail_labels.first()
        self.other = User.objects.create_user(username="o", password="p")
        self.other_account = _account(self.other, "o@x.com")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def assertSameAnswer(self, hidden, unknown, hidden_uuid=None, unknown_uuid=None):
        """A row out of reach answers like one that does not exist."""
        content = unknown.content
        if hidden_uuid is not None:
            content = content.replace(
                str(unknown_uuid).encode(), str(hidden_uuid).encode()
            )
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, content)
        )


class MailRuleCRUDTests(_Base):
    def test_list_empty(self):
        resp = self.client.get(f"/api/v1/mail/rules?account={self.account.uuid}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])

    def test_list_without_a_filter_spans_the_callers_accounts_in_run_order(self):
        second = _account(self.user, "a@x.com")
        MailRule.objects.create(account=self.account, name="late", position=1)
        MailRule.objects.create(account=self.account, name="early", position=0)
        MailRule.objects.create(account=second, name="elsewhere", position=0)
        MailRule.objects.create(account=self.other_account, name="leak")

        resp = self.client.get("/api/v1/mail/rules")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [rule["name"] for rule in resp.data], ["elsewhere", "early", "late"]
        )
        self.assertNotIn("X-Has-More", resp)

    def test_filter_by_account_email(self):
        second = _account(self.user, "a@x.com")
        MailRule.objects.create(account=self.account, name="here")
        MailRule.objects.create(account=second, name="elsewhere")

        resp = self.client.get("/api/v1/mail/rules?account_email=A@x.com")

        self.assertEqual([rule["name"] for rule in resp.data], ["elsewhere"])

    def test_filter_by_enabled(self):
        MailRule.objects.create(account=self.account, name="on")
        MailRule.objects.create(account=self.account, name="off", is_enabled=False)

        on = self.client.get("/api/v1/mail/rules?enabled=true")
        off = self.client.get("/api/v1/mail/rules?enabled=false")
        bad = self.client.get("/api/v1/mail/rules?enabled=maybe")

        self.assertEqual([rule["name"] for rule in on.data], ["on"])
        self.assertEqual([rule["name"] for rule in off.data], ["off"])
        self.assertEqual(bad.status_code, 400)
        self.assertIn("enabled", bad.data)

    def test_other_users_account_lists_like_an_unknown_one(self):
        MailRule.objects.create(account=self.other_account, name="leak")
        hidden = self.client.get(
            f"/api/v1/mail/rules?account={self.other_account.uuid}"
        )
        unknown = self.client.get(f"/api/v1/mail/rules?account={uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.data, [])
        self.assertSameAnswer(hidden, unknown)

    def test_list_malformed_account_400(self):
        resp = self.client.get("/api/v1/mail/rules?account=not-a-uuid")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("account", resp.data)

    def _create(self, **body):
        return self.client.post(
            "/api/v1/mail/rules",
            {
                "account": str(self.account.uuid),
                "name": "r1",
                "conditions": FROM_NEWS,
                "actions": [{"type": "add_label", "label_id": str(self.label.uuid)}],
                **body,
            },
            format="json",
        )

    def test_create_rule(self):
        resp = self._create()
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["name"], "r1")
        self.assertEqual(
            resp.data["account"],
            {"uuid": str(self.account.uuid), "email": "v@x.com", "display_name": ""},
        )
        self.assertIs(resp.data["is_final"], False)
        self.assertTrue(
            MailRule.objects.filter(account=self.account, name="r1").exists()
        )

    def test_a_new_rule_runs_after_the_others_of_its_account(self):
        MailRule.objects.create(account=self.account, name="first", position=0)
        MailRule.objects.create(account=self.account, name="second", position=1)

        resp = self._create(name="third", position=0)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["position"], 2)

    def test_the_first_rule_of_an_account_is_at_position_0(self):
        MailRule.objects.create(account=self.other_account, name="r", position=4)

        self.assertEqual(self._create().data["position"], 0)

    def test_a_new_rule_runs_last_after_earlier_ones_were_deleted(self):
        for position, name in enumerate("abc"):
            MailRule.objects.create(account=self.account, name=name, position=position)
        MailRule.objects.filter(name__in=["a", "b"]).delete()

        resp = self._create(name="d")

        self.assertEqual(resp.status_code, 201, resp.data)
        listed = self.client.get(f"/api/v1/mail/rules?account={self.account.uuid}")
        self.assertEqual([rule["name"] for rule in listed.data], ["c", "d"])

    def test_a_text_condition_without_a_value_is_refused(self):
        blank = [
            {"field": "from", "op": op, "value": value}
            for op in (
                "contains",
                "equals",
                "starts_with",
                "ends_with",
                "matches_regex",
            )
            for value in ("", "  ")
        ]
        blank += [
            {"field": "from", "op": "in_list", "value": value}
            for value in ([], ["a@x.com", ""])
        ]
        blank.append({"type": "any", "conditions": [FROM_NEWS, blank[0]]})
        for conditions in blank:
            with self.subTest(conditions=conditions):
                resp = self._create(conditions=conditions, actions=[{"type": "delete"}])
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(
                    resp.data,
                    {"conditions": ["Give each text condition a value to look for."]},
                )
        self.assertFalse(MailRule.objects.exists())

    def test_a_condition_that_takes_no_value_needs_none(self):
        resp = self._create(conditions={"field": "is_starred", "op": "is_true"})

        self.assertEqual(resp.status_code, 201, resp.data)

    def test_create_final_rule_persists_it(self):
        resp = self._create(is_final=True)
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertIs(resp.data["is_final"], True)
        self.assertTrue(MailRule.objects.get(name="r1").stop_processing)

    def test_create_invalid_conditions_400(self):
        resp = self._create(
            conditions={"field": "BOGUS", "op": "contains", "value": "x"},
            actions=[{"type": "mark_read"}],
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("conditions", resp.data)

    def test_create_no_actions_400(self):
        resp = self._create(actions=[])
        self.assertEqual(resp.status_code, 400)
        self.assertIn("actions", resp.data)

    def test_create_in_other_users_account_answers_like_an_unknown_one(self):
        absent = uuid.uuid4()

        hidden = self._create(account=str(self.other_account.uuid))
        unknown = self._create(account=str(absent))

        self.assertEqual(hidden.status_code, 400)
        self.assertIn("account", hidden.data)
        self.assertSameAnswer(hidden, unknown, self.other_account.uuid, absent)
        self.assertFalse(MailRule.objects.exists())

    def test_get_detail(self):
        rule = MailRule.objects.create(account=self.account, name="r")
        resp = self.client.get(f"/api/v1/mail/rules/{rule.uuid}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["name"], "r")
        self.assertEqual(
            set(resp.data),
            {
                "uuid",
                "account",
                "name",
                "is_enabled",
                "position",
                "is_final",
                "conditions",
                "actions",
                "last_matched_at",
                "match_count",
                "created_at",
                "updated_at",
            },
        )

    def test_other_users_rule_answers_like_an_unknown_one(self):
        rule = MailRule.objects.create(account=self.other_account, name="leak")
        for method in (self.client.get, self.client.patch, self.client.delete):
            hidden = method(f"/api/v1/mail/rules/{rule.uuid}")
            unknown = method(f"/api/v1/mail/rules/{uuid.uuid4()}")
            self.assertEqual(hidden.status_code, 404)
            self.assertSameAnswer(hidden, unknown)
        self.assertTrue(MailRule.objects.filter(pk=rule.pk).exists())

    def test_patch_rule(self):
        rule = MailRule.objects.create(account=self.account, name="old")
        resp = self.client.patch(
            f"/api/v1/mail/rules/{rule.uuid}",
            {"name": "new", "is_enabled": False, "is_final": True},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIs(resp.data["is_final"], True)
        rule.refresh_from_db()
        self.assertEqual(rule.name, "new")
        self.assertFalse(rule.is_enabled)
        self.assertTrue(rule.stop_processing)

    def test_patch_does_not_move_the_rule(self):
        rule = MailRule.objects.create(account=self.account, name="r", position=3)
        resp = self.client.patch(
            f"/api/v1/mail/rules/{rule.uuid}", {"position": 0}, format="json"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["position"], 3)

    def test_patch_keeps_the_counters_a_run_wrote_meanwhile(self):
        rule = MailRule.objects.create(account=self.account, name="old")
        stale = MailRule.objects.get(pk=rule.pk)
        MailRule.objects.filter(pk=rule.pk).update(match_count=7)

        from workspace.mail.views.context import write_columns

        write_columns(stale, {"name": "new"})

        rule.refresh_from_db()
        self.assertEqual((rule.name, rule.match_count), ("new", 7))

    def test_a_rule_deleted_meanwhile_answers_404(self):
        rule = MailRule.objects.create(account=self.account, name="r")

        with written_meanwhile(
            MailRuleSerializer, lambda: MailRule.objects.filter(pk=rule.pk).delete()
        ):
            resp = self.client.patch(
                f"/api/v1/mail/rules/{rule.uuid}", {"name": "new"}, format="json"
            )

        self.assertEqual(resp.status_code, 404)

    def test_the_account_of_a_rule_cannot_be_changed(self):
        second = _account(self.user, "a@x.com")
        rule = MailRule.objects.create(account=self.account, name="r")
        resp = self.client.patch(
            f"/api/v1/mail/rules/{rule.uuid}",
            {"account": str(second.uuid)},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("account", resp.data)

    def test_delete_rule(self):
        rule = MailRule.objects.create(account=self.account, name="r")
        resp = self.client.delete(f"/api/v1/mail/rules/{rule.uuid}")
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(MailRule.objects.filter(pk=rule.pk).exists())


class MailRuleReorderTests(_Base):
    url = "/api/v1/mail/rules/reorder"

    def setUp(self):
        super().setUp()
        self.a = MailRule.objects.create(account=self.account, name="a", position=0)
        self.b = MailRule.objects.create(account=self.account, name="b", position=1)
        self.c = MailRule.objects.create(account=self.account, name="c", position=2)

    def _reorder(self, *rules):
        return self.client.post(
            self.url,
            {"uuids": [str(getattr(rule, "uuid", rule)) for rule in rules]},
            format="json",
        )

    def _positions(self):
        return dict(
            MailRule.objects.filter(account=self.account).values_list(
                "name", "position"
            )
        )

    def test_reorder_takes_the_order_given(self):
        resp = self._reorder(self.c, self.a, self.b)
        self.assertEqual(resp.status_code, 204, resp.content)
        self.assertEqual(resp.content, b"")
        self.assertEqual(self._positions(), {"c": 0, "a": 1, "b": 2})

    def test_the_list_follows_the_new_order(self):
        self._reorder(self.b, self.c, self.a)
        resp = self.client.get("/api/v1/mail/rules")
        self.assertEqual([rule["name"] for rule in resp.data], ["b", "c", "a"])

    def test_leaving_a_rule_out_is_refused(self):
        resp = self._reorder(self.c, self.a)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("uuids", resp.data)
        self.assertEqual(self._positions(), {"a": 0, "b": 1, "c": 2})

    def test_rules_of_two_accounts_are_refused(self):
        second = _account(self.user, "a@x.com")
        elsewhere = MailRule.objects.create(account=second, name="elsewhere")

        resp = self._reorder(self.c, self.a, self.b, elsewhere)

        self.assertEqual(resp.status_code, 400)
        self.assertIn("uuids", resp.data)
        self.assertEqual(self._positions(), {"a": 0, "b": 1, "c": 2})

    def test_other_users_rule_refuses_the_lot_like_an_unknown_one(self):
        leak = MailRule.objects.create(account=self.other_account, name="leak")
        absent = uuid.uuid4()

        hidden = self._reorder(self.c, self.a, self.b, leak)
        unknown = self._reorder(self.c, self.a, self.b, absent)

        self.assertEqual(hidden.status_code, 400)
        self.assertSameAnswer(hidden, unknown, leak.uuid, absent)
        self.assertEqual(self._positions(), {"a": 0, "b": 1, "c": 2})

    def test_other_users_rules_cannot_be_reordered(self):
        first = MailRule.objects.create(account=self.other_account, name="first")
        second = MailRule.objects.create(
            account=self.other_account, name="second", position=1
        )

        resp = self._reorder(second, first)

        self.assertEqual(resp.status_code, 400)
        second.refresh_from_db()
        self.assertEqual(second.position, 1)


class MailRuleTestEndpointTests(_Base):
    url = "/api/v1/mail/rules/test"

    def setUp(self):
        super().setUp()
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            folder_type="inbox",
        )
        self.msg = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            from_email="a@news.com",
            subject="News",
        )
        other_folder = MailFolder.objects.create(
            account=self.other_account, name="INBOX", folder_type="inbox"
        )
        self.other_msg = MailMessage.objects.create(
            account=self.other_account, folder=other_folder, imap_uid=1
        )

    def _test(self, **body):
        return self.client.post(
            self.url, {"message": str(self.msg.uuid), **body}, format="json"
        )

    def test_conditions_that_match(self):
        resp = self._test(conditions=FROM_NEWS)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data, {"is_match": True})

    def test_conditions_that_do_not_match(self):
        resp = self._test(
            conditions={"field": "from", "op": "contains", "value": "@other.com"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {"is_match": False})

    def test_the_conditions_of_a_rule(self):
        rule = MailRule.objects.create(
            account=self.account,
            name="r",
            conditions={"field": "subject", "op": "contains", "value": "News"},
            actions=[{"type": "mark_read"}],
        )
        resp = self._test(rule=str(rule.uuid))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {"is_match": True})

    def test_a_costly_pattern_is_refused_before_it_is_run(self):
        resp = self._test(
            conditions={
                "field": "subject",
                "op": "matches_regex",
                "value": "a{100000}",
            }
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("conditions", resp.data)

    def test_a_stored_rule_over_the_bounds_matches_nothing(self):
        # A rule stored before the bounds existed: the test runs it, and the
        # leaf over the bounds matches nothing - a body of the same length
        # would have matched it had it been compiled. The body, because a
        # subject that long does not fit its column on PostgreSQL.
        self.msg.body_text = "a" * 100000
        self.msg.save(update_fields=["body_text"])
        rule = MailRule.objects.create(
            account=self.account,
            name="r",
            conditions={
                "field": "body",
                "op": "matches_regex",
                "value": "a{100000}",
            },
            actions=[{"type": "mark_read"}],
        )

        resp = self._test(rule=str(rule.uuid))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {"is_match": False})

    def test_nothing_is_applied(self):
        rule = MailRule.objects.create(
            account=self.account,
            name="r",
            conditions=FROM_NEWS,
            actions=[{"type": "mark_read"}],
        )
        self._test(rule=str(rule.uuid))
        self.msg.refresh_from_db()
        rule.refresh_from_db()
        self.assertFalse(self.msg.is_read)
        self.assertEqual(rule.match_count, 0)
        self.assertFalse(MailRuleLog.objects.exists())

    def test_other_users_message_answers_like_an_unknown_one(self):
        absent = uuid.uuid4()

        hidden = self._test(message=str(self.other_msg.uuid), conditions=FROM_NEWS)
        unknown = self._test(message=str(absent), conditions=FROM_NEWS)

        self.assertEqual(hidden.status_code, 400)
        self.assertIn("message", hidden.data)
        self.assertSameAnswer(hidden, unknown, self.other_msg.uuid, absent)

    def test_other_users_rule_answers_like_an_unknown_one(self):
        leak = MailRule.objects.create(
            account=self.other_account, name="leak", conditions=FROM_NEWS
        )
        absent = uuid.uuid4()

        hidden = self._test(rule=str(leak.uuid))
        unknown = self._test(rule=str(absent))

        self.assertEqual(hidden.status_code, 400)
        self.assertIn("rule", hidden.data)
        self.assertSameAnswer(hidden, unknown, leak.uuid, absent)

    def test_a_deleted_message_answers_like_an_unknown_one(self):
        from django.utils import timezone

        MailMessage.objects.filter(pk=self.msg.pk).update(deleted_at=timezone.now())
        resp = self._test(conditions=FROM_NEWS)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("message", resp.data)

    def test_must_provide_rule_or_conditions(self):
        resp = self._test()
        self.assertEqual(resp.status_code, 400)
        self.assertIn("rule", resp.data)

    def test_invalid_conditions_400(self):
        resp = self._test(conditions={"field": "BOGUS", "op": "contains", "value": "x"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("conditions", resp.data)

    def test_a_rule_whose_stored_conditions_cannot_be_read_400(self):
        rule = MailRule.objects.create(account=self.account, name="empty")
        resp = self._test(rule=str(rule.uuid))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data, {"conditions": ["Invalid conditions payload."]})


class MailRuleLogsEndpointTests(_Base):
    def setUp(self):
        super().setUp()
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            folder_type="inbox",
        )
        self.msg = MailMessage.objects.create(
            account=self.account, folder=self.folder, imap_uid=1, subject="Hello"
        )
        self.rule = MailRule.objects.create(account=self.account, name="r")
        self.url = f"/api/v1/mail/rules/{self.rule.uuid}/logs"

    def _log(self, count=1, rule=None):
        return MailRuleLog.objects.bulk_create(
            [
                MailRuleLog(
                    rule=rule or self.rule,
                    rule_name_snapshot="r",
                    message=self.msg,
                    actions_applied=[{"type": "mark_read", "ok": True}],
                )
                for _ in range(count)
            ]
        )

    def test_logs_empty(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])
        self.assertEqual(resp["X-Has-More"], "false")

    def test_a_log_reads_its_rule_name_message_and_actions(self):
        (log,) = self._log()

        resp = self.client.get(self.url)

        (row,) = resp.json()
        self.assertEqual(row["uuid"], str(log.uuid))
        self.assertEqual(row["rule_name"], "r")
        self.assertEqual(
            row["message"], {"uuid": str(self.msg.uuid), "subject": "Hello"}
        )
        self.assertEqual(row["actions_applied"], [{"type": "mark_read", "ok": True}])
        self.assertTrue(row["created_at"].endswith("Z"))

    def test_logs_are_paged(self):
        self._log(75)

        first = self.client.get(self.url, {"count": "true"})
        second = self.client.get(self.url, {"offset": 50})

        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.data), 50)
        self.assertEqual(first["X-Has-More"], "true")
        self.assertEqual(first["X-Total-Count"], "75")
        self.assertEqual(len(second.data), 25)
        self.assertEqual(second["X-Has-More"], "false")
        self.assertNotIn("X-Total-Count", second)
        self.assertFalse(
            {row["uuid"] for row in first.data} & {row["uuid"] for row in second.data}
        )

    def test_limit_past_the_maximum_400(self):
        resp = self.client.get(self.url, {"limit": 1001})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("limit", resp.data)

    def test_only_the_logs_of_the_rule_are_listed(self):
        elsewhere = MailRule.objects.create(account=self.account, name="elsewhere")
        self._log(2)
        self._log(3, rule=elsewhere)

        resp = self.client.get(self.url)

        self.assertEqual(len(resp.data), 2)

    def test_query_count_does_not_grow_with_the_page(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self._log(1)
        self.client.get(self.url)
        with CaptureQueriesContext(connection) as one:
            self.client.get(self.url)
        self._log(4)
        with CaptureQueriesContext(connection) as five:
            self.client.get(self.url)

        self.assertEqual(len(one), len(five))

    def test_other_users_rule_answers_like_an_unknown_one(self):
        leak = MailRule.objects.create(account=self.other_account, name="r")
        self._log(1, rule=leak)

        hidden = self.client.get(f"/api/v1/mail/rules/{leak.uuid}/logs")
        unknown = self.client.get(f"/api/v1/mail/rules/{uuid.uuid4()}/logs")

        self.assertEqual(hidden.status_code, 404)
        self.assertSameAnswer(hidden, unknown)


class MailRuleApplyTests(_Base):
    def setUp(self):
        super().setUp()
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.rule = MailRule.objects.create(
            account=self.account,
            name="r",
            conditions=FROM_NEWS,
            actions=[{"type": "add_label", "label_id": str(self.label.uuid)}],
        )
        self.msg = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            from_name="",
            from_email="n@news.com",
            subject="hi",
        )
        self.other_folder = MailFolder.objects.create(
            account=self.other_account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.url = f"/api/v1/mail/rules/{self.rule.uuid}/apply"

    def _apply(self, folder, url=None, **body):
        return self.client.post(
            url or self.url, {"folder": str(folder), **body}, format="json"
        )

    def test_dry_run_counts_without_applying(self):
        resp = self._apply(self.folder.uuid, is_dry_run=True)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(
            resp.data,
            {
                "scanned": 1,
                "total": 1,
                "matched": 1,
                "applied": 0,
                "imap_failed": 0,
                "is_capped": False,
            },
        )
        self.assertEqual(self.msg.message_labels.count(), 0)

    def test_real_apply_ok(self):
        resp = self._apply(self.folder.uuid, is_dry_run=False)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["applied"], 1)
        self.assertEqual(self.msg.message_labels.get().label, self.label)

    def test_applies_unless_asked_for_a_dry_run(self):
        resp = self._apply(self.folder.uuid)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["applied"], 1)

    def test_missing_folder_400(self):
        resp = self.client.post(self.url, {}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("folder", resp.data)

    def test_other_users_rule_answers_like_an_unknown_one(self):
        other_rule = MailRule.objects.create(
            account=self.other_account,
            name="r",
            conditions={"field": "from", "op": "contains", "value": "@x.com"},
            actions=[{"type": "mark_read"}],
        )

        hidden = self._apply(
            self.folder.uuid, url=f"/api/v1/mail/rules/{other_rule.uuid}/apply"
        )
        unknown = self._apply(
            self.folder.uuid, url=f"/api/v1/mail/rules/{uuid.uuid4()}/apply"
        )

        self.assertEqual(hidden.status_code, 404)
        self.assertSameAnswer(hidden, unknown)

    def test_other_users_folder_answers_like_an_unknown_one(self):
        absent = uuid.uuid4()

        hidden = self._apply(self.other_folder.uuid)
        unknown = self._apply(absent)

        self.assertEqual(hidden.status_code, 400)
        self.assertIn("folder", hidden.data)
        self.assertSameAnswer(hidden, unknown, self.other_folder.uuid, absent)

    def test_folder_of_another_own_account_answers_like_an_unknown_one(self):
        second = _account(self.user, "a@x.com")
        elsewhere = MailFolder.objects.create(
            account=second, name="INBOX", folder_type="inbox"
        )
        absent = uuid.uuid4()

        hidden = self._apply(elsewhere.uuid)
        unknown = self._apply(absent)

        self.assertEqual(hidden.status_code, 400)
        self.assertSameAnswer(hidden, unknown, elsewhere.uuid, absent)


@skipUnless(connection.vendor == "postgresql", "row locks of PostgreSQL")
class MailRuleCreateRaceTests(TransactionTestCase):
    def test_a_create_waits_for_the_one_in_flight_and_takes_the_next_position(self):
        user = User.objects.create_user(username="racer", password="p")
        account = _account(user, "r@x.com")
        MailRule.objects.create(account=account, name="first", position=0)
        inserted, creating = threading.Event(), threading.Event()
        outcome = {}

        # Another create holds the account and its new rule, uncommitted,
        # and commits once this one is seen waiting for the account.
        def create_in_flight():
            with transaction.atomic():
                list(MailAccount.objects.select_for_update().filter(pk=account.pk))
                MailRule.objects.create(account=account, name="other", position=1)
                inserted.set()
                creating.wait(5)
                outcome["create_waited"] = another_connection_waits_on_a_lock()

        thread = in_thread(create_in_flight)
        self.assertTrue(inserted.wait(5))
        creating.set()
        client = APIClient()
        client.force_authenticate(user)
        resp = client.post(
            "/api/v1/mail/rules",
            {
                "account": str(account.uuid),
                "name": "mine",
                "conditions": FROM_NEWS,
                "actions": [{"type": "mark_read"}],
            },
            format="json",
        )
        thread.join()

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(outcome, {"create_waited": True})
        self.assertEqual(
            dict(MailRule.objects.values_list("name", "position")),
            {"first": 0, "other": 1, "mine": 2},
        )

    def test_a_reorder_waits_for_the_create_in_flight_and_sees_its_rule(self):
        user = User.objects.create_user(username="racer", password="p")
        account = _account(user, "r@x.com")
        # Rules older than the positions: all at 0, so a create takes the 1.
        rules = [
            MailRule.objects.create(account=account, name=name, position=0)
            for name in "abc"
        ]
        inserted, reordering = threading.Event(), threading.Event()
        outcome = {}

        def create_in_flight():
            with transaction.atomic():
                list(MailAccount.objects.select_for_update().filter(pk=account.pk))
                MailRule.objects.create(account=account, name="new", position=1)
                inserted.set()
                reordering.wait(5)
                outcome["reorder_waited"] = another_connection_waits_on_a_lock()

        thread = in_thread(create_in_flight)
        self.assertTrue(inserted.wait(5))
        reordering.set()
        client = APIClient()
        client.force_authenticate(user)
        resp = client.post(
            "/api/v1/mail/rules/reorder",
            {"uuids": [str(rule.uuid) for rule in rules]},
            format="json",
        )
        thread.join()

        # The order asked leaves the new rule out, which would run before "c".
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(outcome, {"reorder_waited": True})
        self.assertEqual(
            dict(MailRule.objects.values_list("name", "position")),
            {"a": 0, "b": 0, "c": 0, "new": 1},
        )


class MailRulePatternTests(_Base):
    """A pattern is checked when the rule is written, not when it runs."""

    def _conditions(self, pattern):
        return {
            "type": "all",
            "conditions": [
                {**FROM_NEWS, "case_sensitive": False},
                {
                    "field": "subject",
                    "op": "matches_regex",
                    "value": pattern,
                    "case_sensitive": False,
                },
            ],
        }

    def _create(self, pattern):
        return self.client.post(
            "/api/v1/mail/rules",
            {
                "account": str(self.account.uuid),
                "name": "r",
                "conditions": self._conditions(pattern),
                "actions": [{"type": "add_label", "label_id": str(self.label.uuid)}],
            },
            format="json",
        )

    def test_a_pattern_that_cannot_be_read_is_refused_and_named(self):
        resp = self._create("(urgent")

        self.assertEqual(resp.status_code, 400)
        self.assertIn("(urgent", str(resp.data["conditions"]))
        self.assertFalse(MailRule.objects.exists())

    def test_a_pattern_the_engine_fails_on_is_refused_too(self):
        pattern = "(" * 500

        resp = self._create(pattern)

        self.assertEqual(resp.status_code, 400)
        self.assertIn(pattern, str(resp.data["conditions"][0]))

    def test_a_pattern_that_fails_once_the_case_is_ignored_is_refused(self):
        # Simulated: a pattern that reaches such a bug of the engine stops
        # doing so the day it is fixed.
        def compile_failing_without_case(pattern, flags=0):
            if flags & regex.IGNORECASE:
                raise TypeError

        with patch(
            "workspace.mail.services.rules.schema.regex.compile",
            side_effect=compile_failing_without_case,
        ):
            resp = self._create("urgent")

        self.assertEqual(resp.status_code, 400)
        self.assertIn("urgent", str(resp.data["conditions"][0]))

    def test_a_pattern_too_costly_to_compile_is_refused(self):
        # a{100000} compiles without complaint - in some 20 ms and some 40 MB
        # of the process every other user shares - and matches nothing a rule
        # would ever need. The bound refuses it before anything is compiled.
        resp = self._create("a{100000}")

        self.assertEqual(resp.status_code, 400)
        self.assertIn("a{100000}", str(resp.data["conditions"]))
        self.assertFalse(MailRule.objects.exists())

    def test_a_flag_group_is_stored_and_read_as_the_engine_reads_it(self):
        # Reading the introducers instead of refusing them: a rule that works
        # today keeps working.
        resp = self._create("(?i)urgent")

        self.assertEqual(resp.status_code, 201)

    def test_a_long_alternation_of_addresses_is_stored(self):
        resp = self._create("|".join(f"alice{i}@example.com" for i in range(30)))

        self.assertEqual(resp.status_code, 201)

    def test_a_pattern_too_long_to_compile_is_refused(self):
        resp = self._create("a" * (MAX_PATTERN_LENGTH + 1))

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(MailRule.objects.exists())

    def test_an_update_to_a_costly_pattern_is_refused_too(self):
        uuid = self._create("urgent").data["uuid"]

        resp = self.client.patch(
            f"/api/v1/mail/rules/{uuid}",
            {"conditions": self._conditions("(?:(?:a{99}){99}){99}")},
            format="json",
        )

        self.assertEqual(resp.status_code, 400)

    def test_a_valid_pattern_is_stored_as_written(self):
        resp = self._create(r"^\S+ Urgent")

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["conditions"], self._conditions(r"^\S+ Urgent"))

    def test_an_update_is_checked_too(self):
        uuid = self._create("urgent").data["uuid"]

        resp = self.client.patch(
            f"/api/v1/mail/rules/{uuid}",
            {"conditions": self._conditions("[a-")},
            format="json",
        )

        self.assertEqual(resp.status_code, 400)
