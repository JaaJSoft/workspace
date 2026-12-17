import gettext as gettext_module

from django.apps import apps
from django.conf import settings
from django.http import Http404
from django.utils import translation
from django.utils.cache import patch_cache_control
from django.views.i18n import JavaScriptCatalog

from workspace.core.services.translations import (
    catalog_version,
    shared_locale_dir,
)

DAY_IN_SECONDS = 24 * 60 * 60
YEAR_IN_SECONDS = 365 * DAY_IN_SECONDS


class WorkspaceJavaScriptCatalog(JavaScriptCatalog):
    """The djangojs catalog of one language, as the gettext() globals scripts call.

    The language comes from the URL, not from the request, so a response is a
    function of its URL and a browser may cache it: the shell links the
    catalog of the language it activated, under the fingerprint of what it
    serves (``catalog_version``), and keeps it for good under that URL.

    Only the workspace apps' catalogs are read. Django's own djangojs catalogs
    (the admin's) translate msgids such as "Today" in their own words, and
    would shadow ours whenever INSTALLED_APPS lists them first.

    The shared module's server-side catalog is served too: the words every
    module uses are translated once, for templates and scripts alike.
    """

    def get(self, request, *args, language, **kwargs):
        if language not in dict(settings.LANGUAGES):
            raise Http404
        self.packages = [
            app.name
            for app in apps.get_app_configs()
            if app.name.startswith("workspace.")
        ]
        with translation.override(language):
            response = super().get(request, *args, **kwargs)
        response["Content-Language"] = language
        if settings.DEBUG:
            patch_cache_control(response, no_cache=True)
        elif request.GET.get("v") == catalog_version():
            # Named by what it serves: another translation is another URL.
            patch_cache_control(
                response, public=True, max_age=YEAR_IN_SECONDS, immutable=True
            )
        else:
            patch_cache_control(response, public=True, max_age=DAY_IN_SECONDS)
        return response

    def get_catalog(self):
        shared = gettext_module.translation(
            "django",
            localedir=shared_locale_dir(),
            languages=[translation.to_locale(translation.get_language())],
            fallback=True,
        )
        catalog = self.translation._catalog
        for key, value in getattr(shared, "_catalog", {}).items():
            if key and key not in catalog:
                catalog[key] = value
        return super().get_catalog()
