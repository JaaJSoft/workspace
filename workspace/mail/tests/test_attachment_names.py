from django.test import SimpleTestCase

from workspace.mail.services.attachment_names import attachment_blob_name


class AttachmentBlobNameTests(SimpleTestCase):
    def _name(self, filename, max_length=100):
        directory, _, name = attachment_blob_name(
            "mail/1", filename, max_length
        ).rpartition("/")
        self.assertEqual(directory, "mail/1")
        return name

    def test_the_name_is_one_the_storage_takes(self):
        for filename, expected in (
            ("report.pdf", "report.pdf"),
            ("r\u00e9union.PDF", "r\u00e9union.pdf"),
            ("\u65e5\u672c\u8a9e.txt", "\u65e5\u672c\u8a9e.txt"),
            ("1. Meeting notes.pdf", "1-meeting-notes.pdf"),
            ("backup.tar.gz", "backup-tar.gz"),
            ("../x.pdf", "x.pdf"),
            ("C:\\Users\\ann\\x.pdf", "x.pdf"),
            ("report/", "report"),
            ("???", "attachment"),
            ("???.pdf", "attachment.pdf"),
            ("..", "attachment"),
            ("", "attachment"),
            (".htaccess", "htaccess"),
            ("Dr. Martin and the others", "dr-martin-and-the-others"),
        ):
            with self.subTest(filename):
                self.assertEqual(self._name(filename), expected)

    def test_a_long_name_keeps_its_extension_and_room_for_a_suffix(self):
        name = self._name("1. " + "word " * 50 + "end.docx", max_length=60)

        self.assertTrue(name.endswith(".docx"))
        self.assertEqual(len(f"mail/1/{name}"), 60 - len("_AbCdEf1"))
