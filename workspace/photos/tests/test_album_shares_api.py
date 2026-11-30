"""The shares of an album as a resource: listed and created under the album,
changed and removed at /api/v1/photos/albums/shares/{uuid}."""

import uuid

from django.contrib.auth.models import Group

from workspace.notifications.models import Notification
from workspace.photos.models import Album, AlbumShare
from workspace.photos.queries import VIEWER, get_album_role
from workspace.photos.services.album_sharing import share_album
from workspace.photos.services.albums import create_album
from workspace.projects.models import Project, ProjectMember
from workspace.users.models import GroupVisibility

from .test_album_sharing import API, SharingTestCase

SHARE_KEYS = {"uuid", "role", "user", "group", "project", "created_at"}


def _answer(response):
    return response.status_code, response.content


class SharesApiTestCase(SharingTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def url(self, album=None):
        return f"{API}/{(album or self.album).uuid}/shares"

    def share_url(self, share_uuid):
        return f"{API}/shares/{share_uuid}"

    def post(self, body, album=None):
        return self.client.post(self.url(album), body, content_type="application/json")

    def patch(self, share_uuid, body):
        return self.client.patch(
            self.share_url(share_uuid), body, content_type="application/json"
        )

    def delete(self, share_uuid):
        return self.client.delete(self.share_url(share_uuid))

    def project(self, key, *members, created_by=None):
        project = Project.objects.create(
            name=f"Project {key}", created_by=created_by or self.owner, key=key
        )
        for member in members:
            ProjectMember.objects.create(project=project, user=member)
        return project


class ShareCreateTests(SharesApiTestCase):
    def test_share_with_a_user_notifies_them(self):
        response = self.post({"user": self.bob.pk, "role": "contributor"})

        self.assertEqual(response.status_code, 201)
        share = AlbumShare.objects.get(album=self.album)
        self.assertEqual((share.shared_with, share.shared_by), (self.bob, self.owner))
        data = response.json()
        self.assertEqual(set(data), SHARE_KEYS)
        self.assertEqual(
            (data["uuid"], data["role"], data["group"], data["project"]),
            (str(share.pk), "contributor", None, None),
        )
        self.assertEqual(
            data["user"],
            {
                "id": self.bob.pk,
                "username": "bob",
                "first_name": "",
                "last_name": "",
                "avatar_url": f"/api/v1/users/{self.bob.pk}/avatar",
            },
        )
        self.assertTrue(data["created_at"].endswith("Z"))
        notification = Notification.objects.get(recipient=self.bob)
        self.assertEqual(notification.album, self.album)
        self.assertIn('shared the album "Trip"', notification.title)
        self.assertEqual(notification.url, f"/photos/albums/{self.album.uuid}")

    def test_share_with_a_group_notifies_its_members_but_the_sharer(self):
        team = Group.objects.create(name="Team")
        self.bob.groups.add(team)
        self.carol.groups.add(team)
        self.owner.groups.add(team)

        response = self.post({"group": team.pk, "role": "viewer"})

        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data["group"], {"id": team.pk, "name": "Team"})
        self.assertEqual((data["user"], data["project"]), (None, None))
        self.assertEqual(
            set(Notification.objects.values_list("recipient__username", flat=True)),
            {"bob", "carol"},
        )

    def test_share_with_a_project_the_caller_can_open(self):
        project = self.project("P3", self.owner, self.bob)
        other = self.project("P4", created_by=self.carol)

        ok = self.post({"project": str(project.uuid), "role": "viewer"})
        refused = self.post({"project": str(other.uuid), "role": "viewer"})
        absent = self.post({"project": str(uuid.uuid4()), "role": "viewer"})

        self.assertEqual(ok.status_code, 201)
        self.assertEqual(
            ok.json()["project"],
            {"uuid": str(project.uuid), "name": "Project P3", "key": "P3"},
        )
        self.assertEqual((ok.json()["user"], ok.json()["group"]), (None, None))
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(list(refused.json()), ["project"])
        self.assertEqual(list(absent.json()), ["project"])
        self.assertEqual(get_album_role(self.bob, self.album), VIEWER)
        self.assertEqual(AlbumShare.objects.count(), 1)

    def test_a_target_already_there_is_refused_on_its_field(self):
        team = Group.objects.create(name="Team")
        self.owner.groups.add(team)
        project = self.project("P6", self.owner)
        self.share(user=self.bob)
        self.share(group=team)
        self.share(project=project)

        for field, value in (
            ("user", self.bob.pk),
            ("group", team.pk),
            ("project", str(project.uuid)),
        ):
            response = self.post({field: value, "role": "manager"})

            self.assertEqual(response.status_code, 400, field)
            self.assertEqual(
                response.json(), {field: ["The album is already shared with them."]}
            )
        self.assertEqual(AlbumShare.objects.count(), 3)
        self.assertFalse(AlbumShare.objects.filter(role="manager").exists())

    def test_sharing_with_oneself_is_refused(self):
        response = self.post({"user": self.owner.pk, "role": "viewer"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"user": ["Cannot share with yourself."]})

    def test_the_owner_cannot_be_made_a_member(self):
        self.share(AlbumShare.Role.MANAGER)
        self.client.force_login(self.bob)

        response = self.post({"user": self.owner.pk, "role": "viewer"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"user": ["The owner already holds the album."]}
        )

    def test_who_created_a_group_album_can_be_invited_to_it(self):
        # A group album is its members': the row's owner holds nothing once
        # out of the group.
        team = Group.objects.create(name="Team")
        self.bob.groups.add(team)
        album = Album.objects.create(owner=self.owner, group=team, title="Team")
        self.client.force_login(self.bob)

        response = self.post({"user": self.owner.pk, "role": "viewer"}, album)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(get_album_role(self.owner, album), VIEWER)

    def test_refusals(self):
        team = Group.objects.create(name="Team")
        self.owner.groups.add(team)
        cases = [
            ({"user": 999999, "role": "viewer"}, "user"),
            ({"user": "bob", "role": "viewer"}, "user"),
            ({"group": 999999, "role": "viewer"}, "group"),
            ({"project": "nope", "role": "viewer"}, "project"),
            ({"user": self.bob.pk, "role": "owner"}, "role"),
            ({"user": self.bob.pk}, "role"),
            ({"user": self.bob.pk, "group": team.pk, "role": "viewer"}, None),
            ({"role": "viewer"}, None),
            ({"user": None, "role": "viewer"}, None),
        ]
        for body, field in cases:
            with self.subTest(body=body):
                response = self.post(body)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), [field or "non_field_errors"])
        self.assertFalse(AlbumShare.objects.exists())

    def test_a_deactivated_user_answers_like_an_unknown_one(self):
        self.bob.is_active = False
        self.bob.save(update_fields=["is_active"])

        hidden = self.post({"user": self.bob.pk, "role": "viewer"})
        absent = self.post({"user": 999999, "role": "viewer"})

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.content.replace(str(self.bob.pk).encode(), b"X"),
            absent.content.replace(b"999999", b"X"),
        )
        self.assertFalse(AlbumShare.objects.exists())

    def test_a_manager_shares_further(self):
        self.share(AlbumShare.Role.MANAGER)
        self.client.force_login(self.bob)

        response = self.post({"user": self.carol.pk, "role": "viewer"})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(get_album_role(self.carol, self.album), VIEWER)

    def test_the_first_share_starts_the_notification_clock(self):
        self.assertIsNone(self.album.notified_at)

        self.post({"user": self.bob.pk, "role": "viewer"})

        self.album.refresh_from_db()
        self.assertIsNotNone(self.album.notified_at)


