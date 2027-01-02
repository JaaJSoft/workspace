import email
import json
import tempfile
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import OperationalError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone, translation
from pydantic import ValidationError

from workspace.ai.models import BotProfile
from workspace.ai.services.confirmation import (
    APPROVING_OPTION,
    consume_bound_confirmation,
    request_bound_confirmation,
)
from workspace.ai.tests.agents import asked_text, tool_context
from workspace.ai.tests.confirmations import answer
from workspace.ai.tool_registry import ToolError
from workspace.mail import tasks as mail_tasks
from workspace.mail.ai_tools import (
    BODY_MAX_CHARS,
    SEND_ACTION,
    DraftEmailParams,
    MailToolProvider,
    ReplyToEmailParams,
    SendEmailParams,
)
from workspace.mail.models import MailAccount, MailDraft, MailFolder, MailMessage
from workspace.mail.services.smtp import DeliveryUnknown, SentMessage
from workspace.mail.tests.imap_fake import FakeImapClient, fake_imap

User = get_user_model()


def sent_message():
    """A SentMessage as send_email leaves it: the Sent copy in a temp file."""
    file = tempfile.TemporaryFile()
    file.write(b"Subject: Hi\r\n\r\nHello\r\n")
    return SentMessage(file, "<hi@example.com>", outgoing_start=0)


def plain_body(raw_message):
    """The text/plain part of a built MIME message, decoded."""
    parsed = email.message_from_bytes(raw_message)
    for part in parsed.walk():
        if part.get_content_type() == "text/plain":
            return part.get_payload(decode=True).decode()
    return ""


class MailComposeToolsTestCase(TestCase):
    """Fixtures shared by the draft, reply and send tool tests."""

    def setUp(self):
        self.user = User.objects.create_user(username="composer", password="pw")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="me@example.com",
            display_name="Me",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="me@example.com",
        )
        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.drafts = MailFolder.objects.create(
            account=self.account,
            name="Drafts",
            display_name="Drafts",
            folder_type="drafts",
        )
        self.sent = MailFolder.objects.create(
            account=self.account,
            name="Sent",
            display_name="Sent",
            folder_type="sent",
        )
        self.tools = MailToolProvider()
        self.server = self.enterContext(fake_imap())
        self.server.mailbox("Drafts")

    def tearDown(self):
        cache.clear()

    def _raw(self):
        """The one draft the Drafts mailbox holds."""
        (uid,) = self.server.uids("Drafts")
        return self.server.mailboxes["Drafts"].messages[uid].raw

    def _bot(self, can_send_email=False):
        bot_user = User.objects.create_user(
            username=f"bot-{can_send_email}", password="pw"
        )
        BotProfile.objects.create(user=bot_user, can_send_email=can_send_email)
        # bot_profile is a reverse OneToOne, cached on first access.
        bot_user.refresh_from_db()
        return bot_user

    def _call(self, tool, params, bot=None):
        """Call the tool, and run the save it queues as a worker would."""
        with self.captureOnCommitCallbacks(execute=True):
            return tool(tool_context(user=self.user, bot=bot), params)


class BodyLengthTests(SimpleTestCase):
    """A body over the limit is refused, never cut and reported as written."""

    def test_an_over_long_body_is_refused_with_the_limit(self):
        for params, others in (
            (DraftEmailParams, {"to": ["alice@example.com"], "subject": "Hi"}),
            (ReplyToEmailParams, {"uuid": uuid4()}),
            (SendEmailParams, {"to": ["alice@example.com"]}),
        ):
            with self.subTest(params=params.__name__):
                longest = "x" * BODY_MAX_CHARS
                self.assertEqual(params(body=longest, **others).body, longest)
                with self.assertRaisesMessage(ValidationError, str(BODY_MAX_CHARS)):
                    params(body=longest + "x", **others)


