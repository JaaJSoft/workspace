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

The test jobs also number their shards by hand, and a number missing from the
list is a share of the suite that is never run - and the workflow stays green
while doing it. Those lists are checked here, and so is the pattern the JS job
finds its files with. ``test_ci_shards`` covers what each shard is made of.
"""

import re
import tomllib
import unittest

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
SHARDS_RE = re.compile(r"^ +shard: \[(?P<shards>[\d, ]+)\]$", re.M)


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


class ShardTests(unittest.TestCase):
    def test_every_shard_of_the_split_has_its_job(self):
        for job, suite in (("test", "unit"), ("e2e", "e2e")):
            with self.subTest(job):
                body = _job_body(job)
                shards = [int(n) for n in SHARDS_RE.search(body)["shards"].split(",")]
                self.assertEqual(shards, list(range(1, len(shards) + 1)))
                self.assertIn(
                    f"scripts/ci_tests.py {suite} "
                    "--shard ${{ matrix.shard }}/${{ strategy.job-total }}\n",
                    body,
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
