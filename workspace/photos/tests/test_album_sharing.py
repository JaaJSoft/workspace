"""Sharing albums: who can open one, in which role, and what they see and
may do in it. The endpoints of the shares are in test_album_shares_api.py."""

from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.files.models import File
from workspace.files.queries import get_permission
from workspace.files.services.sharing import share_file
from workspace.photos.actions import AlbumActionRegistry
from workspace.photos.models import Album, AlbumItem, AlbumShare, HiddenFile
from workspace.photos.queries import (
    CONTRIBUTOR,
    MANAGER,
    OWNER,
    VIEWER,
    album_files,
    album_members,
    album_roles,
    direct_share_album_ids,
    get_album_role,
    link_files,
    shared_albums,
    user_albums,
)
from workspace.photos.services.album_sharing import (
    change_share_role,
    leave_album,
    remove_share,
    share_album,
)
from workspace.photos.services.albums import add_items, create_album
from workspace.projects.models import Project, ProjectMember

from .images import make_photo

User = get_user_model()

API = "/api/v1/photos/albums"

# SQLite binds 32766 parameters per statement at most; lowered to this, a
# few dozen ids are as many as a large group's members.
PARAMETER_LIMIT = 50


def _at(day):
    return datetime(2024, 7, day, 12, tzinfo=UTC)


class SharingTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.carol = User.objects.create_user(username="carol", password="p")
        self.outsider = User.objects.create_user(username="outsider", password="p")
        self.photo = make_photo(self.owner, "beach.jpg", _at(14))
        self.album = create_album(self.owner, "Trip", files=[self.photo])

    def tearDown(self):
        cache.clear()

    def share(self, role=AlbumShare.Role.VIEWER, **target):
        target = target or {"user": self.bob}
        return share_album(self.album, role=role, acting_user=self.owner, **target)

    def large_group(self):
        """A group of more users than PARAMETER_LIMIT, and those users."""
        team = Group.objects.create(name="Everyone")
        users = User.objects.bulk_create(
            User(username=f"member-{i}") for i in range(PARAMETER_LIMIT + 1)
        )
        team.user_set.add(*users)
        return team, users


class AlbumRoleTests(SharingTestCase):
    def test_owner_and_outsider(self):
        self.assertEqual(get_album_role(self.owner, self.album), OWNER)
        self.assertIsNone(get_album_role(self.outsider, self.album))

    def test_a_share_grants_its_role(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)

        self.assertEqual(get_album_role(self.bob, self.album), CONTRIBUTOR)
        self.assertIn(self.album, user_albums(self.bob))
        self.assertIn(self.album, shared_albums(self.bob))
        self.assertNotIn(self.album, shared_albums(self.owner))

    def test_group_share_follows_membership(self):
        team = Group.objects.create(name="Team")
        self.share(AlbumShare.Role.VIEWER, group=team)
        self.assertIsNone(get_album_role(self.bob, self.album))

        self.bob.groups.add(team)
        self.assertEqual(get_album_role(self.bob, self.album), VIEWER)

        self.bob.groups.remove(team)
        self.assertIsNone(get_album_role(self.bob, self.album))

    def test_project_share_follows_membership(self):
        project = Project.objects.create(
            name="Website", created_by=self.carol, key="P1"
        )
        self.share(AlbumShare.Role.CONTRIBUTOR, project=project)
        self.assertIsNone(get_album_role(self.bob, self.album))

        ProjectMember.objects.create(project=project, user=self.bob)
        self.assertEqual(get_album_role(self.bob, self.album), CONTRIBUTOR)

    def test_the_highest_role_wins(self):
        team = Group.objects.create(name="Team")
        self.bob.groups.add(team)
        self.share(AlbumShare.Role.VIEWER)
        self.share(AlbumShare.Role.MANAGER, group=team)

        self.assertEqual(get_album_role(self.bob, self.album), MANAGER)
        self.assertEqual(
            album_roles(self.bob, [self.album]), {self.album.uuid: MANAGER}
        )

    def test_album_roles_in_bulk(self):
        other = create_album(self.carol, "Carol's")
        share_album(
            other, role=AlbumShare.Role.VIEWER, acting_user=self.carol, user=self.bob
        )
        self.share(AlbumShare.Role.CONTRIBUTOR)
        mine = create_album(self.bob, "Mine")
        nobody = create_album(self.outsider, "Private")

        roles = album_roles(self.bob, [self.album, other, mine, nobody])

        self.assertEqual(
            roles,
            {self.album.uuid: CONTRIBUTOR, other.uuid: VIEWER, mine.uuid: OWNER},
        )

    def test_group_album_gives_its_members_the_owner_role(self):
        team = Group.objects.create(name="Team")
        self.bob.groups.add(team)
        album = Album.objects.create(owner=self.owner, group=team, title="Team")

        self.assertEqual(get_album_role(self.bob, album), OWNER)
        self.assertEqual(album_roles(self.bob, [album]), {album.uuid: OWNER})
        self.assertIsNone(get_album_role(self.owner, album))

    def test_direct_shares_are_the_ones_one_can_leave(self):
        team = Group.objects.create(name="Team")
        self.carol.groups.add(team)
        self.share(AlbumShare.Role.VIEWER)
        self.share(AlbumShare.Role.VIEWER, group=team)

        self.assertEqual(
            direct_share_album_ids(self.bob, [self.album]), {self.album.uuid}
        )
        self.assertEqual(direct_share_album_ids(self.carol, [self.album]), set())

    def test_members_of_every_kind(self):
        team = Group.objects.create(name="Team")
        self.carol.groups.add(team)
        project = Project.objects.create(
            name="Website", created_by=self.carol, key="P2"
        )
        member = User.objects.create_user(username="dev", password="p")
        ProjectMember.objects.create(project=project, user=member)
        gone = User.objects.create_user(username="gone", password="p", is_active=False)
        self.share(AlbumShare.Role.VIEWER)
        self.share(AlbumShare.Role.VIEWER, group=team)
        self.share(AlbumShare.Role.VIEWER, project=project)
        self.share(AlbumShare.Role.VIEWER, user=gone)

        self.assertEqual(
            set(album_members(self.album).values_list("username", flat=True)),
            {"owner", "bob", "carol", "dev"},
        )

    def test_members_of_a_group_larger_than_a_statement_binds(self):
        team, users = self.large_group()
        self.share(AlbumShare.Role.VIEWER, group=team)

        with sqlite_parameter_limit(PARAMETER_LIMIT):
            members = set(album_members(self.album).values_list("pk", flat=True))

        self.assertEqual(members, {self.owner.pk, *(user.pk for user in users)})


