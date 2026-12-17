"""Core Django settings: paths, debug flags, hosts, URLs, i18n.

Every other settings module builds on the flags defined here.
"""

import mimetypes
import os
import sys
from pathlib import Path

from .env import env_app_version, env_bool, env_list, env_secret_key

# Fix MIME types for JavaScript modules on Windows
mimetypes.add_type("application/javascript", ".js", True)
mimetypes.add_type("application/javascript", ".mjs", True)

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env_bool("DEBUG", default=True)

# Required with DEBUG off; a development key stands in with DEBUG on.
SECRET_KEY = env_secret_key(DEBUG)

# True while running the test suite: disables the debug toolbar and swaps in
# cheaper password hashing / a file-backed test database.
TESTING = "test" in sys.argv

# ALLOWED_HOSTS configurable via comma-separated env; default allows all in container use
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS") or (["*"] if not DEBUG else [])

ROOT_URLCONF = "workspace.urls"

# Disable automatic slash appending to URLs
APPEND_SLASH = False

WSGI_APPLICATION = "workspace.wsgi.application"

# Redirects MEDIA_ROOT to a temporary directory for the duration of a test
# run, so uploads never land in the checkout.
TEST_RUNNER = "workspace.test_runner.MediaRootTestRunner"

# Application version: APP_VERSION, else the release in pyproject.toml ("dev"
# with DEBUG on).
APP_VERSION = env_app_version(DEBUG, BASE_DIR / "pyproject.toml")

# Audience that may reach modules flagged preview=True. Outside it a preview
# module is hidden from the home page, nav, command palette and search, and its
# pages and API answer 404 (workspace.core.module_guard). One of: all, staff,
# admin, none (default staff). Validated/normalized at read time in
# workspace.core.services.module_visibility.
PREVIEW_VISIBILITY = os.getenv("PREVIEW_VISIBILITY", "staff")

# Internationalization
# https://docs.djangoproject.com/en/6.0/topics/i18n/

# The fallback for anonymous pages and for users who never picked a language.
# The interface is written in English and translated through gettext catalogs
# kept in each app's own locale/ directory (docs/guides/translations.md).
LANGUAGE_CODE = "en"

# Each language is named in itself: a picker that showed "French" to a reader
# who cannot read English would hide the very option they are looking for.
LANGUAGES = [
    ("en", "English"),
    ("fr", "Français"),
]

TIME_ZONE = "UTC"

USE_I18N = True

USE_TZ = True

# Default primary key field type
# https://docs.djangoproject.com/en/5.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
