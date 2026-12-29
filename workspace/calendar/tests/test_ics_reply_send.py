import email
import email.policy
from datetime import UTC, datetime, timedelta
from smtplib import SMTPServerDisconnected
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase, APITransactionTestCase

from workspace.calendar.models import Calendar, Event, EventMember
from workspace.calendar.services.invitations import resend_pending_replies
from workspace.calendar.tasks import send_ics_reply
from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.users.services.settings import set_setting

User = get_user_model()


class ReplyFixtureMixin:
    def setUp(self):
        self.user = User.objects.create_user(
            username="bob", email="bob@test.com", password="pass123"
        )
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="bob@test.com",
            imap_host="imap.test.com",
            imap_port=993,
            imap_use_ssl=True,
            smtp_host="smtp.test.com",
            smtp_port=587,
            smtp_use_tls=True,
            username="bob@test.com",
        )
        self.account.set_password("pass")
        self.account.save()
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.calendar = Calendar.objects.create(
            name="Invitations",
            owner=self.user,
            mail_account=self.account,
        )
        self.mail_msg = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            message_id="<invite@example.com>",
            imap_uid=1,
            subject="Invite",
            date=datetime(2026, 3, 1, tzinfo=UTC),
        )
        self.event = Event.objects.create(
            calendar=self.calendar,
            title="Sprint Review",
            start=datetime(2026, 3, 1, 14, 0, tzinfo=UTC),
            end=datetime(2026, 3, 1, 15, 0, tzinfo=UTC),
            owner=self.user,
            ical_uid="evt-123@example.com",
            external_organizer="alice@external.com",
            source_message=self.mail_msg,
        )
        EventMember.objects.create(event=self.event, user=self.user)


