from django.apps import AppConfig
from django.utils.translation import gettext_lazy, pgettext_lazy


class VaultConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.vault"

    def ready(self):
        from workspace.users.settings_registry import user_settings_registry
        from workspace.vault.user_settings import VaultSettings

        user_settings_registry.register("vault", VaultSettings)

        from django.core.checks import Tags, register

        from workspace.vault.checks import retired_ids_check, test_switches_check

        register(test_switches_check, Tags.security)
        register(retired_ids_check, Tags.database)

        # The entry proxies are Django models, so the app registry has to hold
        # them whatever else imported them: an app registry that depends on
        # import order makes `makemigrations --check` answer differently in CI
        # than it does here. The actions register on import too, and are
        # pulled in here rather than lazily so a broken import fails the boot
        # instead of leaving a worker answering "no actions" forever.
        from workspace.core.module_registry import CommandInfo, ModuleInfo, registry
        from workspace.vault import types  # noqa: F401
        from workspace.vault.actions import entry as entry_actions  # noqa: F401
        from workspace.vault.actions import vault as vault_actions  # noqa: F401

        registry.register(
            ModuleInfo(
                name=gettext_lazy("Vault"),
                slug="vault",
                description=gettext_lazy(
                    "Store passwords in an end-to-end encrypted vault."
                ),
                icon="key-round",
                color="purple",
                url="/vault",
                order=40,
                preview=True,
            )
        )

        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("Vault"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "passwords"),
                        pgettext_lazy("command palette keyword", "vault"),
                        pgettext_lazy("command palette keyword", "secrets"),
                    ],
                    icon="key-round",
                    url="/vault",
                    kind="navigate",
                    module_slug="vault",
                    order=40,
                ),
                CommandInfo(
                    name=gettext_lazy("Lock vault"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "lock"),
                        pgettext_lazy("command palette keyword", "vault"),
                        pgettext_lazy("command palette keyword", "secrets"),
                    ],
                    icon="lock",
                    url="/vault?action=lock",
                    kind="navigate",
                    module_slug="vault",
                    order=41,
                ),
                CommandInfo(
                    name=gettext_lazy("New entry"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "new"),
                        pgettext_lazy("command palette keyword", "entry"),
                        pgettext_lazy("command palette keyword", "password"),
                        pgettext_lazy("command palette keyword", "vault"),
                    ],
                    icon="plus",
                    url="/vault?action=new",
                    kind="navigate",
                    module_slug="vault",
                    order=42,
                ),
            ]
        )
