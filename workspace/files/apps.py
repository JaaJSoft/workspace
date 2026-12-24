import importlib
import os

from django.apps import AppConfig
from django.core.files.base import File as DjangoFile
from django.utils.translation import gettext_lazy, pgettext_lazy

from workspace.common.search.schema import register_fulltext_index


class FilesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.files"

    def ready(self):
        from workspace.files.user_settings import FilesSettings
        from workspace.users.settings_registry import user_settings_registry

        user_settings_registry.register("files", FilesSettings)

        # Django's default chunk size (64 KB) causes hundreds of small writes
        # for multi-MB files. On replicated storage (e.g. Longhorn) each write
        # must be confirmed by every replica, so larger chunks dramatically
        # reduce the number of round-trips (224 -> 7 for a 14 MB file).
        DjangoFile.DEFAULT_CHUNK_SIZE = int(
            os.getenv("FILE_UPLOAD_CHUNK_SIZE", 2 * 1024 * 1024)
        )

        from workspace.files.services.raster_formats import register_decoders

        register_decoders()

        from workspace.core.events import event_registry
        from workspace.core.module_registry import (
            CommandInfo,
            ModuleInfo,
            SearchProviderInfo,
            registry,
        )
        from workspace.core.sse_registry import SSEProviderInfo, sse_registry
        from workspace.files import events
        from workspace.files.search import search_files
        from workspace.files.sse_provider import FilesSSEProvider

        registry.register(
            ModuleInfo(
                name=gettext_lazy("Files"),
                slug="files",
                description=gettext_lazy("Store, organize and share files."),
                icon="hard-drive",
                color="indigo",
                url="/files",
                order=10,
            )
        )

        registry.register_search_provider(
            SearchProviderInfo(
                slug="files",
                module_slug="files",
                search_fn=search_files,
                scoped=True,
            )
        )

        sse_registry.register(
            SSEProviderInfo(
                slug="files",
                provider_cls=FilesSSEProvider,
            )
        )
        event_registry.register_module(events)

        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("Files"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "files"),
                        pgettext_lazy("command palette keyword", "documents"),
                        pgettext_lazy("command palette keyword", "storage"),
                    ],
                    icon="hard-drive",
                    url="/files",
                    kind="navigate",
                    module_slug="files",
                    order=10,
                ),
                CommandInfo(
                    name=gettext_lazy("Favorite files"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "favorites"),
                        pgettext_lazy("command palette keyword", "starred"),
                        pgettext_lazy("command palette keyword", "bookmarked"),
                    ],
                    icon="star",
                    url="/files?favorites=1",
                    kind="navigate",
                    module_slug="files",
                    order=11,
                ),
                CommandInfo(
                    name=gettext_lazy("Recent files"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "recent"),
                        pgettext_lazy("command palette keyword", "last opened"),
                        pgettext_lazy("command palette keyword", "history"),
                    ],
                    icon="clock",
                    url="/files?recent=1",
                    kind="navigate",
                    module_slug="files",
                    order=12,
                ),
                CommandInfo(
                    name=gettext_lazy("Trash"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "trash"),
                        pgettext_lazy("command palette keyword", "deleted"),
                        pgettext_lazy("command palette keyword", "recycle bin"),
                    ],
                    icon="trash-2",
                    url="/files/trash",
                    kind="navigate",
                    module_slug="files",
                    order=13,
                ),
                CommandInfo(
                    name=gettext_lazy("Shared with me"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "shared"),
                        pgettext_lazy("command palette keyword", "sharing"),
                        pgettext_lazy("command palette keyword", "received"),
                    ],
                    icon="share-2",
                    url="/files?shared=1",
                    kind="navigate",
                    module_slug="files",
                    order=14,
                ),
                CommandInfo(
                    name=gettext_lazy("Shared by me"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "shared"),
                        pgettext_lazy("command palette keyword", "sharing"),
                        pgettext_lazy("command palette keyword", "public links"),
                    ],
                    icon="share",
                    url="/files/shared-by-me",
                    kind="navigate",
                    module_slug="files",
                    order=15,
                ),
            ]
        )

        from workspace.core.activity_registry import (
            ActivityProviderInfo,
            activity_registry,
        )
        from workspace.files.activity import FilesActivityProvider

        activity_registry.register(
            ActivityProviderInfo(
                slug="files",
                label=gettext_lazy("Files"),
                icon="hard-drive",
                provider_cls=FilesActivityProvider,
            )
        )

        from workspace.ai.tool_registry import tool_registry
        from workspace.files.ai_tools import FilesToolProvider

        tool_registry.register_provider(FilesToolProvider())

        from django.contrib.auth import get_user_model
        from django.db.models.signals import m2m_changed

        from workspace.files.signals import revoke_sharing_on_group_leave

        m2m_changed.connect(
            revoke_sharing_on_group_leave,
            sender=get_user_model().groups.through,
            dispatch_uid="files_revoke_sharing_on_group_leave",
        )

        # Register Prometheus metrics + storage-bytes collector.
        from workspace.files import metrics  # noqa: F401

        # Declare the full-text index so post_migrate can restore its SQLite
        # side after a migration.
        from workspace.files.services.search_index import FILES_FTS

        register_fulltext_index(FILES_FTS)

        # Deployment-time configuration validation (import registers the check).
        from workspace.files import checks  # noqa: F401

        # Register the upload processors and the subscribers of the files
        # events (import for the register_processor and @on_event side effects).
        from workspace.files.services import (  # noqa: F401
            content_hash,
            details,
            document_info,
            link_events,
            media_info,
            processors,
            search_events,
        )
        from workspace.files.services.scanning import scan_events  # noqa: F401
        from workspace.files.services.thumbnails import handlers  # noqa: F401

        details.register_properties_sections()

        # The actions register on import, and this is their menu order: each
        # category has to stay contiguous. Imported here rather than lazily so
        # a broken import fails the boot instead of a worker answering "no
        # actions" forever.
        for action_module in (
            "open",
            "transfer",
            "organize",
            "edit",
            "extract",
            "optimize",
            "info",
            "danger",
            "trash",
        ):
            importlib.import_module(f"workspace.files.actions.{action_module}")
