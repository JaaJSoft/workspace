from django.apps import AppConfig
from django.utils.translation import gettext_lazy, pgettext_lazy


class ChatConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.chat"

    def ready(self):
        from workspace.chat.user_settings import ChatSettings
        from workspace.users.settings_registry import user_settings_registry

        user_settings_registry.register("chat", ChatSettings)

        from workspace.chat.services.message_search import CHAT_FTS
        from workspace.common.search.schema import register_fulltext_index

        register_fulltext_index(CHAT_FTS)

        from workspace.chat.search import search_chat_messages, search_conversations
        from workspace.chat.sse_provider import ChatSSEProvider
        from workspace.core.module_registry import (
            CommandInfo,
            ModuleInfo,
            SearchProviderInfo,
            registry,
        )
        from workspace.core.sse_registry import SSEProviderInfo, sse_registry

        registry.register(
            ModuleInfo(
                name=gettext_lazy("Chat"),
                slug="chat",
                description=gettext_lazy(
                    "Real-time messaging with direct and group conversations."
                ),
                icon="message-circle",
                color="sky",
                url="/chat",
                order=15,
            )
        )

        registry.register_search_provider(
            SearchProviderInfo(
                slug="chat",
                module_slug="chat",
                search_fn=search_conversations,
            )
        )

        registry.register_search_provider(
            SearchProviderInfo(
                slug="chat-messages",
                module_slug="chat",
                search_fn=search_chat_messages,
            )
        )

        sse_registry.register(
            SSEProviderInfo(
                slug="chat",
                provider_cls=ChatSSEProvider,
            )
        )

        import workspace.chat.person_actions  # noqa: F401 - registers the actions
        from workspace.chat import events
        from workspace.core.events import event_registry

        event_registry.register_module(events)

        from workspace.calls.sources import call_source_registry
        from workspace.chat.services.call_source import ConversationCalls

        call_source_registry.register(ConversationCalls())

        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("Chat"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "chat"),
                        pgettext_lazy("command palette keyword", "messages"),
                        pgettext_lazy("command palette keyword", "conversations"),
                    ],
                    icon="message-circle",
                    url="/chat",
                    kind="navigate",
                    module_slug="chat",
                    order=15,
                ),
                CommandInfo(
                    name=gettext_lazy("New conversation"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "new chat"),
                        pgettext_lazy("command palette keyword", "message"),
                    ],
                    icon="message-circle-plus",
                    url="/chat?action=new",
                    kind="action",
                    module_slug="chat",
                    order=16,
                ),
            ]
        )

        from workspace.chat.activity import ChatActivityProvider
        from workspace.core.activity_registry import (
            ActivityProviderInfo,
            activity_registry,
        )

        activity_registry.register(
            ActivityProviderInfo(
                slug="chat",
                label=gettext_lazy("Chat"),
                icon="message-circle",
                provider_cls=ChatActivityProvider,
            )
        )

        from workspace.chat.services.person_section import is_person_section_visible
        from workspace.people.sections import PersonSection
        from workspace.people.sections import (
            section_registry as person_section_registry,
        )

        person_section_registry.register(
            PersonSection(
                slug="chat",
                label=gettext_lazy("Conversations"),
                icon="message-circle",
                template="chat/ui/partials/person_conversations_section.html",
                order=40,
                is_visible=is_person_section_visible,
                scripts=("chat/ui/js/conversation_avatar.js",),
            )
        )

        from workspace.ai.tool_registry import tool_registry
        from workspace.chat.ai_tools import ChatToolProvider

        tool_registry.register_provider(ChatToolProvider())

        from django.contrib.auth.models import Group, User
        from django.db.models.signals import m2m_changed, pre_delete

        from workspace.chat import signals as chat_signals

        m2m_changed.connect(
            chat_signals.sync_on_user_groups_changed,
            sender=User.groups.through,
            dispatch_uid="chat_sync_user_groups",
        )
        pre_delete.connect(
            chat_signals.handle_group_pre_delete,
            sender=Group,
            dispatch_uid="chat_group_pre_delete",
        )

        from workspace.chat.models import Conversation

        pre_delete.connect(
            chat_signals.handle_conversation_pre_delete,
            sender=Conversation,
            dispatch_uid="chat_conversation_pre_delete",
        )
