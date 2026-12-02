"""/api/v1/photos/hidden: what the caller hid from their library."""

import uuid
from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.files.models import FileScan
from workspace.files.services import trash, tree
from workspace.photos.models import HiddenFile
from workspace.photos.queries import library_files
from workspace.photos.services.hidden import hide_files

from .images import make_photo, make_video, upload

User = get_user_model()

URL = "/api/v1/photos/hidden"
BATCH = f"{URL}/batch"
HIDDEN_KEYS = {"uuid", "type", "name", "path", "group", "hidden_at"}


def _at(*args):
    return datetime(*args, tzinfo=UTC)


def _answer(response):
    return response.status_code, response.content


class HiddenApiTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.client.force_login(self.user)
        self.folder = tree.create_folder(owner=self.user, name="Private")
        self.photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))

    def tearDown(self):
        cache.clear()

    def hidden(self, user=None):
        return set(
            HiddenFile.objects.filter(owner=user or self.user).values_list(
                "file_id", flat=True
            )
        )

    def batch(self, action, uuids):
        return self.client.post(
            BATCH,
            {"action": action, "uuids": [str(pk) for pk in uuids]},
            content_type="application/json",
        )

    def family_picnic(self):
        """A photo of a group folder the user hid, then left the group of."""
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        self.bob.groups.add(family)
        group_root = tree.create_folder(owner=self.bob, name="Family", group=family)
        picnic = make_photo(self.bob, "picnic.jpg", _at(2024, 5, 5), parent=group_root)
        hide_files(self.user, [group_root, picnic])
        self.user.groups.remove(family)
        return picnic


