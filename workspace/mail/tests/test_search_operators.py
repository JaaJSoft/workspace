"""GET /api/v1/mail/messages: a list that names no place searches every folder,
and the operators of `q` narrow it."""

from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model

from workspace.mail.models import MailLabel, MailMessage, MailMessageLabel
from workspace.users.services.settings import set_setting

from .test_message_list import NOON, URL, MessageListTestCase, _account, _folder

User = get_user_model()


class EveryFolderTests(MessageListTestCase):
    def setUp(self):
        super().setUp()
        self.sent = _folder(self.account, "Sent", "sent")
        self.spam = _folder(self.account, "Junk", "spam", display_name="Junk")
        self.trash = _folder(self.account, "Trash", "trash")
        self.hidden = _folder(self.account, "Newsletters", is_hidden=True)
        self.projects = _folder(self.account, "Work/Projects")
        self.work = _account(self.user, "bob@work.com")
        self.work_inbox = _folder(self.work, "INBOX", "inbox")
        self.message("in the inbox")
        self.message("in sent", self.sent)
        self.message("in a subfolder", self.projects)
        self.message("in another account", self.work_inbox)
        self.message("in spam", self.spam)
        self.message("in the trash", self.trash)
        self.message("in a hidden folder", self.hidden)

    def test_every_folder_of_every_account_but_spam_trash_and_hidden(self):
        self.assertEqual(
            self.subjects(),
            ["in the inbox", "in sent", "in a subfolder", "in another account"],
        )

    def test_a_search_spans_them_too(self):
        self.assertEqual(set(self.subjects(q="in")), set(self.subjects()))

    def test_each_result_names_its_folder(self):
        rows = self.client.get(URL).data
        self.assertEqual(
            {row["subject"]: row["folder"]["display_name"] for row in rows},
            {
                "in the inbox": "INBOX",
                "in sent": "Sent",
                "in a subfolder": "Projects",
                "in another account": "INBOX",
            },
        )

    def test_a_folder_named_by_parameter_is_listed_whatever_it_is(self):
        self.assertEqual(self.subjects(folder=str(self.trash.uuid)), ["in the trash"])
        self.assertEqual(self.subjects(folder_type="spam"), ["in spam"])
        self.assertEqual(
            self.subjects(folder_name="Newsletters"), ["in a hidden folder"]
        )

    def test_in_reaches_spam_trash_and_hidden_folders(self):
        self.assertEqual(self.subjects(q="in:trash"), ["in the trash"])
        self.assertEqual(self.subjects(q="in:junk"), ["in spam"])
        self.assertEqual(self.subjects(q="in:spam"), ["in spam"])
        self.assertEqual(self.subjects(q="in:newsletters"), ["in a hidden folder"])

    def test_a_label_lists_its_messages_wherever_they_are(self):
        label = MailLabel.objects.create(owner=self.user, name="Keep")
        for message in MailMessage.objects.filter(folder__in=[self.trash, self.sent]):
            MailMessageLabel.objects.create(message=message, label=label)

        self.assertEqual(
            self.subjects(label=str(label.uuid)), ["in sent", "in the trash"]
        )
        self.assertEqual(self.subjects(q="label:keep"), ["in sent", "in the trash"])

    def test_the_account_filter_still_leaves_them_out(self):
        self.assertEqual(
            self.subjects(account=str(self.account.uuid)),
            ["in the inbox", "in sent", "in a subfolder"],
        )


class FolderOperatorTests(MessageListTestCase):
    def setUp(self):
        super().setUp()
        self.sent = _folder(self.account, "Sent Items", "sent")
        self.projects = _folder(self.account, "Work/Projects")
        self.work = _account(self.user, "bob@work.com")
        self.work_sent = _folder(self.work, "[Gmail]/Sent Mail", "sent")
        self.message("mine sent", self.sent)
        self.message("project", self.projects)
        self.message("work sent", self.work_sent)
        self.message("inbox")

    def test_by_path_or_by_the_name_shown(self):
        self.assertEqual(self.subjects(q="in:work/projects"), ["project"])
        self.assertEqual(self.subjects(q="in:PROJECTS"), ["project"])
        self.assertEqual(self.subjects(q='in:"sent items"'), ["mine sent"])

    def test_a_kind_reaches_that_folder_in_every_account(self):
        self.assertEqual(self.subjects(q="in:sent"), ["mine sent", "work sent"])
        self.assertEqual(self.subjects(q="in:inbox"), ["inbox"])

    def test_the_folders_of_ones_own_are_no_kind(self):
        self.assertEqual(self.subjects(q="in:other"), [])

    def test_twice_is_either(self):
        self.assertEqual(self.subjects(q="in:projects in:inbox"), ["project", "inbox"])

    def test_a_merged_folder_stands_for_its_group(self):
        alias = _folder(self.account, "Work/Old projects", alias_of=self.projects)
        self.message("old project", alias)

        self.assertEqual(self.subjects(q="in:projects"), ["project", "old project"])

    def test_another_users_folder_matches_nothing(self):
        other = User.objects.create_user(username="stranger", password="pass")
        foreign = _account(other, "eve@example.com")
        MailMessage.objects.create(
            account=foreign, folder=_folder(foreign, "Secret"), imap_uid=1
        )

        self.assertEqual(self.subjects(q="in:secret"), [])

    def test_the_folder_name_parameter_takes_no_kind(self):
        self.assertEqual(self.subjects(folder_name="sent"), [])


class OperatorTests(MessageListTestCase):
    def test_from_matches_part_of_the_address_or_the_name(self):
        self.message(
            "from elodie", from_email="elodie@example.com", from_name="Élodie Martin"
        )
        self.message("from bob", from_email="bob@example.com", from_name="Bob")

        self.assertEqual(self.subjects(q="from:elodie@"), ["from elodie"])
        self.assertEqual(self.subjects(q="from:ELODIE"), ["from elodie"])
        self.assertEqual(self.subjects(q='from:"elodie martin"'), ["from elodie"])
        self.assertEqual(
            self.subjects(q="from:example.com"), ["from elodie", "from bob"]
        )

    def test_from_twice_is_either(self):
        self.message("from alice", from_email="alice@example.com")
        self.message("from bob", from_email="bob@example.com")
        self.message("from carol", from_email="carol@example.com")

        self.assertEqual(
            self.subjects(q="from:alice from:bob"), ["from alice", "from bob"]
        )

    def test_to_matches_a_recipient_in_to_or_cc(self):
        self.message(
            "to bob", to_addresses=[{"name": "Bob", "email": "bob@example.com"}]
        )
        self.message("cc bob", cc_addresses=[{"name": "", "email": "bob@example.com"}])
        self.message(
            "to carol", to_addresses=[{"name": "", "email": "carol@example.com"}]
        )

        self.assertEqual(self.subjects(q="to:bob"), ["to bob", "cc bob"])

    def test_flags(self):
        self.message("with a file", has_attachments=True, is_read=True)
        self.message("unread")
        self.message("starred", is_starred=True, is_read=True)

        self.assertEqual(self.subjects(q="has:attachment"), ["with a file"])
        self.assertEqual(self.subjects(q="is:unread"), ["unread"])
        self.assertEqual(self.subjects(q="is:starred"), ["starred"])

    def test_label_by_name(self):
        work = MailLabel.objects.create(owner=self.user, name="Équipe")
        labelled = self.message("labelled")
        self.message("bare")
        MailMessageLabel.objects.create(message=labelled, label=work)

        self.assertEqual(self.subjects(q="label:equipe"), ["labelled"])
        self.assertEqual(self.subjects(q="label:equ"), [])

    def test_another_users_label_matches_nothing(self):
        other = User.objects.create_user(username="stranger", password="pass")
        MailLabel.objects.create(owner=other, name="secret")
        self.message("mine")

        self.assertEqual(self.subjects(q="label:secret"), [])

    def test_days_are_inclusive(self):
        self.message("the 9th", date=datetime(2026, 3, 9, 12, tzinfo=UTC))
        self.message("the 10th", date=datetime(2026, 3, 10, 12, tzinfo=UTC))
        self.message("the 11th", date=datetime(2026, 3, 11, 12, tzinfo=UTC))

        self.assertEqual(self.subjects(q="after:2026-03-10"), ["the 11th", "the 10th"])
        self.assertEqual(self.subjects(q="before:2026/03/10"), ["the 10th", "the 9th"])
        self.assertEqual(
            self.subjects(q="after:2026-03-10 before:2026-03-10"), ["the 10th"]
        )

    def test_a_day_is_the_callers_east_of_utc(self):
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        # 01:00 on the 10th in Tokyo, still the 9th in UTC.
        self.message("early on the 10th", date=datetime(2026, 3, 9, 16, tzinfo=UTC))
        # 00:30 on the 11th in Tokyo, still the 10th in UTC.
        self.message(
            "early on the 11th", date=datetime(2026, 3, 10, 15, 30, tzinfo=UTC)
        )

        self.assertEqual(
            self.subjects(q="after:2026-03-10 before:2026-03-10"),
            ["early on the 10th"],
        )

    def test_a_day_is_the_callers_west_of_utc(self):
        set_setting(self.user, "core", "timezone", "America/Los_Angeles")
        # 22:00 on the 9th in Los Angeles, already the 10th in UTC.
        self.message("late on the 9th", date=datetime(2026, 3, 10, 5, tzinfo=UTC))

        self.assertEqual(self.subjects(q="before:2026-03-09"), ["late on the 9th"])
        self.assertEqual(self.subjects(q="after:2026-03-10"), [])

    def test_operators_combine_with_words_and_each_other(self):
        self.message(
            "invoice from alice", from_email="alice@example.com", is_starred=True
        )
        self.message("invoice from bob", from_email="bob@example.com", is_starred=True)
        self.message(
            "lunch with alice", from_email="alice@example.com", is_starred=True
        )
        self.message("invoice unstarred", from_email="alice@example.com")

        self.assertEqual(
            self.subjects(q="invoice from:alice is:starred"), ["invoice from alice"]
        )

    def test_operators_combine_with_the_parameters(self):
        self.message("alice read", from_email="alice@example.com", is_read=True)
        self.message("alice unread", from_email="alice@example.com")

        self.assertEqual(self.subjects(q="from:alice", read="false"), ["alice unread"])

    def test_operators_alone_keep_the_most_recent_first(self):
        self.message("new", from_email="alice@example.com", date=NOON)
        self.message(
            "old", from_email="alice@example.com", date=NOON - timedelta(days=3)
        )
        self.message(
            "middle", from_email="alice@example.com", date=NOON - timedelta(days=1)
        )

        self.assertEqual(self.subjects(q="from:alice"), ["new", "middle", "old"])

    def test_an_unknown_operator_is_searched_as_words(self):
        self.message("Standup", body_text="moved to 10:30 tomorrow")
        self.message("Other")

        self.assertEqual(self.subjects(q="10:30"), ["Standup"])

    def test_a_value_an_operator_cannot_take_400_under_q(self):
        for query in ("before:yesterday", "has:link", "is:spam", "before:9999-12-31"):
            with self.subTest(query=query):
                resp = self.client.get(URL, {"q": query})
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.data), ["q"])
