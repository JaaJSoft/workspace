"""Guards the version an image runs under.

The version names what browsers keep of the app: the URL of the translation
catalog and of the service worker, which names its caches after it. Two
builds sharing one keep serving each other's cached files, so CI hands every
image a version of its own and the image turns it into APP_VERSION.
"""

import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from django.conf import settings

WORKFLOW = Path(settings.BASE_DIR) / ".github" / "workflows" / "docker.yml"
DOCKERFILE = Path(settings.BASE_DIR) / "Dockerfile"
PYPROJECT = Path(settings.BASE_DIR) / "pyproject.toml"

BUILD_STEP_RE = re.compile(
    r"^      - name: (?P<name>.+)\n(?P<body>(?:(?:        .*)?\n)*)", re.M
)
VERSION_ARG = "APP_VERSION=${{ steps.app_version.outputs.version }}"


def _steps():
    return {
        match["name"]: match["body"]
        for match in BUILD_STEP_RE.finditer(WORKFLOW.read_text(encoding="utf-8"))
    }


def _release():
    with open(PYPROJECT, "rb") as manifest:
        return tomllib.load(manifest)["project"]["version"]


class ImageVersionTests(unittest.TestCase):
    def test_every_image_build_passes_the_version(self):
        """The push re-exports the layers of the smoke-tested build: both
        must be built with the same arguments, the version included."""
        builds = {
            name: body
            for name, body in _steps().items()
            if "uses: docker/build-push-action" in body and "target:" not in body
        }
        self.assertGreaterEqual(len(builds), 2)
        for name, body in builds.items():
            with self.subTest(step=name):
                self.assertIn(VERSION_ARG, body)

    def test_the_image_runs_under_the_version_it_was_built_with(self):
        dockerfile = DOCKERFILE.read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r'(?m)^ARG APP_VERSION=""$')
        self.assertRegex(dockerfile, r"(?m)^ENV APP_VERSION=\$\{APP_VERSION\}$")

    @unittest.skipUnless(shutil.which("bash"), "the CI step is a bash script")
    def test_a_tag_builds_the_release_and_any_other_ref_adds_the_commit(self):
        script = _steps()["Compute the app version"].split("run: |\n", 1)[1]
        sha = "0123456789abcdef0123456789abcdef01234567"
        for ref, expected in (
            ("refs/tags/v" + _release(), _release()),
            ("refs/heads/main", f"{_release()}+0123456"),
            ("refs/pull/2124/merge", f"{_release()}+0123456"),
        ):
            with self.subTest(ref=ref), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "output"
                subprocess.run(
                    ["bash", "-e", "-c", script],
                    cwd=settings.BASE_DIR,
                    env={
                        **os.environ,
                        "GITHUB_REF": ref,
                        "GITHUB_SHA": sha,
                        "GITHUB_OUTPUT": str(output),
                    },
                    check=True,
                )
                self.assertEqual(
                    output.read_text(encoding="utf-8").strip(), f"version={expected}"
                )
