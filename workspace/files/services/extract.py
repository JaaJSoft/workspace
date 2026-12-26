"""Extract ZIP archives into the user's file tree.

Security guardrails:
- File type must be in ZIP_LABELS (validated via file_obj.type, not MIME).
- Path entries are rejected on zip-slip (`..`), absolute paths, Windows drives.
- Symlink entries are silently skipped.
- Total uncompressed bytes and total entry count are capped (zip-bomb defence).
- Each entry commits on its own, so the extraction never holds the database
  writer while it decompresses, hashes or stores one; a failure or a
  cancellation deletes for good what it had created.
"""

import logging
import zipfile

from django.conf import settings
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.db import transaction
from django.db.models.functions import Length

from workspace.common.logging import scrub
from workspace.common.text import caseless

from ..models import File
from ..queries import can_create_in
from . import tree
from .hard_delete import announcing_deletion, hard_delete_in_batches
from .names import sibling_nodes
from .quota import check_write_allowed, remaining_bytes
from .refusals import (
    Refusal,
    Refused,
    refusals,
    require_action,
    require_destination,
)
from .scanning.policy import check_copy_allowed

logger = logging.getLogger(__name__)


class ArchiveTooLargeError(ValueError):
    """Raised when an archive's cumulative decompressed size exceeds the cap.

    Distinct from generic ``ValueError`` so the view layer can dispatch this
    case to HTTP 413 (Payload Too Large) instead of 400 (Bad Request) without
    relying on fragile substring matching of the message.
    """


class ArchiveTooManyEntriesError(ValueError):
    """Raised when an archive's entry count exceeds the cap.

    Distinct from generic ``ValueError`` so the view layer can dispatch this
    case to HTTP 413 (Payload Too Large) instead of 400 (Bad Request) without
    relying on fragile substring matching of the message.
    """


ZIP_LABELS = frozenset({"zip"})


def _names_a_windows_drive(name):
    drive, colon, _ = name.partition(":")
    return bool(colon) and len(drive) == 1 and drive.isascii() and drive.isalpha()


def _is_unsafe_path(name):
    if not name:
        return True
    if name.startswith("/") or name.startswith("\\"):
        return True
    if _names_a_windows_drive(name):
        return True
    parts = name.replace("\\", "/").split("/")
    return any(p == ".." for p in parts)


def _is_symlink(info):
    """ZIP symlink bit lives in the high 16 bits of external_attr (unix mode)."""
    return (info.external_attr >> 16) & 0o170000 == 0o120000


_READ_CHUNK = 64 * 1024  # 64 KiB - same chunk size as the download-as-zip path.


def _stream_entry_to_tempfile(zf, info, leaf, total_bytes, max_bytes):
    """Decompress ``info`` into a ``TemporaryUploadedFile`` in chunks.

    Returns ``(tmp, new_total)``. The caller owns ``tmp`` and must close it.
    Raises ``ValueError`` ("Archive too large") when the running total exceeds
    ``max_bytes`` - this matches the project's download-side pattern (see
    ``ContentMixin._build_zip_stream``) of never holding more than one chunk
    in memory.

    ``TemporaryUploadedFile`` spills to disk past ``FILE_UPLOAD_MAX_MEMORY_SIZE``
    (default 2.5 MiB) and exposes ``_committed=False``, so ``FileField.pre_save``
    routes it through ``storage.save()`` which streams via ``.chunks()``.
    """
    tmp = TemporaryUploadedFile(
        name=leaf,
        content_type="application/octet-stream",
        size=0,
        charset=None,
    )
    entry_bytes = 0
    try:
        with zf.open(info, "r") as src:
            while True:
                chunk = src.read(_READ_CHUNK)
                if not chunk:
                    break
                entry_bytes += len(chunk)
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise ArchiveTooLargeError("Archive too large")
                tmp.write(chunk)
        tmp.seek(0)
        # UploadedFile.size is a plain attribute set in __init__, NOT
        # recomputed from the underlying file after writes - leaving it at 0
        # made tree.create_file persist size=0 for every extracted
        # entry. Set the real byte count, mirroring what Django's
        # TemporaryFileUploadHandler.file_complete does after an upload.
        tmp.size = entry_bytes
    except Exception:
        tmp.close()
        raise
    return tmp, total_bytes


