"""Copy every blob of the instance from one storage backend to another.

Each blob keeps its name, so the rows that point at it need no change:
moving an instance between backends is a copy, not a transformation. Only the
directories the app stores blobs under are copied: MEDIA_ROOT can also hold
the SQLite database and the face detection weights, which are not blobs and
never belong in a bucket.

The two backends do not lay the file tree out the same way
(``workspace.files.storage_layout``): a disk mirrors it, a bucket keeps each
blob under an opaque key. A file is read where its row says, so a bucket
serves the tree a disk held as it is. A disk expects more of what a bucket
held: ``verify_file_storage --repair`` brings those blobs onto the tree
before the app starts on them.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from workspace.common.logging import scrub
from workspace.common.storage.facade import BlobStorage
from workspace.files.storage_layout import BLOBS_ROOT

# Every top-level directory a module stores blobs under.
BLOB_ROOTS = (
    "files",  # the file tree, where storage mirrors it (files.storage_layout)
    "trash",  # trashed nodes, there too (files.services.trash_paths)
    BLOBS_ROOT,  # the files kept under opaque keys (files.storage_layout)
    "thumbnails",  # file previews
    "chat",  # message attachments
    "mail",  # mail attachments
    "projects",  # task attachments
    "ai",  # bot voice references
    "avatars",  # user and group conversation avatars
    "people",  # contact photos
    "faces",  # face crops
    "photos",  # album previews and video remuxes
    "video-frames",  # the frames a video is searched by
)

# Object stores report modification times to the second: a copy is only known
# to postdate its source when it is at least that much newer.
_TIMESTAMP_RESOLUTION = timedelta(seconds=1)


def _is_current(copy, blob):
    """Whether *copy*, at the destination, already holds *blob*'s bytes.

    The size alone cannot tell: an edit that kept it - a byte fixed in a text
    file - would leave the stale copy looking current, and copying back after
    a while on the other backend would serve the old version.
    """
    return (
        copy is not None
        and copy.size == blob.size
        and copy.modified >= blob.modified + _TIMESTAMP_RESOLUTION
    )


class Command(BaseCommand):
    help = (
        "Copy every blob from one storage backend to another (see STORAGE_BACKEND "
        "and the S3_* variables). Safe to run again: a blob already at the "
        "destination with the same size, copied after the source last changed, "
        "is skipped."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--to",
            required=True,
            help="Destination backend: 'local' (MEDIA_ROOT) or 's3'.",
        )
        parser.add_argument(
            "--from",
            dest="source",
            help="Source backend; the other one by default.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be copied without writing anything.",
        )

    def handle(self, *args, **options):
        backends = settings.BLOB_BACKENDS
        target = options["to"]
        source = options["source"] or next(
            (name for name in backends if name != target), None
        )
        for name in (source, target):
            if name not in backends:
                raise CommandError(
                    f"No storage backend {name!r} is configured "
                    f"(configured: {', '.join(sorted(backends))}). "
                    "Object storage needs S3_BUCKET and its S3_* settings."
                )
        if source == target:
            raise CommandError("The source and the destination are the same backend.")

        origin = BlobStorage(**backends[source])
        destination = BlobStorage(**backends[target], allow_overwrite=True)
        dry_run = options["dry_run"]

        copied = skipped = failed = size = 0
        off_the_tree = False
        for root in BLOB_ROOTS:
            if not origin.is_dir(root):
                continue
            if root == BLOBS_ROOT and destination.moves_by_rename():
                off_the_tree = True
            existing = {blob.name: blob for blob in destination.iter_blobs(root)}
            for directory in origin.iter_dirs(root):
                if not dry_run:
                    destination.make_dir(directory)
            for blob in origin.iter_blobs(root):
                if _is_current(existing.get(blob.name), blob):
                    skipped += 1
                    continue
                if not dry_run:
                    try:
                        with origin.open(blob.name, "rb") as handle:
                            destination.replace(blob.name, handle)
                    except OSError as exc:
                        failed += 1
                        self.stderr.write(f"  {scrub(blob.name)}: {scrub(exc)}")
                        continue
                copied += 1
                size += blob.size
                if copied % 500 == 0:
                    self.stdout.write(f"  {copied} blob(s) copied so far...")

        verb = "Would copy" if dry_run else "Copied"
        self.stdout.write(
            f"{verb} {copied} blob(s), {size} bytes, from {source} to {target}; "
            f"{skipped} already there."
        )
        if off_the_tree:
            self.stdout.write(
                self.style.WARNING(
                    f"The files under {BLOBS_ROOT}/ are not where a disk keeps "
                    f"them. With STORAGE_BACKEND={target} and before the app "
                    "starts on it, run: manage.py verify_file_storage --repair"
                )
            )
        if failed:
            raise CommandError(f"{failed} blob(s) could not be copied; run again.")
