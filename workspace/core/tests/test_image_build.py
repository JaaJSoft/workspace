"""Guards what goes into the Docker image and what CI says about it.

None of it fails a build: a blob directory missing from .dockerignore, a label
GitHub's metadata overrides or a severity filter the scanner drops all leave a
green workflow behind.
"""

import unittest
from pathlib import Path

import yaml
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
LICENSE_LABEL = "org.opencontainers.image.licenses"


def _patterns(name):
    return {
        line.strip()
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }


def _root_directories(patterns):
    """The patterns naming one directory at the root, such as ``/files/``."""
    return {
        pattern
        for pattern in patterns
        if pattern.startswith("/") and pattern.endswith("/") and pattern.count("/") == 2
    }


def _build_steps():
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
    )
    return workflow["jobs"]["build"]["steps"]


def _inputs_of(action):
    return [
        step["with"]
        for step in _build_steps()
        if step.get("uses", "").startswith(f"{action}@")
    ]


class ImageContentTests(unittest.TestCase):
    def test_what_the_app_writes_into_a_checkout_stays_out_of_the_image(self):
        """MEDIA_ROOT is the checkout by default: its blobs are somebody's
        files, and `COPY . .` takes whatever .dockerignore does not name."""
        written = _root_directories(_patterns(".gitignore"))
        self.assertIn("/files/", written)
        self.assertEqual(written - _patterns(".dockerignore"), set())


class ImageWorkflowTests(unittest.TestCase):
    def test_the_image_is_labelled_with_the_licence_of_the_dockerfile(self):
        (metadata,) = _inputs_of("docker/metadata-action")
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn(f'{LICENSE_LABEL}="BUSL-1.1"', dockerfile)
        self.assertIn(
            f"{LICENSE_LABEL}=BUSL-1.1", metadata.get("labels", "").splitlines()
        )

    def test_the_scan_keeps_its_severity_filter_in_a_sarif_report(self):
        """trivy-action unsets the severity of a SARIF report unless told
        otherwise."""
        (scan,) = _inputs_of("aquasecurity/trivy-action")
        self.assertEqual(scan["format"], "sarif")
        self.assertEqual(scan["severity"], "CRITICAL,HIGH")
        self.assertIs(scan.get("limit-severities-for-sarif"), True)
