import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.models import File
from workspace.files.services import trash, tree
from workspace.photos.services.import_folder import (
    ensure_import_folder,
    import_folder,
)
from workspace.users.services.settings import get_setting, set_setting

User = get_user_model()

API = "/api/v1/photos/import-folder"
ENSURE = f"{API}/ensure"


class ImportFolderTestCase(IsolatedMediaRootMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def _root_pictures_folders(self):
        return File.objects.filter(
            owner=self.user,
            parent__isnull=True,
            name="Pictures",
            node_type=File.NodeType.FOLDER,
            deleted_at__isnull=True,
        )


class ImportFolderServiceTests(ImportFolderTestCase):
    def test_reading_it_never_creates_the_default_folder(self):
        self.assertIsNone(import_folder(self.user))

        self.assertFalse(self._root_pictures_folders().exists())

    def test_ensuring_it_creates_the_default_folder_once(self):
        first = ensure_import_folder(self.user)
        second = ensure_import_folder(self.user)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(self._root_pictures_folders().count(), 1)
        self.assertEqual(
            get_setting(self.user, "photos", "import_folder"), str(first.pk)
        )

    def test_ensuring_an_existing_folder_opens_no_transaction(self):
        # As every import does but the first. On SQLite a transaction takes
        # the write lock at BEGIN, held while the settings come from the cache.
        ensure_import_folder(self.user)

        with CaptureQueriesContext(connection) as queries:
            ensure_import_folder(self.user)

        statements = [query["sql"] for query in queries.captured_queries]
        self.assertEqual(
            [sql for sql in statements if not sql.lstrip().startswith("SELECT")], []
        )

    def test_an_existing_pictures_folder_is_reused(self):
        existing = tree.create_folder(self.user, "Pictures")

        self.assertEqual(ensure_import_folder(self.user).pk, existing.pk)
        self.assertEqual(self._root_pictures_folders().count(), 1)

    def test_a_pictures_folder_in_another_case_is_reused(self):
        existing = tree.create_folder(self.user, "pictures")

        self.assertEqual(import_folder(self.user), existing)
        self.assertEqual(ensure_import_folder(self.user), existing)

    def test_a_trashed_chosen_folder_falls_back_to_the_default_one(self):
        chosen = tree.create_folder(self.user, "Camera")
        set_setting(self.user, "photos", "import_folder", str(chosen.pk))
        trash.soft_delete(chosen, acting_user=self.user)

        self.assertIsNone(import_folder(self.user))
        self.assertEqual(ensure_import_folder(self.user).name, "Pictures")

    def test_a_malformed_stored_value_falls_back_to_the_default_one(self):
        set_setting(self.user, "photos", "import_folder", "not-a-uuid")

        self.assertIsNone(import_folder(self.user))


class ImportFolderLanguageTests(ImportFolderTestCase):
    def setUp(self):
        super().setUp()
        set_setting(self.user, "core", "language", "fr")

    def test_the_default_folder_is_created_in_the_users_language(self):
        folder = ensure_import_folder(self.user)

        self.assertEqual(folder.name, "Images")
        self.assertFalse(self._root_pictures_folders().exists())

    def test_the_default_folder_is_shown_in_the_users_language_before_it_exists(self):
        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "Images")
        self.assertIsNone(response.json()["folder"])

    def test_a_language_change_keeps_the_folder_created_before(self):
        folder = ensure_import_folder(self.user)
        set_setting(self.user, "core", "language", "en")

        self.assertEqual(ensure_import_folder(self.user).pk, folder.pk)
        self.assertFalse(self._root_pictures_folders().exists())


