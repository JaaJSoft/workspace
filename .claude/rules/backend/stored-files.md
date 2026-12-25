---
paths:
  - "workspace/common/storage/**"
  - "workspace/files/{models,storage_layout,upload_handlers}.py"
  - "workspace/files/services/**"
  - "workspace/files/webdav/**"
  - "workspace/files/views/{content,uploads,image_edits,share_links,wopi}.py"
  - "workspace/photos/services/**"
  - "workspace/*/views/{attachments,avatar}.py"
  - "workspace/*/services/{attachments,avatar,deletion,drafts,sending,video}.py"
  - "workspace/ai/tools.py"
  - "workspace/imports/importers/files.py"
  - "workspace/settings/storage.py"
  - "workspace/core/tests/test_storage_paths.py"
---

# Stored files

## Copying file content between rows - never assign a `FieldFile` directly

When duplicating an existing file/attachment into a new row (chat `save-to-files`, mail `save-to-files`, files `copy_node`, anything similar), **never** assign the source `FieldFile` straight to the destination model's `FileField`. Doing so makes both rows point at the same blob in storage, so deleting the source later silently breaks the destination.

The mechanism: Django's `FileField.pre_save` only invokes `storage.save()` (which generates a fresh storage path) when the value's `_committed` attribute is `False`. `FieldFile` (the descriptor returned for an existing row's `FileField`) carries `_committed=True`, so assigning it as-is is treated as "already in storage, do nothing" - the destination row gets the source's path verbatim.

```python
# ❌ Both rows now share the same blob. Delete the source -> destination orphans.
new_file.content = source.content                         # FieldFile, committed
new_file.save()
```

The fix is to wrap in `django.core.files.File` (or any other non-`FieldFile` `File` subclass: `ContentFile`, `UploadedFile`, ...). Those default to `_committed=False`, so `storage.save()` runs and streams the source via `content.chunks()` (default 64KB blocks) into a fresh path. This handles streaming AND the copy-correctness invariant in one move.

```python
# ✅ Streamed copy into a fresh storage path.
from django.core.files.base import File as DjangoFile

with source.content.open('rb') as f:
    new_file.content = DjangoFile(f, name=source.name)
    new_file.save()
```

**Rules:**

- Always pin this with a regression test that asserts `dest.content.name != source.content.name` after the copy AND that the bytes round-trip. Don't rely on a "content equality" check alone - the buggy version with a shared blob also passes a content check (it's the same blob).
- Wrap the open + save in `try/except (FileNotFoundError, OSError)` whenever copying user-uploaded content. A vanished blob otherwise surfaces as a bare 500 with no breadcrumbs. Mirror the response code of the closest read endpoint (404 for chat / mail attachment paths) and log the path through `scrub()` before re-raising or returning.
- `ContentFile(source.read(), ...)` happens to be _committed=False so it copies correctly, but it buffers the entire file in memory before re-emitting it. For anything that could grow (>1MB), prefer the `DjangoFile(open_stream, ...)` idiom.
- Existing precedent in the codebase: `workspace/chat/views/attachments.py:AttachmentSaveToFilesView`, `workspace/mail/views/attachments.py:MailAttachmentSaveToFilesView`, `workspace/files/services/storage_ops.py:copy_node`.

## Stored blobs - go through `BlobStorage`, never a filesystem path

Every FileField and `default_storage` resolve to `BlobStorage` (`workspace/common/storage/facade.py`): Django's Storage API plus the verbs it lacks - `is_dir` / `is_file`, `scan` (one directory level), `make_dir`, `remove_dir_if_empty`, `delete_prefix`, `move` (`overwrite=True` replaces a blob at the destination), `move_exclusive` (a move to a name nothing holds, refused with `FileExistsError` when something does - on a disk even something that appeared after the caller looked), `moves_by_rename` (whether a move is a rename, so bytes written ahead of their name can be put under it for nothing), `staged_writer` (bytes that only replace the blob on `commit()`, staged out of every tree a walk reads), `purge_staged` (drops the staged writes a dead worker left), `free_bytes` (what the store can still take, None when it sets no limit), `move_in` (puts a local file in place without copying it, where the backend can), `replace` (a save that swaps the blob in one step, renaming an upload Django spooled to disk into place when `move_in` can) and `local_path` (a path an external tool can read, a bounded temporary copy where the backend has none). A backend implements them (`backend.py`); `LocalBackend` composes Django's `FileSystemStorage` and passes straight through to it.

