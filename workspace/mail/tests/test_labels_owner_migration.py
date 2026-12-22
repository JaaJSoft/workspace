"""The migration that gives labels to their owner merges a person's namesakes.

Run through the migration executor on the real schema: the labels move from
the account to the person, so what is worth pinning is that no message loses
a label, the rules follow the label that stayed, and two people keep their
own labels apart.
"""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("mail", "0046_drafts")]
AFTER = [("mail", "0047_labels_belong_to_owner")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    executor.loader.build_graph()
    return executor.loader.project_state(targets).apps


def _latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


class LabelsBelongToOwnerMigrationTests(TransactionTestCase):
    def setUp(self):
        old = _migrate(BEFORE)
        self.User = old.get_model("auth", "User")
        self.Account = old.get_model("mail", "MailAccount")
        self.Folder = old.get_model("mail", "MailFolder")
        self.Message = old.get_model("mail", "MailMessage")
        self.Label = old.get_model("mail", "MailLabel")
        self.Link = old.get_model("mail", "MailMessageLabel")
        self.Rule = old.get_model("mail", "MailRule")

        self.alice = self.User.objects.create(username="alice")
        self.bob = self.User.objects.create(username="bob")
        self.work = self._account(self.alice, "alice@work.test")
        self.home = self._account(self.alice, "alice@home.test")
        self.bobs = self._account(self.bob, "bob@test.test")
        self._uid = 0

    def tearDown(self):
        _migrate(_latest())

    def _account(self, owner, email):
        account = self.Account.objects.create(
            owner=owner,
            email=email,
            imap_host="imap.test",
            smtp_host="smtp.test",
            username=email,
        )
        self.Folder.objects.create(
            account=account, name="INBOX", display_name="Inbox", folder_type="inbox"
        )
        return account

    def _message(self, account, *, is_read=False):
        self._uid += 1
        return self.Message.objects.create(
            account=account,
            folder=self.Folder.objects.get(account=account),
            imap_uid=self._uid,
            subject=f"Message {self._uid}",
            is_read=is_read,
        )

    def _label(self, account, name, **fields):
        return self.Label.objects.create(account=account, name=name, **fields)

    def _link(self, label, message):
        self.Link.objects.create(label=label, message=message)

    def _new(self):
        new = _migrate(AFTER)
        return new.get_model("mail", "MailLabel"), new.get_model("mail", "MailRule")

    def test_namesakes_of_one_person_become_one_label_holding_every_message(self):
        work_urgent = self._label(self.work, "Urgent")
        home_urgent = self._label(self.home, "Urgent")
        work_messages = [self._message(self.work) for _ in range(2)]
        home_message = self._message(self.home, is_read=True)
        for message in work_messages:
            self._link(work_urgent, message)
        self._link(home_urgent, home_message)

        Label, _ = self._new()

        urgent = Label.objects.get(owner_id=self.alice.pk, name="Urgent")
        self.assertEqual(urgent.pk, work_urgent.pk)
        self.assertEqual(
            set(urgent.label_links.values_list("message_id", flat=True)),
            {message.pk for message in [*work_messages, home_message]},
        )
        self.assertEqual(urgent.unread_count, 2)
        self.assertFalse(Label.objects.filter(pk=home_urgent.pk).exists())

    def test_the_label_holding_most_messages_stays_with_what_the_others_add(self):
        self._label(self.work, "Bills", color="info")
        home_bills = self._label(
            self.home,
            "bills",
            color="warning",
            description="Invoices and receipts",
            notify_on_apply=True,
        )
        self._link(home_bills, self._message(self.home))

        Label, _ = self._new()

        bills = Label.objects.get(owner_id=self.alice.pk)
        self.assertEqual(bills.pk, home_bills.pk)
        self.assertEqual(bills.color, "warning")
        self.assertEqual(bills.description, "Invoices and receipts")
        self.assertTrue(bills.notify_on_apply)

    def test_the_kept_label_keeps_its_description_and_takes_any_notification(self):
        work_fyi = self._label(self.work, "FYI", description="Mine")
        self._label(self.home, "FYI", description="Other", notify_on_apply=True)
        self._link(work_fyi, self._message(self.work))

        Label, _ = self._new()

        fyi = Label.objects.get(owner_id=self.alice.pk)
        self.assertEqual(fyi.description, "Mine")
        self.assertTrue(fyi.notify_on_apply)

    def test_a_message_holding_two_case_variants_keeps_one(self):
        upper = self._label(self.work, "Todo")
        lower = self._label(self.work, "todo")
        message = self._message(self.work)
        self._link(upper, message)
        self._link(lower, message)
        self._link(upper, self._message(self.work))

        Label, _ = self._new()

        todo = Label.objects.get(owner_id=self.alice.pk)
        self.assertEqual(todo.pk, upper.pk)
        self.assertEqual(todo.label_links.count(), 2)

    def test_a_rule_naming_a_label_that_went_names_the_one_that_stayed(self):
        work_news = self._label(self.work, "News")
        home_news = self._label(self.home, "News")
        self._link(work_news, self._message(self.work))
        rule = self.Rule.objects.create(
            account=self.home,
            name="Newsletters",
            actions=[
                {"type": "add_label", "label_id": str(home_news.pk)},
                {"type": "mark_read"},
            ],
        )

        _, Rule = self._new()

        self.assertEqual(
            Rule.objects.get(pk=rule.pk).actions,
            [
                {"type": "add_label", "label_id": str(work_news.pk)},
                {"type": "mark_read"},
            ],
        )

    def test_accent_and_case_variants_are_one_name(self):
        school = self._label(self.work, "École")
        self._link(school, self._message(self.work))
        self._label(self.home, "ecole")

        Label, _ = self._new()

        self.assertEqual(
            list(
                Label.objects.filter(owner_id=self.alice.pk).values_list(
                    "pk", flat=True
                )
            ),
            [school.pk],
        )

    def test_a_rule_naming_the_label_in_another_spelling_of_its_uuid_follows_it(self):
        work_news = self._label(self.work, "News")
        home_news = self._label(self.home, "News")
        self._link(work_news, self._message(self.work))
        rule = self.Rule.objects.create(
            account=self.home,
            name="Newsletters",
            actions=[
                {"type": "add_label", "label_id": str(home_news.pk).upper()},
                {"type": "remove_label", "label_id": home_news.pk.hex},
                {"type": "add_label", "label_id": "not-a-uuid"},
                "not-an-action",
            ],
        )

        _, Rule = self._new()

        self.assertEqual(
            Rule.objects.get(pk=rule.pk).actions,
            [
                {"type": "add_label", "label_id": str(work_news.pk)},
                {"type": "remove_label", "label_id": str(work_news.pk)},
                {"type": "add_label", "label_id": "not-a-uuid"},
                "not-an-action",
            ],
        )

    def test_two_people_keep_their_labels_apart(self):
        alices = self._label(self.work, "Urgent")
        bobs = self._label(self.bobs, "Urgent")

        Label, _ = self._new()

        self.assertEqual(Label.objects.get(pk=alices.pk).owner_id, self.alice.pk)
        self.assertEqual(Label.objects.get(pk=bobs.pk).owner_id, self.bob.pk)

    def test_positions_are_numbered_again_per_person(self):
        self._label(self.work, "B", position=4)
        self._label(self.home, "A", position=4)
        self._label(self.home, "C", position=1)

        Label, _ = self._new()

        self.assertEqual(
            list(
                Label.objects.filter(owner_id=self.alice.pk)
                .order_by("position")
                .values_list("name", "position")
            ),
            [("C", 0), ("A", 1), ("B", 2)],
        )

    def test_reversed_each_label_goes_back_to_its_owners_first_account(self):
        self._label(self.work, "Urgent")
        self._label(self.home, "Urgent")
        self._label(self.home, "Home")
        self._new()

        old = _migrate(BEFORE)

        Label = old.get_model("mail", "MailLabel")
        self.assertEqual(
            sorted(
                Label.objects.filter(account_id=self.work.pk).values_list(
                    "name", flat=True
                )
            ),
            ["Home", "Urgent"],
        )

    def test_reversed_a_person_without_an_account_loses_their_labels(self):
        self._label(self.work, "Urgent")
        self._label(self.bobs, "Urgent")
        self._new()
        # The new schema's model: the old one would take the labels along.
        new = MigrationExecutor(connection).loader.project_state(AFTER).apps
        new.get_model("mail", "MailAccount").objects.filter(pk=self.bobs.pk).delete()

        old = _migrate(BEFORE)

        self.assertEqual(
            list(old.get_model("mail", "MailLabel").objects.values_list("account_id")),
            [(self.work.pk,)],
        )
