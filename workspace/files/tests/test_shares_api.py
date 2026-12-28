"""A share as a resource: who may list, create, change and remove one.

What each kind of target answers is pinned with the target itself
(``test_sharing``, ``test_sharing_groups``, ``test_sharing_projects``).
"""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from rest_framework.test import APITestCase

from workspace.files.models import FileEvent, FileShare
from workspace.files.queries import (
    FilePermission,
    can_access,
    get_permission,
    shared_files_qs,
)
from workspace.files.services import trash, tree
from workspace.files.views.context import reachable_node
from workspace.notifications.models import Notification
from workspace.projects.models import Project, ProjectMember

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

    def test_they_are_listed_their_own_share_alone(self):
        response = self.client.get(self.shares_url)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [row["uuid"] for row in response.json()], [str(self.share.uuid)]
        )
        self.assertNotIn("other", response.content.decode())

    def test_asking_for_the_share_of_someone_else_finds_nothing(self):
        for params in ({"user": self.other.pk}, {"user_username": "other"}):
            with self.subTest(params=params):
                response = self.client.get(self.shares_url, params)
                self.assertEqual((response.status_code, response.json()), (200, []))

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

    def test_they_cannot_change_their_own_share(self):
        self.assertRefused(
            self.client.patch(
                self.share_url(self.share), {"permission": "ro"}, format="json"
            )
        )
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})

    def test_a_share_of_someone_else_answers_like_an_unknown_one(self):
        for label, call in (
            ("patch", lambda url: self.client.patch(url, {"permission": "rw"}, "json")),
            ("delete", self.client.delete),
        ):
            with self.subTest(method=label):
                hidden = call(self.share_url(self.others_share))
                absent = call(self.share_url(uuid.uuid4()))
                self.assertEqual(hidden.status_code, 404)
                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (absent.status_code, absent.content),
                )
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})

    def test_they_remove_the_share_that_names_them(self):
        response = self.client.delete(self.share_url(self.share))

        self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(self.permissions(), {"other": "ro"})
        # Nobody else took it from them: there is nothing to tell them.
        self.assertFalse(Notification.objects.exists())


class RemoveOwnShareTests(ShareResourceFixture):
    """A recipient gives up the share that names them, and nothing else."""

    def remove(self, user, share):
        self.client.force_authenticate(user)
        return self.client.delete(self.share_url(share))

    def listed(self, caller, **params):
        self.client.force_authenticate(caller)
        response = self.client.get(self.shares_url, params)
        self.assertEqual(response.status_code, 200, response.content)
        return [row["uuid"] for row in response.json()]

    def offered(self, user):
        self.client.force_authenticate(user)
        answer = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(self.file.uuid)]},
            format="json",
        ).json()
        return "remove_own_share" in answer["files"][str(self.file.uuid)]

    def test_a_recipient_drops_the_file_whatever_the_share_allows(self):
        for user, share in (
            (self.sharee, self.share),
            (self.other, self.others_share),
        ):
            with self.subTest(user=user.username):
                self.assertTrue(self.offered(user))
                self.assertIn(self.file, shared_files_qs(user))

                response = self.remove(user, share)

                self.assertEqual(response.status_code, 204, response.content)
                self.assertNotIn(self.file, shared_files_qs(user))
                self.assertFalse(can_access(user, self.file))
        self.assertTrue(can_access(self.owner, self.file))

    def test_the_other_shares_stay_and_the_history_says_who_did_it(self):
        self.remove(self.sharee, self.share)

        self.assertEqual(self.permissions(), {"other": "ro"})
        event = FileEvent.objects.get(file=self.file, action="unshared")
        self.assertEqual(event.actor, self.sharee)
        self.assertEqual(event.metadata["shared_with_id"], self.sharee.pk)
        self.assertFalse(Notification.objects.exists())

    def test_the_timeline_tells_it_from_a_revoked_access(self):
        self.remove(self.sharee, self.share)
        self.client.force_authenticate(self.owner)
        self.client.delete(self.share_url(self.others_share))
        self.client.force_login(self.owner)

        html = self.client.get(f"/files/{self.file.uuid}/events").content.decode()

        self.assertEqual(html.count("removed this from their shares"), 1)
        self.assertEqual(html.count("'s access"), 1)

    def test_the_owner_has_no_share_of_their_own(self):
        self.assertFalse(self.offered(self.owner))
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})

    def test_a_group_or_project_share_follows_membership(self):
        team = Group.objects.create(name="Team")
        self.stranger.groups.add(team)
        project = Project.objects.create(
            name="Launch", key="LCH", created_by=self.owner
        )
        ProjectMember.objects.create(project=project, user=self.stranger)
        for target in ({"shared_with_group": team}, {"shared_with_project": project}):
            with self.subTest(target=next(iter(target))):
                share = FileShare.objects.create(
                    file=self.file, shared_by=self.owner, **target
                )
                self.assertTrue(can_access(self.stranger, self.file))

                self.assertFalse(self.offered(self.stranger))
                self.assertEqual(self.listed(self.stranger), [])
                self.assertEqual(self.remove(self.stranger, share).status_code, 404)

                self.assertTrue(FileShare.objects.filter(pk=share.pk).exists())
                share.delete()

    def test_the_share_of_a_group_stays(self):
        team = Group.objects.create(name="Team")
        self.sharee.groups.add(team)
        FileShare.objects.create(
            file=self.file, shared_by=self.owner, shared_with_group=team
        )

        self.assertEqual(self.remove(self.sharee, self.share).status_code, 204)

        self.assertEqual(get_permission(self.sharee, self.file), FilePermission.VIEW)
        self.assertFalse(self.offered(self.sharee))

    def test_a_share_removed_already_answers_like_an_unknown_one(self):
        self.remove(self.sharee, self.share)

        self.assertFalse(self.offered(self.sharee))
        again = self.remove(self.sharee, self.share)
        absent = self.remove(self.sharee, uuid.uuid4())
        self.assertEqual(again.status_code, 404)
        self.assertEqual(
            (again.status_code, again.content), (absent.status_code, absent.content)
        )

    def test_someone_who_manages_the_file_finds_their_own_share(self):
        """A group's member, also named by a share: theirs is told apart."""
        team = Group.objects.create(name="Team")
        self.owner.groups.add(team)
        self.sharee.groups.add(team)
        root = tree.create_folder(self.owner, "Team", group=team)
        self.file = tree.create_file(self.owner, "plan.md", parent=root)
        self.shares_url = f"/api/v1/files/{self.file.uuid}/shares"
        own = self._share(self.sharee, FileShare.Permission.READ_ONLY)
        others = self._share(self.other, FileShare.Permission.READ_ONLY)

        self.assertEqual(self.listed(self.sharee), [str(own.uuid), str(others.uuid)])
        self.assertEqual(self.listed(self.sharee, user="me"), [str(own.uuid)])
        self.assertEqual(self.remove(self.sharee, own).status_code, 204)
        self.assertEqual(self.permissions(), {"other": "ro"})
        self.assertFalse(Notification.objects.exists())

    def test_a_trashed_file_keeps_its_shares(self):
        trash.soft_delete(self.file, acting_user=self.owner)

        self.assertFalse(self.offered(self.sharee))
        self.assertEqual(self.remove(self.sharee, self.share).status_code, 404)
        # The share is there again once the owner restores the file.
        self.assertEqual(self.permissions(), {"sharee": "rw", "other": "ro"})