A blob is not guaranteed a filesystem path - an object store has none - so outside `workspace/common/storage/` never call `storage.path()` or `<field_file>.path`, read `MEDIA_ROOT` or `storage.location`, or build a `FileSystemStorage`. `core/tests/test_storage_paths.py` fails on each of them. When the code needs something no verb offers, add the verb to `Backend`, implement it in every backend, and give it a case in `BlobStorageContract` (`common/tests/test_storage.py`) so every backend answers it the same way.

- Storage names are `/`-separated whatever the platform: build them with `posixpath`, never `os.path`.
- Node names are stored composed (Unicode NFC), and on a disk a blob's key is its node's tree path, so the two forms of one visible name (macOS sends it decomposed) resolve to one row and one key. The tree services (`files/services/tree.py`) compose every name they are handed with `canonical_name()` (`files/models.py`); compose one wherever else a name enters, and match a name a client sent with `name_forms()`, since a node named before names were composed can still be stored decomposed. The live-name constraints compare `name_key` (`caseless()`), which folds the two forms and every case variant into one name whichever form is stored.
- Two aliases share the backend and differ in what a save under a taken name does. `"files"` holds `File.content` and overwrites, because on a disk a node's blob lives at its tree path. `"default"` keeps both blobs, because mail attachments are keyed by their file name. A FileField whose names can collide never goes on `"files"`.
- **The file tree has two layouts on storage, by backend** (`files/storage_layout.py`). A disk mirrors the tree: a blob sits at its node's tree path (`files/users/<username>/...`, under `trash/` while trashed), a folder is a directory, and a file dropped into it by hand is adopted by the sync. A bucket has no rename, so there a blob sits under an opaque key minted for each write (`blobs/<uuid>`), a folder is a row and nothing else, and renaming, moving, trashing or restoring a node changes rows only. On both, `File.content` is the one record of where a blob is: read a blob through it, never by deriving its path. Code that depends on the layout asks `mirrors_tree()`, never the backend or `STORAGE_BACKEND`. `storage_ops` and `names` already do, so a tree operation built on them needs no branch of its own.
- Where the storage mirrors the tree, every move is journaled (`files/services/relocations.py`) from before it touches a blob until nothing of it is left to drop. The sync leaves journaled paths alone, and a daily task settles an entry a day old: a crash or a rollback had left the bytes and the rows on different sides, and each blob goes back to the side its row points at. A new kind of move goes through `storage_ops._relocate` and gets this for free.
- Under the opaque layout a write never replaces a blob in place. It stores the bytes under a new key before any transaction opens, points the row at it with the one conditional `UPDATE` that is the content write, and drops the blob the row named once that commits (`content_writes._store_as_new_blob`, `storage_ops.drop_blob_on_commit`). A refused write deletes the blob it stored. Never delete a blob a row may still name inside the transaction that repoints it: a rollback would leave the row on nothing. What a crash leaves, a blob no row names, is swept once it is a day old (`files/services/orphan_blobs.py`): a new write path needs no journal, only to store before it names and to drop after it commits.
- One backend, one layout: a bucket never holds a tree path, nor a disk an opaque key. Changing backend is `copy_blobs`, which takes each file's blob to where the destination lays it out and, with `--switch`, points the rows at the copies (`files/services/storage_migration.py`). So never build a tree path on object storage to find, move or delete something: nothing is there, which is why deleting a folder there deletes the blobs of its rows and never a prefix.
