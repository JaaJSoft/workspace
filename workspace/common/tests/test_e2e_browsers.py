import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase
from playwright.sync_api import Error

from workspace.common.tests.e2e.browsers import is_installed, launch


class _BrowserType:
    """A browser whose own build is missing: only a named executable starts."""

    executable_path = "/nowhere/chromium-1/chrome"

    def __init__(self, name="chromium"):
        self.name = name

    def launch(self, **options):
        if "executable_path" not in options:
            raise Error("Executable doesn't exist")
        return options


class PreinstalledChromiumTests(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        environment = mock.patch.dict(
            "os.environ", PLAYWRIGHT_BROWSERS_PATH=directory.name
        )
        environment.start()
        self.addCleanup(environment.stop)

    def _link(self, *names):
        for name in names:
            (self.directory / name).touch()

    def _launched(self, **options):
        started = launch(_BrowserType(), **options)
        self.assertEqual(options.items() - started.items(), set())
        return Path(started["executable_path"]).name

    def test_playwrights_own_build_comes_first(self):
        self._link("chromium")
        browser_type = mock.Mock()

        launch(browser_type, headless=True)

        browser_type.launch.assert_called_once_with(headless=True)

    def test_a_missing_build_falls_back_on_the_one_playwright_would_run(self):
        self._link("chromium", "chromium_headless_shell")

        self.assertEqual(self._launched(headless=True), "chromium_headless_shell")
        self.assertEqual(self._launched(headless=False), "chromium")
        self.assertEqual(self._launched(headless=True, channel="chromium"), "chromium")

    def test_the_full_build_stands_in_for_the_shell(self):
        self._link("chromium")

        self.assertEqual(self._launched(headless=True), "chromium")

    def test_nothing_to_fall_back_on(self):
        with self.assertRaises(Error):
            launch(_BrowserType())
        self.assertFalse(is_installed(_BrowserType()))

        self._link("chromium")
        self.assertTrue(is_installed(_BrowserType()))
        # Only Chromium: another engine is what its tests are about.
        with self.assertRaises(Error):
            launch(_BrowserType("firefox"))
        self.assertFalse(is_installed(_BrowserType("firefox")))


class BrowserTestsTests(SimpleTestCase):
    def test_none_starts_a_browser_on_its_own(self):
        # One that does passes wherever Playwright's own build is installed,
        # CI included.
        starting = [
            path.relative_to(settings.BASE_DIR).as_posix()
            for path in settings.BASE_DIR.glob("workspace/*/tests/e2e/**/*.py")
            if ".launch(" in path.read_text(encoding="utf-8")
        ]

        self.assertEqual(starting, ["workspace/common/tests/e2e/browsers.py"])
