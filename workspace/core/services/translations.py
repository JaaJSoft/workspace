"""Where the interface strings every module shares are translated."""

import functools
import hashlib
from pathlib import Path

import django
from django.apps import apps

# The module whose catalogs hold the strings every module shares ("Cancel",
# "Close", the UI kit's own text). Its server-side catalog is also served to
# the browser, so one msgid covers templates, Python and JavaScript; the
# other modules leave those msgids out of their own catalogs.
SHARED_MODULE = "common"


def shared_locale_dir():
    return Path(apps.get_app_config(SHARED_MODULE).path) / "locale"


def shared_catalogs(module_dir, domain):
    """The shared catalogs whose msgids the *domain* catalog of *module_dir* leaves out.

    The browser reads the shared module's server-side catalog too, so a
    djangojs catalog also leaves out what that one holds - the shared
    module's own included.
    """
    locale_dir = module_dir.parent / SHARED_MODULE / "locale"
    domains = {"django"} if domain == "djangojs" else set()
    if module_dir.name != SHARED_MODULE:
        domains.add(domain)
    return sorted(
        catalog
        for name in domains
        for catalog in locale_dir.glob(f"*/LC_MESSAGES/{name}.po")
    )


@functools.cache
def catalog_version():
    """The token the shell links the JavaScript catalog under.

    The catalog is kept for good under its URL, so the token changes with
    anything it serves: every compiled catalog of the workspace modules, and
    Django, which writes the script around them. A version the app calls
    itself would not do: a build of main, or a release rebuilt with other
    translations, keeps the same one. Read once per process: the files only
    change with a deployment.
    """
    compiled = sorted(
        catalog
        for app in apps.get_app_configs()
        if app.name.startswith("workspace.")
        for catalog in (Path(app.path) / "locale").glob("*/LC_MESSAGES/*.mo")
    )
    return catalog_fingerprint(compiled, django.get_version())


def catalog_fingerprint(compiled, django_version):
    """A short digest of the *compiled* catalog files and of *django_version*."""
    digest = hashlib.sha256(django_version.encode())
    for path in compiled:
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]