class ShareListTests(SharesApiTestCase):
    def test_lists_the_shares_as_a_bare_array_oldest_first(self):
        team = Group.objects.create(name="Team")
        self.share(AlbumShare.Role.CONTRIBUTOR)
        self.share(AlbumShare.Role.VIEWER, group=team)

        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            [(s["role"], s["user"] and s["user"]["username"]) for s in data],
            [("contributor", "bob"), ("viewer", None)],
        )
        self.assertEqual(data[1]["group"], {"id": team.pk, "name": "Team"})
        for share in data:
            self.assertEqual(set(share), SHARE_KEYS)

    def test_the_list_is_neither_paged_nor_kept_by_a_cache(self):
        self.share(user=self.bob)
        self.share(user=self.carol)

        response = self.client.get(self.url(), {"limit": 1})

        self.assertEqual(len(response.json()), 2)
        self.assertNotIn("X-Has-More", response)
        self.assertIn("no-store", response["Cache-Control"])

    def test_who_holds_the_album_is_read_on_the_album(self):
        team = Group.objects.create(name="Team")
        self.owner.groups.add(team)
        album = Album.objects.create(owner=self.owner, group=team, title="Team")

        shares = self.client.get(self.url(album)).json()
        read = self.client.get(f"{API}/{album.uuid}").json()

        self.assertEqual(shares, [])
        self.assertEqual(read["group"], {"id": team.pk, "name": "Team"})
        self.assertEqual(read["owner"]["username"], "owner")

    def test_every_member_reads_the_list_but_only_managers_change_it(self):
        share = self.share(AlbumShare.Role.CONTRIBUTOR)
        self.client.force_login(self.bob)

        self.assertEqual(self.client.get(self.url()).status_code, 200)
        for response in (
            self.post({"user": self.carol.pk, "role": "viewer"}),
            self.patch(share.pk, {"role": "manager"}),
            self.delete(share.pk),
        ):
            self.assertEqual(response.status_code, 403)
            self.assertIn("detail", response.json())
        share.refresh_from_db()
        self.assertEqual(share.role, "contributor")
        self.assertEqual(AlbumShare.objects.count(), 1)

    def test_an_outsider_gets_a_404(self):
        self.client.force_login(self.outsider)

        self.assertEqual(self.client.get(self.url()).status_code, 404)
        self.assertEqual(
            self.post({"user": self.carol.pk, "role": "viewer"}).status_code, 404
        )


class ShareDetailTests(SharesApiTestCase):
    def test_changing_a_role_notifies_without_a_second_share(self):
        share = self.share()

        response = self.patch(share.pk, {"role": "manager"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), SHARE_KEYS)
        self.assertEqual(
            (response.json()["uuid"], response.json()["role"]),
            (str(share.pk), "manager"),
        )
        self.assertEqual(response.json()["user"]["username"], "bob")
        self.assertEqual(AlbumShare.objects.get().role, "manager")
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.bob, title__contains="now a manager"
            ).exists()
        )

    def test_the_same_role_again_notifies_nobody(self):
        share = self.share()
        Notification.objects.all().delete()

        self.assertEqual(self.patch(share.pk, {"role": "viewer"}).status_code, 200)
        self.assertEqual(self.patch(share.pk, {}).status_code, 200)
        self.assertFalse(Notification.objects.exists())

    def test_a_role_that_is_none_is_refused(self):
        share = self.share()

        for role in ("owner", None, ""):
            response = self.patch(share.pk, {"role": role})

            self.assertEqual(response.status_code, 400, role)
            self.assertEqual(list(response.json()), ["role"])
        share.refresh_from_db()
        self.assertEqual(share.role, "viewer")

    def test_the_target_cannot_be_changed(self):
        share = self.share()

        response = self.patch(share.pk, {"user": self.carol.pk})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"user": ["This cannot be changed once set."]}
        )
        share.refresh_from_db()
        self.assertEqual(share.shared_with, self.bob)

    def test_put_is_not_offered(self):
        share = self.share()

        response = self.client.put(
            self.share_url(share.pk),
            {"role": "manager"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 405)

    def test_remove_a_member_notifies_them(self):
        share = self.share()
        Notification.objects.all().delete()

        response = self.delete(share.pk)

        self.assertEqual(_answer(response), (204, b""))
        self.assertIsNone(get_album_role(self.bob, self.album))
        self.assertIn("removed you", Notification.objects.get(recipient=self.bob).title)
        self.assertEqual(self.delete(share.pk).status_code, 404)

    def test_a_deactivated_member_is_removed_but_never_added(self):
        share = self.share()
        self.bob.is_active = False
        self.bob.save(update_fields=["is_active"])

        response = self.delete(share.pk)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(AlbumShare.objects.filter(album=self.album).exists())
        added = self.post({"user": self.bob.pk, "role": "viewer"})
        self.assertEqual(added.status_code, 400)
        self.assertEqual(list(added.json()), ["user"])

    def test_remove_a_project(self):
        project = self.project("P5", self.owner, self.bob)
        share = self.share(AlbumShare.Role.VIEWER, project=project)

        response = self.delete(share.pk)

        self.assertEqual(response.status_code, 204)
        self.assertIsNone(get_album_role(self.bob, self.album))

    def test_a_share_of_an_album_out_of_reach_answers_like_an_unknown_one(self):
        theirs = create_album(self.outsider, "Private")
        share = share_album(
            theirs, role="viewer", acting_user=self.outsider, user=self.carol
        )

        for method, body in (("patch", {"role": "manager"}), ("delete", None)):
            with self.subTest(method=method):
                call = getattr(self.client, method)
                kwargs = {"content_type": "application/json"} if body else {}
                hidden = call(self.share_url(share.pk), body, **kwargs)
                absent = call(self.share_url(uuid.uuid4()), body, **kwargs)

                self.assertEqual(hidden.status_code, 404)
                self.assertEqual(_answer(hidden), _answer(absent))
        share.refresh_from_db()
        self.assertEqual(share.role, "viewer")

    def test_a_share_cannot_be_read_on_its_own(self):
        share = self.share()

        self.assertEqual(self.client.get(self.share_url(share.pk)).status_code, 405)


class HiddenGroupSharesApiTests(SharesApiTestCase):
    """A hidden group the sharer is not in answers like a group that does
    not exist."""

    def setUp(self):
        super().setUp()
        self.team = Group.objects.create(name="Council")
        self.bob.groups.add(self.team)
        GroupVisibility.objects.create(group=self.team, is_hidden=True)
        gone = Group.objects.create(name="Gone")
        self.missing_id = gone.pk
        gone.delete()

    def test_sharing_with_it_answers_like_a_missing_group(self):
        hidden = self.post({"group": self.team.pk, "role": "viewer"})
        absent = self.post({"group": self.missing_id, "role": "viewer"})

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(hidden.status_code, absent.status_code)
        self.assertEqual(
            hidden.content.replace(f'"{self.team.pk}\\"'.encode(), b"X"),
            absent.content.replace(f'"{self.missing_id}\\"'.encode(), b"X"),
        )
        self.assertFalse(AlbumShare.objects.exists())

    def test_a_member_shares_with_it(self):
        self.owner.groups.add(self.team)

        response = self.post({"group": self.team.pk, "role": "viewer"})

        self.assertEqual(response.status_code, 201)

    def test_a_share_made_before_leaving_it_can_still_be_removed(self):
        share = self.share(group=self.team)

        response = self.delete(share.pk)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(AlbumShare.objects.exists())
