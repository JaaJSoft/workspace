from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.tests.agents import tool_context
from workspace.common.dav.auth import clear_auth_cache
from workspace.common.tests.wsgi import served_in_test
from workspace.files.models import File, FileScan
from workspace.files.search import search_files
from workspace.files.services import tree
from workspace.files.services.content_writes import replace_content_from
from workspace.files.services.search_index import index_file
from workspace.files.services.transfers import Outcome, copy_item
from workspace.files.tests.operations import outcome_of, run_operation
from workspace.files.tests.test_actions import actions_of
from workspace.photos.tests.images import png_bytes

User = get_user_model()
BLOCKING = {
    "FILES_MALWARE_SCAN_ENABLED": True,
    "FILES_MALWARE_ON_DETECTION": "block",
}
FLAGGING = {
    "FILES_MALWARE_SCAN_ENABLED": True,
    "FILES_MALWARE_ON_DETECTION": "flag",
}
FAIL_CLOSED = {
    "FILES_MALWARE_SCAN_ENABLED": True,
    "FILES_MALWARE_ON_DETECTION": "block",
    "FILES_MALWARE_ON_ERROR": "closed",
}


class RestEnforcementTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="enf", password="p")
        self.client.force_authenticate(user=self.user)
        self.infected = self._file("bad.txt", FileScan.Status.INFECTED, "Unit.Test")
        self.clean = self._file("good.txt", FileScan.Status.CLEAN)

    def _file(self, name, scan_status=None, signature=""):
        f = File(
            owner=self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        f.content = ContentFile(b"body", name=name)
        f.size = 4
        f.save()
        if scan_status is not None:
            FileScan.objects.create(
                file=f,
                status=scan_status,
                signature=signature,
                scanned_at="2026-08-30T12:00:00Z",
            )
        return f

    def _folder_with_children(self):
        folder = File.objects.create(
            owner=self.user, name="Mixed", node_type=File.NodeType.FOLDER
        )
        clean_child = File(
            owner=self.user,
            name="child_good.txt",
            node_type=File.NodeType.FILE,
            parent=folder,
            mime_type="text/plain",
        )
        clean_child.content = ContentFile(b"body", name="child_good.txt")
        clean_child.size = 4
        clean_child.save()
        FileScan.objects.create(
            file=clean_child,
            status=FileScan.Status.CLEAN,
            scanned_at="2026-08-30T12:00:00Z",
        )

        infected_child = File(
            owner=self.user,
            name="child_bad.txt",
            node_type=File.NodeType.FILE,
            parent=folder,
            mime_type="text/plain",
        )
        infected_child.content = ContentFile(b"body", name="child_bad.txt")
        infected_child.size = 4
        infected_child.save()
        FileScan.objects.create(
            file=infected_child,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )
        return folder

    @override_settings(**BLOCKING)
    def test_content_of_an_infected_file_is_forbidden(self):
        resp = self.client.get(f"/api/v1/files/{self.infected.uuid}/content")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("Unit.Test", str(resp.data))

    @override_settings(**BLOCKING)
    def test_download_of_an_infected_file_is_forbidden(self):
        resp = self.client.get(f"/api/v1/files/{self.infected.uuid}/download")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(**BLOCKING)
    def test_thumbnail_of_an_infected_file_is_forbidden(self):
        resp = self.client.get(f"/api/v1/files/{self.infected.uuid}/thumbnail")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(**BLOCKING)
    def test_clean_file_is_unaffected(self):
        resp = self.client.get(f"/api/v1/files/{self.clean.uuid}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    @override_settings(**BLOCKING)
    def test_unscanned_file_is_unaffected(self):
        pending = self._file("pending.txt")
        resp = self.client.get(f"/api/v1/files/{pending.uuid}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    @override_settings(**FLAGGING)
    def test_flag_policy_leaves_the_file_downloadable(self):
        resp = self.client.get(f"/api/v1/files/{self.infected.uuid}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_disabled_scanning_leaves_the_file_downloadable(self):
        resp = self.client.get(f"/api/v1/files/{self.infected.uuid}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    @override_settings(**BLOCKING)
    def test_bulk_download_omits_the_infected_file(self):
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.infected.uuid), str(self.clean.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        archive = b"".join(resp.streaming_content)
        self.assertIn(b"good.txt", archive)
        self.assertNotIn(b"bad.txt", archive)

    @override_settings(**BLOCKING)
    def test_folder_download_omits_the_infected_descendant(self):
        folder = self._folder_with_children()
        resp = self.client.get(f"/api/v1/files/{folder.uuid}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        archive = b"".join(resp.streaming_content)
        self.assertIn(b"child_good.txt", archive)
        self.assertNotIn(b"child_bad.txt", archive)

    @override_settings(**BLOCKING)
    def test_bulk_download_of_a_folder_omits_the_infected_descendant(self):
        folder = self._folder_with_children()
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(folder.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        archive = b"".join(resp.streaming_content)
        self.assertIn(b"child_good.txt", archive)
        self.assertNotIn(b"child_bad.txt", archive)

        # Under 'flag' policy the same descendant must stay in the archive -
        # this is the case that catches a hand-rolled status check creeping
        # into the ZIP path.
        with override_settings(**FLAGGING):
            resp = self.client.post(
                "/api/v1/files/download",
                {"uuids": [str(folder.uuid)]},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            archive = b"".join(resp.streaming_content)
            self.assertIn(b"child_bad.txt", archive)

    @override_settings(**BLOCKING)
    def test_serializer_reports_the_verdict_and_hides_the_viewer(self):
        resp = self.client.get(f"/api/v1/files/{self.infected.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["scan_status"], FileScan.Status.INFECTED)
        self.assertEqual(resp.data["scan_signature"], "Unit.Test")
        self.assertTrue(resp.data["is_quarantined"])
        self.assertFalse(resp.data["is_viewable"])
        self.assertIsNone(resp.data["content_url"])

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_serializer_reports_nothing_when_disabled(self):
        resp = self.client.get(f"/api/v1/files/{self.infected.uuid}")
        self.assertEqual(resp.data["scan_status"], "")

    @override_settings(**BLOCKING)
    def test_actions_endpoint_omits_download_and_view(self):
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(self.infected.uuid)]},
            format="json",
        )
        ids = {a["id"] for a in actions_of(resp.data, str(self.infected.uuid))}
        self.assertNotIn("download", ids)
        self.assertNotIn("view", ids)
        self.assertNotIn("open_new_tab", ids)

    @override_settings(**BLOCKING)
    def test_actions_endpoint_still_offers_them_for_a_clean_file(self):
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(self.clean.uuid)]},
            format="json",
        )
        ids = {a["id"] for a in actions_of(resp.data, str(self.clean.uuid))}
        self.assertIn("download", ids)


class ShareLinkEnforcementTests(APITestCase):
    # Inlined verbatim by TextViewer/MarkdownViewer into the public page, so
    # its absence from the response is what proves the bytes never left.
    MARKER = b"XyzzyPayloadMarker42"

    def setUp(self):
        self.user = User.objects.create_user(username="lnk", password="p")
        self.file = File(
            owner=self.user,
            name="bad.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            type="text/plain",
        )
        self.file.content = ContentFile(self.MARKER, name="bad.txt")
        self.file.size = len(self.MARKER)
        self.file.save()
        FileScan.objects.create(
            file=self.file,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )
        from workspace.files.models import FileShareLink

        self.link = FileShareLink.objects.create(
            file=self.file, created_by=self.user, token="tok-enforcement-1"
        )

    @override_settings(**BLOCKING)
    def test_public_content_is_forbidden(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(**BLOCKING)
    def test_public_download_is_forbidden(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/download")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_public_download_works_when_scanning_is_off(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    @override_settings(**BLOCKING)
    def test_public_page_does_not_inline_the_quarantined_bytes(self):
        """The text viewer embeds the blob in the page itself, so refusing the
        content endpoint is not enough - the page must not carry the bytes."""
        resp = self.client.get(f"/files/shared/{self.link.token}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertNotIn(self.MARKER, resp.content)
        self.assertIn(b"quarantined", resp.content.lower())
        # A page that refuses the preview but still offers the download link
        # would contradict itself, and the API would 403 the click.
        self.assertNotIn(
            f"/api/v1/files/shared/{self.link.token}/download".encode(),
            resp.content,
        )

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_public_page_serves_the_bytes_when_scanning_is_off(self):
        resp = self.client.get(f"/files/shared/{self.link.token}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn(self.MARKER, resp.content)

    @override_settings(**BLOCKING)
    def test_a_quarantined_descendant_reached_via_node_shows_the_card_not_download(
        self,
    ):
        """The quarantine check must key off the resolved ?node= target, not
        off the share link's own root - a quarantined file inside a shared
        folder must not slip through with its viewer and download link
        intact just because the folder itself is clean."""
        from workspace.files.models import FileShareLink

        folder = File.objects.create(
            owner=self.user, name="Folder", node_type=File.NodeType.FOLDER
        )
        self.file.parent = folder
        self.file.save(update_fields=["parent"])
        folder_link = FileShareLink.objects.create(
            file=folder, created_by=self.user, mode=FileShareLink.Mode.READ
        )

        resp = self.client.get(
            f"/files/shared/{folder_link.token}", {"node": str(self.file.uuid)}
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertNotIn(self.MARKER, resp.content)
        self.assertIn(b"quarantined", resp.content.lower())
        self.assertNotIn(
            f"/api/v1/files/shared/{folder_link.token}/download".encode(),
            resp.content,
        )


class WopiEnforcementTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="wop", password="p")
        self.file = File(
            owner=self.user,
            name="bad.docx",
            node_type=File.NodeType.FILE,
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        self.file.content = ContentFile(b"body", name="bad.docx")
        self.file.size = 4
        self.file.save()
        FileScan.objects.create(
            file=self.file,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )

    def _contents_url(self):
        from django.urls import reverse

        from workspace.files.services.wopi.tokens import mint_access_token

        token = mint_access_token(self.user, self.file.uuid, can_write=False)
        url = reverse("wopi-file-contents", kwargs={"uuid": self.file.uuid})
        return f"{url}?access_token={token}"

    @override_settings(**BLOCKING)
    def test_get_file_is_not_found_for_a_quarantined_document(self):
        resp = self.client.get(self._contents_url())
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_get_file_works_when_scanning_is_off(self):
        resp = self.client.get(self._contents_url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)


class FileCardEnforcementTests(APITestCase):
    """The hover popover renders an excerpt of the file's own content, which is
    a preview like any other."""

    MARKER = "XyzzyExcerptMarker99"

    def setUp(self):
        self.user = User.objects.create_user(username="card", password="p")
        self.client.force_login(self.user)

    def _note(self, name, blocked=False):
        f = File(
            owner=self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
        )
        f.content = ContentFile(self.MARKER.encode(), name=name)
        f.size = len(self.MARKER)
        f.save()
        if blocked:
            FileScan.objects.create(
                file=f,
                status=FileScan.Status.INFECTED,
                signature="Unit.Test",
                scanned_at="2026-08-30T12:00:00Z",
            )
        return f

    @override_settings(**BLOCKING)
    def test_card_omits_the_excerpt_of_a_quarantined_file(self):
        blocked = self._note("bad.md", blocked=True)
        resp = self.client.get(f"/files/{blocked.uuid}/card")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertNotIn(self.MARKER.encode(), resp.content)

    @override_settings(**BLOCKING)
    def test_card_still_shows_the_excerpt_of_a_clean_file(self):
        clean = self._note("good.md")
        resp = self.client.get(f"/files/{clean.uuid}/card")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn(self.MARKER.encode(), resp.content)


class AiEnforcementTests(APITestCase):
    """The AI paths hand file bytes to a third-party provider, so the policy
    has to gate them like any other read path."""

    def setUp(self):
        self.user = User.objects.create_user(username="aiq", password="p")
        self.client.force_authenticate(user=self.user)
        self.file = File.objects.create(
            owner=self.user,
            name="photo.png",
            node_type=File.NodeType.FILE,
            mime_type="image/png",
            type="png",
            category="image",
        )
        self.file.content.save("photo.png", ContentFile(png_bytes()))
        FileScan.objects.create(
            file=self.file,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )

    @override_settings(**BLOCKING)
    def test_read_file_tool_refuses_a_quarantined_file(self):
        from workspace.ai.tool_registry import ToolError
        from workspace.files.ai_tools import FilesToolProvider, ReadFileParams

        with self.assertRaises(ToolError) as caught:
            FilesToolProvider().read_file(
                tool_context(user=self.user), ReadFileParams(uuid=self.file.uuid)
            )
        self.assertEqual(caught.exception.reason, "File is quarantined.")

    @override_settings(**BLOCKING, AI_IMAGE_MODEL="test-model", AI_API_KEY="k")
    def test_ai_edit_refuses_a_quarantined_image(self):
        with patch(
            "workspace.ai.services.image.ai_edit_image",
            return_value=b"\x89PNGedited",
        ) as edit:
            resp = self.client.post(
                f"/api/v1/files/{self.file.uuid}/ai-edit",
                {"prompt": "make it blue"},
                format="multipart",
            )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(resp.data["detail"], "File is quarantined.")
        edit.assert_not_called()

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_ai_edit_works_when_scanning_is_off(self):
        with (
            override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="k"),
            patch(
                "workspace.ai.services.image.ai_edit_image",
                return_value=b"\x89PNGedited",
            ),
        ):
            resp = self.client.post(
                f"/api/v1/files/{self.file.uuid}/ai-edit",
                {"prompt": "make it blue"},
                format="multipart",
            )
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)


class SearchExclusionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="srch", password="p")
        self.clean = self._file("quarterly-report.txt")
        self.infected = self._file("quarterly-invoice.txt")
        FileScan.objects.create(
            file=self.infected,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )

    def _file(self, name, mime_type=""):
        f = File(
            owner=self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type=mime_type,
        )
        f.content = ContentFile(b"body", name=name)
        f.size = 4
        f.save()
        index_file(f)
        return f

    @override_settings(**BLOCKING)
    def test_blocked_file_is_absent_from_search(self):
        names = {r.name for r in search_files("quarterly", self.user, 20)}
        self.assertIn("quarterly-report.txt", names)
        self.assertNotIn("quarterly-invoice.txt", names)

    @override_settings(**FLAGGING)
    def test_flagged_file_stays_searchable(self):
        """Flag mode annotates rather than disappears; hiding it would be a
        different policy than the one the administrator chose."""
        names = {r.name for r in search_files("quarterly", self.user, 20)}
        self.assertIn("quarterly-invoice.txt", names)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_everything_is_searchable_when_scanning_is_off(self):
        names = {r.name for r in search_files("quarterly", self.user, 20)}
        self.assertEqual(len(names), 2)

    @override_settings(**BLOCKING)
    def test_unscanned_files_are_still_returned(self):
        """A file with no scan row is never excluded.

        The NOT IN subquery cannot itself go wrong here: FileScan.file is a
        non-nullable FK, so the trap that would empty every page - one NULL
        making the predicate UNKNOWN for every row - is prevented by the
        schema, not by this test.
        """
        self._file("quarterly-budget.txt")
        names = {r.name for r in search_files("quarterly", self.user, 20)}
        self.assertIn("quarterly-budget.txt", names)

    @override_settings(**FAIL_CLOSED)
    def test_notes_search_drops_a_file_blocked_by_a_later_policy_change(self):
        """The notes provider searches the same File rows and the same FTS
        index as the files provider.

        An 'error' verdict leaves the search document in place - it was never
        blocking when it was written - so flipping FILES_MALWARE_ON_ERROR to
        'closed' afterwards is exactly the case a stale index cannot cover.
        """
        from workspace.notes.search import search_notes

        note = self._file("quarterly-notes.md", mime_type="text/markdown")
        readable = self._file("quarterly-plan.md", mime_type="text/markdown")
        FileScan.objects.create(
            file=note,
            status=FileScan.Status.ERROR,
            detail="daemon unreachable",
            scanned_at="2026-08-30T12:00:00Z",
        )
        names = {r.name for r in search_notes("quarterly", self.user, 20)}
        self.assertIn(readable.name, names)
        self.assertNotIn(note.name, names)


class ViewerPanelEnforcementTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="vwr", password="p")
        self.client.force_login(self.user)
        self.file = File(
            owner=self.user,
            name="bad.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        self.file.content = ContentFile(b"body", name="bad.txt")
        self.file.size = 4
        self.file.save()
        FileScan.objects.create(
            file=self.file,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )

    @override_settings(**BLOCKING)
    def test_viewer_panel_is_refused_for_a_quarantined_file(self):
        resp = self.client.get(
            f"/files/view/{self.file.uuid}", HTTP_X_ALPINE_REQUEST="true"
        )
        self.assertEqual(resp.status_code, 403)
        self.assertIn(b"Quarantined", resp.content)
        # The modal reads this marker to hide its own Download button -
        # $ajax doesn't expose the HTTP status to the component.
        self.assertIn(b"data-viewer-blocked", resp.content)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_viewer_panel_renders_when_scanning_is_off(self):
        resp = self.client.get(
            f"/files/view/{self.file.uuid}", HTTP_X_ALPINE_REQUEST="true"
        )
        self.assertEqual(resp.status_code, 200)

    @override_settings(**BLOCKING)
    def test_a_stranger_still_gets_404_not_403(self):
        """The guard must not leak existence to someone without access."""
        other = User.objects.create_user(username="stranger", password="p")
        self.client.force_login(other)
        resp = self.client.get(
            f"/files/view/{self.file.uuid}", HTTP_X_ALPINE_REQUEST="true"
        )
        self.assertEqual(resp.status_code, 404)


class CopyEnforcementTests(APITestCase):
    """A copy is a new row with no scan of its own: blocked bytes stay put."""

    _file = RestEnforcementTests._file
    _folder_with_children = RestEnforcementTests._folder_with_children

    def setUp(self):
        self.user = User.objects.create_user(username="enf", password="p")
        self.client.force_authenticate(user=self.user)
        self.infected = self._file("bad.txt", FileScan.Status.INFECTED, "Unit.Test")
        self.clean = self._file("good.txt", FileScan.Status.CLEAN)

    @override_settings(**BLOCKING)
    def test_rest_copy_of_an_infected_file_is_forbidden(self):
        resp = run_operation(self.client, "copy", [self.infected], None)

        self.assertEqual(
            outcome_of(resp), ({"failed": 1}, [(self.infected.name, "not_allowed")])
        )
        self.assertEqual(File.objects.filter(name__startswith="bad").count(), 1)

    @override_settings(**BLOCKING)
    def test_copy_action_is_not_offered_for_an_infected_file(self):
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(self.infected.uuid), str(self.clean.uuid)]},
            format="json",
        )

        payload = resp.json()
        infected_ids = {a["id"] for a in actions_of(payload, str(self.infected.uuid))}
        clean_ids = {a["id"] for a in actions_of(payload, str(self.clean.uuid))}
        self.assertNotIn("copy", infected_ids)
        self.assertIn("copy", clean_ids)

    @override_settings(**BLOCKING)
    def test_service_copy_of_an_infected_file_raises(self):
        with self.assertRaisesRegex(Exception, "quarantined"):
            tree.copy(self.infected, None, self.user, acting_user=self.user)
        self.assertEqual(File.objects.filter(name__startswith="bad").count(), 1)

    @override_settings(**BLOCKING)
    def test_folder_copy_leaves_infected_children_behind(self):
        folder = self._folder_with_children()

        copied = tree.copy(folder, None, self.user, acting_user=self.user)

        names = set(File.objects.filter(parent=copied).values_list("name", flat=True))
        self.assertEqual(names, {"child_good.txt"})

    @override_settings(**BLOCKING)
    def test_folder_copy_names_the_files_it_left_behind(self):
        folder = self._folder_with_children()
        inner = File.objects.create(
            owner=self.user,
            name="Inner",
            node_type=File.NodeType.FOLDER,
            parent=folder,
        )
        File.objects.filter(pk=self.infected.pk).update(parent=inner)

        result = copy_item(self.user, folder, None)

        self.assertEqual(result.outcome, Outcome.DONE)
        self.assertEqual(
            sorted(node.name for node in result.left_out),
            ["bad.txt", "child_bad.txt"],
        )

    @override_settings(**BLOCKING)
    def test_rest_folder_copy_counts_the_files_it_left_behind(self):
        folder = self._folder_with_children()
        target = File.objects.create(
            owner=self.user, name="Target", node_type=File.NodeType.FOLDER
        )

        resp = run_operation(self.client, "copy", [folder], target)

        self.assertEqual(outcome_of(resp), ({"done": 1, "left_out": 1}, []))

    @override_settings(**BLOCKING)
    def test_webdav_folder_copy_answers_207_naming_the_files_left_behind(self):
        from workspace.files.tests import test_webdav

        self._folder_with_children()

        code, _, body = self._dav()._request(
            "COPY",
            f"{test_webdav.HOME}/Mixed",
            headers={"Destination": f"{test_webdav.DAV_HOME}/Copied"},
        )

        self.assertEqual(code, 207)
        self.assertIn(b"child_bad.txt", body)
        self.assertIn(b"403", body)
        self.assertNotIn(b"child_good.txt", body)
        copied = File.objects.get(name="Copied", deleted_at__isnull=True)
        self.assertEqual(
            list(File.objects.filter(parent=copied).values_list("name", flat=True)),
            ["child_good.txt"],
        )

    @override_settings(**BLOCKING)
    def test_replacing_content_from_an_infected_file_raises(self):
        target = tree.create_file(
            self.user, "target.txt", content=ContentFile(b"clean", name="target.txt")
        )

        with self.assertRaisesRegex(Exception, "quarantined"):
            replace_content_from(target, self.infected, acting_user=self.user)
        target.refresh_from_db()
        with target.content.open("rb") as fh:
            self.assertEqual(fh.read(), b"clean")

    def _dav(self):
        from workspace.files.tests import test_webdav
        from workspace.files.webdav.app import create_webdav_app

        dav = test_webdav.WebDAVIntegrationTests()
        dav._app = served_in_test(create_webdav_app())
        # DAV logins are cached per username and password, which tests reuse:
        # a cached login from an earlier test names a user it rolled back.
        clear_auth_cache()
        dav.auth = test_webdav._basic_auth_header("enf", "p")
        return dav

    @override_settings(**BLOCKING)
    def test_webdav_copy_of_an_infected_file_is_forbidden(self):
        from workspace.files.tests import test_webdav

        code, _, _ = self._dav()._request(
            "COPY",
            f"{test_webdav.HOME}/bad.txt",
            headers={"Destination": f"{test_webdav.DAV_HOME}/copied.txt"},
        )

        self.assertEqual(code, 403)
        self.assertFalse(File.objects.filter(name="copied.txt").exists())

    @override_settings(**BLOCKING)
    def test_extracting_an_infected_archive_is_forbidden(self):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("payload.txt", b"payload")
        archive = tree.create_file(
            self.user,
            "bad.zip",
            content=ContentFile(buf.getvalue(), name="bad.zip"),
            mime_type="application/zip",
        )
        File.objects.filter(pk=archive.pk).update(type="zip")
        FileScan.objects.create(
            file=archive,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )

        resp = run_operation(self.client, "extract", [archive], None)

        self.assertEqual(
            outcome_of(resp), ({"failed": 1}, [("bad.zip", "quarantined")])
        )
        self.assertFalse(File.objects.filter(name="payload.txt").exists())
