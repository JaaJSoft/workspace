"""Regression tests for content-label refinement by filename extension.

Magika classifies a sparse Markdown file (e.g. ``# Title\n``) as ``txt``. The
stored ``File.type`` must still come out as ``markdown`` so the note shows up in
the notes browser and the ``[[`` search (both filter ``type=markdown``). See
``refine_with_name`` in ``workspace/files/services/detection.py``.
"""

import importlib
import io
import tarfile

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase
from PIL import Image

from workspace.common.tests.migrations import schema_editor_stub
from workspace.files.models import File
from workspace.files.services import tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.links import pending_links_qs


def _png():
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 60, 40)).save(buffer, format="PNG")
    return buffer.getvalue()


def _tar_of_text():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        member = tarfile.TarInfo("notes.txt")
        member.size = 5
        archive.addfile(member, io.BytesIO(b"hello"))
    return buffer.getvalue()


class RefineWithNameTest(TestCase):
    def test_generic_txt_refined_to_markdown_by_md_extension(self):
        from workspace.files.services.detection import refine_with_name

        self.assertEqual(refine_with_name("txt", "notes.md"), "markdown")

    def test_specific_content_label_is_kept(self):
        from workspace.files.services.detection import refine_with_name

        # Confident binary content wins over a misleading .md name.
        self.assertEqual(refine_with_name("png", "notes.md"), "png")

    def test_no_refinement_toward_non_text_extension(self):
        from workspace.files.services.detection import refine_with_name

        # A text blob misnamed .png stays txt, not png.
        self.assertEqual(refine_with_name("txt", "photo.png"), "txt")

    def test_unknown_extension_keeps_label(self):
        from workspace.files.services.detection import refine_with_name

        self.assertEqual(refine_with_name("txt", "data.xyz123"), "txt")

    def test_no_extension_keeps_label(self):
        from workspace.files.services.detection import refine_with_name

        self.assertEqual(refine_with_name("txt", "READSME"), "txt")


