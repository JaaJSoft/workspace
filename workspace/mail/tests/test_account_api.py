"""The mail accounts through the API: list, add, change, remove, and try one
on its servers."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.common.url_guard import UnsafeUrl
from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailMessage,
    MailMessageLabel,
)
from workspace.mail.services.counts import refresh_label_counts

User = get_user_model()

URL = "/api/v1/mail/accounts"
IMAP_PROBE = "workspace.mail.services.imap_connection.test_imap_connection"
SMTP_PROBE = "workspace.mail.services.smtp.test_smtp_connection"
FIELDS = {
    "uuid",
    "email",
    "display_name",
    "signature",
    "auth_method",
    "imap_host",
    "imap_port",
    "has_imap_ssl",
    "smtp_host",
    "smtp_port",
    "has_smtp_starttls",
    "username",
    "is_active",
    "has_all_mail_archive",
    "last_sync_at",
    "last_sync_error",
    "last_checked_at",
    "imap_error",
    "smtp_error",
    "created_at",
    "updated_at",
}


def _account(owner, email, **fields):
    account = MailAccount(
        owner=owner,
        email=email,
        imap_host="imap.example.com",
        smtp_host="smtp.example.com",
        username=email,
        **fields,
    )
    account.set_password("secret")
    account.save()
    return account


class AccountApiTestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pass")
        self.other = User.objects.create_user(username="stranger", password="pass")
        self.account = _account(self.user, "me@example.com")
        self.foreign = _account(self.other, "them@example.com")
        self.client.force_authenticate(self.user)

    def url(self, account=None, suffix=""):
        return f"{URL}/{getattr(account, 'uuid', account) or self.account.uuid}{suffix}"


class AccountListTests(AccountApiTestCase):
    def test_lists_the_callers_accounts_as_a_bare_array(self):
        _account(self.user, "work@example.com")

        resp = self.client.get(URL)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {row["email"] for row in resp.json()},
            {"me@example.com", "work@example.com"},
        )
        self.assertNotIn("X-Has-More", resp)

    def test_an_account_carries_these_fields_and_never_its_password(self):
        (row,) = self.client.get(URL).json()

        self.assertEqual(set(row), FIELDS)
        self.assertNotIn("secret", str(row))

    def test_the_list_row_is_the_account_read_alone(self):
        (row,) = self.client.get(URL).json()
        self.assertEqual(row, self.client.get(self.url()).json())

    def test_booleans_and_empty_values(self):
        MailAccount.objects.filter(pk=self.account.pk).update(
            imap_use_ssl=False, smtp_use_tls=True, archives_in_all_mail=True
        )

        data = self.client.get(self.url()).json()

        self.assertIs(data["has_imap_ssl"], False)
        self.assertIs(data["has_smtp_starttls"], True)
        self.assertIs(data["has_all_mail_archive"], True)
        for field in ("last_sync_at", "last_checked_at", "imap_error", "smtp_error"):
            self.assertIsNone(data[field], field)
        self.assertTrue(data["created_at"].endswith("Z"))

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(URL).status_code, (401, 403))
        self.assertIn(self.client.get(self.url()).status_code, (401, 403))


def _servers_let_in(test):
    """Both servers accept whatever account the test writes."""
    for target in (IMAP_PROBE, SMTP_PROBE):
        probe = patch(target, return_value=(True, None))
        probe.start()
        test.addCleanup(probe.stop)


def _payload(**overrides):
    return {
        "email": "new@example.org",
        "imap_host": "imap.example.org",
        "smtp_host": "smtp.example.org",
        "username": "new",
        "password": "hunter2",
        **overrides,
    }


class AccountWriteTests(AccountApiTestCase):
    def setUp(self):
        super().setUp()
        _servers_let_in(self)

    def _payload(self, **overrides):
        return _payload(**overrides)

    def test_create_answers_the_account_and_keeps_its_password_sealed(self):
        resp = self.client.post(
            URL, self._payload(has_imap_ssl=False, imap_port=143), format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        self.assertEqual(set(resp.json()), FIELDS)
        created = MailAccount.objects.get(uuid=resp.json()["uuid"])
        self.assertEqual(created.owner, self.user)
        self.assertEqual(created.get_password(), "hunter2")
        self.assertNotEqual(created.password_encrypted, "hunter2")
        self.assertIs(created.imap_use_ssl, False)
        self.assertEqual(created.imap_port, 143)
        self.assertIs(resp.json()["has_imap_ssl"], False)

    def test_an_account_whose_labels_cannot_be_seeded_is_not_kept(self):
        # Only a person's first account brings the default labels.
        self.account.delete()
        self.user.mail_labels.all().delete()

        def fail_on_labels(execute, sql, params, many, context):
            if sql.startswith("INSERT") and 'INTO "mail_maillabel"' in sql:
                raise OperationalError("database is locked")
            return execute(sql, params, many, context)

        self.client.raise_request_exception = False
        with connection.execute_wrapper(fail_on_labels):
            resp = self.client.post(URL, self._payload(), format="json")

        self.assertEqual(resp.status_code, 500)
        self.assertFalse(MailAccount.objects.filter(email="new@example.org").exists())

    def test_create_needs_a_password(self):
        payload = self._payload()
        del payload["password"]
        resp = self.client.post(URL, payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("password", resp.data)

    def test_what_the_server_writes_cannot_be_set(self):
        resp = self.client.post(
            URL,
            self._payload(
                has_all_mail_archive=True,
                imap_error="forged",
                last_sync_error="forged",
                auth_method="oauth2",
            ),
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        created = MailAccount.objects.get(uuid=resp.json()["uuid"])
        self.assertIs(created.archives_in_all_mail, False)
        self.assertIsNone(created.imap_error)
        self.assertNotEqual(created.last_sync_error, "forged")
        self.assertNotEqual(created.auth_method, "oauth2")

    def test_patch_changes_what_it_names(self):
        resp = self.client.patch(
            self.url(),
            {"display_name": "Me", "has_smtp_starttls": False, "is_active": False},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.content)
        self.assertEqual(resp.json()["display_name"], "Me")
        self.assertIs(resp.json()["has_smtp_starttls"], False)
        self.account.refresh_from_db()
        self.assertIs(self.account.smtp_use_tls, False)
        self.assertIs(self.account.is_active, False)
        self.assertEqual(self.account.get_password(), "secret")

    def test_patch_can_change_the_password(self):
        resp = self.client.patch(self.url(), {"password": "rotated"}, format="json")

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertNotIn("password", resp.json())
        self.account.refresh_from_db()
        self.assertEqual(self.account.get_password(), "rotated")

    def test_the_address_of_an_account_cannot_be_changed(self):
        resp = self.client.patch(
            self.url(), {"email": "elsewhere@example.com"}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", resp.data)
        self.account.refresh_from_db()
        self.assertEqual(self.account.email, "me@example.com")

    def test_naming_the_address_it_already_has_is_accepted(self):
        resp = self.client.patch(self.url(), {"email": "me@example.com"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_put_is_not_offered(self):
        resp = self.client.put(self.url(), self._payload(), format="json")
        self.assertEqual(resp.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_delete_removes_the_account_and_what_is_kept_of_it(self):
        inbox = MailFolder.objects.create(
            account=self.account, name="INBOX", folder_type="inbox"
        )
        MailMessage.objects.create(account=self.account, folder=inbox, imap_uid=1)

        resp = self.client.delete(self.url())

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(MailAccount.objects.filter(pk=self.account.pk).exists())
        self.assertFalse(MailMessage.objects.exists())
        self.assertTrue(MailAccount.objects.filter(pk=self.foreign.pk).exists())

    def test_delete_keeps_the_labels_and_counts_them_again(self):
        inbox = MailFolder.objects.create(
            account=self.account, name="INBOX", folder_type="inbox"
        )
        message = MailMessage.objects.create(
            account=self.account, folder=inbox, imap_uid=1, is_read=False
        )
        urgent = self.user.mail_labels.get(name="Urgent")
        MailMessageLabel.objects.create(message=message, label=urgent)
        refresh_label_counts(urgent)
        urgent.refresh_from_db()
        self.assertEqual(urgent.unread_count, 1)

        self.client.delete(self.url())

        urgent.refresh_from_db()
        self.assertEqual(urgent.unread_count, 0)

    def test_another_users_account_answers_like_an_unknown_one(self):
        for method, suffix in (
            ("get", ""),
            ("patch", ""),
            ("delete", ""),
            ("post", "/test"),
            ("post", "/sync"),
        ):
            call = getattr(self.client, method)
            hidden = call(self.url(self.foreign, suffix))
            unknown = call(self.url(uuid.uuid4(), suffix))
            self.assertEqual(
                hidden.status_code, status.HTTP_404_NOT_FOUND, (method, suffix)
            )
            self.assertEqual(
                (hidden.status_code, hidden.content),
                (unknown.status_code, unknown.content),
                (method, suffix),
            )
        self.assertTrue(MailAccount.objects.filter(pk=self.foreign.pk).exists())


class AccountConnectionCheckTests(AccountApiTestCase):
    """An account is kept only once its servers let it in: on creation, and
    on a change to its servers or credentials."""

    def _probes(self, imap=(True, None), smtp=(True, None)):
        def probe(target, outcome):
            if isinstance(outcome, Exception):
                return patch(target, side_effect=outcome)
            return patch(target, return_value=outcome)

        imap_probe = probe(IMAP_PROBE, imap).start()
        smtp_probe = probe(SMTP_PROBE, smtp).start()
        self.addCleanup(patch.stopall)
        return imap_probe, smtp_probe

    def test_a_refused_sign_in_creates_nothing_and_says_which_server(self):
        for protocol in ("imap", "smtp"):
            with self.subTest(protocol=protocol):
                refused = {protocol: (False, "[AUTHENTICATIONFAILED] at 10.1.2.3")}
                self._probes(**refused)

                resp = self.client.post(URL, _payload(), format="json")

                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                detail = resp.json()["detail"]
                self.assertIn(protocol.upper(), detail)
                self.assertNotIn("10.1.2.3", detail)
                self.assertFalse(
                    MailAccount.objects.filter(email="new@example.org").exists()
                )
                patch.stopall()

    def test_smtp_is_not_tried_once_imap_refused(self):
        _imap, smtp = self._probes(imap=(False, "refused"))

        self.client.post(URL, _payload(), format="json")

        smtp.assert_not_called()

    def test_a_server_mail_may_not_call_says_why(self):
        refusal = UnsafeUrl("private network")
        self._probes(smtp=refusal)

        resp = self.client.post(URL, _payload(), format="json")

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.json()["detail"], str(refusal.user_message))
        self.assertFalse(MailAccount.objects.filter(email="new@example.org").exists())

    def test_the_servers_are_tried_with_what_was_sent(self):
        imap, smtp = self._probes()

        resp = self.client.post(URL, _payload(imap_port=143), format="json")

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        tried = imap.call_args.args[0]
        self.assertEqual(
            (tried.imap_host, tried.imap_port, tried.username, tried.get_password()),
            ("imap.example.org", 143, "new", "hunter2"),
        )
        smtp.assert_called_once()

    def test_a_created_account_carries_its_successful_check(self):
        self._probes()

        resp = self.client.post(URL, _payload(), format="json")

        self.assertIsNone(resp.json()["imap_error"])
        self.assertIsNone(resp.json()["smtp_error"])
        self.assertIsNotNone(resp.json()["last_checked_at"])

    def test_a_refused_change_of_credentials_keeps_the_old_ones(self):
        for change in (
            {"password": "wrong"},
            {"username": "someone-else"},
            {"imap_host": "imap.elsewhere.org"},
            {"has_smtp_starttls": False},
            {"smtp_port": 25},
        ):
            with self.subTest(change=change):
                self._probes(imap=(False, "refused"))

                resp = self.client.patch(self.url(), change, format="json")

                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("IMAP", resp.json()["detail"])
                account = MailAccount.objects.get(pk=self.account.pk)
                self.assertEqual(
                    (
                        account.get_password(),
                        account.username,
                        account.imap_host,
                        account.smtp_use_tls,
                        account.smtp_port,
                    ),
                    ("secret", "me@example.com", "imap.example.com", True, 587),
                )
                patch.stopall()

    def test_an_accepted_change_of_credentials_is_kept_with_its_check(self):
        self.account.imap_error = "Connection failed"
        self.account.save()
        self._probes()

        resp = self.client.patch(self.url(), {"password": "rotated"}, format="json")

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.content)
        self.account.refresh_from_db()
        self.assertEqual(self.account.get_password(), "rotated")
        self.assertIsNone(self.account.imap_error)
        self.assertIsNotNone(self.account.last_checked_at)

    def test_a_change_that_leaves_the_servers_alone_tries_nothing(self):
        imap, smtp = self._probes(imap=(False, "refused"))
        # What the edit form sends: every field, the servers as they are.
        resp = self.client.patch(
            self.url(),
            {
                "display_name": "Me",
                "imap_host": "imap.example.com",
                "imap_port": 993,
                "has_imap_ssl": True,
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "has_smtp_starttls": True,
                "username": "me@example.com",
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.content)
        imap.assert_not_called()
        smtp.assert_not_called()


class AccountTestEndpointTests(AccountApiTestCase):
    """POST /accounts/<uuid>/test succeeds once both servers were tried: what
    each said is on the account."""

    def _test(self, imap=(True, None), smtp=(True, None)):
        def probe(outcome):
            if isinstance(outcome, Exception):
                return {"side_effect": outcome}
            return {"return_value": outcome}

        with patch(IMAP_PROBE, **probe(imap)), patch(SMTP_PROBE, **probe(smtp)):
            return self.client.post(self.url(suffix="/test"))

    def test_both_servers_fine_answers_the_account_with_no_error(self):
        resp = self._test()

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertEqual(set(data), FIELDS)
        self.assertEqual(data["uuid"], str(self.account.uuid))
        self.assertIsNone(data["imap_error"])
        self.assertIsNone(data["smtp_error"])
        self.assertIsNotNone(data["last_checked_at"])
        self.assertTrue(data["last_checked_at"].endswith("Z"))

    def test_a_refusal_is_a_success_carrying_the_error(self):
        resp = self._test(imap=(False, "LOGIN failed: [AUTHENTICATIONFAILED]"))

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertEqual(data["imap_error"], "Connection failed")
        self.assertIsNone(data["smtp_error"])

    def test_what_the_server_said_is_not_shown(self):
        resp = self._test(
            imap=(False, "imap-internal-7.corp refused 10.0.0.9"),
            smtp=(False, "relay-3.corp said 550"),
        )

        self.assertNotIn("corp", resp.content.decode())
        self.assertEqual(resp.json()["smtp_error"], "Connection failed")

    def test_the_outcome_is_stored_and_read_back(self):
        self._test(smtp=(False, "refused"))

        self.account.refresh_from_db()
        self.assertIsNone(self.account.imap_error)
        self.assertEqual(self.account.smtp_error, "Connection failed")
        self.assertIsNotNone(self.account.last_checked_at)
        read = self.client.get(self.url()).json()
        self.assertEqual(read["smtp_error"], "Connection failed")
        self.assertIsNotNone(read["last_checked_at"])

    def test_a_later_success_clears_the_error(self):
        self._test(imap=(False, "refused"), smtp=(False, "refused"))
        first = self.client.get(self.url()).json()["last_checked_at"]

        resp = self._test()

        self.assertIsNone(resp.json()["imap_error"])
        self.assertIsNone(resp.json()["smtp_error"])
        self.assertGreaterEqual(resp.json()["last_checked_at"], first)

    def test_a_server_mail_may_not_reach_says_why(self):
        refusal = UnsafeUrl("private network")

        resp = self._test(imap=refusal)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.json()["imap_error"], str(refusal.user_message))
        self.assertIsNone(resp.json()["smtp_error"])

    def test_the_check_leaves_what_a_sync_wrote_meanwhile(self):
        def sync_lands(account):
            MailAccount.objects.filter(pk=account.pk).update(
                last_sync_error="Some folders failed to sync."
            )
            return True, None

        with (
            patch(IMAP_PROBE, side_effect=sync_lands),
            patch(SMTP_PROBE, return_value=(True, None)),
        ):
            self.client.post(self.url(suffix="/test"))

        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_error, "Some folders failed to sync.")

    def test_the_check_takes_no_body_and_only_a_post(self):
        self.assertEqual(
            self.client.get(self.url(suffix="/test")).status_code,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )
