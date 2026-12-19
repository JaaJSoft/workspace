"""GET /api/v1/mail/messages: each filter alone, the paging, and the one shape
a message takes in the list and on its own."""

import uuid
from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from workspace.calendar.models import Calendar, Event
from workspace.mail.models import (
    MailAccount,
    MailAttachment,
    MailExtraction,
    MailFolder,
    MailLabel,
    MailMessage,
    MailMessageLabel,
    MailTrustedSender,
)
from workspace.users.services.settings import set_setting

User = get_user_model()

URL = "/api/v1/mail/messages"
NOON = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def _account(owner, email):
    return MailAccount.objects.create(
        owner=owner,
        email=email,
        imap_host="imap.example.com",
        smtp_host="smtp.example.com",
        username=email,
    )


def _folder(account, name, folder_type="other", **fields):
    return MailFolder.objects.create(
        account=account,
        name=name,
        display_name=fields.pop("display_name", name.rpartition("/")[2]),
        folder_type=folder_type,
        **fields,
    )


class MessageListTestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="lister", password="pass")
        self.account = _account(self.user, "alice@example.com")
        self.inbox = _folder(self.account, "INBOX", "inbox")
        self.client.force_authenticate(self.user)
        self._uid = 0

    def tearDown(self):
        cache.clear()

    def message(self, subject, folder=None, **fields):
        folder = folder or self.inbox
        self._uid += 1
        fields.setdefault("date", NOON - timedelta(minutes=self._uid))
        return MailMessage.objects.create(
            account=folder.account,
            folder=folder,
            imap_uid=self._uid,
            subject=subject,
            **fields,
        )

    def subjects(self, **query):
        resp = self.client.get(URL, query)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row["subject"] for row in resp.data]


class AccountFilterTests(MessageListTestCase):
    def setUp(self):
        super().setUp()
        self.work = _account(self.user, "bob@work.com")
        self.work_inbox = _folder(self.work, "INBOX", "inbox")
        self.message("personal")
        self.message("work", self.work_inbox)

    def test_account(self):
        self.assertEqual(self.subjects(account=str(self.work.uuid)), ["work"])

    def test_several_accounts(self):
        both = f"{self.account.uuid},{self.work.uuid}"
        self.assertEqual(self.subjects(account=both), ["personal", "work"])

    def test_account_email_ignores_case(self):
        self.assertEqual(self.subjects(account_email="BOB@work.com"), ["work"])

    def test_account_email_must_match_whole(self):
        self.assertEqual(self.subjects(account_email="bob"), [])

    def test_other_users_account_lists_like_an_unknown_one(self):
        other = User.objects.create_user(username="stranger", password="pass")
        foreign = _account(other, "eve@example.com")
        MailMessage.objects.create(
            account=foreign, folder=_folder(foreign, "INBOX", "inbox"), imap_uid=1
        )

        hidden = self.client.get(URL, {"account": str(foreign.uuid)})
        unknown = self.client.get(URL, {"account": str(uuid.uuid4())})

        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.data, [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertEqual(self.subjects(account_email="eve@example.com"), [])

    def test_malformed_account_400(self):
        resp = self.client.get(URL, {"account": "nope"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("account", resp.data)


class FolderFilterTests(MessageListTestCase):
    def setUp(self):
        super().setUp()
        self.projects = _folder(self.account, "Projects")
        self.launch = _folder(self.account, "Projects/Launch")
        self.message("in the inbox")
        self.message("in projects", self.projects)
        self.message("in launch", self.launch)

    def test_folder(self):
        self.assertEqual(self.subjects(folder=str(self.projects.uuid)), ["in projects"])

    def test_several_folders(self):
        both = f"{self.inbox.uuid},{self.launch.uuid}"
        self.assertEqual(self.subjects(folder=both), ["in the inbox", "in launch"])

    def test_folder_repeated(self):
        resp = self.client.get(
            f"{URL}?folder={self.inbox.uuid}&folder={self.launch.uuid}"
        )
        self.assertEqual(
            [row["subject"] for row in resp.data], ["in the inbox", "in launch"]
        )

    def test_a_folder_stands_for_its_merged_group_whichever_member_is_named(self):
        alias = _folder(self.account, "Projets", alias_of=self.projects)
        self.message("in the alias", alias)

        for named in (self.projects, alias):
            self.assertEqual(
                self.subjects(folder=str(named.uuid)), ["in projects", "in the alias"]
            )

    def test_folder_name_by_path_or_by_the_name_shown(self):
        self.assertEqual(self.subjects(folder_name="Projects/Launch"), ["in launch"])
        self.assertEqual(self.subjects(folder_name="launch"), ["in launch"])
        self.assertEqual(self.subjects(folder_name="inbox"), ["in the inbox"])

    def test_folder_name_must_match_whole(self):
        self.assertEqual(self.subjects(folder_name="Proj"), [])

    def test_folder_name_names_the_merged_group(self):
        alias = _folder(self.account, "Projets", alias_of=self.projects)
        self.message("in the alias", alias)

        self.assertEqual(
            self.subjects(folder_name="Projets"), ["in projects", "in the alias"]
        )

    def test_folder_name_spans_the_callers_accounts(self):
        work = _account(self.user, "bob@work.com")
        self.message("work inbox", _folder(work, "INBOX", "inbox"))

        self.assertEqual(
            self.subjects(folder_name="INBOX"), ["in the inbox", "work inbox"]
        )

    def test_folder_and_account_narrow_each_other(self):
        work = _account(self.user, "bob@work.com")
        self.message("work inbox", _folder(work, "INBOX", "inbox"))

        self.assertEqual(
            self.subjects(folder_name="INBOX", account=str(work.uuid)), ["work inbox"]
        )

    def test_other_users_folder_lists_like_an_unknown_one(self):
        other = User.objects.create_user(username="stranger", password="pass")
        foreign = _folder(_account(other, "eve@example.com"), "Secret")
        MailMessage.objects.create(account=foreign.account, folder=foreign, imap_uid=1)

        hidden = self.client.get(URL, {"folder": str(foreign.uuid)})
        unknown = self.client.get(URL, {"folder": str(uuid.uuid4())})

        self.assertEqual(hidden.data, [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertEqual(self.subjects(folder_name="Secret"), [])

    def test_folder_type_lists_the_folders_of_that_type_in_every_account(self):
        work = _account(self.user, "bob@work.com")
        self.message("work inbox", _folder(work, "INBOX", "inbox"))
        self.message("work sent", _folder(work, "Sent", "sent"))

        self.assertEqual(
            self.subjects(folder_type="inbox"), ["in the inbox", "work inbox"]
        )
        self.assertEqual(self.subjects(folder_type="sent"), ["work sent"])


class FolderFilterCostTests(MessageListTestCase):
    """A folder narrows the list on the message's own column.

    The `(folder, deleted_at, -date)` index serves the page only when the
    folders are a list of ids. A condition on the joined folder table, such
    as `folder__alias_of__in` OR-ed with it, cannot use it: the database
    then reads every live message of the caller's accounts and sorts them
    all to keep a page of a three-message folder.
    """

    def setUp(self):
        super().setUp()
        self.projects = _folder(self.account, "Projects")
        self.alias = _folder(self.account, "Projets", alias_of=self.projects)
        self.message("in projects", self.projects)
        self.message("in the alias", self.alias)

    def where_of_the_page(self, **query):
        with CaptureQueriesContext(connection) as captured:
            resp = self.client.get(URL, query)
        self.assertEqual(resp.status_code, 200, resp.content)
        [page] = [
            q["sql"]
            for q in captured
            if 'FROM "mail_mailmessage"' in q["sql"] and "LIMIT" in q["sql"]
        ]
        return page.partition(" WHERE ")[2]

    def test_the_folder_table_narrows_a_filter_on_its_own_columns(self):
        # Without this, a capture that no longer finds the join would pass
        # every test below.
        self.assertIn('"mail_mailfolder"', self.where_of_the_page(folder_type="inbox"))

    def test_a_folder_named_by_uuid(self):
        for named in (self.projects, self.alias):
            with self.subTest(folder=named.name):
                self.assertNotIn(
                    '"mail_mailfolder"',
                    self.where_of_the_page(folder=str(named.uuid)),
                )

    def test_a_folder_named_by_name(self):
        for named in ("Projects", "Projets"):
            with self.subTest(folder_name=named):
                self.assertNotIn(
                    '"mail_mailfolder"', self.where_of_the_page(folder_name=named)
                )


class FlagAndDateFilterTests(MessageListTestCase):
    def test_read(self):
        self.message("read", is_read=True)
        self.message("unread")

        self.assertEqual(self.subjects(read="true"), ["read"])
        self.assertEqual(self.subjects(read="false"), ["unread"])

    def test_starred(self):
        self.message("starred", is_starred=True)
        self.message("plain")

        self.assertEqual(self.subjects(starred="true"), ["starred"])
        self.assertEqual(self.subjects(starred="false"), ["plain"])

    def test_has_attachments(self):
        self.message("with a file", has_attachments=True)
        self.message("bare")

        self.assertEqual(self.subjects(has_attachments="true"), ["with a file"])
        self.assertEqual(self.subjects(has_attachments="false"), ["bare"])

    def test_distinct_filters_narrow_each_other(self):
        self.message("starred and unread", is_starred=True)
        self.message("starred and read", is_starred=True, is_read=True)
        self.message("unread")

        self.assertEqual(
            self.subjects(starred="true", read="false"), ["starred and unread"]
        )

    def test_date_bounds_are_inclusive(self):
        self.message("the 9th", date=datetime(2026, 3, 9, 12, tzinfo=UTC))
        self.message("the 10th", date=datetime(2026, 3, 10, 12, tzinfo=UTC))
        self.message("the 11th", date=datetime(2026, 3, 11, 12, tzinfo=UTC))

        self.assertEqual(
            self.subjects(date_after="2026-03-10"), ["the 11th", "the 10th"]
        )
        self.assertEqual(
            self.subjects(date_before="2026-03-10"), ["the 10th", "the 9th"]
        )
        self.assertEqual(
            self.subjects(date_after="2026-03-10", date_before="2026-03-10"),
            ["the 10th"],
        )

    def test_a_day_is_the_callers_east_of_utc(self):
        # force_authenticate leaves the request in UTC: the zone is the
        # caller's setting, not the active one.
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        # 01:00 on the 10th in Tokyo, still the 9th in UTC.
        self.message("early on the 10th", date=datetime(2026, 3, 9, 16, tzinfo=UTC))
        # 00:30 on the 11th in Tokyo, still the 10th in UTC.
        self.message(
            "early on the 11th", date=datetime(2026, 3, 10, 15, 30, tzinfo=UTC)
        )

        self.assertEqual(
            self.subjects(date_after="2026-03-10", date_before="2026-03-10"),
            ["early on the 10th"],
        )
        self.assertEqual(self.subjects(date_after="2026-03-11"), ["early on the 11th"])

    def test_a_day_is_the_callers_west_of_utc(self):
        set_setting(self.user, "core", "timezone", "America/Los_Angeles")
        # 22:00 on the 9th in Los Angeles, already the 10th in UTC.
        self.message("late on the 9th", date=datetime(2026, 3, 10, 5, tzinfo=UTC))
        # 23:00 on the 10th in Los Angeles, already the 11th in UTC.
        self.message("late on the 10th", date=datetime(2026, 3, 11, 6, tzinfo=UTC))

        self.assertEqual(
            self.subjects(date_after="2026-03-10", date_before="2026-03-10"),
            ["late on the 10th"],
        )
        self.assertEqual(self.subjects(date_before="2026-03-09"), ["late on the 9th"])

    def test_malformed_date_400_under_its_parameter(self):
        for parameter in ("date_after", "date_before"):
            resp = self.client.get(URL, {parameter: "yesterday"})
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(list(resp.data), [parameter])


class SearchAndOrderingTests(MessageListTestCase):
    def test_q_searches_the_text_of_the_messages(self):
        self.message("Quarterly invoice")
        self.message("Lunch", body_text="see the invoice attached")
        self.message("Holidays")

        self.assertEqual(
            set(self.subjects(q="invoice")), {"Quarterly invoice", "Lunch"}
        )

    def test_q_combines_with_the_other_filters(self):
        self.message("invoice one", is_read=True)
        self.message("invoice two")

        self.assertEqual(self.subjects(q="invoice", read="false"), ["invoice two"])

    def test_a_blank_q_filters_nothing(self):
        self.message("one")
        self.assertEqual(self.subjects(q="  "), ["one"])

    def test_the_most_recent_comes_first(self):
        self.message("old", date=NOON - timedelta(days=2))
        self.message("new", date=NOON)
        self.message("middle", date=NOON - timedelta(days=1))

        self.assertEqual(self.subjects(), ["new", "middle", "old"])
        self.assertEqual(self.subjects(ordering="-date"), ["new", "middle", "old"])
        self.assertEqual(self.subjects(ordering="date"), ["old", "middle", "new"])

    def test_unknown_ordering_400(self):
        resp = self.client.get(URL, {"ordering": "subject"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("ordering", resp.data)

    def test_an_unknown_parameter_is_ignored(self):
        self.message("one")
        self.assertEqual(self.subjects(inbox="all", page="3"), ["one"])


class PagingTests(MessageListTestCase):
    def setUp(self):
        super().setUp()
        # All on the same instant: the tie-break alone orders them.
        for index in range(7):
            self.message(f"m{index}", date=NOON)

    def test_a_page_says_whether_another_follows(self):
        first = self.client.get(URL, {"limit": 3})
        last = self.client.get(URL, {"limit": 3, "offset": 6})

        self.assertEqual(len(first.data), 3)
        self.assertEqual(first["X-Has-More"], "true")
        self.assertEqual(len(last.data), 1)
        self.assertEqual(last["X-Has-More"], "false")

    def test_the_pages_hold_every_message_once(self):
        seen = []
        for offset in (0, 3, 6):
            page = self.client.get(URL, {"limit": 3, "offset": offset})
            seen += [row["subject"] for row in page.data]

        self.assertEqual(sorted(seen), [f"m{index}" for index in range(7)])

    def test_past_the_end_is_an_empty_array(self):
        resp = self.client.get(URL, {"offset": 50})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])
        self.assertEqual(resp["X-Has-More"], "false")

    def test_the_total_is_counted_only_when_asked(self):
        plain = self.client.get(URL, {"limit": 3})
        counted = self.client.get(URL, {"limit": 3, "count": "true"})

        self.assertNotIn("X-Total-Count", plain)
        self.assertEqual(counted["X-Total-Count"], "7")

    def test_the_total_follows_the_filters(self):
        MailMessage.objects.filter(subject__in=["m0", "m1"]).update(is_starred=True)
        resp = self.client.get(URL, {"starred": "true", "count": "true"})
        self.assertEqual(resp["X-Total-Count"], "2")

    def test_fifty_rows_by_default(self):
        MailMessage.objects.bulk_create(
            MailMessage(
                account=self.account, folder=self.inbox, imap_uid=100 + uid, date=NOON
            )
            for uid in range(50)
        )
        resp = self.client.get(URL)
        self.assertEqual(len(resp.data), 50)
        self.assertEqual(resp["X-Has-More"], "true")


class MessageShapeTests(MessageListTestCase):
    """One shape for a message, in the list and alone, without its body."""

    FIELDS = {
        "uuid",
        "account",
        "folder",
        "message_id",
        "subject",
        "from_address",
        "to_addresses",
        "cc_addresses",
        "bcc_addresses",
        "reply_to_addresses",
        "date",
        "snippet",
        "is_read",
        "is_starred",
        "is_answered",
        "is_draft",
        "has_attachments",
        "has_calendar_event",
        "is_sender_trusted",
        "ai_summary",
        "ai_summary_html",
        "labels",
        "attachments",
        "extractions",
        "created_at",
    }

    def setUp(self):
        super().setUp()
        self.msg = self.message(
            "Report",
            message_id="<report@example.com>",
            from_name="Alice",
            from_email="alice@sender.example",
            to_addresses=[{"name": "Me", "email": "me@example.com"}],
            cc_addresses=[{"name": "", "email": "cc@example.com"}],
            snippet="Please find",
            body_text="Please find the report attached.",
            body_html="<p>Please find the report attached.</p>",
            has_attachments=True,
            ai_summary="A **report**.",
        )
        self.label = MailLabel.objects.create(
            owner=self.account.owner, name="Work", color="blue"
        )
        MailMessageLabel.objects.create(message=self.msg, label=self.label)
        self.attachment = MailAttachment.objects.create(
            message=self.msg,
            filename="report.pdf",
            content_type="application/pdf",
            size=3,
            content=ContentFile(b"pdf", name="report.pdf"),
        )

    def _alone(self):
        resp = self.client.get(f"{URL}/{self.msg.uuid}")
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def test_the_list_row_is_the_message_read_alone(self):
        (row,) = self.client.get(URL).json()
        self.assertEqual(row, self._alone())

    def test_a_message_carries_these_fields_and_no_body(self):
        data = self._alone()
        self.assertEqual(set(data), self.FIELDS)
        self.assertNotIn("Please find the report attached", str(data))

    def test_relations_are_small_objects(self):
        data = self._alone()
        self.assertEqual(
            data["account"],
            {
                "uuid": str(self.account.uuid),
                "email": "alice@example.com",
                "display_name": "",
            },
        )
        self.assertEqual(
            data["folder"],
            {
                "uuid": str(self.inbox.uuid),
                "name": "INBOX",
                "display_name": "INBOX",
                "type": "inbox",
            },
        )
        self.assertEqual(
            data["labels"],
            [{"uuid": str(self.label.uuid), "name": "Work", "color": "blue"}],
        )

    def test_addresses_and_instants(self):
        data = self._alone()
        self.assertEqual(
            data["from_address"], {"name": "Alice", "email": "alice@sender.example"}
        )
        self.assertEqual(
            data["to_addresses"], [{"name": "Me", "email": "me@example.com"}]
        )
        self.assertEqual(data["bcc_addresses"], [])
        self.assertTrue(data["date"].endswith("Z"))
        self.assertTrue(data["created_at"].endswith("Z"))

    def test_an_attachment_points_at_its_bytes(self):
        (attachment,) = self._alone()["attachments"]
        base = f"/api/v1/mail/attachments/{self.attachment.uuid}"
        self.assertEqual(
            attachment,
            {
                "uuid": str(self.attachment.uuid),
                "filename": "report.pdf",
                "content_type": "application/pdf",
                "size": 3,
                "content_id": "",
                "is_inline": False,
                "content_url": f"{base}/content",
                "download_url": f"{base}/download",
            },
        )

    def test_the_summary_is_rendered(self):
        data = self._alone()
        self.assertEqual(data["ai_summary"], "A **report**.")
        self.assertIn("<strong>report</strong>", data["ai_summary_html"])

    def test_a_message_without_a_summary_has_none_rendered(self):
        bare = self.message("Bare")
        data = self.client.get(f"{URL}/{bare.uuid}").json()
        self.assertEqual(data["ai_summary"], "")
        self.assertIsNone(data["ai_summary_html"])

    def test_is_sender_trusted_follows_the_callers_trusted_senders(self):
        self.assertIs(self._alone()["is_sender_trusted"], False)
        MailTrustedSender.objects.create(owner=self.user, email="alice@sender.example")
        self.assertIs(self._alone()["is_sender_trusted"], True)

    def test_the_labels_come_in_their_order(self):
        first = MailLabel.objects.create(
            owner=self.account.owner, name="Zed", position=0
        )
        MailLabel.objects.filter(pk=self.label.pk).update(position=5)
        MailMessageLabel.objects.create(message=self.msg, label=first)

        self.assertEqual(
            [label["name"] for label in self._alone()["labels"]], ["Zed", "Work"]
        )

    def test_other_users_message_reads_like_an_unknown_one(self):
        other = User.objects.create_user(username="stranger", password="pass")
        foreign_account = _account(other, "eve@example.com")
        foreign = MailMessage.objects.create(
            account=foreign_account,
            folder=_folder(foreign_account, "INBOX", "inbox"),
            imap_uid=1,
        )

        for suffix in ("", "/body", "/headers", "/download", "/compose?mode=reply"):
            hidden = self.client.get(f"{URL}/{foreign.uuid}{suffix}")
            unknown = self.client.get(f"{URL}/{uuid.uuid4()}{suffix}")
            self.assertEqual(hidden.status_code, 404, suffix)
            self.assertEqual(
                (hidden.status_code, hidden.content),
                (unknown.status_code, unknown.content),
                suffix,
            )

    def test_the_list_costs_the_same_whatever_its_messages_hold(self):
        def queries():
            with CaptureQueriesContext(connection) as captured:
                resp = self.client.get(URL)
            self.assertEqual(resp.status_code, 200)
            return len(captured)

        queries()
        one = queries()
        work = _account(self.user, "bob@work.com")
        work_inbox = _folder(work, "INBOX", "inbox")
        for index in range(4):
            other = self.message(
                f"more {index}",
                work_inbox if index % 2 else self.inbox,
                from_email=f"sender{index}@example.com",
                has_attachments=True,
            )
            label = MailLabel.objects.create(
                owner=other.account.owner, name=f"L{index}"
            )
            MailMessageLabel.objects.create(message=other, label=label)
            MailAttachment.objects.create(message=other, filename=f"{index}.pdf")
        self.assertEqual(queries(), one)


class MessageExtractionsTests(MessageListTestCase):
    """What was extracted from a message rides on it, in the list too."""

    def setUp(self):
        super().setUp()
        self.calendar = Calendar.objects.create(
            owner=self.user, name="Personal", color="primary"
        )

    def _with_event(self, subject, **extraction):
        message = self.message(subject)
        event = Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title=f"Event of {subject}",
            start=NOON,
        )
        MailExtraction.objects.create(
            mail_message=message,
            kind=MailExtraction.Kind.EVENT,
            target_content_type=ContentType.objects.get_for_model(Event),
            target_object_id=event.uuid,
            **extraction,
        )
        return message, event

    def test_a_row_carries_its_detected_extractions(self):
        _message, event = self._with_event("Invitation")

        (row,) = self.client.get(URL).json()

        (extraction,) = row["extractions"]
        self.assertEqual(extraction["kind"], "event")
        self.assertEqual(extraction["target"]["uuid"], str(event.uuid))
        self.assertEqual(extraction["target"]["title"], "Event of Invitation")

    def test_a_dismissed_extraction_is_left_out(self):
        self._with_event("Invitation", status=MailExtraction.Status.DISMISSED)

        (row,) = self.client.get(URL).json()

        self.assertEqual(row["extractions"], [])

    def test_extractions_cost_the_same_whatever_their_number(self):
        def queries():
            with CaptureQueriesContext(connection) as captured:
                resp = self.client.get(URL)
            self.assertEqual(resp.status_code, 200)
            return len(captured)

        self._with_event("first")
        queries()
        one = queries()
        for index in range(4):
            self._with_event(f"more {index}")

        self.assertEqual(queries(), one)


class MessageBodyTests(MessageListTestCase):
    def _body(self, message):
        resp = self.client.get(f"{URL}/{message.uuid}/body")
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp

    def test_answers_the_text_and_the_cleaned_html(self):
        message = self.message(
            "Hello",
            body_text="Hello there",
            body_html="<p>Hello <b>there</b></p><script>alert(1)</script>",
        )

        resp = self._body(message)

        self.assertEqual(
            resp.json(),
            {
                "text": "Hello there",
                "html": "<p>Hello <b>there</b></p>",
                "has_remote_images": False,
                "embedded_attachments": [],
            },
        )
        self.assertEqual(resp["Cache-Control"], "private, no-store")

    def test_a_message_without_a_body(self):
        resp = self._body(self.message("Empty"))
        self.assertEqual(
            resp.json(),
            {
                "text": "",
                "html": "",
                "has_remote_images": False,
                "embedded_attachments": [],
            },
        )

    def test_remote_images_are_reported(self):
        message = self.message(
            "Newsletter", body_html='<img src="https://tracker.example/p.gif">'
        )
        self.assertIs(self._body(message).json()["has_remote_images"], True)

    def test_the_pictures_the_body_embeds_are_named(self):
        message = self.message("Logo", body_html='<img src="cid:logo@example.com">')
        logo = MailAttachment.objects.create(
            message=message,
            filename="logo.png",
            content_type="image/png",
            size=3,
            content=ContentFile(b"png", name="logo.png"),
            content_id="logo@example.com",
            is_inline=True,
        )

        body = self._body(message).json()

        self.assertEqual(body["embedded_attachments"], [str(logo.uuid)])
        self.assertIn(f"/api/v1/mail/attachments/{logo.uuid}/content", body["html"])

    def test_reading_the_body_does_not_mark_the_message_read(self):
        message = self.message("Unread", body_text="x")
        self._body(message)
        message.refresh_from_db()
        self.assertFalse(message.is_read)

    def test_unauthenticated_rejected(self):
        message = self.message("Private", body_text="secret")
        self.client.force_authenticate(user=None)
        resp = self.client.get(f"{URL}/{message.uuid}/body")
        self.assertIn(resp.status_code, (401, 403))
