from django.apps import AppConfig
from django.utils.translation import gettext_lazy, pgettext_lazy


class PeopleConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.people"

    def ready(self):
        from workspace.people.user_settings import PeopleSettings
        from workspace.users.settings_registry import user_settings_registry

        user_settings_registry.register("people", PeopleSettings)

        import workspace.people.services.sync_log  # noqa: F401 - signal receivers
        from workspace.core.module_registry import ModuleInfo, registry

        registry.register(
            ModuleInfo(
                name=gettext_lazy("People"),
                slug="people",
                description=gettext_lazy("Keep your contacts in one address book."),
                icon="contact",
                color="rose",
                url="/people",
                order=32,
            )
        )

        from workspace.core.module_registry import CommandInfo, SearchProviderInfo

        # Registers the actions at boot; a broken import fails the boot
        # instead of a worker answering "no actions" forever.
        from workspace.people.actions import (  # noqa: F401
            contact as contact_actions,
        )
        from workspace.people.actions import person as person_actions  # noqa: F401
        from workspace.people.search import search_persons

        registry.register_search_provider(
            SearchProviderInfo(
                slug="people",
                module_slug="people",
                search_fn=search_persons,
                scoped=True,
            )
        )
        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("People"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "people"),
                        pgettext_lazy("command palette keyword", "contacts"),
                        pgettext_lazy("command palette keyword", "address book"),
                    ],
                    icon="contact",
                    url="/people",
                    kind="navigate",
                    module_slug="people",
                    order=35,
                ),
                CommandInfo(
                    name=gettext_lazy("New contact"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "new contact"),
                        pgettext_lazy("command palette keyword", "new person"),
                        pgettext_lazy("command palette keyword", "add contact"),
                    ],
                    icon="user-plus",
                    url="/people?action=new-person",
                    kind="action",
                    module_slug="people",
                    order=36,
                ),
                CommandInfo(
                    name=gettext_lazy("Import contacts"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "import contacts"),
                        pgettext_lazy("command palette keyword", "vcard"),
                        pgettext_lazy("command palette keyword", "vcf"),
                    ],
                    icon="upload",
                    url="/people?action=import",
                    kind="action",
                    module_slug="people",
                    order=37,
                ),
            ]
        )
