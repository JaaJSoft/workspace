"""A share as a resource: who may list, create, change and remove one.

What each kind of target answers is pinned with the target itself
(``test_sharing``, ``test_sharing_groups``, ``test_sharing_projects``).
"""

import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from rest_framework.test import APITestCase

from workspace.files.models import FileShare
from workspace.files.services import trash, tree

User = get_user_model()


class ShareResourceFixture(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.sharee = User.objects.create_user(username="sharee", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")
        self.stranger = User.objects.create_user(username="stranger", password="pw")
        self.file = tree.create_file(
            self.owner, "doc.txt", content=ContentFile(b"hello", name="doc.txt")
        )
        self.share = self._share(self.sharee, FileShare.Permission.READ_WRITE)
        self.others_share = self._share(self.other, FileShare.Permission.READ_ONLY)
        self.shares_url = f"/api/v1/files/{self.file.uuid}/shares"

    def tearDown(self):
        cache.clear()

    def _share(self, user, permission):
        return FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with=user,
            permission=permission,
        )

    def share_url(self, share):
        return f"/api/v1/files/shares/{getattr(share, 'uuid', share)}"

    def permissions(self):
        return dict(
            FileShare.objects.filter(file=self.file).values_list(
                "shared_with__username", "permission"
            )
        )


class ShareListTests(ShareResourceFixture):
    def test_the_owner_lists_them_oldest_first(self):
        self.client.force_authenticate(self.owner)

        response = self.client.get(self.shares_url)

        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()
        self.assertEqual(
            [(row["user"]["username"], row["permission"]) for row in rows],
            [("sharee", "rw"), ("other", "ro")],
        )
        self.assertEqual(
            set(rows[0]),
            {"uuid", "file", "user", "group", "project", "permission", "created_at"},
        )
        self.assertEqual(rows[0]["uuid"], str(self.share.uuid))

    def test_a_creation_answers_what_the_list_shows(self):
        self.client.force_authenticate(self.owner)

        created = self.client.post(
            self.shares_url,
            {"user": self.stranger.pk, "permission": "rw"},
            format="json",
        )

        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(self.client.get(self.shares_url).json()[-1], created.json())

    def test_a_user_who_cannot_sign_in_is_refused_like_an_unknown_one(self):
        self.stranger.is_active = False
        self.stranger.save(update_fields=["is_active"])
        self.client.force_authenticate(self.owner)

        def answer(user_id):
            response = self.client.post(
                self.shares_url, {"user": user_id}, format="json"
            )
            # The refusal quotes the id it was sent, the one thing that may differ.
            return response.status_code, response.content.replace(
                str(user_id).encode(), b"<id>"
            )

        hidden = answer(self.stranger.pk)

        self.assertEqual(hidden[0], 400)
        self.assertEqual(hidden, answer(987654))
        self.assertNotIn("stranger", self.permissions())


class ShareeTests(ShareResourceFixture):
    """Seeing the file is not managing who else sees it."""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.sharee)

    def assertRefused(self, response):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(list(response.json()), ["detail"])
        # The refusal names nobody the file is shared with.
        self.assertNotIn("other", response.content.decode())

    def test_they_cannot_list_who_it_is_shared_with(self):
        self.assertRefused(self.client.get(self.shares_url))

    def test_they_cannot_share_it_further(self):
        for body in (
            {"user": self.stranger.pk, "permission": "rw"},
            # Already shared with them: saying so would list the shares one by one.
            {"user": self.other.pk},
            {},
        ):
            with self.subTest(body=body):
                self.assertRefused(
                    self.client.post(self.shares_url, body, format="json")
                )
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})

    def test_they_cannot_change_a_share_not_even_their_own(self):
        for share in (self.share, self.others_share):
            with self.subTest(share=share.shared_with.username):
                self.assertRefused(
                    self.client.patch(
                        self.share_url(share), {"permission": "rw"}, format="json"
                    )
                )
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})

    def test_they_cannot_remove_a_share(self):
        for share in (self.share, self.others_share):
            with self.subTest(share=share.shared_with.username):
                self.assertRefused(self.client.delete(self.share_url(share)))
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})


class ShareOutOfReachTests(ShareResourceFixture):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.stranger)

    def assertLikeAnUnknownOne(self, call, hidden_url, absent_url):
        hidden = call(hidden_url)
        absent = call(absent_url)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_share_of_a_file_out_of_reach_answers_like_an_unknown_one(self):
        ghost = self.share_url(uuid.uuid4())
        for label, call in (
            ("patch", lambda url: self.client.patch(url, {"permission": "rw"}, "json")),
            ("delete", self.client.delete),
        ):
            with self.subTest(method=label):
                self.assertLikeAnUnknownOne(
                    call, self.share_url(self.others_share), ghost
                )
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})

    def test_the_shares_of_a_file_out_of_reach_answer_like_an_unknown_file(self):
        ghost = f"/api/v1/files/{uuid.uuid4()}/shares"
        for label, call in (
            ("get", self.client.get),
            (
                "post",
                lambda url: self.client.post(url, {"user": self.stranger.pk}, "json"),
            ),
        ):
            with self.subTest(method=label):
                self.assertLikeAnUnknownOne(call, self.shares_url, ghost)
        self.assertNotIn("stranger", self.permissions())

    def test_a_share_of_a_trashed_file_is_gone_with_it(self):
        trash.soft_delete(self.file, acting_user=self.owner)
        self.client.force_authenticate(self.owner)

        self.assertLikeAnUnknownOne(
            lambda url: self.client.patch(url, {"permission": "rw"}, "json"),
            self.share_url(self.others_share),
            self.share_url(uuid.uuid4()),
        )


class ShareManagerTests(ShareResourceFixture):
    def test_a_group_member_shares_a_file_of_the_group(self):
        team = Group.objects.create(name="Team")
        self.owner.groups.add(team)
        self.sharee.groups.add(team)
        root = tree.create_folder(self.owner, "Team", group=team)
        plan = tree.create_file(self.owner, "plan.md", parent=root)
        self.client.force_authenticate(self.sharee)
        url = f"/api/v1/files/{plan.uuid}/shares"

        created = self.client.post(url, {"user": self.stranger.pk}, format="json")
        listed = self.client.get(url)

        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(
            [row["user"]["username"] for row in listed.json()], ["stranger"]
        )

    def test_an_unknown_permission_is_refused_under_its_field(self):
        self.client.force_authenticate(self.owner)

        response = self.client.patch(
            self.share_url(self.share), {"permission": "admin"}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["permission"])
        self.assertEqual(self.permissions()["sharee"], "rw")