def extract_zip(file_obj, dest_folder, *, acting_user, checkpoint=None):
    """Extract a .zip archive into ``dest_folder``.

    ``dest_folder`` may be ``None`` to extract into the user's root (no parent).
    *checkpoint* is called before every entry with the bytes of the archive
    already behind, and may raise to stop there: like any failure, that takes
    back what was extracted.

    Returns ``{'destination_uuid': str or None, 'files_created': int}``.
    Raises ``ValueError`` on bad MIME, zip-slip, oversize archives, corruption,
    or an entry landing in a folder the user cannot edit,
    ``QuarantinedSource`` when the malware policy blocks the archive, and
    ``ParentGone`` when a folder it extracts into is trashed meanwhile.
    """
    if file_obj.node_type != File.NodeType.FILE:
        raise ValueError("Source is not a file")
    if file_obj.type not in ZIP_LABELS:
        raise ValueError("Not a ZIP archive")
    check_copy_allowed(file_obj)

    max_bytes = settings.FILES_EXTRACT_MAX_BYTES
    max_entries = settings.FILES_EXTRACT_MAX_ENTRIES

    try:
        source = file_obj.content.open("rb")
    except (FileNotFoundError, OSError) as e:
        logger.warning("Cannot open archive %s: %s", scrub(file_obj.content.name), e)
        raise ValueError("Archive content missing") from e

    # Rows this extraction created, files and folders alike.
    created_pks = []
    files_created = 0
    try:
        with source, zipfile.ZipFile(source) as zf:
            entries = zf.infolist()
            if len(entries) > max_entries:
                raise ArchiveTooManyEntriesError("Too many entries in archive")

            try:
                folder_cache = {(): dest_folder}
                total_bytes = 0
                dest_group = dest_folder.group if dest_folder is not None else None
                # The bucket is read once and the running total is kept in
                # Python, so the loop costs no quota query per entry.
                # ``total_bytes`` counts bytes actually decompressed, which
                # is what makes it safe to hand create_file check_quota=False
                # below - a zip header can lie, the running total cannot.
                quota_remaining = remaining_bytes(owner=acting_user, group=dest_group)

                bytes_read = 0
                for info in entries:
                    if checkpoint is not None:
                        checkpoint(bytes_read)
                    bytes_read += info.compress_size

                    if _is_symlink(info):
                        continue
                    if _is_unsafe_path(info.filename):
                        raise ValueError(
                            f"Unsafe entry in archive: {scrub(info.filename)}"
                        )

                    parts = [
                        p for p in info.filename.replace("\\", "/").split("/") if p
                    ]
                    if not parts:
                        continue

                    if info.is_dir():
                        _ensure_folder_chain(
                            parts, folder_cache, acting_user, created_pks
                        )
                        continue

                    parent = _ensure_folder_chain(
                        parts[:-1], folder_cache, acting_user, created_pks
                    )
                    leaf = parts[-1]

                    if (
                        quota_remaining is not None
                        and total_bytes + info.file_size > quota_remaining
                    ):
                        # Declared size: a refusal before the entry is
                        # decompressed at all. The service names the bucket
                        # and re-reads usage, which already includes bytes
                        # written earlier in this extraction - so charge
                        # only this entry.
                        check_write_allowed(
                            owner=acting_user,
                            group=dest_group,
                            additional_bytes=info.file_size,
                        )

                    tmp, total_bytes = _stream_entry_to_tempfile(
                        zf,
                        info,
                        leaf,
                        total_bytes,
                        max_bytes,
                    )
                    try:
                        if (
                            quota_remaining is not None
                            and total_bytes > quota_remaining
                        ):
                            # Real size, now that the entry is on disk:
                            # this is the gate an understated header would
                            # otherwise walk past.
                            check_write_allowed(
                                owner=acting_user,
                                group=dest_group,
                                additional_bytes=tmp.size,
                            )
                        # In no transaction of ours: create_file hashes and
                        # stores the bytes before it opens its own.
                        new_file = tree.create_file(
                            acting_user,
                            leaf,
                            parent=parent,
                            content=tmp,
                            acting_user=acting_user,
                            check_quota=False,
                            live_parent=True,
                        )
                        created_pks.append(new_file.pk)
                    finally:
                        tmp.close()
                    files_created += 1
            except Exception:
                # Half an archive is worse than none: take back every row
                # created so far, and their blobs with them.
                try:
                    _take_back(created_pks, acting_user)
                except Exception:
                    logger.exception("Could not take back a failed extraction")
                raise
    except zipfile.BadZipFile as e:
        raise ValueError("Corrupted archive") from e

    return {
        "destination_uuid": str(dest_folder.uuid) if dest_folder is not None else None,
        "files_created": files_created,
    }


