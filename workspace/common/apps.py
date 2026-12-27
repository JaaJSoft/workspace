from django.apps import AppConfig
from django.db.backends.signals import connection_created
from django.db.models.signals import post_migrate


class CommonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workspace.common"

    def ready(self):
        from django.core.checks import register

        from workspace.common.bulk_update import bind_bulk_update
        from workspace.common.db.checks import check_sqlite_planner
        from workspace.common.folding import register_sqlite_fold
        from workspace.common.gevent_asyncio import isolate_asyncio_per_greenlet
        from workspace.common.in_lists import bind_long_lists
        from workspace.common.search.checks import check_sqlite_fts_support
        from workspace.common.search.schema import rebuild_sqlite_fts_indexes
        from workspace.common.serializers import bind_relation_messages
        from workspace.common.vectors.checks import check_vector_backends
        from workspace.common.vectors.sqlite import load_sqlite_vec

        register(check_sqlite_fts_support)
        register(check_sqlite_planner)
        register(check_vector_backends)

        bind_long_lists()
        bind_bulk_update()
        bind_relation_messages()
        isolate_asyncio_per_greenlet()

        # Before any query: a connection opened without sqlite-vec keeps
        # serving vector search from the numpy fallback.
        connection_created.connect(
            load_sqlite_vec, dispatch_uid="common.load_sqlite_vec"
        )

        connection_created.connect(
            register_sqlite_fold, dispatch_uid="common.register_sqlite_fold"
        )

        # Django emits every post_migrate signal at the end of the whole
        # migrate command, so this single hookup runs after all apps'
        # migrations regardless of app order.
        post_migrate.connect(rebuild_sqlite_fts_indexes, sender=self)
