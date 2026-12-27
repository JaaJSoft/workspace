from django.urls import path

from .views import (
    comments,
    content,
    conversions,
    events,
    files,
    graph,
    image_edits,
    locks,
    marks,
    operations,
    qrcodes,
    share_links,
    shares,
    storage,
    tags,
    uploads,
    wopi,
)

FILES = "api/v1/files"
NODE = f"{FILES}/<uuid:uuid>"
# What is listed and created under a file, then addressed on its own.
OF_FILE = f"{FILES}/<uuid:file_uuid>"
SHARED = f"{FILES}/shared/<str:token>"

urlpatterns = [
    path(FILES, files.FileListView.as_view(), name="file-list"),
    path(f"{FILES}/batch", files.FileBatchView.as_view(), name="file-batch"),
    path(
        f"{FILES}/batch/available-actions",
        files.FileBatchAvailableActionsView.as_view(),
        name="file-batch-available-actions",
    ),
    path(
        f"{FILES}/available-actions",
        files.FileAvailableActionsView.as_view(),
        name="file-available-actions",
    ),
    path(
        f"{FILES}/download",
        content.SelectionDownloadView.as_view(),
        name="file-selection-download",
    ),
    path(f"{FILES}/trash", files.FileTrashView.as_view(), name="file-trash"),
    path(f"{FILES}/pinned", marks.PinnedListView.as_view(), name="file-pinned"),
    path(
        f"{FILES}/pinned/reorder",
        marks.PinnedReorderView.as_view(),
        name="file-pinned-reorder",
    ),
    path(f"{FILES}/graph", graph.FileGraphView.as_view(), name="file-graph"),
    path(f"{FILES}/storage", storage.StorageView.as_view(), name="file-storage-root"),
    path(f"{FILES}/sync", storage.SyncView.as_view(), name="file-sync-root"),
    # --- tags ---
    path(f"{FILES}/tags", tags.TagListView.as_view(), name="file-tags"),
    path(
        f"{FILES}/tags/purge-unused",
        tags.TagPurgeView.as_view(),
        name="file-tags-purge-unused",
    ),
    path(f"{FILES}/tags/<uuid:uuid>", tags.TagDetailView.as_view(), name="file-tag"),
    path(
        f"{FILES}/tags/<uuid:uuid>/merge",
        tags.TagMergeView.as_view(),
        name="file-tag-merge",
    ),
    # --- uploads and operations ---
    path(
        f"{FILES}/uploads",
        uploads.UploadSessionListView.as_view(),
        name="file-upload-sessions",
    ),
    path(
        f"{FILES}/uploads/<uuid:uuid>",
        uploads.UploadSessionView.as_view(),
        name="file-upload-session",
    ),
    path(
        f"{FILES}/uploads/<uuid:uuid>/finalize",
        uploads.UploadSessionFinalizeView.as_view(),
        name="file-upload-session-finalize",
    ),
    path(
        f"{FILES}/conversions",
        conversions.ConversionListView.as_view(),
        name="file-conversions",
    ),
    path(
        f"{FILES}/operations",
        operations.FileOperationListView.as_view(),
        name="file-operations",
    ),
    path(
        f"{FILES}/operations/<uuid:uuid>",
        operations.FileOperationView.as_view(),
        name="file-operation",
    ),
    path(
        f"{FILES}/operations/<uuid:uuid>/cancel",
        operations.FileOperationCancelView.as_view(),
        name="file-operation-cancel",
    ),
    # --- what belongs to a file, addressed on its own ---
    path(
        f"{FILES}/comments/<uuid:uuid>",
        comments.FileCommentDetailView.as_view(),
        name="file-comment",
    ),
    path(f"{FILES}/shares", shares.SentShareListView.as_view(), name="shares"),
    path(
        f"{FILES}/shares/<uuid:uuid>",
        shares.FileShareDetailView.as_view(),
        name="file-share",
    ),
    path(
        f"{FILES}/share-links",
        shares.OwnedShareLinkListView.as_view(),
        name="share-links",
    ),
    path(
        f"{FILES}/share-links/revoke-expired",
        shares.RevokeExpiredLinksView.as_view(),
        name="share-links-revoke-expired",
    ),
    path(
        f"{FILES}/share-links/<uuid:uuid>",
        shares.ShareLinkDetailView.as_view(),
        name="share-link",
    ),
    path(
        f"{FILES}/share-links/<uuid:uuid>/qrcode",
        qrcodes.ShareLinkQRCodeView.as_view(),
        name="share-link-qrcode",
    ),
    # --- public links ---
    path(SHARED, share_links.SharedFileMetaView.as_view(), name="shared-file-meta"),
    path(
        f"{SHARED}/verify",
        share_links.SharedFileVerifyView.as_view(),
        name="shared-file-verify",
    ),
    path(
        f"{SHARED}/content",
        share_links.SharedFileContentView.as_view(),
        name="shared-file-content",
    ),
    path(
        f"{SHARED}/download",
        share_links.SharedFileDownloadView.as_view(),
        name="shared-file-download",
    ),
    path(
        f"{SHARED}/thumbnail",
        share_links.SharedFileThumbnailView.as_view(),
        name="shared-file-thumbnail",
    ),
    path(
        f"{SHARED}/upload",
        share_links.SharedFolderUploadView.as_view(),
        name="shared-folder-upload",
    ),
    # --- one file or folder ---
    path(NODE, files.FileDetailView.as_view(), name="file-detail"),
    path(f"{NODE}/content", content.FileContentView.as_view(), name="file-content"),
    path(f"{NODE}/download", content.FileDownloadView.as_view(), name="file-download"),
    path(
        f"{NODE}/thumbnail", content.FileThumbnailView.as_view(), name="file-thumbnail"
    ),
    path(
        f"{NODE}/duplicates",
        files.FileDuplicatesView.as_view(),
        name="file-duplicates",
    ),
    path(f"{NODE}/favorite", marks.FavoriteView.as_view(), name="file-favorite"),
    path(f"{NODE}/pin", marks.PinView.as_view(), name="file-pin"),
    path(f"{NODE}/lock", locks.FileLockView.as_view(), name="file-lock"),
    path(
        f"{NODE}/image-edit",
        image_edits.ImageEditView.as_view(),
        name="file-image-edit",
    ),
    path(
        f"{NODE}/image-edit/rotate",
        image_edits.ImageRotateView.as_view(),
        name="file-image-rotate",
    ),
    path(f"{NODE}/ai-edit", image_edits.AIEditView.as_view(), name="file-ai-edit"),
    path(
        f"{NODE}/ai-edit-prompt",
        image_edits.AIEditPromptView.as_view(),
        name="file-ai-edit-prompt",
    ),
    path(f"{NODE}/storage", storage.FolderStorageView.as_view(), name="file-storage"),
    path(f"{NODE}/sync", storage.FolderSyncView.as_view(), name="file-sync"),
    path(
        f"{NODE}/mentionable-users",
        comments.MentionableUsersView.as_view(),
        name="file-mentionable-users",
    ),
    path(
        f"{OF_FILE}/comments",
        comments.FileCommentListView.as_view(),
        name="file-comments",
    ),
    path(f"{OF_FILE}/events", events.FileEventListView.as_view(), name="file-events"),
    path(f"{OF_FILE}/shares", shares.FileShareListView.as_view(), name="file-shares"),
    path(
        f"{OF_FILE}/share-links",
        shares.ShareLinkListView.as_view(),
        name="file-share-links",
    ),
    path(
        f"{OF_FILE}/tags/<uuid:uuid>", tags.FileTagView.as_view(), name="file-tag-link"
    ),
    # WOPI host endpoints - the path shape is fixed by the protocol: the
    # editor appends /contents to the WOPISrc it was handed.
    path("api/wopi/files/<uuid:uuid>", wopi.WopiFileView.as_view(), name="wopi-file"),
    path(
        "api/wopi/files/<uuid:uuid>/contents",
        wopi.WopiFileContentsView.as_view(),
        name="wopi-file-contents",
    ),
]
