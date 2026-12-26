from django.apps import AppConfig


class CallsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.calls"

    def ready(self):
        from workspace.core.events import event_registry
        from workspace.core.sse_registry import SSEProviderInfo, sse_registry
        from workspace.users.settings_registry import user_settings_registry

        from . import events
        from .sse_provider import SLUG, CallsSSEProvider
        from .user_settings import CallsSettings

        user_settings_registry.register("calls", CallsSettings)
        sse_registry.register(SSEProviderInfo(slug=SLUG, provider_cls=CallsSSEProvider))
        event_registry.register_module(events)
