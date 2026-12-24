"""The admin's test mail."""

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from workspace.core.models import EmailDelivery
from workspace.core.services.admin_dashboard import ADMIN_TEST_FEATURE, email_panel

User = get_user_model()

ENABLED = override_settings(
    EMAIL_ENABLED=True,
    EMAIL_BASE_URL="https://ws.example.com",
    DEFAULT_FROM_EMAIL="Workspace <noreply@example.com>",
)


class AdminTestEmailTests(TestCase):
    url = "/admin/email/test"

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="root", email="root@example.com", password="pw"
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def messages(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def test_staff_only(self):
        self.client.logout()
        user = User.objects.create_user(username="joe", password="pw")
        self.client.force_login(user)
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login", response["Location"])
        self.assertFalse(EmailDelivery.objects.exists())

    def test_post_only(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_disabled_explains_itself(self):
        response = self.client.post(self.url)
        self.assertRedirects(response, reverse("admin:index"))
        self.assertIn("not configured", self.messages(response)[0])
        self.assertFalse(EmailDelivery.objects.exists())

    @ENABLED
    def test_an_admin_without_an_address_is_told_so(self):
        self.admin.email = ""
        self.admin.save(update_fields=["email"])
        response = self.client.post(self.url)
        self.assertIn("no email address", self.messages(response)[0])
        self.assertFalse(EmailDelivery.objects.exists())

    @ENABLED
    def test_sends_through_the_normal_path(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url)

        self.assertRedirects(response, reverse("admin:index"))
        self.assertIn("queued for root@example.com", self.messages(response)[0])
        self.assertEqual(mail.outbox[0].to, ["root@example.com"])
        delivery = EmailDelivery.objects.get()
        self.assertEqual(delivery.feature, ADMIN_TEST_FEATURE)
        self.assertEqual(delivery.user, self.admin)
        self.assertEqual(delivery.status, EmailDelivery.Status.SENT)

    @ENABLED
    def test_the_dashboard_shows_the_outcome(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url)

        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, "Send a test email")
        self.assertContains(response, "Last test to root@example.com: sent")

    def test_the_dashboard_disables_the_button_when_it_cannot_send(self):
        response = self.client.get(reverse("admin:index"))
        panel = response.context["email_panel"]
        self.assertFalse(panel["enabled"])
        self.assertIn("not configured", panel["unavailable"])
        self.assertContains(response, "disabled")

    @ENABLED
    def test_the_panel_shows_only_the_viewers_own_tests(self):
        other = User.objects.create_superuser(
            username="other", email="other@example.com", password="pw"
        )
        EmailDelivery.objects.create(
            to_address="other@example.com",
            user=other,
            feature=ADMIN_TEST_FEATURE,
            template="core/email/admin_test",
            subject="s",
        )
        request = self.client.get(reverse("admin:index")).wsgi_request
        self.assertIsNone(email_panel(request)["last_test"])
