"""The places where the API does not follow its standard yet.

Each entry is a debt, not an exemption: a module brought in line removes its
own, and ``test_api_standard`` fails on an entry that is no longer a gap, so
the list only gets shorter. Nothing is ever added here to get a new endpoint
through."""

KNOWN_GAPS = {
    "another paginator": {
        "chat/services/message_lists.py",
    },
    "error without a body": {
        "vault/views/account.py::AccountConfirmView.post",
        "vault/views/account.py::AccountEnvelopeView.get",
        "vault/views/account.py::AccountFinalizeView.post",
        "vault/views/account.py::AccountInitView.post",
        "vault/views/account.py::AccountRotateView.post",
        "vault/views/entries.py::EntryBatchPurgeView._selection",
        "vault/views/entries.py::EntryBatchPurgeView._whole_trash",
        "vault/views/entries.py::EntryDetailView.delete",
        "vault/views/entries.py::EntryDetailView.get",
        "vault/views/entries.py::EntryDetailView.put",
        "vault/views/entries.py::EntryListView.get",
        "vault/views/entries.py::EntryRestoreView.post",
        "vault/views/entries.py::_EntryWriteMixin._write",
        "vault/views/folders.py::FolderDeleteView.post",
        "vault/views/folders.py::FolderDetailView.patch",
        "vault/views/folders.py::FolderListView.get",
        "vault/views/folders.py::FolderListView.post",
        "vault/views/folders.py::_FolderWriteMixin._verified",
        "vault/views/migration.py::MigrationListView.get",
        "vault/views/migration.py::VaultMigrateView.post",
        "vault/views/tags.py::TagDeleteView.post",
        "vault/views/tags.py::TagDetailView.patch",
        "vault/views/tags.py::TagListView.get",
        "vault/views/tags.py::TagListView.post",
        "vault/views/tags.py::_TagWriteMixin._verified",
        "vault/views/vaults.py::VaultDetailView.delete",
        "vault/views/vaults.py::VaultDetailView.patch",
        "vault/views/vaults.py::VaultListView.post",
    },
    "path vocabulary": {
        "/api/v1/vault/actions",
        "/api/v1/vault/folders/{uuid}/delete",
        "/api/v1/vault/tags/{uuid}/delete",
    },
    "query parameter read by hand": {
        "vault/views/entries.py::EntryListView.get",
        "vault/views/folders.py::FolderListView.get",
        "vault/views/tags.py::TagListView.get",
    },
    "schema complaint": {
        "EntryListView",
        "MigrationListView",
        "VaultListView",
        "enum kind",
        "enum on_conflict",
        "enum status",
        "enum type",
        "operationId api_v1_settings_retrieve",
    },
    "update without PATCH": {
        "/api/v1/vault/entries/{uuid}",
    },
}