class EventRespondReplyTest(ReplyFixtureMixin, APITestCase):
    def _answer(self, answer):
        self.client.force_authenticate(self.user)
        url = f"/api/v1/events/{self.event.pk}/response"
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.put(url, {"status": answer}, format="json")

    def _queued(self, answer):
        """The arguments the reply of the stored *answer* is queued with."""
        since = EventMember.objects.get(
            event=self.event, user=self.user
        ).reply_pending_since
        return (str(self.event.pk), self.user.id, answer, since.isoformat())

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_accept_sends_reply_email(self, mock_send):
        resp = self._answer("accepted")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        mock_send.assert_called_once_with(*self._queued("accepted"))

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_the_answer_stores_the_reply_it_owes(self, _):
        self._answer("accepted")
        membership = EventMember.objects.get(event=self.event, user=self.user)
        self.assertIsNotNone(membership.reply_pending_since)

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_withdrawing_the_answer_drops_the_reply_owed(self, _):
        self._answer("accepted")
        self.client.delete(f"/api/v1/events/{self.event.pk}/response")
        membership = EventMember.objects.get(event=self.event, user=self.user)
        self.assertIsNone(membership.reply_pending_since)

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_decline_sends_reply_email(self, mock_send):
        resp = self._answer("declined")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        mock_send.assert_called_once_with(*self._queued("declined"))

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_the_reply_leaves_once_the_answer_is_committed(self, mock_send):
        self.client.force_authenticate(self.user)
        url = f"/api/v1/events/{self.event.pk}/response"
        with self.captureOnCommitCallbacks() as callbacks:
            self.client.put(url, {"status": "accepted"}, format="json")
            mock_send.assert_not_called()
        for callback in callbacks:
            callback()
        mock_send.assert_called_once_with(*self._queued("accepted"))

    @patch(
        "workspace.calendar.tasks.send_ics_reply.delay",
        side_effect=ConnectionError("broker down"),
    )
    def test_a_broker_down_keeps_the_answer_and_the_reply_owed(self, _):
        """The sweep sends the reply later: the answer succeeds."""
        with self.assertLogs("django.test", "ERROR"):
            resp = self._answer("accepted")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        membership = EventMember.objects.get(event=self.event, user=self.user)
        self.assertEqual(membership.status, EventMember.Status.ACCEPTED)
        self.assertIsNotNone(membership.reply_pending_since)

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_no_reply_for_non_email_event(self, mock_send):
        self.event.external_organizer = None
        self.event.source_message = None
        self.event.save()
        self.client.force_authenticate(self.user)
        url = f"/api/v1/events/{self.event.pk}/response"
        resp = self.client.put(url, {"status": "accepted"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        mock_send.assert_not_called()
        membership = EventMember.objects.get(event=self.event, user=self.user)
        self.assertIsNone(membership.reply_pending_since)


class EventRespondReplyCommitTest(ReplyFixtureMixin, APITransactionTestCase):
    """The answer commits for real, so the reply is queued inside the request."""

    @patch(
        "workspace.calendar.tasks.send_ics_reply.delay",
        side_effect=ConnectionError("broker down"),
    )
    def test_a_broker_down_answers_success_with_the_reply_owed(self, _):
        self.client.force_authenticate(self.user)
        with self.assertLogs("django.db.backends.base", "ERROR"):
            resp = self.client.put(
                f"/api/v1/events/{self.event.pk}/response",
                {"status": "accepted"},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        membership = EventMember.objects.get(event=self.event, user=self.user)
        self.assertEqual(membership.status, EventMember.Status.ACCEPTED)
        self.assertIsNotNone(membership.reply_pending_since)


class SendIcsReplyMessageTest(ReplyFixtureMixin, TestCase):
    """What the organizer receives when the member answers."""

    def tearDown(self):
        cache.clear()

    def _sent_message(self, response_status):
        answered_at = timezone.now()
        EventMember.objects.filter(event=self.event, user=self.user).update(
            status=response_status, reply_pending_since=answered_at
        )
        server = MagicMock()
        with patch("workspace.mail.services.smtp.connect_smtp", return_value=server):
            send_ics_reply(
                str(self.event.pk),
                self.user.id,
                response_status,
                answered_at.isoformat(),
            )
        sender, recipients, raw = server.sendmail.call_args.args
        self.assertEqual(sender, "bob@test.com")
        self.assertEqual(recipients, ["alice@external.com"])
        server.quit.assert_called_once()
        if isinstance(raw, str):
            raw = raw.encode("ascii")
        return email.message_from_bytes(raw, policy=email.policy.default)

    def test_reply_is_written_in_the_members_language(self):
        set_setting(self.user, "core", "language", "fr")

        msg = self._sent_message("accepted")

        self.assertEqual(msg["Subject"], "Accepté\u00a0: Sprint Review")
        body = msg.get_body(preferencelist=("plain",))
        self.assertEqual(
            body.get_content().strip(), "bob a accepté «\u00a0Sprint Review\u00a0»."
        )

    def test_reply_carries_the_itip_part(self):
        msg = self._sent_message("declined")

        self.assertEqual(msg["Subject"], "Declined: Sprint Review")
        self.assertEqual(msg["To"], "alice@external.com")
        self.assertEqual(msg["From"].addresses[0].addr_spec, "bob@test.com")
        calendar_part = next(
            part for part in msg.walk() if part.get_content_type() == "text/calendar"
        )
        self.assertEqual(calendar_part.get_param("method"), "REPLY")
        ics = calendar_part.get_content()
        self.assertIn("METHOD:REPLY", ics)
        self.assertIn("PARTSTAT=DECLINED", ics)


class ReplyOwedTest(ReplyFixtureMixin, TestCase):
    """A reply owed is cleared once mailed, and queued again while it is not."""

    def _owe(self, answer, since):
        EventMember.objects.filter(event=self.event, user=self.user).update(
            status=answer, reply_pending_since=since
        )
        return since

    def _send(self, answer, answered_at):
        send_ics_reply(
            str(self.event.pk), self.user.id, answer, answered_at.isoformat()
        )

    def _owed_since(self):
        return EventMember.objects.get(
            event=self.event, user=self.user
        ).reply_pending_since

    def test_sending_the_reply_clears_it(self):
        since = self._owe("accepted", timezone.now())
        with patch("workspace.mail.services.smtp.connect_smtp"):
            self._send("accepted", since)
        self.assertIsNone(self._owed_since())

    def test_a_reply_accepted_before_the_connection_dropped_clears_it(self):
        since = self._owe("accepted", timezone.now())
        with patch("workspace.mail.services.smtp.connect_smtp") as connect:
            connect.return_value.quit.side_effect = SMTPServerDisconnected("gone")
            self._send("accepted", since)
        self.assertIsNone(self._owed_since())

    def test_a_failed_send_keeps_it(self):
        since = self._owe("accepted", timezone.now())
        with (
            patch(
                "workspace.mail.services.smtp.connect_smtp",
                side_effect=OSError("smtp down"),
            ),
            self.assertRaises(OSError),
        ):
            self._send("accepted", since)
        self.assertIsNotNone(self._owed_since())

    def test_a_reply_for_an_answer_changed_since_is_not_mailed(self):
        first = timezone.now() - timedelta(minutes=1)
        self._owe("declined", timezone.now())
        with patch("workspace.mail.services.smtp.connect_smtp") as connect:
            self._send("accepted", first)
        connect.assert_not_called()
        self.assertIsNotNone(self._owed_since())

    def test_a_reply_for_the_same_answer_given_again_since_is_not_mailed(self):
        """Accepted, declined, accepted again: the first accept's task must
        neither mail an answer older than the decline nor clear the new one."""
        first = timezone.now() - timedelta(minutes=1)
        again = self._owe("accepted", timezone.now())
        with patch("workspace.mail.services.smtp.connect_smtp") as connect:
            self._send("accepted", first)
        connect.assert_not_called()
        self.assertEqual(self._owed_since(), again)

    def test_a_reply_cleared_by_a_newer_answer_once_mailed_keeps_it_owed(self):
        """The first task mailed, then a newer answer stamped the row before
        the first cleared it: the newer reply stays owed."""
        first = self._owe("accepted", timezone.now() - timedelta(minutes=1))
        again = timezone.now()

        def answered_again_meanwhile(*args, **kwargs):
            self._owe("accepted", again)

        server = MagicMock()
        server.sendmail.side_effect = answered_again_meanwhile
        with patch("workspace.mail.services.smtp.connect_smtp", return_value=server):
            self._send("accepted", first)
        self.assertEqual(self._owed_since(), again)

    def test_a_deactivated_account_sends_nothing_and_owes_nothing(self):
        since = self._owe("accepted", timezone.now())
        type(self.user).objects.filter(pk=self.user.pk).update(is_active=False)
        with patch("workspace.mail.services.smtp.connect_smtp") as connect:
            self._send("accepted", since)
        connect.assert_not_called()
        self.assertIsNone(self._owed_since())

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_the_sweep_queues_a_reply_owed_for_a_while(self, mock_send):
        since = self._owe("declined", timezone.now() - timedelta(minutes=30))
        self.assertEqual(resend_pending_replies(), 1)
        mock_send.assert_called_once_with(
            str(self.event.pk), self.user.id, "declined", since.isoformat()
        )

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_the_sweep_leaves_a_fresh_reply_to_its_first_delivery(self, mock_send):
        self._owe("accepted", timezone.now() - timedelta(minutes=1))
        self.assertEqual(resend_pending_replies(), 0)
        mock_send.assert_not_called()
        self.assertIsNotNone(self._owed_since())

    @patch("workspace.calendar.tasks.send_ics_reply.delay")
    def test_the_sweep_gives_up_on_a_reply_owed_for_days(self, mock_send):
        self._owe("accepted", timezone.now() - timedelta(days=2))
        self.assertEqual(resend_pending_replies(), 0)
        mock_send.assert_not_called()
        self.assertIsNone(self._owed_since())
