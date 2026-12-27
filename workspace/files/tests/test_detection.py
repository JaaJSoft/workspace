import json
import os
import subprocess
import sys
import unittest

from django.conf import settings
from django.test import SimpleTestCase, TestCase


class DetectFromBytesTest(TestCase):
    def test_detects_python(self):
        from workspace.files.services.detection import detect_from_bytes

        result = detect_from_bytes(
            b'import os\nimport sys\n\ndef main():\n    print("hello world")\n'
        )
        self.assertEqual(result.label, "python")
        self.assertEqual(result.group, "code")
        self.assertGreater(result.score, 0.0)
        self.assertGreater(len(result.mime_type), 0)

    def test_detects_json(self):
        from workspace.files.services.detection import detect_from_bytes

        result = detect_from_bytes(b'{"key": "value", "number": 42}')
        # Magika classifies single JSON objects as jsonl
        self.assertIn(result.label, ("json", "jsonl"))

    def test_detects_html(self):
        from workspace.files.services.detection import detect_from_bytes

        result = detect_from_bytes(
            b"<!DOCTYPE html>\n<html><head><title>Test</title></head>"
            b"<body></body></html>"
        )
        self.assertEqual(result.label, "html")

    def test_empty_bytes(self):
        from workspace.files.services.detection import detect_from_bytes

        result = detect_from_bytes(b"")
        self.assertEqual(result.label, "empty")

    def test_unknown_binary(self):
        from workspace.files.services.detection import detect_from_bytes

        result = detect_from_bytes(bytes(range(256)) * 4)
        self.assertIsNotNone(result.label)


class DetectFromStreamTest(TestCase):
    def test_detects_from_stream(self):
        from io import BytesIO

        from workspace.files.services.detection import detect_from_stream

        stream = BytesIO(b'{"key": "value"}')
        result = detect_from_stream(stream)
        self.assertIn(result.label, ("json", "jsonl"))

    def test_stream_position_irrelevant(self):
        from io import BytesIO

        from workspace.files.services.detection import detect_from_stream

        stream = BytesIO(b'import os\nprint("hi")\n')
        stream.read()  # advance to end
        result = detect_from_stream(stream)
        self.assertIsNotNone(result.label)

    def test_large_upload_is_not_read_into_memory(self):
        """Django spools an upload over 2.5 MB to a temp file whose wrapper
        Magika rejects; detection must still read only the bytes it samples."""
        import tracemalloc

        from django.core.files.uploadedfile import TemporaryUploadedFile

        from workspace.files.services.detection import (
            detect_from_bytes,
            detect_from_stream,
        )

        upload = TemporaryUploadedFile("big.py", "text/x-python", 0, "utf-8")
        self.addCleanup(upload.close)
        upload.write(b'import os\nprint("hi")\n' * 1_000_000)  # 22 MB
        upload.seek(5)
        # Loads the process-wide model now, so the peak below is the detection.
        detect_from_bytes(b"")

        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        result = detect_from_stream(upload)
        peak = tracemalloc.get_traced_memory()[1]

        self.assertEqual(result.label, "python")
        self.assertLess(peak, 2 * 1024 * 1024)
        self.assertEqual(upload.tell(), 5)

    def test_large_import_is_not_read_into_memory(self):
        """An import hands over a SpooledTemporaryFile, which is no buffered
        stream and has no ``.file`` to reach one through."""
        import tempfile
        import tracemalloc

        from django.core.files.base import File as DjangoFile

        from workspace.files.services.detection import (
            detect_from_bytes,
            detect_from_stream,
        )

        source = b'import os\nprint("hi")\n'
        for spooled_to in ("disk", "memory"):
            max_size = 1024 if spooled_to == "disk" else 64 * 1024 * 1024
            with (
                self.subTest(spooled_to=spooled_to),
                tempfile.SpooledTemporaryFile(max_size=max_size) as spool,
            ):
                for _ in range(1000):
                    spool.write(source * 1000)  # 22 MB in all
                spool.seek(5)
                # Loads the model now, so the peak below is the detection.
                detect_from_bytes(b"")

                tracemalloc.start()
                self.addCleanup(tracemalloc.stop)
                result = detect_from_stream(DjangoFile(spool, name="big.py"), "big.py")
                peak = tracemalloc.get_traced_memory()[1]
                tracemalloc.stop()

                self.assertEqual(result.label, "python")
                self.assertLess(peak, 2 * 1024 * 1024)
                self.assertEqual(spool.tell(), 5)
                self.assertFalse(spool.closed)

    def test_a_stream_that_only_goes_forward_is_still_detected(self):
        from workspace.files.services.detection import detect_from_stream

        class ForwardOnly:
            def read(self, size=-1):
                return b'import os\nimport sys\n\ndef main():\n    print("hi")\n'

        self.assertEqual(detect_from_stream(ForwardOnly()).label, "python")


