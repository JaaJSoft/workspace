import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection
from django.test import TestCase
from imapclient.exceptions import IMAPClientError
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.services import folder_changes
from workspace.mail.services.folder_merge import merge_folder
from workspace.mail.tests.imap_fake import FakeImapClient, fake_imap

User = get_user_model()


class MailTestMixin:
    """Common setup for mail folder tests."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="mailuser",
            email="mail@test.com",
            password="pass123",
        )
        self.other_user = User.objects.create_user(
            username="other",
            email="other@test.com",
            password="pass123",
        )

        self.account = MailAccount.objects.create(
            owner=self.user,
            email="user@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="user@example.com",
        )
        self.account.set_password("secret")
        self.account.save()

        self.other_account = MailAccount.objects.create(
            owner=self.other_user,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )

        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.sent = MailFolder.objects.create(
            account=self.account,
            name="Sent",
            display_name="Sent",
            folder_type="sent",
        )
        self.custom = MailFolder.objects.create(
            account=self.account,
            name="MyFolder",
            display_name="MyFolder",
            folder_type="other",
        )
        self.other_folder = MailFolder.objects.create(
            account=self.other_account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )


# ---------- Model Tests ----------


class MailFolderModelTests(MailTestMixin, TestCase):
    """Tests for MailFolder model icon/color fields."""

    def test_icon_color_null_by_default(self):
        self.assertIsNone(self.inbox.icon)
        self.assertIsNone(self.inbox.color)

    def test_set_icon_and_color(self):
        self.inbox.icon = "star"
        self.inbox.color = "text-warning"
        self.inbox.save()
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.icon, "star")
        self.assertEqual(self.inbox.color, "text-warning")

    def test_icon_blank_allowed(self):
        self.inbox.icon = ""
        self.inbox.color = ""
        self.inbox.save()
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.icon, "")
        self.assertEqual(self.inbox.color, "")


# ---------- Folder List & Create API ----------


class MailFolderListTests(MailTestMixin, APITestCase):
    """Tests for GET /api/v1/mail/folders"""

    url = "/api/v1/mail/folders"

    def test_unauthenticated_rejected(self):
        resp = self.client.get(self.url, {"account": self.account.uuid})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_list_folders(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url, {"account": self.account.uuid})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 3)

    def test_list_folders_includes_icon_color(self):
        self.inbox.icon = "star"
        self.inbox.color = "text-info"
        self.inbox.save()

        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url, {"account": self.account.uuid})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        inbox_data = next(f for f in resp.data if f["type"] == "inbox")
        self.assertEqual(inbox_data["icon"], "star")
        self.assertEqual(inbox_data["color"], "text-info")

    def test_list_without_a_filter_spans_the_callers_accounts(self):
        second = MailAccount.objects.create(
            owner=self.user,
            email="second@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="second@example.com",
        )
        MailFolder.objects.create(account=second, name="INBOX", folder_type="inbox")

        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [(f["account"]["email"], f["name"]) for f in resp.data],
            [
                ("second@example.com", "INBOX"),
                ("user@example.com", "INBOX"),
                ("user@example.com", "MyFolder"),
                ("user@example.com", "Sent"),
            ],
        )
        self.assertNotIn("X-Has-More", resp)

    def test_other_users_account_lists_like_an_unknown_one(self):
        self.client.force_authenticate(self.user)
        hidden = self.client.get(self.url, {"account": self.other_account.uuid})
        unknown = self.client.get(self.url, {"account": uuid.uuid4()})
        self.assertEqual(hidden.status_code, status.HTTP_200_OK)
        self.assertEqual(hidden.data, [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )

    def test_filter_by_account_email(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url, {"account_email": "USER@example.com"})
        self.assertEqual(len(resp.data), 3)
        resp = self.client.get(self.url, {"account_email": "other@example.com"})
        self.assertEqual(resp.data, [])

    def test_filter_by_type(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url, {"type": "inbox,sent"})
        self.assertEqual({f["name"] for f in resp.data}, {"INBOX", "Sent"})

    def test_unknown_type_returns_400(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url, {"type": "bogus"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("type", resp.data)

    def test_a_folder_reads_its_account_and_parent(self):
        child = MailFolder.objects.create(
            account=self.account,
            name="MyFolder/Child",
            display_name="Child",
            folder_type="other",
        )
        self.client.force_authenticate(self.user)

        resp = self.client.get(f"{self.url}/{child.uuid}")

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resp.data["account"],
            {
                "uuid": str(self.account.uuid),
                "email": "user@example.com",
                "display_name": "",
            },
        )
        self.assertEqual(
            resp.data["parent"],
            {
                "uuid": str(self.custom.uuid),
                "name": "MyFolder",
                "display_name": "MyFolder",
                "type": "other",
            },
        )
        root = self.client.get(f"{self.url}/{self.custom.uuid}")
        self.assertIsNone(root.data["parent"])

    def test_a_parent_the_list_leaves_out_is_still_named(self):
        MailFolder.objects.filter(pk=self.custom.pk).update(is_hidden=True)
        child = MailFolder.objects.create(
            account=self.account,
            name="MyFolder/Child",
            display_name="Child",
            folder_type="other",
        )
        self.client.force_authenticate(self.user)

        resp = self.client.get(self.url)

        row = next(f for f in resp.data if f["uuid"] == str(child.uuid))
        self.assertEqual(row["parent"]["uuid"], str(self.custom.uuid))

    def test_the_delimiter_of_the_account_cuts_the_path(self):
        MailAccount.objects.filter(pk=self.account.pk).update(imap_delimiter=".")
        MailFolder.objects.create(
            account=self.account, name="INBOX.Receipts", display_name="Receipts"
        )
        slashed = MailFolder.objects.create(
            account=self.account, name="MyFolder/Child", display_name="MyFolder/Child"
        )
        self.client.force_authenticate(self.user)

        resp = self.client.get(self.url)

        parents = {f["name"]: f["parent"] for f in resp.data}
        self.assertEqual(parents["INBOX.Receipts"]["uuid"], str(self.inbox.uuid))
        self.assertIsNone(parents[slashed.name])

    def test_query_count_does_not_grow_with_the_folders(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.client.force_authenticate(self.user)

        def queries():
            with CaptureQueriesContext(connection) as captured:
                resp = self.client.get(self.url, {"include_aliases": "true"})
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            return len(captured)

        queries()
        before = queries()
        second = MailAccount.objects.create(
            owner=self.user,
            email="second@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="second@example.com",
        )
        for account in (self.account, second):
            root = MailFolder.objects.create(
                account=account, name="Work", display_name="Work"
            )
            for index in range(3):
                MailFolder.objects.create(
                    account=account,
                    name=f"Work/Sub{index}",
                    display_name=f"Sub{index}",
                )
                MailFolder.objects.create(
                    account=account,
                    name=f"Alias{index}",
                    display_name=f"Alias{index}",
                    alias_of=root,
                )

        self.assertEqual(queries(), before)

    def test_other_users_folder_reads_like_an_unknown_one(self):
        self.client.force_authenticate(self.user)
        hidden = self.client.get(f"{self.url}/{self.other_folder.uuid}")
        unknown = self.client.get(f"{self.url}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )

    def test_malformed_account_id_returns_400(self):
        """Non-UUID account param on a collection endpoint must return 400
        (client error), distinct from 404 (well-formed UUID that doesn't
        resolve to an accessible account)."""
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url, {"account": "not-a-uuid"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)


class MailFolderCreateTests(MailTestMixin, APITestCase):
    """Tests for POST /api/v1/mail/folders"""

    url = "/api/v1/mail/folders"

    def test_unauthenticated_rejected(self):
        resp = self.client.post(self.url, {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @patch("workspace.mail.services.folder_changes.create_folder")
    def test_create_folder(self, mock_create):
        folder = MailFolder.objects.create(
            account=self.account,
            name="NewFolder",
            display_name="NewFolder",
            folder_type="other",
        )
        mock_create.return_value = folder

        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            {
                "account": str(self.account.uuid),
                "display_name": "NewFolder",
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["name"], "NewFolder")
        self.assertEqual(resp.data["display_name"], "NewFolder")
        self.assertEqual(resp.data["account"]["uuid"], str(self.account.uuid))
        mock_create.assert_called_once_with(self.account, "NewFolder", "")

    @patch("workspace.mail.services.folder_changes.create_folder")
    def test_a_folder_cannot_be_created_merged(self, mock_create):
        """`alias_of` was accepted and ignored: the folder was created on its
        own, and nothing in the answer but its null said so."""
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            {
                "account": str(self.account.uuid),
                "display_name": "NewFolder",
                "alias_of": str(self.sent.uuid),
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data, {"alias_of": ["A folder is merged once it has been created."]}
        )
        mock_create.assert_not_called()

    @patch("workspace.mail.services.folder_changes.create_folder")
    def test_a_folder_created_with_a_null_alias_is_a_plain_folder(self, mock_create):
        mock_create.return_value = self.custom
        self.client.force_authenticate(self.user)

        resp = self.client.post(
            self.url,
            {
                "account": str(self.account.uuid),
                "display_name": "NewFolder",
                "alias_of": None,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

    def test_create_folder_missing_display_name(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            {
                "account": str(self.account.uuid),
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("display_name", resp.data)

    def _create(self, **body):
        return self.client.post(
            self.url,
            {"account": str(self.account.uuid), "display_name": "Sub", **body},
            format="json",
        )

    def test_create_in_other_users_account_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.user)
        absent = uuid.uuid4()

        hidden = self._create(account=str(self.other_account.uuid))
        unknown = self._create(account=str(absent))

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("account", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(self.other_account.uuid).encode()
                ),
            ),
        )
        self.assertFalse(MailFolder.objects.filter(display_name="Sub").exists())

    def test_create_under_other_users_folder_answers_like_an_unknown_parent(self):
        self.client.force_authenticate(self.user)
        absent = uuid.uuid4()

        hidden = self._create(parent=str(self.other_folder.uuid))
        unknown = self._create(parent=str(absent))

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("parent", hidden.data)
        self.assertEqual(
            hidden.content,
            unknown.content.replace(
                str(absent).encode(), str(self.other_folder.uuid).encode()
            ),
        )

    @patch(
        "workspace.mail.services.folder_changes.create_folder",
        side_effect=Exception("IMAP error"),
    )
    def test_create_folder_imap_failure(self, mock_create):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            {
                "account": str(self.account.uuid),
                "display_name": "BadFolder",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to create folder"})


# ---------- Folder Update (Icon/Color) ----------


class MailFolderUpdateIconTests(MailTestMixin, APITestCase):
    """Tests for PATCH /api/v1/mail/folders/<uuid> (icon/color)"""

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    def test_unauthenticated_rejected(self):
        resp = self.client.patch(self._url(self.inbox), {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_update_icon(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox),
            {
                "icon": "star",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["icon"], "star")
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.icon, "star")

    def test_update_color(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox),
            {
                "color": "text-success",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["color"], "text-success")
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.color, "text-success")

    def test_update_icon_and_color(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox),
            {
                "icon": "heart",
                "color": "text-error",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.icon, "heart")
        self.assertEqual(self.inbox.color, "text-error")

    def test_clear_icon_with_null(self):
        self.inbox.icon = "star"
        self.inbox.save()

        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox),
            {
                "icon": None,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.inbox.refresh_from_db()
        self.assertIsNone(self.inbox.icon)

    def test_cannot_update_other_user_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.other_folder),
            {
                "icon": "star",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_update_nonexistent_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            "/api/v1/mail/folders/00000000-0000-0000-0000-000000000000",
            {"icon": "star"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_empty_patch_is_ok(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(self._url(self.inbox), {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)


# ---------- Folder Rename ----------


class MailFolderRenameTests(MailTestMixin, APITestCase):
    """Tests for PATCH /api/v1/mail/folders/<uuid> (rename via display_name)"""

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    @patch("workspace.mail.services.folder_changes.rename_folder")
    def test_rename_folder(self, mock_rename):
        def side_effect(account, folder, new_name):
            folder.name = new_name
            folder.display_name = new_name
            folder.save(update_fields=["name", "display_name", "updated_at"])
            return folder

        mock_rename.side_effect = side_effect

        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom),
            {
                "display_name": "RenamedFolder",
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["display_name"], "RenamedFolder")
        mock_rename.assert_called_once()

    def test_rename_same_name_no_imap_call(self):
        """Renaming to the same name should not call IMAP."""
        self.client.force_authenticate(self.user)
        with patch(
            "workspace.mail.services.folder_changes.rename_folder"
        ) as mock_rename:
            resp = self.client.patch(
                self._url(self.custom),
                {
                    "display_name": "MyFolder",  # same name
                },
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            mock_rename.assert_not_called()

    @patch(
        "workspace.mail.services.folder_changes.rename_folder",
        side_effect=Exception("IMAP error"),
    )
    def test_rename_imap_failure(self, mock_rename):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom),
            {
                "display_name": "FailRename",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to rename folder"})
        # Folder should not have been renamed locally
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.display_name, "MyFolder")

    def test_rename_with_icon_combined(self):
        """Icon/color and rename can be sent together."""
        with patch(
            "workspace.mail.services.folder_changes.rename_folder"
        ) as mock_rename:

            def side_effect(account, folder, new_name):
                folder.name = new_name
                folder.display_name = new_name
                folder.save(update_fields=["name", "display_name", "updated_at"])
                return folder

            mock_rename.side_effect = side_effect

            self.client.force_authenticate(self.user)
            resp = self.client.patch(
                self._url(self.custom),
                {
                    "display_name": "NewName",
                    "icon": "rocket",
                    "color": "text-info",
                },
                format="json",
            )

            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            self.assertEqual(resp.data["display_name"], "NewName")
            self.assertEqual(resp.data["icon"], "rocket")
            self.assertEqual(resp.data["color"], "text-info")

    def test_cannot_rename_other_user_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.other_folder),
            {
                "display_name": "Hacked",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)


class MailFolderNamesOnTheServerTests(MailTestMixin, APITestCase):
    """The create and rename endpoints, down to the mailbox the server holds."""

    list_url = "/api/v1/mail/folders"

    def setUp(self):
        super().setUp()
        self.server = self.enterContext(fake_imap())
        self.server.mailbox("MyFolder")
        self.client.force_authenticate(self.user)

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    def _nested(self, name, display_name):
        self.server.mailbox(name)
        return MailFolder.objects.create(
            account=self.account,
            name=name,
            display_name=display_name,
            folder_type="other",
        )

    def test_create_sends_the_typed_name_in_modified_utf7(self):
        resp = self.client.post(
            self.list_url,
            {"account": str(self.account.uuid), "display_name": "Réunions & co"},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["name"], "R&AOk-unions &- co")
        self.assertEqual(resp.data["display_name"], "Réunions & co")
        self.assertIn("R&AOk-unions &- co", self.server.mailboxes)

    def test_create_answers_the_row_a_sync_imported_meanwhile(self):
        real_create = FakeImapClient.create_folder
        imported = []

        def create_while_a_sync_imports(client, name):
            real_create(client, name)
            imported.append(
                MailFolder.objects.create(
                    account=self.account,
                    name=name,
                    display_name=name,
                    folder_type="other",
                )
            )

        with patch.object(FakeImapClient, "create_folder", create_while_a_sync_imports):
            resp = self.client.post(
                self.list_url,
                {"account": str(self.account.uuid), "display_name": "Projects"},
                format="json",
            )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertEqual(resp.data["uuid"], str(imported[0].uuid))
        self.assertEqual(
            MailFolder.objects.filter(account=self.account, name="Projects").count(),
            1,
        )

    def test_create_under_a_parent_with_a_non_ascii_name(self):
        parent = self._nested("R&AOk-unions", "Réunions")

        resp = self.client.post(
            self.list_url,
            {
                "account": str(self.account.uuid),
                "display_name": "Été",
                "parent": str(parent.uuid),
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["display_name"], "Été")
        self.assertEqual(resp.data["parent"]["uuid"], str(parent.uuid))
        self.assertIn("R&AOk-unions/&AMk-t&AOk-", self.server.mailboxes)

    def test_create_refused_by_the_server_leaves_no_row(self):
        resp = self.client.post(
            self.list_url,
            {"account": str(self.account.uuid), "display_name": "MyFolder"},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(
            MailFolder.objects.filter(account=self.account, name="MyFolder").count(), 1
        )

    def test_rename_sends_the_typed_name_in_modified_utf7(self):
        resp = self.client.patch(
            self._url(self.custom), {"display_name": "Réunions & co"}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["name"], "R&AOk-unions &- co")
        self.assertEqual(resp.data["display_name"], "Réunions & co")
        self.assertIn("R&AOk-unions &- co", self.server.mailboxes)
        self.assertNotIn("MyFolder", self.server.mailboxes)

    def test_rename_to_the_name_it_already_shows_sends_nothing(self):
        folder = self._nested("R&AOk-unions", "Réunions")

        resp = self.client.patch(
            self._url(folder), {"display_name": "Réunions"}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self.server.commands, [])

    def test_rename_of_a_nested_folder_keeps_its_parent_and_its_subfolders(self):
        self._nested("Parent", "Parent")
        folder = self._nested("Parent/Old", "Old")
        child = self._nested("Parent/Old/Child", "Child")

        resp = self.client.patch(
            self._url(folder), {"display_name": "New"}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["name"], "Parent/New")
        self.assertEqual(resp.data["display_name"], "New")
        self.assertIn("Parent/New", self.server.mailboxes)
        self.assertIn("Parent/New/Child", self.server.mailboxes)
        child.refresh_from_db()
        self.assertEqual(child.name, "Parent/New/Child")
        self.assertEqual(child.display_name, "Child")

    def test_rename_refused_by_the_server_changes_nothing(self):
        self.server.fail("rename")

        resp = self.client.patch(
            self._url(self.custom), {"display_name": "Refused"}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.name, "MyFolder")
        self.assertEqual(self.custom.display_name, "MyFolder")
        self.assertIn("MyFolder", self.server.mailboxes)

    def test_a_local_failure_after_the_server_renamed_is_no_server_refusal(self):
        def fail_rename_here(execute, sql, params, many, context):
            if sql.startswith('UPDATE "mail_mailfolder" SET "name"'):
                raise OperationalError("database is locked")
            return execute(sql, params, many, context)

        self.client.raise_request_exception = False
        with connection.execute_wrapper(fail_rename_here):
            resp = self.client.patch(
                self._url(self.custom), {"display_name": "Renamed"}, format="json"
            )

        self.assertEqual(resp.status_code, 500)

    def test_move_under_a_parent_renames_the_mailbox_on_the_server(self):
        parent = self._nested("Work", "Work")

        resp = self.client.patch(
            self._url(self.custom), {"parent": str(parent.uuid)}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["name"], "Work/MyFolder")
        self.assertEqual(resp.data["display_name"], "MyFolder")
        self.assertEqual(resp.data["parent"]["uuid"], str(parent.uuid))
        self.assertIn("Work/MyFolder", self.server.mailboxes)
        self.assertNotIn("MyFolder", self.server.mailboxes)

    def test_move_to_the_root_with_a_null_parent(self):
        self._nested("Work", "Work")
        nested = self._nested("Work/Projects", "Projects")

        resp = self.client.patch(self._url(nested), {"parent": None}, format="json")

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["name"], "Projects")
        self.assertIsNone(resp.data["parent"])
        self.assertIn("Projects", self.server.mailboxes)

    def test_naming_the_parent_it_already_has_sends_nothing(self):
        parent = self._nested("Work", "Work")
        nested = self._nested("Work/Projects", "Projects")

        resp = self.client.patch(
            self._url(nested), {"parent": str(parent.uuid)}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self.server.commands, [])

    def test_move_and_rename_in_one_request(self):
        parent = self._nested("Work", "Work")

        resp = self.client.patch(
            self._url(self.custom),
            {"parent": str(parent.uuid), "display_name": "Renamed"},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["name"], "Work/Renamed")
        self.assertIn("Work/Renamed", self.server.mailboxes)

    def test_move_into_itself_or_its_own_subfolder_is_refused_on_parent(self):
        child = self._nested("MyFolder/Child", "Child")

        for target in (self.custom, child):
            resp = self.client.patch(
                self._url(self.custom), {"parent": str(target.uuid)}, format="json"
            )
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                resp.data, {"parent": ["A folder cannot be moved into itself."]}
            )
        self.assertEqual(self.server.commands, [])

    def test_a_merge_made_impossible_during_the_rename_answers_the_renamed_folder(
        self,
    ):
        target = self._nested("Target", "Target")
        elsewhere = self._nested("Elsewhere", "Elsewhere")
        real_rename = folder_changes.rename_folder

        def rename_while_another_request_merges(*args):
            renamed = real_rename(*args)
            merge_folder(MailFolder.objects.get(pk=target.pk), elsewhere)
            return renamed

        with patch.object(
            folder_changes, "rename_folder", rename_while_another_request_merges
        ):
            resp = self.client.patch(
                self._url(self.custom),
                {"display_name": "Renamed", "alias_of": str(target.uuid)},
                format="json",
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["name"], "Renamed")
        self.assertIsNone(resp.data["alias_of"])
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.name, "Renamed")
        self.assertIsNone(self.custom.alias_of_id)
        self.assertIn("Renamed", self.server.mailboxes)

    def test_move_refused_by_the_server_answers_502_and_changes_nothing(self):
        parent = self._nested("Work", "Work")
        self.server.fail("rename")

        resp = self.client.patch(
            self._url(self.custom), {"parent": str(parent.uuid)}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to move folder"})
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.name, "MyFolder")


# ---------- Folder Move ----------


class MailFolderMoveTests(MailTestMixin, APITestCase):
    """Tests for PATCH /api/v1/mail/folders/<uuid> (move via parent)"""

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    @patch("workspace.mail.services.folder_changes.move_folder")
    def test_move_folder_to_parent(self, mock_move):
        """Move a root folder under another folder."""
        work = MailFolder.objects.create(
            account=self.account,
            name="Work",
            display_name="Work",
            folder_type="other",
        )

        def side_effect(account, folder, new_parent_name, new_display_name):
            folder.name = f"{new_parent_name}/{folder.display_name}"
            folder.display_name = folder.display_name
            folder.save(update_fields=["name", "display_name", "updated_at"])
            return folder

        mock_move.side_effect = side_effect

        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom),
            {
                "parent": str(work.uuid),
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        mock_move.assert_called_once_with(self.account, self.custom, "Work", None)

    @patch("workspace.mail.services.folder_changes.rename_folder")
    @patch("workspace.mail.services.folder_changes.move_folder")
    def test_a_move_and_a_rename_are_one_command(self, mock_move, mock_rename):
        """Two commands could be refused between them: the folder would have
        moved for a request answered as failed."""
        work = MailFolder.objects.create(
            account=self.account, name="Work", display_name="Work", folder_type="other"
        )
        mock_move.side_effect = lambda account, folder, parent, name: folder

        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom),
            {"parent": str(work.uuid), "display_name": "Renamed"},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        mock_move.assert_called_once_with(self.account, self.custom, "Work", "Renamed")
        mock_rename.assert_not_called()

    @patch("workspace.mail.services.folder_changes.move_folder")
    def test_move_folder_to_root(self, mock_move):
        """Move a subfolder to root using a null parent."""
        MailFolder.objects.create(
            account=self.account,
            name="Work",
            display_name="Work",
            folder_type="other",
        )
        subfolder = MailFolder.objects.create(
            account=self.account,
            name="Work/Projects",
            display_name="Projects",
            folder_type="other",
        )

        def side_effect(account, folder, new_parent_name, new_display_name):
            folder.name = folder.display_name
            folder.save(update_fields=["name", "display_name", "updated_at"])
            return folder

        mock_move.side_effect = side_effect

        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(subfolder),
            {
                "parent": None,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        mock_move.assert_called_once_with(self.account, subfolder, "", None)

    def test_cannot_move_special_folder(self):
        """Special folders (inbox, sent, etc.) cannot be moved."""
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox),
            {
                "parent": str(self.custom.uuid),
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data, {"parent": ["Cannot move a special folder"]})

    @patch(
        "workspace.mail.services.folder_changes.move_folder",
        side_effect=Exception("IMAP error"),
    )
    def test_move_imap_failure(self, mock_move):
        destination = MailFolder.objects.create(
            account=self.account,
            name="Destination",
            display_name="Destination",
            folder_type="other",
        )
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom),
            {
                "parent": str(destination.uuid),
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to move folder"})

    def test_cannot_move_other_user_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.other_folder),
            {
                "parent": str(self.custom.uuid),
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_move_under_other_users_folder_answers_like_an_unknown_parent(self):
        self.client.force_authenticate(self.user)
        absent = uuid.uuid4()

        hidden = self.client.patch(
            self._url(self.custom),
            {"parent": str(self.other_folder.uuid)},
            format="json",
        )
        unknown = self.client.patch(
            self._url(self.custom), {"parent": str(absent)}, format="json"
        )

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(self.other_folder.uuid).encode()
                ),
            ),
        )

    def test_move_under_a_folder_of_another_own_account_is_refused(self):
        second = MailAccount.objects.create(
            owner=self.user,
            email="second@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="second@example.com",
        )
        elsewhere = MailFolder.objects.create(
            account=second, name="Elsewhere", display_name="Elsewhere"
        )
        self.client.force_authenticate(self.user)

        resp = self.client.patch(
            self._url(self.custom), {"parent": str(elsewhere.uuid)}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data, {"parent": ["The parent is a folder of another account."]}
        )

    def test_the_account_of_a_folder_cannot_be_changed(self):
        second = MailAccount.objects.create(
            owner=self.user,
            email="second@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="second@example.com",
        )
        self.client.force_authenticate(self.user)

        resp = self.client.patch(
            self._url(self.custom), {"account": str(second.uuid)}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("account", resp.data)
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.account_id, self.account.pk)


# ---------- Folder Delete ----------


class MailFolderDeleteTests(MailTestMixin, APITestCase):
    """Tests for DELETE /api/v1/mail/folders/<uuid>"""

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    def test_unauthenticated_rejected(self):
        resp = self.client.delete(self._url(self.custom))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @patch("workspace.mail.services.folder_changes.delete_folder")
    def test_delete_custom_folder(self, mock_delete):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._url(self.custom))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        mock_delete.assert_called_once()

    def test_cannot_delete_special_folder_inbox(self):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._url(self.inbox))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("special folder", resp.data["detail"].lower())

    def test_cannot_delete_special_folder_sent(self):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._url(self.sent))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_cannot_delete_other_user_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._url(self.other_folder))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    @patch(
        "workspace.mail.services.folder_changes.delete_folder",
        side_effect=Exception("IMAP error"),
    )
    def test_delete_imap_failure(self, mock_delete):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._url(self.custom))
        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to delete folder"})
        self.assertTrue(MailFolder.objects.filter(pk=self.custom.pk).exists())

    def test_delete_nonexistent_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(
            "/api/v1/mail/folders/00000000-0000-0000-0000-000000000000",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)


# ---------- Folder Hide/Unhide ----------


class MailFolderHideTests(MailTestMixin, APITestCase):
    """Tests for hiding/showing folders via PATCH is_hidden."""

    list_url = "/api/v1/mail/folders"

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    def test_hide_other_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom), {"is_hidden": True}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data["is_hidden"])
        self.custom.refresh_from_db()
        self.assertTrue(self.custom.is_hidden)

    def test_cannot_hide_special_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox), {"is_hidden": True}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data, {"is_hidden": ["Cannot hide a special folder"]})

    @patch("workspace.mail.services.folder_changes.rename_folder")
    def test_invalid_is_hidden_skips_imap_rename(self, mock_rename):
        """A PATCH with both display_name (which would trigger an IMAP rename)
        AND is_hidden=true on a special folder must reject WITHOUT performing
        the rename - otherwise IMAP and DB go out of sync (rename happened but
        the 400 prevents the local save)."""
        self.client.force_authenticate(self.user)
        original_name = self.inbox.name
        original_display = self.inbox.display_name

        resp = self.client.patch(
            self._url(self.inbox),
            {"display_name": "Renamed", "is_hidden": True},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        mock_rename.assert_not_called()
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.name, original_name)
        self.assertEqual(self.inbox.display_name, original_display)

    def test_unhide_folder(self):
        self.custom.is_hidden = True
        self.custom.save()
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom), {"is_hidden": False}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertFalse(resp.data["is_hidden"])
        self.custom.refresh_from_db()
        self.assertFalse(self.custom.is_hidden)

    def test_hidden_folders_excluded_from_listing(self):
        self.custom.is_hidden = True
        self.custom.save()
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.list_url, {"account": self.account.uuid})
        uuids = [f["uuid"] for f in resp.data]
        self.assertNotIn(str(self.custom.uuid), uuids)
        self.assertEqual(len(resp.data), 2)

    def test_include_hidden_includes_all(self):
        self.custom.is_hidden = True
        self.custom.save()
        self.client.force_authenticate(self.user)
        resp = self.client.get(
            self.list_url,
            {
                "account": self.account.uuid,
                "include_hidden": "true",
            },
        )
        uuids = [f["uuid"] for f in resp.data]
        self.assertIn(str(self.custom.uuid), uuids)
        self.assertEqual(len(resp.data), 3)


class MailFolderHideGroupTests(MailTestMixin, APITestCase):
    """Hiding a canonical with aliases must hide the whole group.

    Search and the notification filter key on the message's physical
    folder, so a visible alias under a hidden canonical would keep
    surfacing mail the user just hid.
    """

    def setUp(self):
        super().setUp()
        self.alias = MailFolder.objects.create(
            account=self.account,
            name="MyFolder2",
            display_name="MyFolder2",
            folder_type="other",
            alias_of=self.custom,
        )

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    def test_hiding_the_canonical_hides_the_alias(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.custom), {"is_hidden": True}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.alias.refresh_from_db()
        self.assertTrue(self.alias.is_hidden)

    def test_hiding_the_canonical_removes_alias_mail_from_search(self):
        from workspace.mail.search import search_mail

        MailMessage.objects.create(
            account=self.account,
            folder=self.alias,
            imap_uid=1,
            subject="quarterly invoice",
        )
        self.client.force_authenticate(self.user)
        self.client.patch(self._url(self.custom), {"is_hidden": True}, format="json")

        results = search_mail("invoice", self.user, 10)
        self.assertEqual(results, [])


# ---------- Mark All Read ----------


class MailFolderMarkReadTests(MailTestMixin, APITestCase):
    """Tests for POST /api/v1/mail/folders/<uuid>/mark-read"""

    def setUp(self):
        super().setUp()
        patcher = patch("workspace.mail.services.imap_messages.mark_uids_read")
        self.mark_uids_read = patcher.start()
        self.addCleanup(patcher.stop)

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}/mark-read"

    def test_unauthenticated_rejected(self):
        resp = self.client.post(self._url(self.inbox))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_mark_all_read(self):
        # Create unread messages
        for i in range(3):
            MailMessage.objects.create(
                account=self.account,
                folder=self.inbox,
                imap_uid=100 + i,
                is_read=False,
            )
        self.inbox.unread_count = 3
        self.inbox.save()

        self.client.force_authenticate(self.user)
        resp = self.client.post(self._url(self.inbox))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")

        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.unread_count, 0)
        self.assertTrue(
            all(m.is_read for m in MailMessage.objects.filter(folder=self.inbox))
        )

    def test_mark_all_read_no_messages(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(self._url(self.inbox))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)

    def test_cannot_mark_other_user_folder(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(self._url(self.other_folder))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_refreshes_label_unread_count(self):
        """Marking a folder all-read must also refresh MailLabel.unread_count
        for any label attached to those messages, otherwise the sidebar label
        badges stay stale until the next user-side toggle."""
        from workspace.mail.models import MailLabel, MailMessageLabel

        msg = MailMessage.objects.create(
            account=self.account,
            folder=self.inbox,
            imap_uid=200,
            is_read=False,
        )
        label = MailLabel.objects.create(
            owner=self.account.owner,
            name="Important",
            unread_count=1,
        )
        MailMessageLabel.objects.create(message=msg, label=label)

        self.client.force_authenticate(self.user)
        resp = self.client.post(self._url(self.inbox))

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        label.refresh_from_db()
        self.assertEqual(label.unread_count, 0)

    def test_sends_the_seen_flag_to_the_server(self):
        """Without the server copy, the next sync's reconcile reads the
        messages as unread on IMAP and flips them back."""
        for uid in (100, 101):
            MailMessage.objects.create(
                account=self.account, folder=self.inbox, imap_uid=uid
            )
        MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=102, is_read=True
        )

        self.client.force_authenticate(self.user)
        self.client.post(self._url(self.inbox))

        self.mark_uids_read.assert_called_once()
        account, folder, uids = self.mark_uids_read.call_args.args
        self.assertEqual((account, folder), (self.account, self.inbox))
        self.assertEqual(sorted(uids), [100, 101])

    def test_a_server_refusal_leaves_the_messages_unread_and_says_so(self):
        """A 502 says nothing was done: the same request may pass later."""
        msg = MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=100
        )
        MailFolder.objects.filter(pk=self.inbox.pk).update(unread_count=1)
        self.mark_uids_read.side_effect = OSError("connection refused")

        self.client.force_authenticate(self.user)
        resp = self.client.post(self._url(self.inbox))

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(
            resp.json(),
            {
                "detail": "The mail server refused to mark these messages read. "
                "Try again later."
            },
        )
        msg.refresh_from_db()
        self.inbox.refresh_from_db()
        self.assertFalse(msg.is_read)
        self.assertEqual(self.inbox.unread_count, 1)

    def test_the_service_reports_synced_when_the_server_took_the_flags(self):
        from workspace.mail.services.triage import mark_folder_read

        MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=100
        )

        self.assertEqual(mark_folder_read(self.inbox), (1, True))

    def test_other_users_folder_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.user)
        hidden = self.client.post(self._url(self.other_folder))
        unknown = self.client.post(f"/api/v1/mail/folders/{uuid.uuid4()}/mark-read")
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )

    def test_no_server_round_trip_when_nothing_is_unread(self):
        self.client.force_authenticate(self.user)
        self.client.post(self._url(self.inbox))
        self.mark_uids_read.assert_not_called()


class MarkUidsReadImapTests(MailTestMixin, TestCase):
    """The IMAP half of mark-all-read."""

    def setUp(self):
        super().setUp()
        self.server = self.enterContext(fake_imap())

    def test_stores_seen_on_the_given_uids_of_the_folder(self):
        from workspace.mail.services.imap_messages import mark_uids_read

        for uid in (3, 5, 7):
            self.server.deliver("INBOX", uid=uid)
        self.server.deliver("Sent", uid=3)

        mark_uids_read(self.account, self.inbox, [7, 3])

        self.assertEqual(self.server.flags("INBOX", 3), {r"\Seen"})
        self.assertEqual(self.server.flags("INBOX", 5), set())
        self.assertEqual(self.server.flags("INBOX", 7), {r"\Seen"})
        self.assertEqual(self.server.flags("Sent", 3), set())
        self.assertEqual(
            self.server.named("add_flags"), [("add_flags", [3, 7], [r"\Seen"])]
        )

    def test_splits_large_folders_into_bounded_commands(self):
        from workspace.mail.services.imap_messages import (
            UID_BATCH_SIZE,
            mark_uids_read,
        )

        mark_uids_read(self.account, self.inbox, range(1, UID_BATCH_SIZE + 2))

        first, second = self.server.named("add_flags")
        self.assertEqual(first[1], list(range(1, UID_BATCH_SIZE + 1)))
        self.assertEqual(second[1], [UID_BATCH_SIZE + 1])
        self.assertEqual(len(self.server.named("select")), 1)

    def test_a_refused_store_raises(self):
        from workspace.mail.services.imap_messages import mark_uids_read

        self.server.deliver("INBOX", uid=1)
        self.server.fail("add_flags")

        with self.assertRaises(IMAPClientError):
            mark_uids_read(self.account, self.inbox, [1])

        self.assertEqual(self.server.flags("INBOX", 1), set())
        (connection,) = self.server.connections
        self.assertTrue(connection.closed)

    def test_a_refused_store_reports_the_folder_unsynced(self):
        from workspace.mail.services.triage import mark_folder_read

        self.server.deliver("INBOX", uid=1)
        message = MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=1
        )
        MailFolder.objects.filter(pk=self.inbox.pk).update(
            remote_state={"highestmodseq": 2}
        )
        self.server.fail("add_flags")

        self.assertEqual(mark_folder_read(self.inbox), (0, False))

        message.refresh_from_db()
        self.inbox.refresh_from_db()
        self.assertFalse(message.is_read)
        # The next sync has to read the mailbox to put the flag right.
        self.assertIsNone(self.inbox.remote_state)


class MailFolderAiClassifyTests(MailTestMixin, APITestCase):
    """Tests for PATCH /api/v1/mail/folders/<uuid> (is_ai_classified)."""

    def _url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    def test_a_folder_is_classified_by_default(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(f"/api/v1/mail/folders?account={self.account.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        inbox = next(f for f in resp.data if f["uuid"] == str(self.inbox.uuid))
        self.assertIs(inbox["is_ai_classified"], True)

    def test_disable_classification(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox),
            {"is_ai_classified": False},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIs(resp.data["is_ai_classified"], False)
        self.inbox.refresh_from_db()
        self.assertTrue(self.inbox.ai_classify_disabled)

    def test_re_enable_classification(self):
        self.inbox.ai_classify_disabled = True
        self.inbox.save(update_fields=["ai_classify_disabled"])

        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.inbox),
            {"is_ai_classified": True},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIs(resp.data["is_ai_classified"], True)
        self.inbox.refresh_from_db()
        self.assertFalse(self.inbox.ai_classify_disabled)

    def test_allowed_on_special_folder(self):
        # Unlike is_hidden, the flag has no folder_type restriction.
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._url(self.sent),
            {"is_ai_classified": False},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.sent.refresh_from_db()
        self.assertTrue(self.sent.ai_classify_disabled)


class MailFolderListMergeTests(MailTestMixin, APITestCase):
    """GET /api/v1/mail/folders with merged folders in the account."""

    url = "/api/v1/mail/folders"

    def setUp(self):
        super().setUp()
        self.alias = MailFolder.objects.create(
            account=self.account,
            name="Envoyes",
            display_name="Envoyes",
            folder_type="sent",
            alias_of=self.sent,
        )
        self.client.force_authenticate(self.user)

    def test_aliases_are_excluded_by_default(self):
        resp = self.client.get(self.url, {"account": self.account.uuid})
        names = {f["name"] for f in resp.data}
        self.assertNotIn("Envoyes", names)
        self.assertIn("Sent", names)

    def test_include_aliases_returns_them(self):
        resp = self.client.get(
            self.url, {"account": self.account.uuid, "include_aliases": "true"}
        )
        names = {f["name"] for f in resp.data}
        self.assertIn("Envoyes", names)

    def test_canonical_carries_its_aliases(self):
        resp = self.client.get(self.url, {"account": self.account.uuid})
        sent = next(f for f in resp.data if f["name"] == "Sent")
        self.assertEqual(
            sent["aliases"],
            [
                {
                    "uuid": str(self.alias.uuid),
                    "name": "Envoyes",
                    "display_name": "Envoyes",
                    "type": "sent",
                }
            ],
        )
        self.assertIsNone(sent["alias_of"])

    def test_alias_reports_its_canonical(self):
        resp = self.client.get(
            self.url, {"account": self.account.uuid, "include_aliases": "true"}
        )
        alias = next(f for f in resp.data if f["name"] == "Envoyes")
        self.assertEqual(
            alias["alias_of"],
            {
                "uuid": str(self.sent.uuid),
                "name": "Sent",
                "display_name": "Sent",
                "type": "sent",
            },
        )

    def test_counts_are_summed_over_the_group(self):
        MailFolder.objects.filter(pk=self.sent.pk).update(
            message_count=3, unread_count=1
        )
        MailFolder.objects.filter(pk=self.alias.pk).update(
            message_count=4, unread_count=2
        )

        resp = self.client.get(self.url, {"account": self.account.uuid})
        sent = next(f for f in resp.data if f["name"] == "Sent")
        self.assertEqual(sent["message_count"], 7)
        self.assertEqual(sent["unread_count"], 3)


class MailFolderMergeApiTests(MailTestMixin, APITestCase):
    """PATCH /api/v1/mail/folders/<uuid> with alias_of merges and detaches."""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def url(self, folder):
        return f"/api/v1/mail/folders/{folder.uuid}"

    def merge(self, folder, into):
        target = None if into is None else str(getattr(into, "uuid", into))
        return self.client.patch(self.url(folder), {"alias_of": target}, format="json")

    def test_merge_answers_the_folder_under_its_canonical(self):
        resp = self.merge(self.custom, self.sent)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["uuid"], str(self.custom.uuid))
        self.assertEqual(
            resp.data["alias_of"],
            {
                "uuid": str(self.sent.uuid),
                "name": "Sent",
                "display_name": "Sent",
                "type": "sent",
            },
        )
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.alias_of_id, self.sent.pk)

        canonical = self.client.get(self.url(self.sent))
        self.assertEqual(
            [alias["uuid"] for alias in canonical.data["aliases"]],
            [str(self.custom.uuid)],
        )

    def test_merge_into_other_users_folder_answers_like_an_unknown_one(self):
        absent = uuid.uuid4()

        hidden = self.merge(self.custom, self.other_folder)
        unknown = self.merge(self.custom, absent)

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("alias_of", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(self.other_folder.uuid).encode()
                ),
            ),
        )
        self.custom.refresh_from_db()
        self.assertIsNone(self.custom.alias_of_id)

    def test_merge_across_own_accounts_is_refused_on_alias_of(self):
        second = MailAccount.objects.create(
            owner=self.user,
            email="second@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="second@example.com",
        )
        elsewhere = MailFolder.objects.create(
            account=second, name="Elsewhere", display_name="Elsewhere"
        )

        resp = self.merge(self.custom, elsewhere)

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data, {"alias_of": ["Only folders of the same account can be merged"]}
        )

    def test_self_merge_returns_400(self):
        resp = self.merge(self.custom, self.custom)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data, {"alias_of": ["A folder cannot be merged into itself"]}
        )

    def test_chained_merge_returns_400(self):
        self.merge(self.custom, self.sent)
        extra = MailFolder.objects.create(
            account=self.account,
            name="Extra",
            display_name="Extra",
            folder_type="other",
        )
        resp = self.merge(extra, self.custom)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data,
            {"alias_of": ["The target folder is already merged into another one"]},
        )

    def test_merging_a_folder_that_has_aliases_returns_400(self):
        self.merge(self.custom, self.sent)

        resp = self.merge(self.sent, self.inbox)

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data,
            {"alias_of": ["Unmerge this folder's own aliases before merging it"]},
        )

    def test_a_refused_merge_renames_nothing_on_the_server(self):
        with patch(
            "workspace.mail.services.folder_changes.rename_folder"
        ) as mock_rename:
            resp = self.client.patch(
                self.url(self.custom),
                {"alias_of": str(self.custom.uuid), "display_name": "Renamed"},
                format="json",
            )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        mock_rename.assert_not_called()

    @patch(
        "workspace.mail.services.folder_changes.rename_folder",
        side_effect=Exception("IMAP error"),
    )
    def test_a_refused_rename_merges_nothing(self, _rename):
        for changes in (
            {"alias_of": str(self.sent.uuid)},
            {"is_hidden": True, "icon": "rocket"},
        ):
            with self.subTest(changes=changes):
                resp = self.client.patch(
                    self.url(self.custom),
                    {**changes, "display_name": "Renamed"},
                    format="json",
                )

                self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
                self.custom.refresh_from_db()
                self.assertEqual(
                    (self.custom.alias_of, self.custom.is_hidden, self.custom.icon),
                    (None, False, None),
                )

    @patch(
        "workspace.mail.services.folder_changes.rename_folder",
        side_effect=Exception("IMAP error"),
    )
    def test_a_refused_rename_unmerges_nothing(self, _rename):
        self.merge(self.custom, self.sent)

        resp = self.client.patch(
            self.url(self.custom),
            {"alias_of": None, "display_name": "Renamed"},
            format="json",
        )

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.alias_of, self.sent)

    def test_malformed_alias_of_returns_400(self):
        resp = self.merge(self.custom, "not-a-uuid")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("alias_of", resp.data)

    def test_unmerge_detaches(self):
        self.merge(self.custom, self.sent)

        resp = self.merge(self.custom, None)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIsNone(resp.data["alias_of"])
        self.custom.refresh_from_db()
        self.assertIsNone(self.custom.alias_of_id)

    def test_detaching_a_folder_that_is_not_merged_changes_nothing(self):
        resp = self.merge(self.custom, None)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIsNone(resp.data["alias_of"])

    def test_other_users_folder_returns_404(self):
        resp = self.merge(self.other_folder, self.sent)
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)


class MailFolderDeletePromotesAliasTests(MailTestMixin, APITestCase):
    """DELETE /api/v1/mail/folders/<uuid> on a canonical promotes an heir."""

    def setUp(self):
        super().setUp()
        self.alias = MailFolder.objects.create(
            account=self.account,
            name="MyFolder2",
            display_name="MyFolder2",
            folder_type="other",
            alias_of=self.custom,
        )
        self.client.force_authenticate(self.user)

    @patch("workspace.mail.services.folder_changes.delete_folder")
    def test_alias_survives_as_a_standalone_folder(self, delete_folder):
        resp = self.client.delete(f"/api/v1/mail/folders/{self.custom.uuid}")

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.alias.refresh_from_db()
        self.assertIsNone(self.alias.alias_of_id)
