from django.urls import path

from .views import account, entries, folders, migration, tags, vaults

V = "api/v1/vault"

urlpatterns = [
    path(f"{V}/account", account.AccountView.as_view(), name="vault-account"),
    path(
        f"{V}/account/finalize",
        account.AccountFinalizeView.as_view(),
        name="vault-account-finalize",
    ),
    path(
        f"{V}/account/rotate",
        account.AccountRotateView.as_view(),
        name="vault-account-rotate",
    ),
    path(
        f"{V}/account/confirm",
        account.AccountConfirmView.as_view(),
        name="vault-account-confirm",
    ),
    path(
        f"{V}/migrations",
        migration.MigrationListView.as_view(),
        name="vault-migrations",
    ),
    path(f"{V}/vaults", vaults.VaultListView.as_view(), name="vault-list"),
    path(
        f"{V}/vaults/available-actions",
        vaults.VaultAvailableActionsView.as_view(),
        name="vault-available-actions",
    ),
    path(
        f"{V}/vaults/<uuid:uuid>",
        vaults.VaultDetailView.as_view(),
        name="vault-detail",
    ),
    path(
        f"{V}/vaults/<uuid:uuid>/migrate",
        migration.VaultMigrateView.as_view(),
        name="vault-migrate",
    ),
    path(f"{V}/folders", folders.FolderListView.as_view(), name="vault-folder-list"),
    path(
        f"{V}/folders/batch",
        folders.FolderBatchView.as_view(),
        name="vault-folder-batch",
    ),
    path(
        f"{V}/folders/<uuid:uuid>",
        folders.FolderDetailView.as_view(),
        name="vault-folder-detail",
    ),
    path(f"{V}/tags", tags.TagListView.as_view(), name="vault-tag-list"),
    path(f"{V}/tags/batch", tags.TagBatchView.as_view(), name="vault-tag-batch"),
    path(
        f"{V}/tags/<uuid:uuid>",
        tags.TagDetailView.as_view(),
        name="vault-tag-detail",
    ),
    path(f"{V}/entries", entries.EntryListView.as_view(), name="vault-entry-list"),
    path(
        f"{V}/entries/trash",
        entries.EntryTrashView.as_view(),
        name="vault-entry-trash",
    ),
    path(
        f"{V}/entries/batch",
        entries.EntryBatchView.as_view(),
        name="vault-entry-batch",
    ),
    path(
        f"{V}/entries/available-actions",
        entries.EntryAvailableActionsView.as_view(),
        name="vault-entry-available-actions",
    ),
    path(
        f"{V}/entries/<uuid:uuid>",
        entries.EntryDetailView.as_view(),
        name="vault-entry-detail",
    ),
    path(
        f"{V}/entries/<uuid:uuid>/restore",
        entries.EntryRestoreView.as_view(),
        name="vault-entry-restore",
    ),
]