class LabelFromNameTest(TestCase):
    def test_known_extension(self):
        from workspace.files.services.detection import label_from_name

        self.assertEqual(label_from_name("notes.md"), "markdown")

    def test_unknown_extension(self):
        from workspace.files.services.detection import label_from_name

        self.assertEqual(label_from_name("data.xyz123"), "unknown")

    def test_empty_filename(self):
        from workspace.files.services.detection import label_from_name

        self.assertEqual(label_from_name(""), "unknown")

    def test_case_insensitive(self):
        from workspace.files.services.detection import label_from_name

        self.assertEqual(label_from_name("PHOTO.JPG"), "jpeg")


class DetectFromNameTest(TestCase):
    def test_known_extension(self):
        from workspace.files.services.detection import detect_from_name

        result = detect_from_name("script.py")
        self.assertEqual(result.label, "python")

    def test_unknown_extension(self):
        from workspace.files.services.detection import detect_from_name

        result = detect_from_name("data.xyz123")
        self.assertEqual(result.label, "unknown")

    def test_no_extension(self):
        from workspace.files.services.detection import detect_from_name

        result = detect_from_name("README")
        self.assertIsNotNone(result.label)

    def test_empty_filename(self):
        from workspace.files.services.detection import detect_from_name

        result = detect_from_name("")
        self.assertEqual(result.label, "unknown")
        self.assertEqual(result.score, 0.0)

    def test_a_format_without_a_mime_type_is_plain_bytes(self):
        from workspace.files.services.detection import detect_from_name

        for name in ("data.sqlite", "track.gpx", "disk.img", "files.sum"):
            with self.subTest(name=name):
                self.assertEqual(
                    detect_from_name(name).mime_type, "application/octet-stream"
                )

    def test_common_extensions(self):
        from workspace.files.services.detection import detect_from_name

        cases = {
            "photo.jpg": "jpeg",
            "photo.jpeg": "jpeg",
            "image.png": "png",
            "doc.pdf": "pdf",
            "video.mp4": "mp4",
            "song.mp3": "mp3",
            "archive.zip": "zip",
            "styles.css": "css",
            "page.html": "html",
            "data.json": "json",
            "notes.md": "markdown",
            "app.js": "javascript",
            "main.go": "go",
            "lib.rs": "rust",
            "doc.docx": "docx",
            "sheet.xlsx": "xlsx",
        }
        for filename, expected_label in cases.items():
            result = detect_from_name(filename)
            self.assertEqual(
                result.label,
                expected_label,
                msg=f"{filename} -> expected {expected_label}, got {result.label}",
            )


class IsoMediaImageTest(TestCase):
    """HEIF and AVIF share the MP4 container; the ftyp brand tells them apart."""

    def test_heic_is_a_heif_image_not_an_mp4(self):
        from workspace.files.services.detection import detect_from_bytes
        from workspace.files.tests.rasters import heic_bytes

        result = detect_from_bytes(heic_bytes())

        self.assertEqual(
            (result.label, result.group, result.mime_type),
            ("heif", "image", "image/heic"),
        )

    def test_avif_is_an_image(self):
        from workspace.files.services.detection import detect_from_bytes
        from workspace.files.tests.rasters import avif_bytes

        result = detect_from_bytes(avif_bytes())

        self.assertEqual(
            (result.label, result.group, result.mime_type),
            ("avif", "image", "image/avif"),
        )

    def test_stream_detection_reads_the_brand_and_rewinds(self):
        from io import BytesIO

        from workspace.files.services.detection import detect_from_stream
        from workspace.files.tests.rasters import heic_bytes

        stream = BytesIO(heic_bytes())

        self.assertEqual(detect_from_stream(stream).label, "heif")
        self.assertEqual(stream.tell(), 0)

    def test_a_generic_heif_brand_defers_to_the_compatible_ones(self):
        from workspace.files.services.detection import _image_label_from_ftyp
        from workspace.files.tests.rasters import ftyp_box

        self.assertEqual(
            _image_label_from_ftyp(ftyp_box(b"mif1", b"mif1", b"heic")), "heif"
        )
        self.assertEqual(
            _image_label_from_ftyp(ftyp_box(b"mif1", b"mif1", b"miaf", b"avif")),
            "avif",
        )

    def test_hevc_and_quicktime_videos_stay_videos(self):
        from workspace.files.services.detection import detect_from_bytes
        from workspace.files.tests.videos import clip_bytes

        self.assertEqual(detect_from_bytes(clip_bytes("clip_hevc.mp4")).label, "mp4")
        self.assertEqual(detect_from_bytes(clip_bytes("clip_iphone.mov")).label, "qt")

    def test_avif_extension_is_an_image(self):
        from workspace.files.services.detection import detect_from_name

        self.assertEqual(detect_from_name("photo.avif").group, "image")
        self.assertEqual(detect_from_name("IMG_0001.HEIC").label, "heif")


LOAD_THEN_FORK = """
import json, os, signal
import django
django.setup()
from workspace.files.services.detection import detect_from_bytes

SAMPLE = b'import os\\nimport sys\\n\\ndef main():\\n    print("hello world")\\n'
threads_before = len(os.listdir("/proc/self/task"))
label = detect_from_bytes(SAMPLE).label
started = len(os.listdir("/proc/self/task")) - threads_before
pid = os.fork()
if pid == 0:
    signal.alarm(20)
    os._exit(0 if detect_from_bytes(SAMPLE).label == label else 1)
child = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
print(json.dumps({"label": label, "started_threads": started, "child_exit": child}))
"""


@unittest.skipUnless(sys.platform == "linux", "counts the threads in /proc")
class DetectionModelThreadsTest(SimpleTestCase):
    """The gunicorn master loads the model and forks its workers from it."""

    def test_the_model_runs_on_the_calling_thread_and_survives_a_fork(self):
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "workspace.settings"}
        result = subprocess.run(
            [sys.executable, "-c", LOAD_THEN_FORK],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        seen = json.loads(result.stdout.strip().splitlines()[-1])
        # A pool of threads, one per core, would not survive the fork: a
        # child would wait for threads that only exist in its parent.
        self.assertEqual(
            seen, {"label": "python", "started_threads": 0, "child_exit": 0}
        )


class ExtensionNamedAfterALabelTest(TestCase):
    def test_a_label_named_like_the_extension_takes_it(self):
        from workspace.files.services.detection import label_from_name

        # The MPEG transport stream lists .tsv among its extensions first.
        self.assertEqual(label_from_name("table.tsv"), "tsv")


class ExtensionTwoFormatsShareTest(TestCase):
    """.ts is an MPEG transport stream and TypeScript: the content decides."""

    def test_the_extension_names_both(self):
        from workspace.files.services.detection import labels_from_name, text_decides

        self.assertEqual(labels_from_name("app.ts"), ("mpegts", "typescript"))
        self.assertTrue(text_decides("app.ts"))
        self.assertFalse(text_decides("notes.md"))

    def test_text_content_names_typescript_and_binary_the_stream(self):
        from workspace.files.services.detection import label_from_name

        self.assertEqual(label_from_name("app.ts", text=True), "typescript")
        self.assertEqual(label_from_name("clip.ts", text=False), "mpegts")
        self.assertEqual(label_from_name("clip.ts"), "mpegts")

    def test_short_or_empty_source_is_refined_to_typescript(self):
        from workspace.files.services.detection import refine_with_name

        self.assertEqual(refine_with_name("txt", "app.ts"), "typescript")
        self.assertEqual(refine_with_name("empty", "app.ts"), "typescript")

    def test_content_magika_cannot_place_is_not_taken_for_code(self):
        from workspace.files.services.detection import refine_with_name

        self.assertEqual(refine_with_name("unknown", "clip.ts"), "unknown")

    def test_a_file_created_empty_is_typescript(self):
        from django.contrib.auth import get_user_model

        from workspace.files.services import tree

        user = get_user_model().objects.create_user(username="dev", password="x")

        self.assertEqual(tree.create_file(user, "app.ts").type, "typescript")
