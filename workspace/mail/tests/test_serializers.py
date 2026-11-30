from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from workspace.calendar.models import Calendar, Event
from workspace.mail.models import MailAccount, MailExtraction, MailFolder, MailMessage
from workspace.mail.queries import message_rows
from workspace.mail.serializers import MailMessageSerializer

User = get_user_model()


def _serialized(message):
    """*message* as a route answers it: loaded the way the views load a row."""
    row = message_rows(MailMessage.objects.filter(pk=message.pk)).get()
    return MailMessageSerializer(row).data


class MailAiSummaryHtmlEscapingTests(TestCase):
    """ai_summary_html is rendered into Alpine x-html, so raw HTML in the
    (LLM-produced, attacker-influenced) summary must be escaped, not executed."""

    def setUp(self):
        self.user = User.objects.create_user(username="a", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="a@x.com",
            imap_host="x",
            imap_port=993,
            smtp_host="x",
            smtp_port=587,
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            folder_type="inbox",
        )

    def _summary_html(self, summary):
        message = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            message_id="<m@x>",
            date=datetime.now(UTC),
            ai_summary=summary,
        )
        return _serialized(message)["ai_summary_html"]

    def test_raw_html_is_escaped(self):
        html = self._summary_html("Hi <img src=x onerror=alert(1)> there")
        self.assertNotIn("<img", html)
        self.assertIn("&lt;img", html)

    def test_markdown_still_renders(self):
        html = self._summary_html("**bold** text")
        self.assertIn("<strong>bold</strong>", html)


class MailMessageExtractionsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="s", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="s@x.com",
            imap_host="x",
            imap_port=993,
            smtp_host="x",
            smtp_port=587,
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            folder_type="inbox",
        )
        self.message = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            message_id="<m@x>",
            date=datetime.now(UTC),
        )
        self.calendar = Calendar.objects.create(
            owner=self.user,
            name="C",
            color="primary",
        )
        self.event = Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title="X",
            start=datetime(2026, 6, 1, 12, tzinfo=UTC),
        )

    def test_a_message_includes_its_extractions(self):
        MailExtraction.objects.create(
            mail_message=self.message,
            kind=MailExtraction.Kind.EVENT,
            target_content_type=ContentType.objects.get_for_model(Event),
            target_object_id=self.event.uuid,
        )

        data = _serialized(self.message)
        self.assertEqual(len(data["extractions"]), 1)
        self.assertEqual(data["extractions"][0]["kind"], "event")
        self.assertEqual(data["extractions"][0]["target"]["title"], "X")

    def test_dismissed_extractions_are_left_out(self):
        MailExtraction.objects.create(
            mail_message=self.message,
            kind=MailExtraction.Kind.EVENT,
            status=MailExtraction.Status.DISMISSED,
            target_content_type=ContentType.objects.get_for_model(Event),
            target_object_id=self.event.uuid,
        )
        data = _serialized(self.message)
        self.assertEqual(data["extractions"], [])
