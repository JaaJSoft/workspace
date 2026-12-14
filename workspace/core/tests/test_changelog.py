from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from workspace.core import changelog as changelog_module


class ParseChangelogTests(TestCase):
    def setUp(self):
        cache.clear()

    def _parse(self, md):
        with patch.object(changelog_module, "_CHANGELOG_PATH") as path_mock:
            path_mock.read_text.return_value = md
            return changelog_module._parse_changelog()

    def test_version_only_has_empty_title(self):
        entries = self._parse("## 0.17.0\n\n### Highlights\n\nStuff.\n")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["version"], "0.17.0")
        self.assertEqual(entries[0]["title"], "")

    def test_version_with_em_dash_title(self):
        entries = self._parse(
            "## 0.18.0 \u2014 Performance & Reliability\n\n"
            "### Highlights\n\nFast stuff.\n"
        )
        self.assertEqual(entries[0]["version"], "0.18.0")
        self.assertEqual(entries[0]["title"], "Performance & Reliability")

    def test_version_with_en_dash_title(self):
        entries = self._parse("## 0.18.0 \u2013 Calendar\n\n### Highlights\n\nX.\n")
        self.assertEqual(entries[0]["title"], "Calendar")

    def test_version_with_hyphen_title(self):
        entries = self._parse("## 0.18.0 - Perf\n\n### Highlights\n\nX.\n")
        self.assertEqual(entries[0]["title"], "Perf")

    def test_version_with_colon_title(self):
        entries = self._parse("## 0.18.0: Perf\n\n### Highlights\n\nX.\n")
        self.assertEqual(entries[0]["title"], "Perf")

    def test_multiple_entries_keep_order(self):
        entries = self._parse(
            "## 0.18.0 \u2014 Newer\n\n### Highlights\n\nA.\n\n"
            "## 0.17.0\n\n### Highlights\n\nB.\n"
        )
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["version"], "0.18.0")
        self.assertEqual(entries[0]["title"], "Newer")
        self.assertEqual(entries[1]["version"], "0.17.0")
        self.assertEqual(entries[1]["title"], "")

    def test_html_body_is_rendered(self):
        entries = self._parse("## 0.1.0\n\n### Highlights\n\nFast stuff.\n")
        self.assertIn("Fast stuff", entries[0]["html"])
        self.assertIn("<h3>", entries[0]["html"])

    def test_file_not_found_returns_empty_list(self):
        with patch.object(changelog_module, "_CHANGELOG_PATH") as path_mock:
            path_mock.read_text.side_effect = FileNotFoundError
            entries = changelog_module._parse_changelog()
        self.assertEqual(entries, [])


class LatestVersionTests(TestCase):
    def setUp(self):
        changelog_module.get_latest_version.cache_clear()
        self.addCleanup(changelog_module.get_latest_version.cache_clear)

    def _latest(self, md):
        with patch.object(changelog_module, "_CHANGELOG_PATH") as path_mock:
            path_mock.read_text.return_value = md
            return changelog_module.get_latest_version()

    def test_reads_the_first_heading(self):
        latest = self._latest(
            "# Changelog\n\n## 0.18.0 - Newer\n\nA.\n\n## 0.17.0\n\nB.\n"
        )
        self.assertEqual(latest, "0.18.0")

    def test_renders_no_markdown(self):
        with patch.object(changelog_module.mistune, "create_markdown") as render:
            self._latest("## 0.18.0\n\n### Highlights\n\nA.\n")
        render.assert_not_called()

    def test_no_heading_is_none(self):
        self.assertIsNone(self._latest("# Changelog\n\nNothing yet.\n"))

    def test_missing_file_is_none(self):
        with patch.object(changelog_module, "_CHANGELOG_PATH") as path_mock:
            path_mock.read_text.side_effect = FileNotFoundError
            self.assertIsNone(changelog_module.get_latest_version())

    def test_matches_the_first_parsed_entry_of_the_real_file(self):
        self.assertEqual(
            changelog_module.get_latest_version(),
            changelog_module.get_changelog_entries()[0]["version"],
        )

    def test_reads_the_file_once_per_process(self):
        with patch.object(changelog_module, "_CHANGELOG_PATH") as path_mock:
            path_mock.read_text.return_value = "## 0.18.0\n"
            changelog_module.get_latest_version()
            changelog_module.get_latest_version()
        path_mock.read_text.assert_called_once()