class ShareChangedMeanwhileTests(ShareResourceFixture):
    """A request acts on the share it names, never on what replaced it."""

    def while_served(self, change):
        """Run *change* once the view has read the share, before it acts."""

        def reached(*args):
            answer = reachable_node(*args)
            change()
            return answer

        return patch("workspace.files.views.shares.reachable_node", reached)

    def reissue(self):
        self.share.delete()
        self.reissued = self._share(self.sharee, FileShare.Permission.READ_ONLY)

    def test_a_removal_spares_the_share_made_since(self):
        for user in (self.sharee, self.owner):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user)
                with self.while_served(self.reissue):
                    response = self.client.delete(self.share_url(self.share))

                self.assertEqual(response.status_code, 404, response.content)
                self.assertTrue(FileShare.objects.filter(pk=self.reissued.pk).exists())
                self.share = self.reissued
        self.assertFalse(FileEvent.objects.filter(action="unshared").exists())
        self.assertFalse(Notification.objects.exists())

    def test_a_share_removed_twice_at_once_is_gone_for_the_second(self):
        self.client.force_authenticate(self.sharee)
        with self.while_served(self.share.delete):
            response = self.client.delete(self.share_url(self.share))

        self.assertEqual(response.status_code, 404, response.content)

    def test_a_permission_change_never_grants_a_removed_share_again(self):
        self.client.force_authenticate(self.owner)
        with self.while_served(self.share.delete):
            response = self.client.patch(
                self.share_url(self.share), {"permission": "ro"}, "json"
            )

        self.assertEqual(response.status_code, 404, response.content)
        self.assertEqual(self.permissions(), {"other": "ro"})
        self.assertFalse(Notification.objects.exists())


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


class ShareeRenameTests(ShareResourceFixture):
    def test_a_refused_rename_does_not_tell_which_names_are_taken(self):
        folder = tree.create_folder(self.owner, "Private")
        self.file = tree.create_file(
            self.owner,
            "shared.txt",
            parent=folder,
            content=ContentFile(b"hello", name="shared.txt"),
        )
        tree.create_file(
            self.owner,
            "secret.txt",
            parent=folder,
            content=ContentFile(b"secret", name="secret.txt"),
        )
        self._share(self.other, FileShare.Permission.READ_ONLY)
        self._share(self.sharee, FileShare.Permission.READ_WRITE)
        url = f"/api/v1/files/{self.file.uuid}"
        for user in (self.other, self.sharee):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user)
                taken, free = (
                    self.client.patch(url, {"name": name}, format="json")
                    for name in ("secret.txt", "nothing-there.txt")
                )
                self.assertEqual(free.status_code, 403, free.content)
                self.assertEqual(
                    (taken.status_code, taken.content), (free.status_code, free.content)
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
