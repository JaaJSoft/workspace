import tomllib

from django.conf import settings
from django.test import SimpleTestCase

# orjson: heap overflow in dumps() (CVE-2026-120506) and one JSON key taken for
# another in loads() (CVE-2026-111182), neither fixed upstream. A package that
# depends on it brings it back as surely as naming it does.
BANNED = {"orjson"}


class BannedPackagesTests(SimpleTestCase):
    def test_no_banned_package_is_locked(self):
        lock = tomllib.loads(
            (settings.BASE_DIR / "uv.lock").read_text(encoding="utf-8")
        )
        locked = {package["name"] for package in lock["package"]}

        self.assertIn("django", locked)
        self.assertEqual(locked & BANNED, set())