class ImportFolderApiTests(ImportFolderTestCase):
    def put(self, body):
        return self.client.put(API, body, content_type="application/json")

    def test_login_required(self):
        self.client.logout()

        self.assertIn(self.client.get(API).status_code, (401, 403))
        self.assertIn(self.client.post(ENSURE).status_code, (401, 403))
        self.assertIn(self.put({"folder": str(uuid.uuid4())}).status_code, (401, 403))

    def test_get_names_the_default_folder_without_creating_it(self):
        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "folder": None,
                "name": "Pictures",
                "path": "Pictures",
                "group": None,
                "dav_path": "/My Files/Pictures",
            },
        )
        self.assertFalse(self._root_pictures_folders().exists())

    def test_ensure_creates_the_default_folder_once(self):
        response = self.client.post(ENSURE)

        self.assertEqual(response.status_code, 200)
        folder = self._root_pictures_folders().get()
        self.assertEqual(
            response.json(),
            {
                "folder": {"uuid": str(folder.pk), "name": "Pictures"},
                "name": "Pictures",
                "path": "Pictures",
                "group": None,
                "dav_path": "/My Files/Pictures",
            },
        )
        self.assertEqual(self.client.post(ENSURE).json(), response.json())
        self.assertEqual(self.client.get(API).json(), response.json())
        self.assertEqual(self._root_pictures_folders().count(), 1)

    def test_a_file_holding_the_default_name_does_not_stop_an_import(self):
        tree.create_file(
            self.user, "Pictures", content=ContentFile(b"x", name="Pictures")
        )
        announced = self.client.get(API).json()

        response = self.client.post(ENSURE)

        self.assertEqual(response.status_code, 200)
        created = response.json()
        self.assertEqual(created["name"], "Pictures (Copy)")
        self.assertEqual(announced, {**created, "folder": None})
        self.assertEqual(self.client.post(ENSURE).json(), created)

    def test_put_chooses_a_personal_folder(self):
        camera = tree.create_folder(self.user, "Camera")
        roll = tree.create_folder(self.user, "Roll", parent=camera)

        response = self.put({"folder": str(roll.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "folder": {"uuid": str(roll.pk), "name": "Roll"},
                "name": "Roll",
                "path": "Camera/Roll",
                "group": None,
                "dav_path": "/My Files/Camera/Roll",
            },
        )
        self.assertEqual(self.client.get(API).json(), response.json())
        self.assertEqual(
            self.client.post(ENSURE).json()["folder"]["uuid"], str(roll.pk)
        )
        self.assertFalse(self._root_pictures_folders().exists())

    def test_put_chooses_a_folder_of_one_of_the_users_groups(self):
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        shared = tree.create_folder(self.bob, "Holidays", group=family)

        response = self.put({"folder": str(shared.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["group"], {"id": family.pk, "name": "Family"})
        self.assertIsNone(response.json()["dav_path"])

    def test_put_refuses_a_folder_the_user_cannot_add_files_to(self):
        others = tree.create_folder(self.bob, "Private")
        a_file = tree.create_file(
            self.user, "note.txt", content=ContentFile(b"x", name="note.txt")
        )

        for value in (str(others.pk), str(a_file.pk), "not-a-uuid", None):
            with self.subTest(value=value):
                response = self.put({"folder": value})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["folder"])
        self.assertIsNone(get_setting(self.user, "photos", "import_folder"))

    def test_a_folder_out_of_reach_is_refused_like_an_unknown_one(self):
        others = tree.create_folder(self.bob, "Private")
        nothing = uuid.uuid4()

        hidden = self.put({"folder": str(others.pk)})
        absent = self.put({"folder": str(nothing)})

        self.assertEqual(
            hidden.json(),
            {"folder": ["This item does not exist or is out of your reach."]},
        )
        self.assertEqual(
            hidden.content.decode().replace(str(others.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )

    def test_put_refuses_a_body_that_is_not_an_object(self):
        folder = tree.create_folder(self.user, "Camera")

        for body in ([str(folder.pk)], "Camera", 1, {}):
            with self.subTest(body=body):
                response = self.put(body)

                self.assertEqual(response.status_code, 400)
        self.assertIsNone(get_setting(self.user, "photos", "import_folder"))


class ImportFolderPageTests(ImportFolderTestCase):
    def test_the_page_embeds_the_import_folder_without_creating_it(self):
        response = self.client.get("/photos")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["import_folder"]["path"], "Pictures")
        self.assertContains(response, 'id="photos-import-folder-data"')
        self.assertFalse(self._root_pictures_folders().exists())
