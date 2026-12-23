"""The Docker Compose example hands the app the settings its README documents.

Compose reads `.env` to fill the `${...}` of the file, and gives a container
only what its service names. A documented variable the file did not name was
ignored without an error.
"""

import re
import unittest

import yaml
from django.conf import settings

DEPLOYMENT = settings.BASE_DIR / "docs" / "deployments" / "docker-compose"
APP_SERVICES = ("web", "celery-worker", "migrate")
# Read by Compose itself, to pick the image.
COMPOSE_ONLY = {"WORKSPACE_IMAGE"}


def _documented_variables():
    readme = (DEPLOYMENT / "README.md").read_text(encoding="utf-8")
    return set(re.findall(r"^\| `([A-Z][A-Z0-9_]+)`", readme, re.M)) - COMPOSE_ONLY


def _reads_env_file(service):
    return any(
        (entry["path"] if isinstance(entry, dict) else entry) == ".env"
        for entry in service.get("env_file", [])
    )


class DockerComposeEnvironmentTests(unittest.TestCase):
    def test_every_documented_variable_reaches_the_app(self):
        compose = yaml.safe_load(
            (DEPLOYMENT / "docker-compose.yml").read_text(encoding="utf-8")
        )
        documented = _documented_variables()
        self.assertIn("SECRET_KEY", documented)

        for name in APP_SERVICES:
            service = compose["services"][name]
            environment = service["environment"]
            ignored = {
                variable
                for variable in documented
                # `environment` wins over `env_file`, so a value written there
                # has to come from the variable itself.
                if (
                    f"${{{variable}" not in str(environment[variable])
                    if variable in environment
                    else not _reads_env_file(service)
                )
            }
            with self.subTest(service=name):
                self.assertEqual(ignored, set())
