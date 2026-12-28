from django.apps import AppConfig


class AIConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.ai"

    def ready(self):
        from workspace.ai.sse_provider import AISSEProvider, AIStreamSSEProvider
        from workspace.core.sse_registry import SSEProviderInfo, sse_registry

        sse_registry.register(
            SSEProviderInfo(
                slug="ai",
                provider_cls=AISSEProvider,
            )
        )
        sse_registry.register(
            SSEProviderInfo(
                slug="ai_stream",
                provider_cls=AIStreamSSEProvider,
            )
        )

        from workspace.ai import events
        from workspace.core.events import event_registry

        event_registry.register_module(events)

        from django.db.models.signals import post_delete

        from workspace.ai import signals
        from workspace.ai.models import AITask

        post_delete.connect(
            signals.handle_task_deleted,
            sender=AITask,
            dispatch_uid="ai_task_deleted",
        )

        from workspace.ai.tool_registry import tool_registry
        from workspace.ai.tools import CoreToolProvider

        tool_registry.register_provider(CoreToolProvider())

        from workspace.ai.tools import ScheduleToolProvider

        tool_registry.register_provider(ScheduleToolProvider())

        from workspace.ai.tools import AgentGoalToolProvider

        tool_registry.register_provider(AgentGoalToolProvider())

        from workspace.ai.tools import WeatherToolProvider

        tool_registry.register_provider(WeatherToolProvider())

        from workspace.ai.tools import SearchToolProvider

        tool_registry.register_provider(SearchToolProvider())

        from workspace.ai.tools import DrawingToolProvider

        tool_registry.register_provider(DrawingToolProvider())

        from django.conf import settings

        if getattr(settings, "AI_IMAGE_MODEL", ""):
            from workspace.ai.tools import ImageToolProvider

            tool_registry.register_provider(ImageToolProvider())

        if getattr(settings, "AI_TTS_MODEL", ""):
            from workspace.ai.tools import VoiceToolProvider

            tool_registry.register_provider(VoiceToolProvider())

        if getattr(settings, "SEARXNG_URL", ""):
            from workspace.ai.tools import WebToolProvider

            tool_registry.register_provider(WebToolProvider())

        # Import task submodules so Celery's autodiscover_tasks() sees them
        # via the @shared_task decorators evaluated at import time.
        from workspace.ai.tasks import (  # noqa: F401
            agent_goals,
            calendar,
            captions,
            chat,
            editor,
            housekeeping,
            images,
            mail,
            scheduled,
        )
