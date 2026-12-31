import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile

from workspace.files.services import trash, tree
from workspace.users.tests.settings_api import SettingsApiTestCase

# What notes.js holds as its defaults and sends back whole, the two folders
# aside: they are null until the page has created them.
PAGE_PREFERENCES = {
    "showTags": True,
    "compactList": False,
    "showFolders": True,
    "showJournal": True,
    "journalCalendar": False,
    "showGroupFolders": True,
    "defaultView": "all",
    "sortBy": "modified",
    "confirmBeforeDelete": True,
    "hiddenItems": [],
    "showHidden": False,
}


class NotesSettingsTests(SettingsApiTestCase):
    module = "notes"

    def test_the_preferences_the_page_sends_are_stored_whole(self):
        folders = {
            "defaultFolderUuid": str(tree.create_folder(self.user, "Memos").pk),
            "journalFolderUuid": str(tree.create_folder(self.user, "Diary").pk),
        }
        self.assertAccepts(
            "preferences",
            [
                PAGE_PREFERENCES,
                {**PAGE_PREFERENCES, **folders, "hiddenItems": [str(uuid.uuid4())]},
            ],
        )

    def test_a_folder_not_chosen_yet_is_left_out(self):
        sent = {
            **PAGE_PREFERENCES,
            "defaultFolderUuid": None,
            "journalFolderUuid": None,
        }
        self.assertEqual(self.put("preferences", sent).status_code, 200)
        self.assertEqual(self.stored()["preferences"], PAGE_PREFERENCES)

    def test_a_preference_takes_the_values_its_control_offers(self):
        self.assertRefuses(
            "preferences",
            [
                {"defaultView": "kanban"},
                {"sortBy": "mood"},
                {"journalCalendar": "open"},
                {"journalFolderUuid": "the usual one"},
                {"hiddenItems": ["not-a-uuid"]},
                {"hiddenItems": "all"},
                ["journal"],
            ],
        )

    def test_a_folder_that_is_not_a_personal_one_is_refused(self):
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        bob = get_user_model().objects.create_user(username="bob", password="p")
        trashed = tree.create_folder(self.user, "Old")
        trash.soft_delete(trashed, acting_user=self.user)
        unusable = {
            "group": tree.create_folder(self.user, "Shared", group=family).pk,
            "someone else's": tree.create_folder(bob, "Private").pk,
            "file": tree.create_file(
                self.user, "a.md", content=ContentFile(b"x", name="a.md")
            ).pk,
            "trashed": trashed.pk,
            "unknown": uuid.uuid4(),
        }

        for option in ("defaultFolderUuid", "journalFolderUuid"):
            answers = set()
            for kind, folder in unusable.items():
                with self.subTest(option=option, kind=kind):
                    response = self.put("preferences", {option: str(folder)})

                    self.assertEqual(response.status_code, 400)
                    self.assertIn(
                        "Choose one of your personal folders.",
                        response.content.decode(),
                    )
                    answers.add(response.content)
            # Nothing tells a folder out of reach from one that does not exist.
            self.assertEqual(len(answers), 1)
        self.assertNotIn("preferences", self.stored())

    def test_a_stored_folder_gone_since_does_not_block_the_other_options(self):
        folder = tree.create_folder(self.user, "Memos")
        chosen = {"defaultFolderUuid": str(folder.pk)}
        self.assertEqual(self.put("preferences", chosen).status_code, 200)
        trash.soft_delete(folder, acting_user=self.user)

        self.assertAccepts("preferences", [{**chosen, "showTags": False}])
