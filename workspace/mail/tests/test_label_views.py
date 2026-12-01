import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailLabel,
    MailMessage,
    MailMessageLabel,
)
from workspace.mail.serializers import MailLabelSerializer
from workspace.mail.signals import DEFAULT_LABELS

User = get_user_model()


class MailLabelCRUDTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="lblcrud", password="pass123")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="lbl@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="lbl@test.com",
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_list_labels(self):
        resp = self.client.get(f"/api/v1/mail/labels?account={self.account.uuid}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data), len(DEFAULT_LABELS))
        self.assertEqual(resp.data[0]["name"], "Urgent")

    def _second_account(self):
        return MailAccount.objects.create(
            owner=self.user,
            email="second@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="second@test.com",
        )

    def test_list_without_a_filter_spans_the_callers_accounts(self):
        self._second_account()
        resp = self.client.get("/api/v1/mail/labels")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data), 2 * len(DEFAULT_LABELS))
        self.assertEqual(
            {label["account"]["email"] for label in resp.data},
            {"lbl@test.com", "second@test.com"},
        )
        self.assertNotIn("X-Has-More", resp)

    def test_filter_by_account_email(self):
        self._second_account()
        resp = self.client.get("/api/v1/mail/labels?account_email=SECOND@test.com")
        self.assertEqual(len(resp.data), len(DEFAULT_LABELS))
        self.assertEqual(
            {label["account"]["email"] for label in resp.data}, {"second@test.com"}
        )

    def test_other_users_account_lists_like_an_unknown_one(self):
        user2 = User.objects.create_user(username="other", password="pass")
        acc2 = MailAccount.objects.create(
            owner=user2,
            email="other@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="other@test.com",
        )
        hidden = self.client.get(f"/api/v1/mail/labels?account={acc2.uuid}")
        unknown = self.client.get(f"/api/v1/mail/labels?account={uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.data, [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )

    def test_list_malformed_account_returns_400(self):
        """Non-UUID account param must not crash with ValidationError -> 500."""
        resp = self.client.get("/api/v1/mail/labels?account=not-a-uuid")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("account", resp.data)

    def test_create_label(self):
        resp = self.client.post(
            "/api/v1/mail/labels",
            {
                "account": str(self.account.uuid),
                "name": "Custom",
                "color": "accent",
            },
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["name"], "Custom")
        self.assertEqual(
            resp.data["account"],
            {
                "uuid": str(self.account.uuid),
                "email": "lbl@test.com",
                "display_name": "",
            },
        )
        self.assertTrue(
            MailLabel.objects.filter(account=self.account, name="Custom").exists()
        )

    def test_create_notifying_label_persists_it(self):
        resp = self.client.post(
            "/api/v1/mail/labels",
            {
                "account": str(self.account.uuid),
                "name": "Critical",
                "is_notifying": True,
            },
        )
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(resp.data["is_notifying"])
        self.assertTrue(
            MailLabel.objects.get(account=self.account, name="Critical").notify_on_apply
        )

    def test_create_duplicate_name_is_refused_on_name(self):
        resp = self.client.post(
            "/api/v1/mail/labels",
            {
                "account": str(self.account.uuid),
                "name": "Urgent",
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.data,
            {"name": ["A label with this name already exists for this account."]},
        )

    def test_rename_to_a_taken_name_is_refused_on_name(self):
        label = MailLabel.objects.create(account=self.account, name="Mine")
        resp = self.client.patch(
            f"/api/v1/mail/labels/{label.uuid}", {"name": "Urgent"}, format="json"
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("name", resp.data)
        label.refresh_from_db()
        self.assertEqual(label.name, "Mine")

    def _taken_meanwhile(self, name):
        """Another request creates *name* once this one checked it was free."""
        real_validate = MailLabelSerializer.validate

        def validate(serializer, attrs):
            attrs = real_validate(serializer, attrs)
            MailLabel.objects.create(account=self.account, name=name)
            return attrs

        return patch.object(MailLabelSerializer, "validate", validate)

    def test_a_name_taken_while_creating_is_refused_on_name(self):
        with self._taken_meanwhile("Travel"):
            resp = self.client.post(
                "/api/v1/mail/labels",
                {"account": str(self.account.uuid), "name": "Travel"},
            )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.data,
            {"name": ["A label with this name already exists for this account."]},
        )

    def test_a_name_taken_while_renaming_is_refused_on_name(self):
        label = MailLabel.objects.create(account=self.account, name="Mine")
        with self._taken_meanwhile("Travel"):
            resp = self.client.patch(
                f"/api/v1/mail/labels/{label.uuid}", {"name": "Travel"}, format="json"
            )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("name", resp.data)
        label.refresh_from_db()
        self.assertEqual(label.name, "Mine")

    def test_rename_to_its_own_name_is_accepted(self):
        label = MailLabel.objects.create(account=self.account, name="Mine")
        resp = self.client.patch(
            f"/api/v1/mail/labels/{label.uuid}", {"name": "Mine"}, format="json"
        )
        self.assertEqual(resp.status_code, 200)

    def test_same_name_on_another_account_is_accepted(self):
        second = self._second_account()
        MailLabel.objects.create(account=second, name="Shared name")
        resp = self.client.post(
            "/api/v1/mail/labels",
            {"account": str(self.account.uuid), "name": "Shared name"},
        )
        self.assertEqual(resp.status_code, 201)

    def test_create_in_other_users_account_answers_like_an_unknown_one(self):
        user2 = User.objects.create_user(username="other-create", password="pass")
        acc2 = MailAccount.objects.create(
            owner=user2,
            email="oc@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="oc@test.com",
        )
        absent = uuid.uuid4()

        def create(account):
            return self.client.post(
                "/api/v1/mail/labels", {"account": str(account), "name": "Leak"}
            )

        hidden = create(acc2.uuid)
        unknown = create(absent)

        self.assertEqual(hidden.status_code, 400)
        self.assertIn("account", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(str(absent).encode(), str(acc2.uuid).encode()),
            ),
        )
        self.assertFalse(MailLabel.objects.filter(name="Leak").exists())

    def test_the_account_of_a_label_cannot_be_changed(self):
        second = self._second_account()
        label = MailLabel.objects.create(account=self.account, name="Mine")
        resp = self.client.patch(
            f"/api/v1/mail/labels/{label.uuid}",
            {"account": str(second.uuid)},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("account", resp.data)
        label.refresh_from_db()
        self.assertEqual(label.account_id, self.account.pk)

    def test_get_label(self):
        label = self.account.labels.get(name="Urgent")
        resp = self.client.get(f"/api/v1/mail/labels/{label.uuid}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            set(resp.data),
            {
                "uuid",
                "account",
                "name",
                "description",
                "color",
                "icon",
                "position",
                "is_notifying",
                "unread_count",
            },
        )

    def test_update_label(self):
        label = self.account.labels.first()
        resp = self.client.patch(
            f"/api/v1/mail/labels/{label.uuid}",
            {"color": "primary", "icon": "star"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        label.refresh_from_db()
        self.assertEqual(label.color, "primary")
        self.assertEqual(label.icon, "star")

    def test_delete_label(self):
        label = self.account.labels.first()
        resp = self.client.delete(f"/api/v1/mail/labels/{label.uuid}")
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(MailLabel.objects.filter(pk=label.pk).exists())

    def test_delete_other_user_label(self):
        user2 = User.objects.create_user(username="other2", password="pass")
        acc2 = MailAccount.objects.create(
            owner=user2,
            email="other2@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="other2@test.com",
        )
        label2 = acc2.labels.first()
        hidden = self.client.delete(f"/api/v1/mail/labels/{label2.uuid}")
        unknown = self.client.delete(f"/api/v1/mail/labels/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertTrue(MailLabel.objects.filter(pk=label2.pk).exists())

    def test_unauthenticated(self):
        self.client.logout()
        resp = self.client.get(f"/api/v1/mail/labels?account={self.account.uuid}")
        self.assertIn(resp.status_code, [401, 403])

    def test_patch_sets_is_notifying(self):
        label = MailLabel.objects.create(account=self.account, name="Deadline")
        resp = self.client.patch(
            f"/api/v1/mail/labels/{label.uuid}",
            {"is_notifying": True},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIs(resp.data["is_notifying"], True)
        label.refresh_from_db()
        self.assertTrue(label.notify_on_apply)

    def test_list_exposes_is_notifying(self):
        MailLabel.objects.create(account=self.account, name="Deadline")
        resp = self.client.get(f"/api/v1/mail/labels?account={self.account.uuid}")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("is_notifying", resp.json()[0])
        self.assertFalse(resp.json()[0]["is_notifying"])

    def test_create_label_with_description_persists_it(self):
        resp = self.client.post(
            "/api/v1/mail/labels",
            {
                "account": str(self.account.uuid),
                "name": "Suivi",
                "description": "Client follow-ups I still owe an answer",
            },
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(
            resp.data["description"], "Client follow-ups I still owe an answer"
        )
        self.assertEqual(
            MailLabel.objects.get(account=self.account, name="Suivi").description,
            "Client follow-ups I still owe an answer",
        )

    def test_patch_sets_description(self):
        label = MailLabel.objects.create(account=self.account, name="Perso")
        resp = self.client.patch(
            f"/api/v1/mail/labels/{label.uuid}",
            {"description": "Anything from friends and family"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        label.refresh_from_db()
        self.assertEqual(label.description, "Anything from friends and family")

    def test_patch_can_clear_the_description(self):
        label = MailLabel.objects.create(
            account=self.account, name="Perso", description="Friends and family"
        )
        resp = self.client.patch(
            f"/api/v1/mail/labels/{label.uuid}",
            {"description": ""},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        label.refresh_from_db()
        self.assertEqual(label.description, "")

    def test_description_longer_than_the_field_is_rejected(self):
        resp = self.client.post(
            "/api/v1/mail/labels",
            {
                "account": str(self.account.uuid),
                "name": "TooLong",
                "description": "x" * 201,
            },
        )
        self.assertEqual(resp.status_code, 400)

    def test_list_exposes_description(self):
        resp = self.client.get(f"/api/v1/mail/labels?account={self.account.uuid}")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("description", resp.json()[0])


class MessageLabelFilterTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="filteruser", password="pass123")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="filter@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="filter@test.com",
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.folder2 = MailFolder.objects.create(
            account=self.account,
            name="Archive",
            display_name="Archive",
            folder_type="archive",
        )
        self.msg1 = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            subject="Urgent mail",
        )
        self.msg2 = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=2,
            subject="Normal mail",
        )
        self.msg3 = MailMessage.objects.create(
            account=self.account,
            folder=self.folder2,
            imap_uid=1,
            subject="Archived urgent",
        )
        self.label_urgent = self.account.labels.get(name="Urgent")
        MailMessageLabel.objects.create(message=self.msg1, label=self.label_urgent)
        MailMessageLabel.objects.create(message=self.msg3, label=self.label_urgent)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_filter_by_label_cross_folder(self):
        resp = self.client.get(f"/api/v1/mail/messages?label={self.label_urgent.uuid}")
        self.assertEqual(resp.status_code, 200)
        uuids = {m["uuid"] for m in resp.data}
        self.assertEqual(uuids, {str(self.msg1.uuid), str(self.msg3.uuid)})

    def test_filter_by_label_and_folder(self):
        resp = self.client.get(
            f"/api/v1/mail/messages?folder={self.folder.uuid}&label={self.label_urgent.uuid}"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([m["uuid"] for m in resp.data], [str(self.msg1.uuid)])

    def test_several_labels_list_a_message_holding_two_of_them_once(self):
        label_fyi = self.account.labels.get(name="FYI")
        MailMessageLabel.objects.create(message=self.msg1, label=label_fyi)
        MailMessageLabel.objects.create(message=self.msg2, label=label_fyi)

        resp = self.client.get(
            f"/api/v1/mail/messages?label={self.label_urgent.uuid},{label_fyi.uuid}"
        )

        self.assertEqual(resp.status_code, 200)
        uuids = [m["uuid"] for m in resp.data]
        self.assertEqual(len(uuids), 3)
        self.assertEqual(
            set(uuids), {str(self.msg1.uuid), str(self.msg2.uuid), str(self.msg3.uuid)}
        )

    def test_filter_by_label_name_ignores_case(self):
        resp = self.client.get("/api/v1/mail/messages?label_name=URGENT")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            {m["uuid"] for m in resp.data}, {str(self.msg1.uuid), str(self.msg3.uuid)}
        )

    def test_label_name_naming_nothing_lists_nothing(self):
        resp = self.client.get("/api/v1/mail/messages?label_name=Urg")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])

    def test_malformed_label_returns_400(self):
        resp = self.client.get("/api/v1/mail/messages?label=not-a-uuid")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("label", resp.data)

    def test_message_includes_labels_field(self):
        resp = self.client.get(f"/api/v1/mail/messages?folder={self.folder.uuid}")
        self.assertEqual(resp.status_code, 200)
        msg_data = next(m for m in resp.data if m["uuid"] == str(self.msg1.uuid))
        self.assertEqual(
            msg_data["labels"],
            [{"uuid": str(self.label_urgent.uuid), "name": "Urgent", "color": "error"}],
        )

    def test_other_users_label_lists_like_an_unknown_one(self):
        user2 = User.objects.create_user(username="other3", password="pass")
        acc2 = MailAccount.objects.create(
            owner=user2,
            email="o3@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="o3@test.com",
        )
        label2 = acc2.labels.first()
        hidden = self.client.get(f"/api/v1/mail/messages?label={label2.uuid}")
        unknown = self.client.get(f"/api/v1/mail/messages?label={uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.data, [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )

    def test_other_users_label_name_lists_nothing(self):
        user2 = User.objects.create_user(username="other-name", password="pass")
        acc2 = MailAccount.objects.create(
            owner=user2,
            email="on@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="on@test.com",
        )
        MailLabel.objects.create(account=acc2, name="Theirs only")
        resp = self.client.get("/api/v1/mail/messages?label_name=Theirs only")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])


class MessageLabelAssignTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="assignuser", password="pass123")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="assign@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="assign@test.com",
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.msg = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            subject="Test",
        )
        self.label_urgent = self.account.labels.get(name="Urgent")
        self.label_fyi = self.account.labels.get(name="FYI")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _url(self, message, label):
        return f"/api/v1/mail/messages/{message.uuid}/labels/{label.uuid}"

    def test_put_attaches_the_label(self):
        resp = self.client.put(self._url(self.msg, self.label_urgent))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        self.client.put(self._url(self.msg, self.label_fyi))
        self.assertEqual(self.msg.message_labels.count(), 2)

    def test_put_is_idempotent(self):
        MailMessageLabel.objects.create(message=self.msg, label=self.label_urgent)
        resp = self.client.put(self._url(self.msg, self.label_urgent))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self.msg.message_labels.count(), 1)

    def test_delete_takes_the_label_off(self):
        MailMessageLabel.objects.create(message=self.msg, label=self.label_urgent)
        MailMessageLabel.objects.create(message=self.msg, label=self.label_fyi)
        resp = self.client.delete(self._url(self.msg, self.label_urgent))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self.msg.message_labels.count(), 1)
        self.assertEqual(self.msg.message_labels.first().label, self.label_fyi)

    def test_delete_is_idempotent(self):
        resp = self.client.delete(self._url(self.msg, self.label_urgent))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self.msg.message_labels.count(), 0)

    def test_the_link_moves_the_unread_counter_of_the_label(self):
        self.client.put(self._url(self.msg, self.label_urgent))
        self.label_urgent.refresh_from_db()
        self.assertEqual(self.label_urgent.unread_count, 1)

        self.client.delete(self._url(self.msg, self.label_urgent))
        self.label_urgent.refresh_from_db()
        self.assertEqual(self.label_urgent.unread_count, 0)

    def _foreign(self, username):
        user2 = User.objects.create_user(username=username, password="pass")
        acc2 = MailAccount.objects.create(
            owner=user2,
            email=f"{username}@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username=f"{username}@test.com",
        )
        folder2 = MailFolder.objects.create(
            account=acc2,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        msg2 = MailMessage.objects.create(
            account=acc2,
            folder=folder2,
            imap_uid=1,
            subject="Foreign",
        )
        return acc2, msg2

    def _assert_like_unknown(self, hidden_url, unknown_url):
        for method in (self.client.put, self.client.delete):
            hidden = method(hidden_url)
            unknown = method(unknown_url)
            self.assertEqual(hidden.status_code, 404)
            self.assertEqual(
                (hidden.status_code, hidden.content),
                (unknown.status_code, unknown.content),
            )

    def test_other_users_label_answers_like_an_unknown_one(self):
        acc2, _msg2 = self._foreign("other4")
        foreign_label = acc2.labels.first()

        self._assert_like_unknown(
            self._url(self.msg, foreign_label),
            f"/api/v1/mail/messages/{self.msg.uuid}/labels/{uuid.uuid4()}",
        )
        self.assertEqual(self.msg.message_labels.count(), 0)

    def test_label_of_another_own_account_answers_like_an_unknown_one(self):
        second = MailAccount.objects.create(
            owner=self.user,
            email="second@test.com",
            imap_host="imap.test.com",
            smtp_host="smtp.test.com",
            username="second@test.com",
        )
        elsewhere = second.labels.first()

        self._assert_like_unknown(
            self._url(self.msg, elsewhere),
            f"/api/v1/mail/messages/{self.msg.uuid}/labels/{uuid.uuid4()}",
        )
        self.assertEqual(self.msg.message_labels.count(), 0)

    def test_other_users_message_answers_like_an_unknown_one(self):
        _acc2, msg2 = self._foreign("other5")

        self._assert_like_unknown(
            self._url(msg2, self.label_urgent),
            f"/api/v1/mail/messages/{uuid.uuid4()}/labels/{self.label_urgent.uuid}",
        )
        self.assertEqual(msg2.message_labels.count(), 0)
