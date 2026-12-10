"""Copy every blob of the instance from one storage backend to another.

Most blobs keep their name: a thumbnail or an attachment sits under the same
key on a disk and in a bucket. The file tree does not
(``workspace.files.storage_layout``): a disk mirrors it, a bucket keeps each
file under an opaque key. Its blobs are copied to where the destination lays
them out, and ``--switch`` then points the files at those copies, which is
the moment the instance changes backend.

Only the directories the app stores blobs under are copied: MEDIA_ROOT can
also hold the SQLite database and the face detection weights, which are not
blobs and never belong in a bucket.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from workspace.common.logging import scrub
from workspace.common.storage.backend import is_current_copy
from workspace.common.storage.facade import BlobStorage
from workspace.files.services import storage_migration

# Every top-level directory a module stores blobs under, the file tree aside:
# its roots differ from one backend to the other (files.storage_layout).
BLOB_ROOTS = (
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

# How many names a problem lists before it only counts them.
_LISTED = 20


class Command(BaseCommand):
    help = (
        "Copy every blob from one storage backend to another (see STORAGE_BACKEND "
        "and the S3_* variables). Safe to run again: a blob already at the "
        "destination with the same size, copied after the source last changed, "
        "is skipped. With --switch, the files are then pointed at the copies."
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
        parser.add_argument(
            "--switch",
            action="store_true",
            help=(
                "Once everything is copied, point every file at its blob on "
                "the destination. Only with the app stopped: from then on the "
                "database names keys the source does not hold, and "
                "STORAGE_BACKEND has to name the destination before it starts."
            ),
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
        dry_run, switch = options["dry_run"], options["switch"]
        if dry_run and switch:
            raise CommandError("--switch changes the database: it has no dry run.")

        origin = BlobStorage(**backends[source])
        destination = BlobStorage(**backends[target], allow_overwrite=True)

        copied = skipped = failed = size = 0
        for root in BLOB_ROOTS:
            if not origin.is_dir(root):
                continue
            existing = {blob.name: blob for blob in destination.iter_blobs(root)}
            for directory in origin.iter_dirs(root):
                if not dry_run:
                    destination.make_dir(directory)
            for blob in origin.iter_blobs(root):
                if is_current_copy(existing.get(blob.name), blob):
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

        tree = storage_migration.copy_tree(origin, destination, dry_run=dry_run)
        copied += tree.copied
        skipped += tree.skipped
        size += tree.size
        failed += len(tree.failed)
        self._list("file(s) could not be copied", tree.failed)
        self._list("file(s) have a blob on neither backend", tree.missing)
        self._list(
            f"file(s) on {target} belong to no file and would be taken for new ones",
            tree.strays,
        )

        verb = "Would copy" if dry_run else "Copied"
        self.stdout.write(
            f"{verb} {copied} blob(s), {size} bytes, from {source} to {target}; "
            f"{skipped} already there."
        )
        if failed:
            raise CommandError(f"{failed} blob(s) could not be copied; run again.")
        if dry_run:
            return
        if not switch:
            self.stdout.write(
                f"The files still point at {source}. With the app stopped, run "
                f"again with --switch, then set STORAGE_BACKEND={target}."
            )
            return
        if tree.strays:
            raise CommandError(
                f"{len(tree.strays)} file(s) on {target} belong to no file: set "
                "them aside and run again. Nothing was switched."
            )
        changed = storage_migration.repoint(destination)
        self.stdout.write(
            self.style.SUCCESS(
                f"Pointed {changed} file(s) at their blob on {target}. Set "
                f"STORAGE_BACKEND={target} before the app starts."
            )
        )

    def _list(self, label, items):
        if not items:
            return
        self.stderr.write(f"{len(items)} {label}:")
        for item in items[:_LISTED]:
            self.stderr.write(f"  {scrub(item)}")
        if len(items) > _LISTED:
            self.stderr.write(f"  ... and {len(items) - _LISTED} more")