def _take_back(created_pks, acting_user):
    """Delete what a failed extraction created, and nothing else.

    Every node was announced as it was created, so its end is too.
    """
    parents = dict(
        File.objects.filter(pk__in=created_pks).values_list("pk", "parent_id")
    )
    announcing_deletion(parents, lambda: _delete_created(created_pks), acting_user)


def _delete_created(created_pks):
    """Delete the created files, then the created folders left empty.

    A created folder is visible as soon as it is committed, so someone may
    have put something in it meanwhile: it is only deleted once empty, and
    what they added stays where they put it.
    """
    hard_delete_in_batches(
        File.objects.filter(pk__in=created_pks).exclude(node_type=File.NodeType.FOLDER)
    )
    # Deepest first: a created subfolder is gone before its parent comes up.
    folder_pks = (
        File.objects.filter(pk__in=created_pks, node_type=File.NodeType.FOLDER)
        .order_by(Length("path").desc())
        .values_list("pk", flat=True)
    )
    for pk in list(folder_pks):
        with transaction.atomic():
            # Locked before the emptiness check: a child added after it cannot
            # commit until the folder is gone, and then fails on its parent
            # rather than being collected by the delete's cascade.
            folder = (
                File.objects.select_for_update(of=("self",))
                .select_related("owner")
                .filter(pk=pk)
                .first()
            )
            if folder is not None and not File.objects.filter(parent_id=pk).exists():
                folder.delete()


def extract_item(user, node, parent, *, checkpoint=None):
    """Extract the archive *node* into *parent* (None for the user's root).

    *checkpoint* is handed to :func:`extract_zip`.

    Returns how many files came out. The reason an archive could not be read
    stays in the log: its entry names are the archive author's text.
    """
    require_action("extract", user, node)
    require_destination(user, parent)
    try:
        with refusals():
            result = extract_zip(node, parent, acting_user=user, checkpoint=checkpoint)
            return result["files_created"]
    except ArchiveTooLargeError as error:
        raise Refused(Refusal.ARCHIVE_TOO_LARGE) from error
    except ArchiveTooManyEntriesError as error:
        raise Refused(Refusal.ARCHIVE_TOO_MANY_ENTRIES) from error
    except ValueError as error:
        logger.info("Extracting %s refused: %s", scrub(str(node.pk)), scrub(str(error)))
        raise Refused(Refusal.ARCHIVE_INVALID) from error


def _ensure_folder_chain(parts, folder_cache, acting_user, created_pks):
    """Walk path segments, creating folders as needed. () maps to the destination.

    The pk of every folder created is appended to *created_pks*.
    """
    current_key = ()
    current = folder_cache[current_key]
    for segment in parts:
        next_key = current_key + (segment,)
        if next_key in folder_cache:
            current = folder_cache[next_key]
            current_key = next_key
            continue

        # The folder a create_folder here would collide with: at the root that
        # is one of the user's own, never another user's or a group's.
        existing = (
            sibling_nodes(acting_user, current)
            .filter(name_key=caseless(segment), node_type=File.NodeType.FOLDER)
            .first()
        )
        if existing is not None and not can_create_in(acting_user, existing):
            raise ValueError("Cannot extract into a folder you cannot edit")
        if existing is None:
            existing = tree.create_folder(
                acting_user,
                segment,
                parent=current,
                acting_user=acting_user,
                live_parent=True,
            )
            created_pks.append(existing.pk)
        folder_cache[next_key] = existing
        current = existing
        current_key = next_key
    return current
