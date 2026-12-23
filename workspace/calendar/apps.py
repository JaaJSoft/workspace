from django.apps import AppConfig
from django.utils.translation import gettext_lazy, pgettext_lazy


class CalendarConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.calendar"
    label = "calendar"

    def ready(self):
        from workspace.calendar.user_settings import CalendarSettings
        from workspace.users.settings_registry import user_settings_registry

        user_settings_registry.register("calendar", CalendarSettings)

        import workspace.calendar.person_actions  # noqa: F401 - registers the actions
        import workspace.calendar.services.sync_log  # noqa: F401 - signal receivers
        from workspace.calendar.search import search_events
        from workspace.core.module_registry import (
            CommandInfo,
            ModuleInfo,
            SearchProviderInfo,
            registry,
        )

        registry.register(
            ModuleInfo(
                name=gettext_lazy("Calendar"),
                slug="calendar",
                description=gettext_lazy(
                    "Plan and manage events, meetings and invitations."
                ),
                icon="calendar",
                color="teal",
                url="/calendar",
                order=20,
            )
        )

        registry.register_search_provider(
            SearchProviderInfo(
                slug="calendar",
                module_slug="calendar",
                search_fn=search_events,
                scoped=True,
            )
        )

        from workspace.calendar.search import search_polls

        registry.register_search_provider(
            SearchProviderInfo(
                slug="calendar_polls",
                module_slug="calendar",
                search_fn=search_polls,
            )
        )

        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("Calendar"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "calendar"),
                        pgettext_lazy("command palette keyword", "agenda"),
                        pgettext_lazy("command palette keyword", "events"),
                        pgettext_lazy("command palette keyword", "planning"),
                    ],
                    icon="calendar",
                    url="/calendar",
                    kind="navigate",
                    module_slug="calendar",
                    order=20,
                ),
                CommandInfo(
                    name=gettext_lazy("New event"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "new event"),
                        pgettext_lazy("command palette keyword", "meeting"),
                        pgettext_lazy("command palette keyword", "schedule"),
                    ],
                    icon="calendar-plus",
                    url="/calendar?action=new-event",
                    kind="action",
                    module_slug="calendar",
                    order=21,
                ),
                CommandInfo(
                    name=gettext_lazy("New poll"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "new poll"),
                        pgettext_lazy("command palette keyword", "survey"),
                        pgettext_lazy("command palette keyword", "vote"),
                    ],
                    icon="bar-chart-3",
                    url="/calendar?action=new-poll",
                    kind="action",
                    module_slug="calendar",
                    order=22,
                ),
            ]
        )

        from workspace.ai.tool_registry import tool_registry
        from workspace.calendar.ai_tools import CalendarToolProvider

        tool_registry.register_provider(CalendarToolProvider())

        from workspace.calendar.activity import CalendarActivityProvider
        from workspace.core.activity_registry import (
            ActivityProviderInfo,
            activity_registry,
        )

        activity_registry.register(
            ActivityProviderInfo(
                slug="calendar",
                # A 64px tab of the activity feed: the French module name is cut there.
                label=pgettext_lazy("activity source", "Calendar"),
                icon="calendar",
                provider_cls=CalendarActivityProvider,
            )
        )

        from workspace.calendar.services.event_search import EVENT_FTS
        from workspace.common.search.schema import register_fulltext_index

        register_fulltext_index(EVENT_FTS)

        from workspace.calendar.today import pending_invitations, todays_events
        from workspace.core.today_registry import TodaySource, today_registry

        today_registry.register(
            TodaySource(
                slug="events",
                module_slug="calendar",
                label=gettext_lazy("Events"),
                description=gettext_lazy("What is left on your calendar today."),
                icon="calendar",
                url="/calendar",
                items_fn=todays_events,
                template="calendar/ui/partials/today_event.html",
                order=10,
            )
        )
        today_registry.register(
            TodaySource(
                slug="invitations",
                module_slug="calendar",
                label=gettext_lazy("Invitations"),
                description=gettext_lazy("Events you have not answered yet."),
                icon="mail-question-mark",
                url="/calendar",
                items_fn=pending_invitations,
                template="calendar/ui/partials/today_invitation.html",
                order=40,
            )
        )
