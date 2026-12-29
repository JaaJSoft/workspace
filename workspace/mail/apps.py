from django.apps import AppConfig
from django.utils.translation import gettext_lazy, pgettext_lazy


class MailConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.mail"
    label = "mail"

    def ready(self):
        from workspace.mail.user_settings import MailSettings
        from workspace.users.settings_registry import user_settings_registry

        user_settings_registry.register("mail", MailSettings)

        from workspace.core.events import event_registry
        from workspace.core.sse_registry import SSEProviderInfo, sse_registry

        from . import events
        from .sse_provider import SLUG, MailSSEProvider

        sse_registry.register(SSEProviderInfo(slug=SLUG, provider_cls=MailSSEProvider))
        event_registry.register_module(events)

        from workspace.common.search.schema import register_fulltext_index
        from workspace.mail.search import MAIL_FTS, search_contacts, search_mail

        register_fulltext_index(MAIL_FTS)

        from workspace.core.module_registry import (
            CommandInfo,
            ModuleInfo,
            SearchProviderInfo,
            registry,
        )

        registry.register(
            ModuleInfo(
                name=gettext_lazy("Mail"),
                slug="mail",
                description=gettext_lazy(
                    "Read and send emails from external mail accounts."
                ),
                icon="mail",
                color="amber",
                url="/mail",
                order=25,
            )
        )

        registry.register_search_provider(
            SearchProviderInfo(
                slug="mail",
                module_slug="mail",
                search_fn=search_mail,
            )
        )

        registry.register_search_provider(
            SearchProviderInfo(
                slug="mail-contacts",
                module_slug="mail",
                search_fn=search_contacts,
            )
        )

        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("Mail"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "mail"),
                        pgettext_lazy("command palette keyword", "email"),
                        pgettext_lazy("command palette keyword", "inbox"),
                    ],
                    icon="mail",
                    url="/mail",
                    kind="navigate",
                    module_slug="mail",
                    order=25,
                ),
                CommandInfo(
                    name=gettext_lazy("New email"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "new email"),
                        pgettext_lazy("command palette keyword", "compose"),
                        pgettext_lazy("command palette keyword", "send"),
                    ],
                    icon="mail-plus",
                    url="/mail?compose=",
                    kind="action",
                    module_slug="mail",
                    order=26,
                ),
            ]
        )

        from workspace.ai.tool_registry import tool_registry
        from workspace.mail.ai_tools import MailToolProvider

        tool_registry.register_provider(MailToolProvider())

        from workspace.core.activity_registry import (
            ActivityProviderInfo,
            activity_registry,
        )
        from workspace.mail.activity import MailActivityProvider

        activity_registry.register(
            ActivityProviderInfo(
                slug="mail",
                label=gettext_lazy("Mail"),
                icon="mail",
                provider_cls=MailActivityProvider,
            )
        )

        from workspace.mail.services.correspondents import correspondent_counts
        from workspace.people.message_counts import message_count_registry

        message_count_registry.register(correspondent_counts)

        import workspace.mail.person_actions  # noqa: F401 - registers the actions
        import workspace.mail.signals  # noqa: F401
        from workspace.core.today_registry import TodaySource, today_registry
        from workspace.mail.today import important_mail, is_urgent_mail

        today_registry.register(
            TodaySource(
                slug="mail",
                module_slug="mail",
                label=gettext_lazy("Mail"),
                description=gettext_lazy(
                    "Starred mail, and unread mail with a label that notifies you."
                ),
                icon="mail",
                url="/mail",
                items_fn=important_mail,
                template="mail/ui/partials/today_mail.html",
                is_urgent=is_urgent_mail,
                order=30,
            )
        )
