"""Guards the CI workflow against drifting from the repository it tests.

The E2E jobs run inside the official Playwright image instead of installing
Chromium on every run. That image only contains the browser build matching
its own tag, and the ``playwright`` Python package only drives the build it
was released with - so the image tag and the locked package version have to
move together. Nothing at runtime checks that: a mismatch surfaces as
"Executable doesn't exist" once the tests are already running. The job's
runner has to be the image's Ubuntu release too: setup-python hands the
container an interpreter built for the host, linked against the host's
OpenSSL, and `import ssl` fails when the container's is older.

The Django and E2E jobs also enumerate their modules by hand, so a module whose
tests land after the matrix was written is never run - and the workflow stays
green while doing it. Those lists are checked against the tree here, and so is
the pattern the JS job finds its files with.
"""

import re
import tomllib
import unittest
from fnmatch import fnmatch

from django.conf import settings

WORKFLOW = settings.BASE_DIR / ".github" / "workflows" / "tests.yml"
DOCKER_WORKFLOW = WORKFLOW.with_name("docker.yml")
IMAGE_CHECKS = settings.BASE_DIR / ".github" / "scripts" / "check_image.sh"
LOCK = settings.BASE_DIR / "uv.lock"

IMAGE_RE = re.compile(
    r"image:\s*mcr\.microsoft\.com/playwright/python:v(?P<version>[\d.]+)-\w+"
)
IMAGE_CODENAME_RE = re.compile(
    r"image:\s*mcr\.microsoft\.com/playwright/python:v[\d.]+-(?P<codename>\w+)"
)
RUNS_ON_RE = re.compile(r"^    runs-on:\s*(?P<runner>\S+)", re.M)
UBUNTU_RUNNERS = {
    "jammy": "ubuntu-22.04",
    "noble": "ubuntu-24.04",
    "resolute": "ubuntu-26.04",
}
JOB_RE = re.compile(r"^  (?P<name>[\w-]+):\n(?P<body>(?:(?:    .*)?\n)*)", re.M)
MATRIX_ENTRY_RE = re.compile(
    r"^ +- module: (?P<module>\w+)\n(?: +files: (?P<files>\S+)\n)?", re.M
)


def _locked_playwright_version():
    lock = tomllib.loads(LOCK.read_text(encoding="utf-8"))
    return next(
        pkg["version"] for pkg in lock["package"] if pkg["name"] == "playwright"
    )


def _job_body(job):
    return next(
        m["body"]
        for m in JOB_RE.finditer(WORKFLOW.read_text(encoding="utf-8"))
        if m["name"] == job
    )


def _matrix(job):
    """The entries of a workflow job's matrix: a module, and which of its test
    files."""
    return [
        (m["module"], m["files"] or "test*.py")
        for m in MATRIX_ENTRY_RE.finditer(_job_body(job))
    ]


def _test_files(browser):
    """The (module, name) of every test file, the browser ones or the others."""
    root = settings.BASE_DIR / "workspace"
    return [
        (path.relative_to(root).parts[0], path.name)
        for path in root.glob("*/tests/**/test_*.py")
        if ("e2e" in path.parts) == browser
    ]


class PlaywrightImageTests(unittest.TestCase):
    def test_e2e_image_matches_locked_playwright_version(self):
        matches = IMAGE_RE.findall(WORKFLOW.read_text(encoding="utf-8"))
        self.assertTrue(matches, "the E2E job no longer runs in the Playwright image")
        for image_version in matches:
            self.assertEqual(
                image_version,
                _locked_playwright_version(),
                "bump the Playwright image tag in tests.yml to the version pinned in uv.lock",
            )

    def test_e2e_runner_matches_image_ubuntu_release(self):
        body = _job_body("e2e")
        codename = IMAGE_CODENAME_RE.search(body)["codename"]
        self.assertEqual(
            RUNS_ON_RE.search(body)["runner"],
            UBUNTU_RUNNERS[codename],
            f"run the e2e job on the Ubuntu release of its -{codename} image, not ubuntu-latest",
        )


class MatrixCoverageTests(unittest.TestCase):
    def test_every_test_file_runs_in_one_job_of_its_matrix(self):
        for job, files in (
            ("test", _test_files(browser=False)),
            ("e2e", _test_files(browser=True)),
        ):
            entries = _matrix(job)
            for module, name in files:
                with self.subTest(job=job, module=module, file=name):
                    jobs = [
                        entry
                        for entry in entries
                        if entry[0] == module and fnmatch(name, entry[1])
                    ]
                    self.assertEqual(
                        len(jobs), 1, f"update the `{job}` matrix in tests.yml"
                    )

    def test_no_job_of_a_matrix_is_empty(self):
        for job, files in (
            ("test", _test_files(browser=False)),
            ("e2e", _test_files(browser=True)),
        ):
            for module, pattern in _matrix(job):
                with self.subTest(job=job, module=module, files=pattern):
                    self.assertTrue(
                        any(m == module and fnmatch(n, pattern) for m, n in files)
                    )

    def test_the_js_job_finds_every_js_test(self):
        pattern = re.search(r'node --test "(?P<glob>[^"]+)"', _job_body("js"))["glob"]
        root = settings.BASE_DIR
        self.assertEqual(
            set(root.glob(pattern)), set((root / "workspace").rglob("*.test.js"))
        )


class ImageCheckTests(unittest.TestCase):
    def test_every_check_of_the_image_is_started_and_waited_for(self):
        """One started and never waited for fails without anyone knowing."""
        checks = re.findall(
            r"^check_([\w-]+)\(\)", IMAGE_CHECKS.read_text(encoding="utf-8"), re.M
        )
        workflow = DOCKER_WORKFLOW.read_text(encoding="utf-8")
        started = re.findall(r"for check in ([\w -]+); do", workflow)
        waited = re.search(r"background\.sh wait (sqlite[\w -]+)$", workflow, re.M)[1]

        self.assertCountEqual(" ".join(started).split(), checks)
        self.assertCountEqual(waited.split(), checks)
