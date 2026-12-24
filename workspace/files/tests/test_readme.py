"""The README shown above a folder's listing and on its public link."""

from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.files.models import File, FileScan, FileShareLink
from workspace.files.services import tree
from workspace.files.services.readme import (
    README_MAX_BYTES,
    find_readme,
    readme_version,
)
from workspace.files.services.sharing import create_share_link
from workspace.files.tests.plans import instance_walks

User = get_user_model()

BLOCKING = {
    "FILES_MALWARE_SCAN_ENABLED": True,
    "FILES_MALWARE_ON_DETECTION": "block",
}


def write_readme(owner, parent, content=b"# Welcome\n\nThe house rules.", name=None):
    name = name or "README.md"
    return tree.create_file(
        owner,
        name,
        parent=parent,
        content=ContentFile(content, name=name),
        mime_type="text/markdown",
    )


class ReadmeVersionTests(TestCase):
    def test_it_follows_the_content(self):
        user = User.objects.create_user(username="alice", password="pw")
        readme = write_readme(user, tree.create_folder(user, "Docs"))
        before = readme_version(readme)
        File.objects.filter(pk=readme.pk).update(content_hash="other")
        readme.refresh_from_db()
        self.assertNotEqual(readme_version(readme), before)
        self.assertEqual(readme_version(None), "")


class FolderPageReadmeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.folder = tree.create_folder(self.user, "Docs")
        self.client.force_login(self.user)

    def _open(self, folder=None, **params):
        return self.client.get(f"/files/{(folder or self.folder).uuid}", params)

    def test_the_readme_is_rendered_above_the_listing(self):
        write_readme(self.user, self.folder)
        page = self._open().content.decode()
        self.assertIn("The house rules.", page)
        self.assertLess(page.index("house"), page.index('id="listing-body"'))

    def test_it_is_what_the_markdown_viewer_renders_read_only(self):
        write_readme(self.user, self.folder)
        html = self._open().context["readme_html"]
        self.assertIn("markdownViewerCrepe()", html)
        self.assertIn("canEdit: false", html)

    def test_past_the_cap_the_box_says_so(self):
        write_readme(self.user, self.folder, b"house" + b"a" * README_MAX_BYTES)
        response = self._open()
        self.assertContains(response, "Too large to show here.")
        self.assertNotContains(response, "house")

    def test_nothing_shows_for_an_empty_one(self):
        write_readme(self.user, self.folder, b"")
        self.assertIsNone(self._open().context["readme"])

    def test_a_vanished_blob_leaves_the_folder_open(self):
        readme = write_readme(self.user, self.folder)
        readme.content.storage.delete(readme.content.name)
        response = self._open()
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["readme"])

    def test_its_text_cannot_leave_the_script_that_carries_it(self):
        write_readme(self.user, self.folder, b"</script><img src=x onerror=x()>'")
        page = self._open().content.decode()
        self.assertNotIn("<img src=x", page)

    def test_its_name_is_matched_in_any_case(self):
        write_readme(self.user, self.folder, name="ReadMe.MD")
        self.assertContains(self._open(), "The house rules.")

    def test_a_folder_without_one_shows_nothing_more(self):
        write_readme(
            self.user, tree.create_folder(self.user, "Sub", parent=self.folder)
        )
        write_readme(self.user, None)
        # A row alone: a directory left on disk would stand in other tests' way.
        File.objects.create(
            owner=self.user,
            name="README.md",
            node_type=File.NodeType.FOLDER,
            parent=self.folder,
        )
        response = self._open()
        self.assertIsNone(response.context["readme"])
        self.assertNotContains(response, "house")

    def test_a_trashed_readme_is_gone(self):
        readme = write_readme(self.user, self.folder)
        File.objects.filter(pk=readme.pk).update(deleted_at=timezone.now())
        self.assertIsNone(self._open().context["readme"])

    def test_a_member_reads_the_one_of_a_group_folder(self):
        group = Group.objects.create(name="Team")
        other = User.objects.create_user(username="bob", password="pw")
        self.user.groups.add(group)
        other.groups.add(group)
        root = File.objects.create(
            owner=other, group=group, name="Team", node_type=File.NodeType.FOLDER
        )
        readme = write_readme(other, root)
        self.assertEqual(readme.group, group)
        self.assertContains(self._open(root), "The house rules.")

    def test_someone_who_cannot_open_the_folder_reads_nothing(self):
        write_readme(self.user, self.folder)
        self.client.force_login(User.objects.create_user(username="eve", password="pw"))
        self.assertEqual(self._open().status_code, 404)

    @override_settings(**BLOCKING)
    def test_a_quarantined_readme_is_not_shown(self):
        readme = write_readme(self.user, self.folder)
        FileScan.objects.update_or_create(
            file=readme,
            defaults={
                "status": FileScan.Status.INFECTED,
                "scanned_at": timezone.now(),
            },
        )
        response = self._open()
        self.assertNotContains(response, "house")
        self.assertEqual(response.context["readme_version"], "")

    def test_a_refresh_of_a_few_rows_names_the_readme(self):
        readme = write_readme(self.user, self.folder)
        response = self.client.get(
            f"/files/{self.folder.uuid}",
            {"nodes": str(readme.uuid)},
            HTTP_X_ALPINE_REQUEST="true",
        )
        self.assertContains(response, f'data-readme-version="{readme_version(readme)}"')
        self.assertNotContains(response, "house")

    @skipUnless(connection.vendor == "sqlite", "SQLite query plans")
    def test_it_is_looked_up_among_the_children_of_the_folder(self):
        write_readme(self.user, self.folder)
        children = File.objects.filter(
            owner=self.user,
            group__isnull=True,
            deleted_at__isnull=True,
            parent=self.folder,
        )
        self.assertEqual(instance_walks(lambda: find_readme(children)), [])


class PublicLinkReadmeTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="alice", password="pw")
        self.folder = tree.create_folder(self.owner, "Delivery")
        self.readme = write_readme(self.owner, self.folder)

    def _open(self, mode, params=None, **options):
        link = create_share_link(
            self.folder, acting_user=self.owner, mode=mode, **options
        )
        return self.client.get(f"/files/shared/{link.token}", params or {})

    def test_a_readable_link_shows_it(self):
        for mode in (FileShareLink.Mode.READ, FileShareLink.Mode.BOTH):
            with self.subTest(mode=mode):
                page = self._open(mode).content.decode()
                self.assertIn("The house rules.", page)
                self.assertLess(page.index("house"), page.index('id="shared-listing"'))

    def test_an_upload_only_link_does_not(self):
        response = self._open(FileShareLink.Mode.DROP)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "house")
        self.assertNotContains(response, "README")

    def test_a_locked_link_does_not(self):
        response = self._open(FileShareLink.Mode.READ, password="secret-word")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "house")

    def test_a_subfolder_shows_its_own(self):
        sub = tree.create_folder(self.owner, "Sub", parent=self.folder)
        write_readme(self.owner, sub, b"About the annex.")
        response = self._open(FileShareLink.Mode.READ, {"node": str(sub.uuid)})
        self.assertContains(response, "About the annex.")
        self.assertNotContains(response, "house")

    def test_a_search_shows_its_results_alone(self):
        response = self._open(FileShareLink.Mode.READ, {"q": "read"})
        self.assertContains(response, "README.md")
        self.assertNotContains(response, "house")

    @override_settings(**BLOCKING)
    def test_a_quarantined_readme_is_not_shown(self):
        FileScan.objects.update_or_create(
            file=self.readme,
            defaults={
                "status": FileScan.Status.INFECTED,
                "scanned_at": timezone.now(),
            },
        )
        self.assertNotContains(self._open(FileShareLink.Mode.READ), "house")