class DraftEmailTests(MailComposeToolsTestCase):
    def test_draft_is_appended_and_described(self):
        result = self._call(
            self.tools.draft_email,
            DraftEmailParams(to=["alice@example.com"], subject="Lunch", body="Friday?"),
        )

        payload = json.loads(result)
        self.assertEqual(payload["status"], "draft saved")
        self.assertEqual(payload["folder"], "Drafts")
        self.assertEqual(payload["to"], ["alice@example.com"])
        draft = MailDraft.objects.get()
        self.assertEqual(draft.account, self.account)
        self.assertEqual(payload["uuid"], str(draft.copy.uuid))
        raw = self._raw()
        self.assertIn(b"To: alice@example.com", raw)
        self.assertIn(b"Subject: Lunch", raw)

    def test_bcc_is_written_into_the_draft_headers(self):
        # Drafts are re-parsed from IMAP on open, and the header is the only
        # place the Bcc list survives that round-trip.
        self._call(
            self.tools.draft_email,
            DraftEmailParams(
                to=["alice@example.com"],
                subject="Lunch",
                body="Friday?",
                bcc=["hidden@example.com"],
            ),
        )
        raw = self._raw()
        self.assertIn(b"Bcc: hidden@example.com", raw)

    def test_rejects_a_recipient_that_is_not_an_address(self):
        for addresses in (
            {"to": ["Alice"]},
            {"to": ["alice@example.com"], "cc": ["Bob"]},
            {"to": ["alice@example.com"], "bcc": ["Bob"]},
        ):
            with (
                self.subTest(addresses),
                self.assertRaisesMessage(ToolError, "not a usable email address"),
            ):
                self._call(
                    self.tools.draft_email,
                    DraftEmailParams(subject="Lunch", body="Friday?", **addresses),
                )
        self.assertFalse(MailDraft.objects.exists())

    def test_missing_drafts_folder_is_reported(self):
        self.drafts.delete()
        with self.assertRaisesMessage(ToolError, "no Drafts folder"):
            self._call(
                self.tools.draft_email,
                DraftEmailParams(
                    to=["alice@example.com"], subject="Lunch", body="Friday?"
                ),
            )

    def test_a_draft_the_server_refuses_is_reported_unsaved(self):
        """The tool waits on the server: it must not tell the model a draft
        is in Drafts when it never got there."""
        self.server.fail("append")

        with self.assertRaises(ToolError) as caught:
            self._call(
                self.tools.draft_email,
                DraftEmailParams(
                    to=["alice@example.com"], subject="Lunch", body="Friday?"
                ),
            )

        self.assertEqual(
            caught.exception.reason,
            "The mail server refused the draft. Nothing was saved.",
        )
        self.assertFalse(MailDraft.objects.exists())

    def test_a_draft_stored_before_the_server_failed_is_reported_saved(self):
        """The APPEND went through: the draft is in Drafts, whatever came
        after it."""
        self.server.fail("select")

        result = self._call(
            self.tools.draft_email,
            DraftEmailParams(to=["alice@example.com"], subject="Lunch", body="Friday?"),
        )

        self.assertEqual(json.loads(result)["status"], "draft saved")
        self.assertIn(b"Subject: Lunch", self._raw())
        self.assertTrue(MailDraft.objects.exists())

    def test_an_append_whose_answer_was_lost_is_reported_uncertain(self):
        """The server stored the draft, then the connection dropped before it
        said so: the draft is saved again later, never written twice."""
        append = FakeImapClient.append

        def store_then_drop(client, *args, **kwargs):
            append(client, *args, **kwargs)
            raise OSError("connection reset")

        with patch.object(FakeImapClient, "append", store_then_drop):
            result = self._call(
                self.tools.draft_email,
                DraftEmailParams(
                    to=["alice@example.com"], subject="Lunch", body="Friday?"
                ),
            )

        self.assertIn("it is not known whether the draft reached Drafts", result)
        self.assertIn("do not draft it again", result)
        draft = MailDraft.objects.get()
        self.assertEqual(draft.failure, MailDraft.Failure.UNREACHABLE)
        self.assertEqual(len(self.server.uids("Drafts")), 1)

        MailDraft.objects.filter(pk=draft.pk).update(
            updated_at=timezone.now() - timedelta(minutes=6)
        )
        with self.captureOnCommitCallbacks(execute=True):
            mail_tasks.retry_drafts()

        self.assertEqual(len(self.server.uids("Drafts")), 1)
        draft.refresh_from_db()
        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)

    def test_second_account_must_be_named(self):
        MailAccount.objects.create(
            owner=self.user,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )
        with self.assertRaises(ToolError) as caught:
            self._call(
                self.tools.draft_email,
                DraftEmailParams(
                    to=["alice@example.com"], subject="Lunch", body="Friday?"
                ),
            )
        self.assertIn("account argument is required", caught.exception.reason)
        self.assertIn("other@example.com", caught.exception.reason)
        self.assertFalse(MailDraft.objects.exists())

    def test_named_account_is_honoured(self):
        other = MailAccount.objects.create(
            owner=self.user,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )
        MailFolder.objects.create(
            account=other, name="Drafts", display_name="Drafts", folder_type="drafts"
        )
        self._call(
            self.tools.draft_email,
            DraftEmailParams(
                to=["alice@example.com"],
                subject="Lunch",
                body="Friday?",
                account="other@example.com",
            ),
        )
        self.assertEqual(MailDraft.objects.get().account, other)


