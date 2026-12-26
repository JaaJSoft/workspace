import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.test import TestCase

from workspace.files.models import File, FileLink, FileLinkState
from workspace.files.services import trash, tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.links import (
    EXTRACTOR_VERSION,
    extract_link_targets,
    pending_links_qs,
    reconcile_file_links,
    refresh_file_links,
)
from workspace.files.services.processors import get_processor

from .catch_up import run_catch_up

User = get_user_model()


def _make_markdown(user, name, body=""):
    """Create a markdown File whose ``type`` is forced to 'markdown'."""
    f = tree.create_file(
        owner=user,
        name=name,
        content=ContentFile(body.encode("utf-8"), name=name),
        mime_type="text/markdown",
    )
    f.type = "markdown"
    f.save(update_fields=["type"])
    return f


def _set_content(f, body):
    """Overwrite a file's stored content with new bytes."""
    f.content.save(f.name, ContentFile(body.encode("utf-8")), save=True)


class FileLinkModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="model-links", password="p")

    def _file(self, name):
        return File.objects.create(
            owner=self.user, name=name, node_type=File.NodeType.FILE
        )

    def test_create_link(self):
        a, b = self._file("a.md"), self._file("b.md")
        link = FileLink.objects.create(source=a, target=b)
        self.assertEqual(link.source, a)
        self.assertEqual(link.target, b)

    def test_unique_source_target(self):
        a, b = self._file("a.md"), self._file("b.md")
        FileLink.objects.create(source=a, target=b)
        with self.assertRaises(IntegrityError), transaction.atomic():
            FileLink.objects.create(source=a, target=b)

    def test_cascade_on_hard_delete(self):
        # The FK ON DELETE CASCADE removes edges when a file is permanently
        # deleted.
        a, b = self._file("a.md"), self._file("b.md")
        FileLink.objects.create(source=a, target=b)
        a.delete()
        self.assertEqual(FileLink.objects.count(), 0)

    def test_soft_delete_keeps_edges(self):
        # Soft-deleted notes keep their edges by design: a restore brings the
        # links back, and the (future) graph read filters deleted nodes out
        # instead. So trashing a file must NOT prune its FileLink rows.
        a, b = self._file("a.md"), self._file("b.md")
        FileLink.objects.create(source=a, target=b)
        trash.soft_delete(a)
        self.assertEqual(FileLink.objects.count(), 1)


class ExtractLinkTargetsTests(TestCase):
    def test_finds_single_note_link(self):
        u = uuid.uuid4()
        text = f"See [Beta](/notes?file={u}) for details."
        self.assertEqual(extract_link_targets(text), {str(u)})

    def test_finds_multiple_distinct_links(self):
        a, b = uuid.uuid4(), uuid.uuid4()
        text = f"[A](/notes?file={a}) and [B](/notes?file={b})"
        self.assertEqual(extract_link_targets(text), {str(a), str(b)})

    def test_deduplicates_repeated_link(self):
        u = uuid.uuid4()
        text = f"[x](/notes?file={u}) [x again](/notes?file={u})"
        self.assertEqual(extract_link_targets(text), {str(u)})

    def test_ignores_non_uuid_file_token(self):
        # 36 chars in the [0-9a-fA-F-] class but not a valid UUID -> dropped.
        text = "[bad](/notes?file=" + ("-" * 36) + ")"
        self.assertEqual(extract_link_targets(text), set())

    def test_finds_embed(self):
        u = uuid.uuid4()
        text = f"Intro\n\n![report.pdf](/api/v1/files/{u}/content)\n"
        self.assertEqual(extract_link_targets(text), {str(u)})

    def test_finds_embed_with_escaped_alt_and_title(self):
        u = uuid.uuid4()
        text = f'![a \\] b](</api/v1/files/{u}/content> "caption")'
        self.assertEqual(extract_link_targets(text), {str(u)})

    def test_finds_links_and_embeds_in_one_pass(self):
        note, image = uuid.uuid4(), uuid.uuid4()
        text = (
            f"[Note](/notes?file={note})\n\n![photo.jpg](/api/v1/files/{image}/content)"
        )
        self.assertEqual(extract_link_targets(text), {str(note), str(image)})

    def test_ignores_content_url_outside_a_destination(self):
        # Prose quoting the endpoint is not a reference to the file.
        u = uuid.uuid4()
        self.assertEqual(
            extract_link_targets(f"The API serves /api/v1/files/{u}/content."),
            set(),
        )

    def test_ignores_longer_paths_under_the_content_endpoint(self):
        u = uuid.uuid4()
        self.assertEqual(
            extract_link_targets(f"![x](/api/v1/files/{u}/contents)"), set()
        )

    def test_empty_and_no_links(self):
        self.assertEqual(extract_link_targets(""), set())
        self.assertEqual(extract_link_targets(None), set())
        self.assertEqual(extract_link_targets("# Title\n\nNo links here."), set())


class ReconcileFileLinksTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="reconcile-links", password="p")

    def test_creates_edges_for_resolved_targets(self):
        b = _make_markdown(self.user, "B.md", "# B")
        a = _make_markdown(self.user, "A.md", f"[B](/notes?file={b.uuid})")
        targets = reconcile_file_links(a)
        self.assertEqual(targets, {b.uuid})
        self.assertEqual(
            set(FileLink.objects.filter(source=a).values_list("target_id", flat=True)),
            {b.uuid},
        )

    def test_idempotent(self):
        b = _make_markdown(self.user, "B.md", "# B")
        a = _make_markdown(self.user, "A.md", f"[B](/notes?file={b.uuid})")
        reconcile_file_links(a)
        reconcile_file_links(a)
        self.assertEqual(FileLink.objects.filter(source=a).count(), 1)

    def test_removing_link_deletes_edge(self):
        b = _make_markdown(self.user, "B.md", "# B")
        a = _make_markdown(self.user, "A.md", f"[B](/notes?file={b.uuid})")
        reconcile_file_links(a)
        _set_content(a, "# A with no links")
        reconcile_file_links(a)
        self.assertEqual(FileLink.objects.filter(source=a).count(), 0)

    def test_emptying_a_note_deletes_its_edges(self):
        b = _make_markdown(self.user, "B.md", "# B")
        for body in ("", " \n\n"):
            with self.subTest(body=body):
                a = _make_markdown(self.user, "A.md", f"[B](/notes?file={b.uuid})")
                reconcile_file_links(a)
                update_content(a, ContentFile(body.encode(), name="A.md"), edit=True)

                self.assertEqual(reconcile_file_links(a), set())

                self.assertFalse(FileLink.objects.filter(source=a).exists())
                self.assertNotIn(a, pending_links_qs())
                a.delete()

    def test_a_note_uploaded_empty_does_not_stay_pending(self):
        # The second is declared as a type only the document parser reads,
        # which refuses an empty file.
        for name, mime_type in (("a.md", "text/markdown"), ("b.md", "text/html")):
            with self.subTest(mime_type=mime_type):
                blank = tree.create_file(
                    owner=self.user,
                    name=name,
                    content=ContentFile(b"", name=name),
                    mime_type=mime_type,
                )
                blank.refresh_from_db()
                self.assertIn(blank, pending_links_qs())

                self.assertEqual(reconcile_file_links(blank), set())

                self.assertNotIn(blank, pending_links_qs())

    def test_unreadable_content_preserves_edges(self):
        # A read failure (file_text -> None, e.g. an IO error or a blob that
        # vanished) must NOT wipe existing edges:
        # clearing on a transient failure would silently lose the note's graph.
        b = _make_markdown(self.user, "B.md", "# B")
        a = _make_markdown(self.user, "A.md", f"[B](/notes?file={b.uuid})")
        reconcile_file_links(a)
        self.assertEqual(FileLink.objects.filter(source=a).count(), 1)
        a.content.storage.delete(a.content.name)
        self.assertIsNone(reconcile_file_links(a))
        self.assertEqual(FileLink.objects.filter(source=a).count(), 1)

    def test_embed_creates_edge_to_any_file_type(self):
        pdf = tree.create_file(
            owner=self.user,
            name="report.pdf",
            content=ContentFile(b"%PDF-1.4\n", name="report.pdf"),
            mime_type="application/pdf",
        )
        a = _make_markdown(
            self.user, "A.md", f"![report.pdf](/api/v1/files/{pdf.uuid}/content)"
        )
        self.assertEqual(reconcile_file_links(a), {pdf.uuid})
        self.assertEqual(
            list(FileLink.objects.filter(source=a).values_list("target_id", flat=True)),
            [pdf.uuid],
        )

    def test_self_link_skipped(self):
        a = _make_markdown(self.user, "A.md", "placeholder")
        _set_content(a, f"[self](/notes?file={a.uuid})")
        targets = reconcile_file_links(a)
        self.assertEqual(targets, set())
        self.assertEqual(FileLink.objects.filter(source=a).count(), 0)

    def test_nonexistent_target_creates_no_edge(self):
        a = _make_markdown(self.user, "A.md", f"[ghost](/notes?file={uuid.uuid4()})")
        targets = reconcile_file_links(a)
        self.assertEqual(targets, set())
        self.assertEqual(FileLink.objects.filter(source=a).count(), 0)

    def test_non_markdown_is_skipped(self):
        b = _make_markdown(self.user, "B.md", "# B")
        txt = tree.create_file(
            owner=self.user,
            name="note.txt",
            content=ContentFile(f"[B](/notes?file={b.uuid})".encode(), name="note.txt"),
            mime_type="text/plain",
        )
        txt.type = "text"
        txt.save(update_fields=["type"])
        self.assertIsNone(reconcile_file_links(txt))
        self.assertEqual(FileLink.objects.filter(source=txt).count(), 0)


class FileLinksCatchUpTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="backfill-links", password="p")

    def _pending(self, **kwargs):
        return set(pending_links_qs(**kwargs).values_list("pk", flat=True))

    def test_registered_with_the_catch_up(self):
        self.assertIs(get_processor("file_links").process, refresh_file_links)

    def test_populates_existing_links_and_is_idempotent(self):
        b = _make_markdown(self.user, "B.md", "# B")
        a = _make_markdown(self.user, "A.md", f"[B](/notes?file={b.uuid})")
        self.assertEqual(FileLink.objects.count(), 0)

        self.assertEqual(run_catch_up("file_links"), 2)

        self.assertEqual(
            set(FileLink.objects.filter(source=a).values_list("target_id", flat=True)),
            {b.uuid},
        )
        self.assertEqual(run_catch_up("file_links"), 0)
        self.assertEqual(FileLink.objects.count(), 1)

    def test_a_reconciled_note_is_pending_again_once_its_content_changes(self):
        a = _make_markdown(self.user, "A.md", "# A")
        reconcile_file_links(a)
        self.assertEqual(self._pending(), set())
        self.assertEqual(self._pending(reanalyze=True), {a.pk})

        File.objects.filter(pk=a.pk).update(content_hash="f" * 64)

        self.assertEqual(self._pending(), {a.pk})

    def test_a_newer_extractor_makes_every_note_pending(self):
        a = _make_markdown(self.user, "A.md", "# A")
        reconcile_file_links(a)

        with mock.patch(
            "workspace.files.services.links.EXTRACTOR_VERSION", EXTRACTOR_VERSION + 1
        ):
            self.assertEqual(self._pending(), {a.pk})

    def test_other_files_are_never_pending(self):
        tree.create_file(
            owner=self.user,
            name="note.txt",
            content=ContentFile(b"text", name="note.txt"),
            mime_type="text/plain",
        )
        self.assertEqual(self._pending(), set())

    def test_an_unreadable_note_records_no_state(self):
        a = _make_markdown(self.user, "A.md", "# A")
        a.content.storage.delete(a.content.name)

        self.assertFalse(refresh_file_links(a))
        self.assertFalse(FileLinkState.objects.exists())
        self.assertEqual(self._pending(), {a.pk})
