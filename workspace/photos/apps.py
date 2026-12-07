from django.apps import AppConfig
from django.utils.translation import gettext_lazy, pgettext_lazy


class PhotosConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.photos"

    def ready(self):
        from workspace.photos.user_settings import PhotosSettings
        from workspace.users.settings_registry import user_settings_registry

        user_settings_registry.register("photos", PhotosSettings)

        from workspace.common.vectors.schema import register_vector_index
        from workspace.core.module_registry import (
            CommandInfo,
            ModuleInfo,
            SearchProviderInfo,
            registry,
        )
        from workspace.files.properties_sections import (
            PropertiesSection,
            properties_section_registry,
        )
        from workspace.files.sensitivity import (
            SensitivityProvider,
            register_sensitivity_provider,
        )
        from workspace.people.sections import PersonSection
        from workspace.people.sections import (
            section_registry as person_section_registry,
        )
        from workspace.photos import signals  # noqa: F401

        # The album and face actions register on import. Imported here rather than
        # lazily so a broken import fails the boot instead of a worker
        # answering "no actions" forever.
        from workspace.photos.actions import album as album_actions  # noqa: F401
        from workspace.photos.actions import face as face_actions  # noqa: F401
        from workspace.photos.indexes import FACE_EMBEDDINGS, PHOTO_EMBEDDINGS
        from workspace.photos.queries import has_photos_of_person
        from workspace.photos.search import search_photos

        # Imported for the @on_event side effect, here rather than
        # lazily so a broken import fails the boot instead of leaving uploads
        # silently unanalyzed.
        from workspace.photos.services import handlers  # noqa: F401
        from workspace.photos.services.details import (
            is_section_visible,
            is_video_section_visible,
            section_context,
            video_section_context,
        )
        from workspace.photos.services.sensitive_photos import (
            mark_sensitive,
            sensitive_level_expression,
        )

        register_vector_index(FACE_EMBEDDINGS)
        register_vector_index(PHOTO_EMBEDDINGS)

        from workspace.core.activity_registry import (
            ActivityProviderInfo,
            activity_registry,
        )
        from workspace.photos.activity import PhotosActivityProvider

        activity_registry.register(
            ActivityProviderInfo(
                slug="photos",
                label=gettext_lazy("Photos"),
                icon="images",
                provider_cls=PhotosActivityProvider,
            )
        )

        registry.register(
            ModuleInfo(
                name=gettext_lazy("Photos"),
                slug="photos",
                description=gettext_lazy(
                    "Browse your photos and videos by the day they were taken."
                ),
                icon="images",
                color="lime",
                url="/photos",
                order=12,
            )
        )

        registry.register_search_provider(
            SearchProviderInfo(
                slug="photos",
                module_slug="photos",
                search_fn=search_photos,
                scoped=True,
                refines=("files",),
            )
        )

        # A contact's page in People lists the photos they are in, through
        # the viewer's own face clusters: people never learns about faces.
        person_section_registry.register(
            PersonSection(
                slug="photos",
                label=gettext_lazy("Photos"),
                icon="images",
                template="photos/ui/partials/person_photos_section.html",
                order=50,
                is_visible=has_photos_of_person,
            )
        )

        # Files blurs what photos flags: the flag is on the MediaItem row.
        register_sensitivity_provider(
            SensitivityProvider(level=sensitive_level_expression, mark=mark_sensitive)
        )

        properties_section_registry.register(
            PropertiesSection(
                slug="photo",
                label=gettext_lazy("Photo"),
                template="photos/ui/partials/properties_section.html",
                is_visible=is_section_visible,
                get_context=section_context,
                scripts=(
                    "photos/ui/js/vendor/leaflet/leaflet.js",
                    "photos/ui/js/photo_map.js",
                ),
                stylesheets=("photos/ui/css/vendor/leaflet/leaflet.css",),
            )
        )
        properties_section_registry.register(
            PropertiesSection(
                slug="video",
                label=gettext_lazy("Video"),
                template="photos/ui/partials/properties_video_section.html",
                is_visible=is_video_section_visible,
                get_context=video_section_context,
            )
        )

        registry.register_commands(
            [
                CommandInfo(
                    name=gettext_lazy("Photos"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "photos"),
                        pgettext_lazy("command palette keyword", "pictures"),
                        pgettext_lazy("command palette keyword", "images"),
                        pgettext_lazy("command palette keyword", "videos"),
                        pgettext_lazy("command palette keyword", "timeline"),
                        pgettext_lazy("command palette keyword", "gallery"),
                    ],
                    icon="images",
                    url="/photos",
                    kind="navigate",
                    module_slug="photos",
                    order=12,
                ),
                CommandInfo(
                    name=gettext_lazy("Favorite photos"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "favorites"),
                        pgettext_lazy("command palette keyword", "starred photos"),
                        pgettext_lazy("command palette keyword", "best pictures"),
                    ],
                    icon="star",
                    url="/photos?favorites=1",
                    kind="navigate",
                    module_slug="photos",
                    order=13,
                ),
                CommandInfo(
                    name=gettext_lazy("Videos"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "videos"),
                        pgettext_lazy("command palette keyword", "movies"),
                        pgettext_lazy("command palette keyword", "clips"),
                        pgettext_lazy("command palette keyword", "recordings"),
                    ],
                    icon="video",
                    url="/photos?type=video",
                    kind="navigate",
                    module_slug="photos",
                    order=14,
                ),
                CommandInfo(
                    name=gettext_lazy("Undated photos"),
                    keywords=[
                        pgettext_lazy("command palette keyword", "undated"),
                        pgettext_lazy("command palette keyword", "no date"),
                        pgettext_lazy("command palette keyword", "screenshots"),
                        pgettext_lazy("command palette keyword", "photos"),
                    ],
                    icon="calendar-x",
                    url="/photos?date=undated",
                    kind="navigate",
                    module_slug="photos",
                    order=15,
                ),
            ]
        )