class AlbumVisibilityTests(SharingTestCase):
    """What a member sees: the items their contributors vouch for."""

    def test_a_member_sees_the_owners_photos_they_cannot_open_in_files(self):
        self.share()

        self.assertIsNone(get_permission(self.bob, self.photo))
        self.assertEqual(list(album_files(self.bob, self.album)), [self.photo])

    def test_an_outsider_sees_nothing(self):
        self.assertEqual(list(album_files(self.outsider, self.album)), [])

    def test_a_trashed_photo_leaves_the_album_and_comes_back_on_restore(self):
        self.share()
        File.objects.filter(pk=self.photo.pk).update(deleted_at=timezone.now())
        self.assertEqual(list(album_files(self.bob, self.album)), [])
        self.assertEqual(list(link_files(self.album)), [])

        File.objects.filter(pk=self.photo.pk).update(deleted_at=None)
        self.assertEqual(list(album_files(self.bob, self.album)), [self.photo])

    def test_a_hard_deleted_photo_takes_its_item_along(self):
        File.objects.filter(pk=self.photo.pk).delete()

        self.assertFalse(AlbumItem.objects.filter(album=self.album).exists())

    def test_a_photo_shared_with_the_owner_only_stays_theirs(self):
        # The owner may put a photo Carol shared with them in their album;
        # it is not theirs to pass on, so Bob never sees it.
        carols = make_photo(self.carol, "carol.jpg", _at(15))
        share_file(
            carols, target_user=self.owner, permission="ro", acting_user=self.carol
        )
        add_items(self.album, [carols], added_by=self.owner)
        self.share()

        self.assertEqual(set(album_files(self.owner, self.album)), {self.photo, carols})
        self.assertEqual(list(album_files(self.bob, self.album)), [self.photo])
        self.assertEqual(list(link_files(self.album)), [self.photo])

    def test_a_member_who_can_open_the_photo_sees_it_anyway(self):
        carols = make_photo(self.carol, "carol.jpg", _at(15))
        share_file(
            carols, target_user=self.owner, permission="ro", acting_user=self.carol
        )
        share_file(
            carols, target_user=self.bob, permission="ro", acting_user=self.carol
        )
        add_items(self.album, [carols], added_by=self.owner)
        self.share()

        self.assertEqual(set(album_files(self.bob, self.album)), {self.photo, carols})

    def test_a_group_photo_is_vouched_for_while_its_contributor_is_in_the_group(self):
        team = Group.objects.create(name="Team")
        self.owner.groups.add(team)
        group_photo = make_photo(self.owner, "team.jpg", _at(16))
        File.objects.filter(pk=group_photo.pk).update(group=team)
        add_items(self.album, [group_photo], added_by=self.owner)
        self.share()
        self.assertIn(group_photo, album_files(self.bob, self.album))

        self.owner.groups.remove(team)
        self.assertNotIn(group_photo, album_files(self.bob, self.album))

    def test_contributions_stay_after_their_contributor_leaves(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        bobs = make_photo(self.bob, "bob.jpg", _at(17))
        add_items(self.album, [bobs], added_by=self.bob)

        leave_album(self.album, self.bob)

        self.assertIn(bobs, album_files(self.owner, self.album))

    def test_leaving_may_take_the_contributions_along(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        bobs = make_photo(self.bob, "bob.jpg", _at(17))
        add_items(self.album, [bobs], added_by=self.bob)

        self.assertTrue(leave_album(self.album, self.bob, remove_items=True))

        self.assertNotIn(bobs, album_files(self.owner, self.album))
        self.assertIn(self.photo, album_files(self.owner, self.album))

    def test_an_item_whose_contributor_is_gone_is_vouched_for_by_nobody(self):
        self.share()
        AlbumItem.objects.filter(album=self.album).update(added_by=None)

        self.assertEqual(list(album_files(self.bob, self.album)), [])
        self.assertEqual(list(album_files(self.owner, self.album)), [self.photo])

    def test_what_a_member_hid_stays_hidden_for_them_alone(self):
        self.share()
        HiddenFile.objects.create(owner=self.owner, file=self.photo)

        self.assertEqual(list(album_files(self.owner, self.album)), [])
        self.assertEqual(list(album_files(self.bob, self.album)), [self.photo])


class RoleActionMatrixTests(SharingTestCase):
    """Which album action each role is offered: the menus and the endpoints
    both read this."""

    EXPECTED = {
        OWNER: {
            "rename",
            "edit_description",
            "change_sort",
            "add_items",
            "remove_items",
            "set_cover",
            "share",
            "download",
            "delete",
        },
        MANAGER: {
            "rename",
            "edit_description",
            "change_sort",
            "add_items",
            "remove_items",
            "set_cover",
            "share",
            "download",
            "delete",
            "leave",
        },
        CONTRIBUTOR: {"add_items", "remove_items", "download", "leave"},
        VIEWER: {"download", "leave"},
        None: set(),
    }

    def actions(self, role, *, direct=True):
        return {
            a["id"]
            for a in AlbumActionRegistry.get_available_actions(
                self.bob, self.album, role=role, direct=direct
            )
        }

    def test_each_role(self):
        for role, expected in self.EXPECTED.items():
            with self.subTest(role=role):
                self.assertEqual(self.actions(role), expected)

    def test_reorder_needs_manual_order_and_a_manager(self):
        self.album.sort_mode = Album.SortMode.MANUAL
        for role in (OWNER, MANAGER):
            self.assertIn("reorder", self.actions(role))
        for role in (CONTRIBUTOR, VIEWER):
            self.assertNotIn("reorder", self.actions(role))

    def test_a_viewer_only_downloads_while_the_album_allows_it(self):
        self.album.allow_download = False

        self.assertNotIn("download", self.actions(VIEWER))
        self.assertIn("download", self.actions(CONTRIBUTOR))

    def test_only_a_share_by_name_can_be_left(self):
        self.assertNotIn("leave", self.actions(VIEWER, direct=False))


class LeaveApiTests(SharingTestCase):
    def test_leave_a_direct_share(self):
        self.share()
        self.client.force_login(self.bob)

        response = self.client.post(
            f"{API}/{self.album.uuid}/leave", {}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 204)
        self.assertIsNone(get_album_role(self.bob, self.album))

    def test_leave_with_the_photos_one_added(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        bobs = make_photo(self.bob, "bob.jpg", _at(17))
        add_items(self.album, [bobs], added_by=self.bob)
        self.client.force_login(self.bob)

        self.client.post(
            f"{API}/{self.album.uuid}/leave",
            {"remove_items": True},
            content_type="application/json",
        )

        self.assertFalse(AlbumItem.objects.filter(file=bobs).exists())

    def test_neither_the_owner_nor_a_group_member_can_leave(self):
        team = Group.objects.create(name="Team")
        self.carol.groups.add(team)
        self.share(AlbumShare.Role.VIEWER, group=team)
        for user in (self.owner, self.carol):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.post(f"{API}/{self.album.uuid}/leave")
                self.assertEqual(response.status_code, 403)


class MemberItemsApiTests(SharingTestCase):
    """Adding and removing photos as an invited member."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.bob)

    def batch(self, action, files):
        return self.client.post(
            f"{API}/{self.album.uuid}/items/batch",
            {"action": action, "uuids": [str(f.uuid) for f in files]},
            content_type="application/json",
        )

    def test_a_contributor_adds_their_own_photos(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        bobs = make_photo(self.bob, "bob.jpg", _at(17))

        response = self.batch("add", [bobs])

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["uuid"] for item in response.json()], [str(bobs.pk)])
        self.assertEqual(AlbumItem.objects.get(file=bobs).added_by, self.bob)

    def test_a_contributor_cannot_add_a_photo_shared_with_them(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        carols = make_photo(self.carol, "carol.jpg", _at(18))
        share_file(
            carols, target_user=self.bob, permission="ro", acting_user=self.carol
        )

        response = self.batch("add", [carols])

        self.assertEqual(response.status_code, 400)
        self.assertIn("uuids", response.json())
        self.assertFalse(AlbumItem.objects.filter(file=carols).exists())

    def test_a_viewer_cannot_add(self):
        self.share(AlbumShare.Role.VIEWER)
        bobs = make_photo(self.bob, "bob.jpg", _at(17))

        self.assertEqual(self.batch("add", [bobs]).status_code, 403)

    def test_a_contributor_removes_what_they_added_and_nothing_else(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        bobs = make_photo(self.bob, "bob.jpg", _at(17))
        add_items(self.album, [bobs], added_by=self.bob)

        self.assertEqual(self.batch("remove", [bobs, self.photo]).status_code, 403)
        self.assertTrue(AlbumItem.objects.filter(file=bobs).exists())
        self.assertEqual(self.batch("remove", [bobs]).status_code, 204)
        self.assertFalse(AlbumItem.objects.filter(file=bobs).exists())
        self.assertTrue(AlbumItem.objects.filter(file=self.photo).exists())

    def test_a_manager_removes_any_photo(self):
        self.share(AlbumShare.Role.MANAGER)

        self.assertEqual(self.batch("remove", [self.photo]).status_code, 204)
        self.assertFalse(AlbumItem.objects.filter(file=self.photo).exists())

    def test_a_viewer_cannot_remove(self):
        self.share(AlbumShare.Role.VIEWER)

        self.assertEqual(self.batch("remove", [self.photo]).status_code, 403)
        self.assertTrue(AlbumItem.objects.filter(file=self.photo).exists())

    def test_a_manager_edits_and_a_contributor_does_not(self):
        contributor = self.share(AlbumShare.Role.CONTRIBUTOR)
        url = f"{API}/{self.album.uuid}"
        body = {"title": "Renamed"}

        refused = self.client.patch(url, body, content_type="application/json")
        change_share_role(contributor, AlbumShare.Role.MANAGER, acting_user=self.owner)
        accepted = self.client.patch(url, body, content_type="application/json")

        self.assertEqual(refused.status_code, 403)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["role"], "manager")

    def test_the_download_setting_answers_to_the_share_action(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        url = f"{API}/{self.album.uuid}"
        body = {"allow_download": False}

        self.assertEqual(
            self.client.patch(url, body, content_type="application/json").status_code,
            403,
        )
        self.client.force_login(self.owner)
        response = self.client.patch(url, body, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.album.refresh_from_db()
        self.assertFalse(self.album.allow_download)

    def test_the_album_list_names_the_role(self):
        self.share(AlbumShare.Role.CONTRIBUTOR)
        File.objects.filter(pk=self.photo.pk).update(has_thumbnail=True)

        data = self.client.get(API).json()

        self.assertEqual(
            [(a["title"], a["role"], a["owner"]["username"]) for a in data],
            [("Trip", "contributor", "owner")],
        )
        self.assertEqual(
            data[0]["cover_url"],
            f"{API}/{self.album.uuid}/items/{self.photo.uuid}/thumbnail",
        )


class ShareServiceTests(SharingTestCase):
    def test_the_service_wants_exactly_one_target(self):
        for target in ({}, {"user": self.bob, "group": Group(name="Team")}):
            with self.assertRaises(ValueError):
                share_album(self.album, role="viewer", acting_user=self.owner, **target)

    def test_a_target_already_there_keeps_the_share_it_has(self):
        first = self.share(AlbumShare.Role.VIEWER)

        again = self.share(AlbumShare.Role.MANAGER)

        self.assertEqual(again.pk, first.pk)
        self.assertEqual(AlbumShare.objects.get().role, "viewer")

    def test_removing_a_share_keeps_what_its_target_added(self):
        share = self.share(AlbumShare.Role.CONTRIBUTOR)
        bobs = make_photo(self.bob, "bob.jpg", _at(17))
        add_items(self.album, [bobs], added_by=self.bob)

        remove_share(share, acting_user=self.owner)

        self.assertIsNone(get_album_role(self.bob, self.album))
        self.assertIn(bobs, album_files(self.owner, self.album))


class ShareNotificationPatchTests(SharingTestCase):
    def test_sharing_with_a_user_without_an_account_left_notifies_nobody(self):
        self.bob.is_active = False
        self.bob.save(update_fields=["is_active"])

        with patch(
            "workspace.photos.services.album_notifications.notify_many"
        ) as notify_many:
            self.share()

        notify_many.assert_not_called()
