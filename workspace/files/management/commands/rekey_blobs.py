"""Give an opaque key to the blobs a bucket still holds under tree paths.

A bucket filled while it mirrored the file tree, or copied from a disk, keeps
each of those blobs where it was written: its row names it, so nothing needs
it moved (``workspace.files.storage_layout``). This command is for whoever
wants the bucket uniform all the same. Each blob is copied inside the store
to a key of its own, its row is pointed at the copy, and the original is
dropped.

Safe to run while the app serves and to run again: a file written, trashed
or deleted meanwhile is left to that change. Each move is journaled like a
move of the tree (``services/relocations.py``) until its original is gone,
so what a run cut short or a delete the store refused leaves on either side
is settled with the other unfinished moves.
"""

from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from workspace.common.logging import scrub
from workspace.files.models import File
from workspace.files.services import relocations, trash_paths
from workspace.files.storage_layout import (
    BLOBS_ROOT,
    FILES_ROOT,
    mirrors_tree,
    new_blob_key,
)

# What became of one blob: moved, moved with its original kept by a failed
# delete, left to a change that landed meanwhile, or missing from storage.
MOVED, KEPT, SKIPPED, MISSING = "moved", "kept", "skipped", "missing"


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

        # How many rows still name each blob. One named by several, which an
        # older layout could leave, is dropped with the last of them.
        naming = Counter(name for _, name in named)
        counts = dict.fromkeys((MOVED, KEPT, SKIPPED, MISSING), 0)
        for pk, name in named:
            outcome = self._rekey(storage, pk, name, naming)
            counts[outcome] += 1
            if outcome == MISSING:
                self.stderr.write(f"  {pk}: no blob at {scrub(name)}")
            moved = counts[MOVED] + counts[KEPT]
            if outcome in (MOVED, KEPT) and moved % 500 == 0:
                self.stdout.write(f"  {moved} blob(s) moved so far...")

        markers = self._drop_empty_directories(storage)
        self.stdout.write(
            f"Moved {counts[MOVED] + counts[KEPT]} blob(s) to an opaque key; "
            f"{counts[SKIPPED]} changed meanwhile and were left alone. Dropped "
            f"{markers} empty directory marker(s)."
        )
        if counts[KEPT]:
            self.stdout.write(
                self.style.WARNING(
                    f"{counts[KEPT]} original(s) could not be deleted. Their "
                    "moves stay journaled, and the nightly settling of "
                    "unfinished moves drops them."
                )
            )
        if counts[MISSING]:
            raise CommandError(
                f"{counts[MISSING]} file(s) point at a blob that is gone."
            )

    def _rekey(self, storage, pk, name, naming):
        """Move one file's blob from *name* to an opaque key; what became of it."""
        row = File.objects.filter(pk=pk, content=name)
        # A row naming what is a directory would take all it holds.
        if not storage.is_file(name):
            return self._gone(row)
        key = new_blob_key()
        entry = relocations.begin(name, key, discard_unnamed=True)
        try:
            relocation = storage.relocate(name, key)
        except FileNotFoundError:
            relocations.end(entry)
            return self._gone(row)
        # Only while the row still names the blob that was copied: one
        # written again since has a key of its own, one deleted has none.
        if not row.update(content=key):
            storage.delete(key)
            relocations.end(entry)
            return SKIPPED
        naming[name] -= 1
        if naming[name]:
            # Still another row's blob: nothing of this move is left to drop.
            relocations.end(entry)
            return MOVED
        if not relocation.commit():
            return KEPT
        relocations.end(entry)
        return MOVED

    @staticmethod
    def _gone(row):
        """A blob that is not there: missing only if its row still names it.

        A write or a deletion that landed since the rows were read took it
        away, and left the row on another blob or on none.
        """
        return MISSING if row.exists() else SKIPPED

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
