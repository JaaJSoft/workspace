from django.apps import AppConfig
from django.utils.translation import gettext_lazy, pgettext_lazy


class ImportsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.imports"

    def ready(self):
        from workspace.core.events import event_registry
        from workspace.core.module_registry import CommandInfo, ModuleInfo, registry
        from workspace.core.sse_registry import SSEProviderInfo, sse_registry

        from . import events
        from .importers.base import register_builtin_importers
        from .providers.registry import register_builtin_providers
        from .sse_provider import SLUG, ImportsSSEProvider

        register_builtin_providers()
        register_builtin_importers()
        sse_registry.register(
            SSEProviderInfo(slug=SLUG, provider_cls=ImportsSSEProvider)
        )
        event_registry.register_module(events)

        # A real module (page, commands, notifications) that is used once when
        # arriving rather than lived in, so it stays off the home dashboard.
        registry.register(
            ModuleInfo(
                name=gettext_lazy("Imports"),
                slug="imports",
                description=gettext_lazy(
                    "Bring your files and contacts over from another cloud."
                ),
                icon="download-cloud",
                color="cyan",
                url="/imports",
                order=90,
                preview=True,
                show_on_dashboard=False,
            )
        )

        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("Import from another cloud"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "import"),
                        pgettext_lazy("command palette keyword", "migrate"),
                        pgettext_lazy("command palette keyword", "nextcloud"),
                        pgettext_lazy("command palette keyword", "webdav"),
                        pgettext_lazy("command palette keyword", "cloud"),
                        pgettext_lazy("command palette keyword", "contacts"),
                    ],
                    icon="download-cloud",
                    url="/imports?new=1",
                    kind="navigate",
                    module_slug="imports",
                    order=90,
                ),
                CommandInfo(
                    name=gettext_lazy("My imports"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "imports"),
                        pgettext_lazy("command palette keyword", "migration"),
                        pgettext_lazy("command palette keyword", "jobs"),
                    ],
                    icon="download-cloud",
                    url="/imports",
                    kind="navigate",
                    module_slug="imports",
                    order=91,
                ),
            ]
        )