class StoredTypeHonoursExtensionTest(TestCase):
    """End-to-end: a sparse .md created/updated through the services is stored
    with ``type='markdown'``, not the ``txt`` Magika reads from the content."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("md_detect", password="x")

    def test_create_file_sparse_markdown_is_tagged_markdown(self):
        f = tree.create_file(
            self.user,
            "sparse.md",
            content=ContentFile(b"# Title\n", name="sparse.md"),
            mime_type="text/markdown",
        )
        self.assertEqual(f.type, "markdown")

    def test_update_content_sparse_markdown_is_tagged_markdown(self):
        f = tree.create_file(
            self.user,
            "note.md",
            content=ContentFile(
                b"# Rich\n\nA real paragraph of content here.\n", name="note.md"
            ),
        )
        update_content(
            f,
            ContentFile(b"# Tiny\n", name="note.md"),
            name="note.md",
        )
        f.refresh_from_db()
        self.assertEqual(f.type, "markdown")


class MarkdownNamedAfterWhatItQuotesTest(TestCase):
    """A short note is Markdown whatever language its few bytes look like."""

    NOTES = {
        "code block": b"```python\nimport os\nprint(os.getcwd())\n```\n",
        "wiki link": b"[[Other note]]",
        "link": b"[B](/notes?file=0199c0de-1111-7000-8000-000000000001)",
        "bold": b"**bold words**",
        "html": b"<p>hi</p>",
        "json": b'{"a": 1}',
    }

    def setUp(self):
        self.user = get_user_model().objects.create_user("md_quotes", password="x")

    def _typed(self, f):
        f.refresh_from_db()
        return f.type, f.category, f.mime_type

    def test_an_uploaded_note_is_markdown(self):
        for index, (what, body) in enumerate(self.NOTES.items()):
            for extension in ("md", "MARKDOWN"):
                with self.subTest(what=what, extension=extension):
                    name = f"{index}.{extension}"
                    f = tree.create_file(
                        self.user, name, content=ContentFile(body, name=name)
                    )
                    self.assertEqual(
                        self._typed(f), ("markdown", "text", "text/markdown")
                    )

    def test_a_replaced_note_is_markdown(self):
        f = tree.create_file(
            self.user, "a.md", content=ContentFile(b"# Title\n", name="a.md")
        )
        for what, body in self.NOTES.items():
            with self.subTest(what=what):
                update_content(f, ContentFile(body, name="a.md"), name="a.md")
                self.assertEqual(self._typed(f), ("markdown", "text", "text/markdown"))

    def test_the_same_bytes_under_another_name_keep_their_type(self):
        f = tree.create_file(
            self.user,
            "a.json",
            content=ContentFile(self.NOTES["wiki link"], name="a.json"),
        )
        self.assertEqual(f.type, "json")

    def test_binary_content_named_md_is_not_markdown(self):
        binaries = {
            "png": _png(),
            # Text but for its padding: a tar of a text file decodes as UTF-8.
            "tar": _tar_of_text(),
        }
        for label, data in binaries.items():
            with self.subTest(label=label):
                name = f"{label}.md"
                f = tree.create_file(
                    self.user, name, content=ContentFile(data, name=name)
                )
                self.assertEqual(f.type, label)


class RetypeMarkdownMigrationTest(TestCase):
    """The 0089 data migration retypes the notes stored under what they quote."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("md_retype", password="x")

    def _stored_as(self, name, data, type_, category, mime_type):
        """A file as the old detection left it."""
        f = tree.create_file(self.user, name, content=ContentFile(data, name=name))
        File.objects.filter(pk=f.pk).update(
            type=type_, category=category, mime_type=mime_type
        )
        return f

    def _migrate(self):
        importlib.import_module(
            "workspace.files.migrations.0089_retype_markdown_read_as_code"
        ).retype_markdown(apps, schema_editor_stub())

    def _typed(self, f):
        f.refresh_from_db()
        return f.type, f.category, f.mime_type

    def test_text_becomes_markdown(self):
        stored = [
            self._stored_as("a.md", b"[[B]]", "json", "code", "application/json"),
            self._stored_as("b.MARKDOWN", b"**b**", "ini", "text", "text/plain"),
            # Text labels filed under another category, and a binary one the
            # model gave to text.
            self._stored_as("c.md", b"<svg/>", "svg", "image", "image/svg+xml"),
            self._stored_as(
                "d.md", b"```python\n```", "snap", "archive", "application/octet-stream"
            ),
        ]

        self._migrate()

        for f in stored:
            with self.subTest(name=f.name):
                self.assertEqual(self._typed(f), ("markdown", "text", "text/markdown"))
        self.assertEqual(
            set(pending_links_qs().values_list("pk", flat=True)), {f.pk for f in stored}
        )

    def test_everything_else_keeps_its_type(self):
        image = ("png", "image", "image/png")
        code = ("json", "code", "application/json")
        picture = self._stored_as("a.md", _png(), *image)
        lost = self._stored_as("lost.md", b"text", *image)
        lost.content.storage.delete(lost.content.name)
        other = self._stored_as("a.json", b"{}", *code)

        self._migrate()

        self.assertEqual(self._typed(picture), image)
        self.assertEqual(self._typed(lost), image)
        self.assertEqual(self._typed(other), code)


class RelabelMigrationTest(TestCase):
    """The 0032 data migration repairs rows mislabeled before the fix shipped:
    a sparse .md stored as type='txt' must be relabeled to 'markdown'."""

    def setUp(self):
        from workspace.files.models import File

        self.File = File
        self.user = get_user_model().objects.create_user("relabel", password="x")

    def _make(self, name, type_, category="text"):
        return self.File.objects.create(
            owner=self.user,
            name=name,
            node_type=self.File.NodeType.FILE,
            mime_type="application/octet-stream",
            type=type_,
            category=category,
        )

    def test_relabels_only_misdetected_text_files(self):
        mig = importlib.import_module(
            "workspace.files.migrations.0035_relabel_misdetected_text"
        )

        md_txt = self._make("note.md", "txt")  # -> markdown
        md_empty = self._make("blank.md", "empty")  # -> markdown
        plain = self._make("plain.txt", "txt")  # stays txt
        already = self._make("good.md", "markdown")  # untouched (not generic)
        image = self._make("photo.png", "png", "image")  # untouched (not generic)

        mig.relabel_generic_text_types(self.File)

        for f in (md_txt, md_empty, plain, already, image):
            f.refresh_from_db()
        self.assertEqual(md_txt.type, "markdown")
        self.assertEqual(md_empty.type, "markdown")
        self.assertEqual(plain.type, "txt")
        self.assertEqual(already.type, "markdown")
        self.assertEqual(image.type, "png")
