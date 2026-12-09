"""Give an opaque key to the blobs a bucket still holds under tree paths.

A bucket filled while it mirrored the file tree, or copied from a disk, keeps
each of those blobs where it was written: its row names it, so nothing needs
it moved (``workspace.files.storage_layout``). This command is for whoever
wants the bucket uniform all the same. Each blob is copied inside the store
to a key of its own, its row is pointed at the copy, and the original is
dropped.

Safe to run while the app serves and to run again: a file written, trashed
or deleted meanwhile is left to that change, and what an interrupted run
copied without naming it is an orphan the nightly sweep removes.
"""

from django.core.management.base import BaseCommand, CommandError

from workspace.common.logging import scrub
from workspace.files.models import File
from workspace.files.services import trash_paths
from workspace.files.storage_layout import (
    BLOBS_ROOT,
    FILES_ROOT,
    mirrors_tree,
    new_blob_key,
)


class Command(BaseCommand):
    help = (
        "On object storage, move every file's blob still stored under a tree "
        "path to an opaque key, and drop the directory markers left empty."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many blobs would be moved without writing anything.",
        )

    def handle(self, *args, **options):
        if mirrors_tree():
            raise CommandError(
                "This storage mirrors the file tree: a blob belongs at its "
                "tree path there, and verify_file_storage --repair puts it back."
            )
        storage = File._meta.get_field("content").storage
        rows = File.objects.with_blob().exclude(content__startswith=f"{BLOBS_ROOT}/")
        # Read whole: the loop writes the rows it reads.
        named = list(rows.order_by().values_list("pk", "content"))
        if options["dry_run"]:
            self.stdout.write(f"Would move {len(named)} blob(s) to an opaque key.")
            return

        moved = skipped = missing = 0
        for pk, name in named:
            key = new_blob_key()
            try:
                # A row naming what is a directory would take all it holds.
                if not storage.is_file(name):
                    raise FileNotFoundError(name)
                relocation = storage.relocate(name, key)
            except FileNotFoundError:
                missing += 1
                self.stderr.write(f"  {pk}: no blob at {scrub(name)}")
                continue
            # Only while the row still names the blob that was copied: one
            # written again since has a key of its own, one deleted has none.
            if File.objects.filter(pk=pk, content=name).update(content=key):
                relocation.commit()
                moved += 1
            else:
                storage.delete(key)
                skipped += 1
            if moved and moved % 500 == 0:
                self.stdout.write(f"  {moved} blob(s) moved so far...")

        markers = self._drop_empty_directories(storage)
        self.stdout.write(
            f"Moved {moved} blob(s) to an opaque key; {skipped} changed "
            f"meanwhile and were left alone. Dropped {markers} empty "
            "directory marker(s)."
        )
        if missing:
            raise CommandError(f"{missing} file(s) point at a blob that is gone.")

    def _drop_empty_directories(self, storage):
        """Remove the markers of the directories nothing sits under any more."""
        dropped = 0
        for root in (FILES_ROOT, trash_paths.TRASH_ROOT):
            if not storage.is_dir(root):
                continue
            # Deepest first: a directory holding only an empty one is empty.
            directories = sorted(
                storage.iter_dirs(root), key=lambda name: -name.count("/")
            )
            for directory in [*directories, root]:
                if storage.remove_dir_if_empty(directory):
                    dropped += 1
        return dropped