class HiddenListTests(HiddenApiTestCase):
    def test_login_required(self):
        self.client.logout()

        self.assertIn(self.client.get(URL).status_code, (401, 403))

    def test_lists_what_is_hidden_by_path(self):
        inside = make_photo(self.user, "b.jpg", _at(2024, 7, 15), parent=self.folder)
        hide_files(self.user, [self.photo, inside, self.folder])

        response = self.client.get(URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(e["path"], e["type"]) for e in response.json()],
            [("a.jpg", "media"), ("Private", "folder"), ("Private/b.jpg", "media")],
        )

    def test_an_entry_carries_every_key(self):
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        group_root = tree.create_folder(owner=self.user, name="Family", group=family)
        hide_files(self.user, [self.photo, group_root])

        photo, folder = self.client.get(URL).json()

        self.assertEqual(set(photo), HIDDEN_KEYS)
        self.assertEqual(set(folder), HIDDEN_KEYS)
        self.assertEqual(
            {key: photo[key] for key in ("uuid", "type", "name", "path", "group")},
            {
                "uuid": str(self.photo.pk),
                "type": "media",
                "name": "a.jpg",
                "path": "a.jpg",
                "group": None,
            },
        )
        self.assertTrue(photo["hidden_at"].endswith("Z"))
        self.assertEqual(folder["uuid"], str(group_root.pk))
        self.assertEqual(folder["group"], {"id": family.pk, "name": "Family"})

    def test_type_narrows_to_folders_or_to_media(self):
        clip = make_video(self.user, "clip.webm", _at(2024, 7, 16))
        hide_files(self.user, [self.photo, self.folder, clip])

        def names(**query):
            response = self.client.get(URL, query)
            self.assertEqual(response.status_code, 200, response.content)
            return [entry["name"] for entry in response.json()]

        self.assertEqual(names(type="folder"), ["Private"])
        self.assertEqual(names(type="media"), ["a.jpg", "clip.webm"])
        self.assertEqual(names(type="folder,media"), ["a.jpg", "clip.webm", "Private"])

    def test_an_unknown_type_is_refused(self):
        response = self.client.get(URL, {"type": "photo"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("type", response.json())

    def test_pages_with_limit_and_offset(self):
        hide_files(self.user, [self.photo, self.folder])

        first = self.client.get(URL, {"limit": 1, "count": "true"})
        last = self.client.get(URL, {"limit": 1, "offset": 1})

        self.assertEqual([e["name"] for e in first.json()], ["a.jpg"])
        self.assertEqual((first["X-Has-More"], first["X-Total-Count"]), ("true", "2"))
        self.assertEqual([e["name"] for e in last.json()], ["Private"])
        self.assertEqual(last["X-Has-More"], "false")

    def test_what_someone_else_hid_is_not_listed(self):
        hide_files(self.bob, [make_photo(self.bob, "b.jpg", _at(2024, 7, 14))])

        self.assertEqual(self.client.get(URL).json(), [])

    def test_what_is_out_of_reach_by_now_is_left_out(self):
        self.family_picnic()
        trashed = tree.create_folder(owner=self.user, name="Old")
        hide_files(self.user, [trashed, self.photo])
        trash.soft_delete(trashed, acting_user=self.user)

        names = [entry["name"] for entry in self.client.get(URL).json()]

        self.assertEqual(names, ["a.jpg"])


class HiddenLinkTests(HiddenApiTestCase):
    def url(self, file_uuid):
        return f"{URL}/{file_uuid}"

    def test_put_hides_a_photo_or_a_folder(self):
        for file_obj in (self.photo, self.folder):
            response = self.client.put(self.url(file_obj.pk))

            self.assertEqual(_answer(response), (204, b""))
        self.assertEqual(self.hidden(), {self.photo.pk, self.folder.pk})
        self.assertNotIn(self.photo, library_files(self.user))

    def test_hiding_again_changes_nothing(self):
        self.client.put(self.url(self.photo.pk))
        first = HiddenFile.objects.get()

        response = self.client.put(self.url(self.photo.pk))

        self.assertEqual(response.status_code, 204)
        self.assertEqual(HiddenFile.objects.get().pk, first.pk)

    def test_delete_brings_it_back(self):
        hide_files(self.user, [self.photo, self.folder])

        response = self.client.delete(self.url(self.photo.pk))

        self.assertEqual(_answer(response), (204, b""))
        self.assertEqual(self.hidden(), {self.folder.pk})

    def test_bringing_back_what_is_not_hidden_changes_nothing(self):
        response = self.client.delete(self.url(self.photo.pk))

        self.assertEqual(response.status_code, 204)

    def test_a_file_that_is_no_photo_is_not_found(self):
        notes = upload(self.user, "notes.txt", b"hello")

        response = self.client.put(self.url(notes.pk))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.hidden(), set())

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        theirs = make_photo(self.bob, "b.jpg", _at(2024, 7, 14))
        HiddenFile.objects.create(owner=self.bob, file=theirs)

        for method in ("put", "delete"):
            with self.subTest(method=method):
                call = getattr(self.client, method)
                hidden = call(self.url(theirs.pk))
                absent = call(self.url(uuid.uuid4()))

                self.assertEqual(hidden.status_code, 404)
                self.assertEqual(_answer(hidden), _answer(absent))
        self.assertEqual(self.hidden(), set())
        self.assertEqual(self.hidden(self.bob), {theirs.pk})

    def test_a_file_of_a_group_one_left_answers_like_an_unknown_one(self):
        picnic = self.family_picnic()

        hidden = self.client.delete(self.url(picnic.pk))
        absent = self.client.delete(self.url(uuid.uuid4()))

        self.assertEqual(_answer(hidden), _answer(absent))
        self.assertIn(picnic.pk, self.hidden())

    def test_unhiding_never_touches_another_users_rows(self):
        hide_files(self.user, [self.photo])
        HiddenFile.objects.create(owner=self.bob, file=self.photo)

        self.client.delete(self.url(self.photo.pk))

        self.assertEqual(self.hidden(), set())
        self.assertTrue(HiddenFile.objects.filter(owner=self.bob).exists())


class HiddenBatchTests(HiddenApiTestCase):
    def test_hide_answers_what_is_now_hidden(self):
        hide_files(self.user, [self.folder])

        response = self.batch("hide", [self.photo.pk, self.folder.pk])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(e["uuid"], e["type"]) for e in response.json()],
            [(str(self.photo.pk), "media"), (str(self.folder.pk), "folder")],
        )
        self.assertEqual(set(response.json()[0]), HIDDEN_KEYS)
        self.assertEqual(self.hidden(), {self.photo.pk, self.folder.pk})

    def test_a_file_out_of_reach_refuses_the_whole_batch(self):
        theirs = make_photo(self.bob, "b.jpg", _at(2024, 7, 14))

        response = self.batch("hide", [self.photo.pk, theirs.pk])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"uuids": [f"Item {theirs.pk} does not exist or is out of your reach."]},
        )
        self.assertEqual(self.hidden(), set())

    def test_a_file_that_is_no_photo_is_refused(self):
        notes = upload(self.user, "notes.txt", b"hello")

        response = self.batch("hide", [notes.pk])

        self.assertEqual(response.status_code, 400)
        self.assertIn("uuids", response.json())

    def test_a_malformed_body_is_refused(self):
        photo = str(self.photo.pk)
        for body, field in (
            ({}, "action"),
            ({"uuids": [photo]}, "action"),
            ({"action": "remove", "uuids": [photo]}, "action"),
            ({"action": "hide"}, "uuids"),
            ({"action": "hide", "uuids": []}, "uuids"),
            ({"action": "hide", "uuids": ["nope"]}, "uuids"),
            ({"action": "hide", "uuids": [photo, photo]}, "uuids"),
        ):
            response = self.client.post(BATCH, body, content_type="application/json")

            self.assertEqual(response.status_code, 400, body)
            self.assertIn(field, response.json(), body)
        self.assertEqual(self.hidden(), set())

    def test_unhide_answers_the_photos_named_as_the_library_reads_them(self):
        hide_files(self.user, [self.photo, self.folder])

        response = self.batch("unhide", [self.photo.pk, self.folder.pk])

        # A folder is no photo: it is left out of the answer.
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(m["uuid"], m["is_hidden"]) for m in response.json()],
            [(str(self.photo.pk), False)],
        )
        media = self.client.get(f"/api/v1/photos/media/{self.photo.pk}").json()
        self.assertEqual(response.json()[0], media)
        self.assertEqual(self.hidden(), set())

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_a_quarantined_photo_brought_back_is_answered_as_the_library_reads_it(self):
        hide_files(self.user, [self.photo])
        FileScan.objects.create(
            file=self.photo,
            status=FileScan.Status.INFECTED,
            content_hash=self.photo.content_hash,
            scanned_at=timezone.now(),
        )

        response = self.batch("unhide", [self.photo.pk])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
        media = self.client.get(f"/api/v1/photos/media/{self.photo.pk}")
        self.assertEqual(media.status_code, 404)
        self.assertEqual(self.hidden(), set())

    def test_a_photo_brought_back_under_a_hidden_folder_still_reads_hidden(self):
        inside = make_photo(self.user, "b.jpg", _at(2024, 7, 15), parent=self.folder)
        hide_files(self.user, [self.folder, inside, self.photo])

        response = self.batch("unhide", [inside.pk, self.photo.pk])

        # What the page needs to keep the tile of a photo its folder hides.
        self.assertEqual(
            [(m["uuid"], m["is_hidden"]) for m in response.json()],
            [(str(inside.pk), True), (str(self.photo.pk), False)],
        )
        self.assertEqual(self.hidden(), {self.folder.pk})
        self.assertNotIn(inside, library_files(self.user))

    def test_unhiding_a_file_of_a_group_one_left_answers_like_an_unknown_one(self):
        picnic = self.family_picnic()
        nothing = uuid.uuid4()

        hidden = self.batch("unhide", [picnic.pk])
        absent = self.batch("unhide", [nothing])

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(hidden.status_code, absent.status_code)
        self.assertEqual(
            hidden.content.decode().replace(str(picnic.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        self.assertIn(picnic.pk, self.hidden())

    def test_unhiding_never_touches_another_users_rows(self):
        hide_files(self.user, [self.photo])
        HiddenFile.objects.create(owner=self.bob, file=self.photo)

        self.batch("unhide", [self.photo.pk])

        self.assertTrue(HiddenFile.objects.filter(owner=self.bob).exists())
