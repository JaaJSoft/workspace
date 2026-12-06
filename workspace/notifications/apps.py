from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.notifications"

    def ready(self):
        from workspace.core.sse_registry import SSEProviderInfo, sse_registry
        from workspace.notifications.sse_provider import NotificationsSSEProvider

        sse_registry.register(
            SSEProviderInfo(
                slug="notifications",
                provider_cls=NotificationsSSEProvider,
            )
        )

        from workspace.core.events import event_registry
        from workspace.notifications import events

        event_registry.register_module(events)

        from django.db.models.signals import post_delete

        from workspace.notifications import signals
        from workspace.notifications.models import Notification

        post_delete.connect(
            signals.handle_notification_deleted,
            sender=Notification,
            dispatch_uid="notifications_notification_deleted",
        )
