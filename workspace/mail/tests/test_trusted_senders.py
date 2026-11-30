"""Trusted senders: whose messages show their remote images without asking."""

from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailMessage,
    MailTrustedSender,
)

User = get_user_model()
URL = "/api/v1/mail/trusted-senders"


def _message(owner, from_email, body_html=""):
    account = MailAccount.objects.create(
        owner=owner,
        email=f"{owner.username}@example.com",
        imap_host="imap.example.com",
        smtp_host="smtp.example.com",
        username=owner.username,
    )
    folder = MailFolder.objects.create(
        account=account, name="INBOX", display_name="Inbox", folder_type="inbox"
    )
    return MailMessage.objects.create(
        account=account,
        folder=folder,
        imap_uid=1,
        from_email=from_email,
        date=timezone.now(),
        body_html=body_html,
    )


def _url(email):
    return f"{URL}/{quote(email)}"


class TrustedSenderEndpointTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_trusting_stores_the_address_lowercased_once(self):
        for _ in range(2):
            resp = self.client.put(_url(" News@Shop.Example "))
            self.assertEqual(resp.status_code, 204)
            self.assertEqual(resp.content, b"")

        self.assertEqual(
            list(MailTrustedSender.objects.values_list("owner", "email")),
            [(self.alice.pk, "news@shop.example")],
        )

    def test_distrusting_removes_only_the_callers_row(self):
        MailTrustedSender.objects.create(owner=self.alice, email="news@shop.example")
        MailTrustedSender.objects.create(owner=self.bob, email="news@shop.example")

        resp = self.client.delete(_url("NEWS@shop.example"))

        self.assertEqual(resp.status_code, 204)
        self.assertEqual(
            list(MailTrustedSender.objects.values_list("owner", flat=True)),
            [self.bob.pk],
        )

    def test_distrusting_a_sender_that_was_not_trusted_changes_nothing(self):
        MailTrustedSender.objects.create(owner=self.bob, email="news@shop.example")

        resp = self.client.delete(_url("news@shop.example"))

        self.assertEqual(resp.status_code, 204)
        self.assertEqual(MailTrustedSender.objects.count(), 1)

    def test_an_address_with_a_plus_sign_keeps_it(self):
        resp = self.client.put(_url("news+promo@shop.example"))

        self.assertEqual(resp.status_code, 204)
        self.assertEqual(
            MailTrustedSender.objects.get().email, "news+promo@shop.example"
        )

    def test_a_blank_address_is_refused(self):
        resp = self.client.put(_url("  "))

        self.assertEqual(resp.status_code, 400)
        self.assertIn("email", resp.data)
        self.assertFalse(MailTrustedSender.objects.exists())

    def test_an_address_longer_than_the_column_is_refused(self):
        resp = self.client.put(_url("a" * 250 + "@shop.example"))

        self.assertEqual(resp.status_code, 400)
        self.assertIn("email", resp.data)
        self.assertFalse(MailTrustedSender.objects.exists())

    def test_anonymous_callers_are_refused(self):
        resp = APIClient().put(_url("a@b.example"))

        self.assertIn(resp.status_code, (401, 403))
        self.assertFalse(MailTrustedSender.objects.exists())

    def test_the_list_holds_the_callers_senders_in_order(self):
        MailTrustedSender.objects.create(owner=self.alice, email="zed@shop.example")
        MailTrustedSender.objects.create(owner=self.alice, email="amy@shop.example")
        MailTrustedSender.objects.create(owner=self.bob, email="bob@shop.example")

        resp = self.client.get(URL)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [row["email"] for row in resp.json()],
            ["amy@shop.example", "zed@shop.example"],
        )
        self.assertEqual(set(resp.json()[0]), {"email", "created_at"})
        self.assertTrue(resp.json()[0]["created_at"].endswith("Z"))
        self.assertEqual(resp["X-Has-More"], "false")

    def test_the_list_is_paged(self):
        MailTrustedSender.objects.bulk_create(
            MailTrustedSender(owner=self.alice, email=f"s{index}@shop.example")
            for index in range(3)
        )

        resp = self.client.get(URL, {"limit": 2, "count": "true"})

        self.assertEqual(len(resp.data), 2)
        self.assertEqual(resp["X-Has-More"], "true")
        self.assertEqual(resp["X-Total-Count"], "3")

    def test_the_list_is_refused_to_anonymous_callers(self):
        resp = APIClient().get(URL)
        self.assertIn(resp.status_code, (401, 403))


class MessageImageFieldsTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.message = _message(
            self.alice,
            "News@Shop.Example",
            '<p>Sale</p><img src="https://cdn.shop.example/banner.png">',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def _get(self, suffix=""):
        url = f"/api/v1/mail/messages/{self.message.uuid}{suffix}"
        return self.client.get(url).json()

    def test_remote_images_are_flagged_and_untrusted_by_default(self):
        self.assertTrue(self._get("/body")["has_remote_images"])
        self.assertFalse(self._get()["is_sender_trusted"])

    def test_a_sender_trusted_by_the_owner_is_reported_whatever_the_case(self):
        MailTrustedSender.objects.create(owner=self.alice, email="news@shop.example")

        self.assertTrue(self._get()["is_sender_trusted"])

    def test_trusting_through_the_api_shows_on_the_message(self):
        self.client.put(_url("news@shop.example"))
        self.assertTrue(self._get()["is_sender_trusted"])

        self.client.delete(_url("news@shop.example"))
        self.assertFalse(self._get()["is_sender_trusted"])

    def test_another_users_trust_does_not_apply(self):
        MailTrustedSender.objects.create(owner=self.bob, email="news@shop.example")

        self.assertFalse(self._get()["is_sender_trusted"])