class ReplyToEmailTests(MailComposeToolsTestCase):
    def setUp(self):
        super().setUp()
        self.parent = MailMessage.objects.create(
            account=self.account,
            folder=self.inbox,
            imap_uid=7,
            message_id="<parent@example.com>",
            references="<root@example.com>",
            subject="Quarterly review",
            from_email="alice@example.com",
            from_name="Alice",
            date=datetime(2026, 3, 4, 9, 15, tzinfo=UTC),
            body_text="Are we still on for Friday?",
            to_addresses=[
                {"email": "me@example.com"},
                {"email": "bob@example.com"},
            ],
        )

    def test_reply_threads_and_quotes(self):
        result = self._call(
            self.tools.reply_to_email,
            ReplyToEmailParams(uuid=self.parent.uuid, body="Yes, Friday works."),
        )

        self.assertEqual(json.loads(result)["status"], "draft saved")
        raw = self._raw()
        self.assertIn(b"In-Reply-To: <parent@example.com>", raw)
        self.assertIn(b"References: <root@example.com> <parent@example.com>", raw)
        self.assertIn(b"Subject: Re: Quarterly review", raw)
        self.assertIn(b"To: alice@example.com", raw)
        body = plain_body(raw)
        self.assertTrue(body.startswith("Yes, Friday works."))
        self.assertIn("On Wednesday, March 4, 2026, 09:15, Alice wrote:", body)
        self.assertIn("> Are we still on for Friday?", body)

    def test_reply_carries_the_account_signature_above_the_quote(self):
        self.account.signature = "Me, from accounting"
        self.account.save(update_fields=["signature"])
        self._call(
            self.tools.reply_to_email,
            ReplyToEmailParams(uuid=self.parent.uuid, body="Yes."),
        )
        body = plain_body(self._raw()).replace("\r\n", "\n")
        self.assertTrue(body.startswith("Yes.\n-- \nMe, from accounting\n\n\n---\nOn "))

    def test_reply_all_widens_the_recipients(self):
        self._call(
            self.tools.reply_to_email,
            ReplyToEmailParams(uuid=self.parent.uuid, body="Yes.", reply_all=True),
        )
        raw = self._raw()
        self.assertIn(b"To: alice@example.com, bob@example.com", raw)

    def test_reply_goes_to_the_reply_to_address(self):
        self.parent.reply_to_addresses = [{"email": "support@example.com"}]
        self.parent.save(update_fields=["reply_to_addresses"])
        self._call(
            self.tools.reply_to_email,
            ReplyToEmailParams(uuid=self.parent.uuid, body="Yes."),
        )
        self.assertIn(b"To: support@example.com\r\n", self._raw())

    def test_a_message_with_no_one_to_answer_fails_the_call(self):
        self.parent.from_email = "me@example.com"
        self.parent.to_addresses = []
        self.parent.save(update_fields=["from_email", "to_addresses"])
        with self.assertRaisesMessage(ToolError, "no one to answer"):
            self._call(
                self.tools.reply_to_email,
                ReplyToEmailParams(uuid=self.parent.uuid, body="Hi"),
            )
        self.assertFalse(MailDraft.objects.exists())

    def test_another_users_message_is_not_reachable(self):
        stranger = User.objects.create_user(username="stranger", password="pw")
        other_account = MailAccount.objects.create(
            owner=stranger,
            email="stranger@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="stranger@example.com",
        )
        other_folder = MailFolder.objects.create(
            account=other_account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        theirs = MailMessage.objects.create(
            account=other_account, folder=other_folder, imap_uid=1, subject="Private"
        )
        with self.assertRaises(ToolError) as caught:
            self._call(
                self.tools.reply_to_email,
                ReplyToEmailParams(uuid=theirs.uuid, body="Hi"),
            )
        self.assertEqual(caught.exception.reason, "Email not found or access denied.")
        self.assertFalse(MailDraft.objects.exists())


class SendEmailTests(MailComposeToolsTestCase):
    CONVERSATION = "11111111-1111-1111-1111-111111111111"

    def _send(self, params, bot, context, conversation_id=CONVERSATION):
        return self.tools.send_email(
            tool_context(
                user=self.user,
                bot=bot,
                conversation_id=conversation_id,
                context=context,
            ),
            params,
        )

    def _asked(self, bot, option_index=APPROVING_OPTION, **params):
        """The token of a first call whose question the user answered."""
        context = {}
        params = {
            "to": ["alice@example.com"],
            "subject": "Hi",
            "body": "Hello",
            **params,
        }
        returned = self._send(SendEmailParams(**params), bot, context)
        token = json.loads(asked_text(returned))["confirmation_token"]
        answer(context, self.user, option_index)
        return token

    def test_a_bot_without_the_capability_cannot_send(self):
        context = {}
        with (
            patch("workspace.mail.services.smtp.send_email") as smtp,
            self.assertRaisesMessage(ToolError, "not allowed to send email"),
        ):
            self._send(
                SendEmailParams(to=["alice@example.com"], subject="Hi", body="Hello"),
                self._bot(can_send_email=False),
                context,
            )
        self.assertNotIn("stop_after_round", context)
        smtp.assert_not_called()

    def test_first_call_asks_and_sends_nothing(self):
        context = {}
        with patch("workspace.mail.services.smtp.send_email") as smtp:
            result = self._send(
                SendEmailParams(to=["alice@example.com"], subject="Hi", body="Hello"),
                self._bot(can_send_email=True),
                context,
            )

        payload = json.loads(asked_text(result))
        self.assertEqual(payload["status"], "awaiting confirmation")
        self.assertTrue(context["stop_after_round"])
        self.assertGreaterEqual(len(context["question"]["options"]), 2)
        smtp.assert_not_called()
        answer(context, self.user)
        pinned = consume_bound_confirmation(
            SEND_ACTION, self.user, self.CONVERSATION, payload["confirmation_token"]
        )
        self.assertEqual(pinned["to"], ["alice@example.com"])
        self.assertEqual(pinned["subject"], "Hi")

    def _preview(self, **params):
        """What the question of a first call shows, its details by label."""
        context = {}
        self._send(SendEmailParams(**params), self._bot(can_send_email=True), context)
        preview = context["question"]["preview"]
        details = {row["label"]: row["value"] for row in preview["details"]}
        return details, preview["text"]

    def test_the_question_shows_everything_that_would_go_out(self):
        # Instructions planted in an email can have the model add a hidden
        # recipient: the user must see it before saying yes.
        details, text = self._preview(
            to=["alice@example.com", "bob@example.com"],
            cc=["carol@example.com"],
            bcc=["mallory@example.com"],
            subject="Hi",
            body="Hello\n\nsee you",
        )
        self.assertEqual(
            details,
            {
                "From": "me@example.com",
                "To": "alice@example.com, bob@example.com",
                "Cc": "carol@example.com",
                "Bcc": "mallory@example.com",
                "Subject": "Hi",
            },
        )
        self.assertEqual(text, "Hello\n\nsee you")

    def test_the_question_says_what_the_email_lacks(self):
        details, text = self._preview(to=["alice@example.com"])
        self.assertEqual(
            details,
            {
                "From": "me@example.com",
                "To": "alice@example.com",
                "Subject": "(no subject)",
            },
        )
        self.assertEqual(text, "(no text)")

    def test_the_question_is_asked_in_the_users_language(self):
        with translation.override("fr"):
            context = {}
            self._send(
                SendEmailParams(to=["alice@example.com"], bcc=["b@example.com"]),
                self._bot(can_send_email=True),
                context,
            )
        question = context["question"]
        self.assertEqual(question["question"], "Envoyer cet e-mail ?")
        self.assertEqual(question["options"][APPROVING_OPTION], "Oui, l’envoyer")
        self.assertIn(
            {"label": "Cci", "value": "b@example.com"}, question["preview"]["details"]
        )

    def _refused(self, token, bot, **options):
        """The refusal of a confirming call, which must not reach SMTP."""
        with (
            patch("workspace.mail.services.smtp.send_email") as smtp,
            self.assertRaisesMessage(ToolError, "cannot be used"),
        ):
            self._send(SendEmailParams(confirmation_token=token), bot, {}, **options)
        smtp.assert_not_called()

    def test_confirmed_call_sends_what_the_user_was_shown(self):
        bot = self._bot(can_send_email=True)
        token = self._asked(bot, bcc=["hidden@example.com"])

        sent = sent_message()
        with (
            patch("workspace.mail.services.smtp.send_email", return_value=sent) as smtp,
            patch("workspace.mail.services.imap_messages.append_to_sent") as append,
            patch("workspace.mail.services.imap_sync.sync_folder_messages"),
        ):
            result = self._send(
                # Tampered arguments on the confirming call: the payload comes
                # from the cache, so they must not reach SMTP.
                SendEmailParams(
                    to=["mallory@example.com"],
                    subject="Something else",
                    body="Not this",
                    confirmation_token=token,
                ),
                bot,
                {},
            )

        self.assertEqual(json.loads(result)["status"], "sent")
        kwargs = smtp.call_args.kwargs
        self.assertEqual(kwargs["to"], ["alice@example.com"])
        self.assertEqual(kwargs["subject"], "Hi")
        self.assertEqual(kwargs["body_text"], "Hello")
        self.assertEqual(kwargs["bcc"], ["hidden@example.com"])
        # Bcc belongs in the SMTP envelope only - the header would leak the
        # hidden recipients to everyone else.
        self.assertNotIn("include_bcc", kwargs)
        self.assertEqual(append.call_args.args[2], "<hi@example.com>")

    def test_a_token_can_only_be_redeemed_once(self):
        bot = self._bot(can_send_email=True)
        token = self._asked(bot)

        sent = sent_message()
        with (
            patch("workspace.mail.services.smtp.send_email", return_value=sent),
            patch("workspace.mail.services.imap_messages.append_to_sent"),
            patch("workspace.mail.services.imap_sync.sync_folder_messages"),
        ):
            self._send(SendEmailParams(confirmation_token=token), bot, {})

        self._refused(token, bot)

    def test_a_declined_question_sends_nothing(self):
        # A model that calls again with the token after "No" - following
        # instructions planted in an email it read, say - sends nothing.
        bot = self._bot(can_send_email=True)
        for declining in (1, 2):
            token = self._asked(bot, option_index=declining)
            self._refused(token, bot)

    def test_an_unanswered_question_sends_nothing(self):
        bot = self._bot(can_send_email=True)
        returned = self._send(
            SendEmailParams(to=["alice@example.com"], subject="Hi", body="Hello"),
            bot,
            {},
        )
        token = json.loads(asked_text(returned))["confirmation_token"]
        self._refused(token, bot)

    def test_a_token_belonging_to_someone_else_is_unknown(self):
        stranger = User.objects.create_user(username="stranger", password="pw")
        token = request_bound_confirmation(
            {},
            "Send this?",
            action=SEND_ACTION,
            user=stranger,
            conversation_id=self.CONVERSATION,
            payload={"account_id": str(self.account.uuid), "to": ["alice@x.test"]},
        )
        self._refused(token, self._bot(can_send_email=True))

    def test_a_token_cannot_be_carried_into_another_conversation(self):
        bot = self._bot(can_send_email=True)
        token = self._asked(bot)

        self._refused(
            token, bot, conversation_id="22222222-2222-2222-2222-222222222222"
        )

    def _failed_send(self, error):
        """The failure of an approved send SMTP answers with *error*."""
        bot = self._bot(can_send_email=True)
        token = self._asked(bot)
        with (
            patch("workspace.mail.services.smtp.send_email", side_effect=error),
            self.assertRaises(ToolError) as caught,
        ):
            self._send(SendEmailParams(confirmation_token=token), bot, {})
        return caught.exception

    def test_an_smtp_failure_fails_the_call(self):
        failure = self._failed_send(TimeoutError("timed out"))
        self.assertIn("did not complete the send", failure.reason)
        # The token is spent: the same call again would only be refused.
        self.assertFalse(failure.retryable)
        self.assertIn("without a token", failure.reason)

    def test_an_unconfirmed_send_is_not_reported_as_unsent(self):
        failure = self._failed_send(DeliveryUnknown("no reply"))
        self.assertIn("may or may not have been sent", failure.reason)
        self.assertNotIn("Nothing was changed", failure.reason)
        self.assertNotIn("without a token", failure.reason)
        self.assertFalse(failure.retryable)

    def test_a_database_error_after_the_send_is_not_reported_as_unsent(self):
        bot = self._bot(can_send_email=True)
        token = self._asked(bot)
        with (
            patch("workspace.mail.services.smtp.send_email") as smtp,
            patch(
                "workspace.mail.services.sending._archive",
                side_effect=OperationalError("database is locked"),
            ),
            self.assertRaises(ToolError) as caught,
        ):
            # A bare mock would swallow what is raised inside its block.
            smtp.return_value.__exit__.return_value = False
            self._send(SendEmailParams(confirmation_token=token), bot, {})
        smtp.assert_called_once()
        self.assertFalse(caught.exception.retryable)
        self.assertIn("may have gone through", caught.exception.reason)
        self.assertNotIn("without a token", caught.exception.reason)

    def test_a_pending_question_defers_the_confirmation(self):
        # The round halts on the question the user can actually see, and
        # nothing is pinned: a token for a prompt nobody was shown would turn
        # their answer to the other question into approval of this send.
        context = {"question": {"question": "Something else?", "options": ["a", "b"]}}
        with (
            patch("workspace.mail.services.smtp.send_email") as smtp,
            self.assertRaises(ToolError) as caught,
        ):
            self._send(
                SendEmailParams(to=["alice@example.com"], subject="Hi", body="Hello"),
                self._bot(can_send_email=True),
                context,
            )
        self.assertIn("Another question is already waiting", caught.exception.reason)
        self.assertIn("Something else?", caught.exception.reason)
        self.assertEqual(context["question"]["question"], "Something else?")
        self.assertTrue(context["stop_after_round"])
        smtp.assert_not_called()
