"""Check that storage holds what the rows say, and put right what can be.

Every file's blob is where its row names it, and no blob is left that no row
names. Where the storage mirrors the tree (``storage_layout``) there is more
to hold: a file's blob sits at its node's tree path (under ``trash/`` while
trashed), and a folder has a directory. That is what makes a media directory
readable without the database, and what the sync relies on; nothing else
checks it. It is also what brings the blobs copied from a bucket, which sit
under opaque keys, onto the tree a disk expects.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from workspace.common.logging import scrub
from workspace.files.models import File, canonical_name
from workspace.files.services import (
    relocations,
    storage_ops,
    trash_paths,
    tree,
)
from workspace.files.storage_layout import (
    BLOBS_ROOT,
    FILES_ROOT,
    is_opaque,
    mirrors_tree,
)


class Command(BaseCommand):
    help = (
        "Verify that every file's blob exists and list the blobs no file points "
        "at; on a storage that mirrors the tree, also that every blob sits at "
        "its tree path and every folder has a directory. --repair puts right "
        "what can be."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--repair",
            action="store_true",
            help=(
                "Compose the names stored decomposed; on a storage that mirrors "
                "the tree, also settle the moves a dead worker or a rolled-back "
                "transaction left unfinished, move each blob off its tree path "
                "back onto it and give every folder without a directory one."
            ),
        )
        parser.add_argument(
            "--settle-after",
            type=int,
            default=int(relocations.SETTLE_AFTER.total_seconds() // 60),
            metavar="MINUTES",
            help=(
                "Only settle the moves journaled at least this long ago (default "
                "a day). Settling a move still running would undo it: lower it "
                "only with the app stopped."
            ),
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=20,
            help="How many of each problem to list (default 20).",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        # Under the opaque layout a blob has no place to be but where its row
        # says, and a folder nothing on storage: the tree checks do not apply.
        mirrored = mirrors_tree()
        if options["repair"]:
            self._repair(timedelta(minutes=options["settle_after"]), limit, mirrored)

        storage = File._meta.get_field("content").storage
        blobs, directories = set(), set()
        # Both layouts' roots on either storage: a bucket filled from a disk
        # holds the keys the disk had, and a disk filled from a bucket holds
        # opaque ones until --repair moves them.
        for root in (FILES_ROOT, trash_paths.TRASH_ROOT, BLOBS_ROOT):
            if storage.is_dir(root):
                blobs.update(blob.name for blob in storage.iter_blobs(root))
                if mirrored:
                    directories.update(storage.iter_dirs(root))

        missing, misplaced, dirless, decomposed, referenced = [], [], [], [], set()
        nodes = File.objects.select_related("owner", "parent__owner").order_by("path")
        for node in nodes.iterator(chunk_size=2000):
            if node.deleted_at is None and node.name != canonical_name(node.name):
                decomposed.append(f"{node.pk} {node.path}")
            if node.node_type == File.NodeType.FOLDER:
                if mirrored and storage_ops.node_storage_path(node) not in directories:
                    dirless.append(node)
                continue
            if not node.content:
                continue
            name = node.content.name
            referenced.add(name)
            if name not in blobs:
                missing.append(f"{node.pk} {name}")
            elif mirrored and name != storage_ops.node_storage_path(node):
                misplaced.append(
                    f"{node.pk} {name} (expected {storage_ops.node_storage_path(node)})"
                )
        orphans = sorted(blobs - referenced)

        self._report("file(s) whose blob is missing", missing, limit)
        if mirrored:
            self._report("blob(s) off their file's tree path", misplaced, limit)
        self._report("blob(s) no file points at", orphans, limit)
        if mirrored:
            self._report(
                "folder(s) without a directory",
                [
                    f"{node.pk} {storage_ops.node_storage_path(node)}"
                    for node in dirless
                ],
                limit,
            )
        self._report("name(s) stored decomposed", decomposed, limit)
        if mirrored:
            self._report(
                "move(s) not finished yet",
                [
                    f"{entry.source} -> {entry.destination} "
                    f"({entry.written:%Y-%m-%d %H:%M})"
                    for entry in relocations.entries()
                ],
                limit,
            )

        if dirless and options["repair"]:
            for node in dirless:
                storage.make_dir(storage_ops.node_storage_path(node))
            self.stdout.write(f"Created {len(dirless)} folder directory(ies).")
        if missing:
            raise CommandError(f"{len(missing)} file(s) point at a blob that is gone.")
        self.stdout.write(self.style.SUCCESS("Every file's blob is in storage."))

    def _repair(self, settle_after, limit, mirrored):
        if mirrored:
            self._settle_moves(settle_after, limit)

        renamed, refused = 0, []
        live = File.objects.filter(deleted_at__isnull=True)
        decomposed = [
            (pk, path)
            for pk, name, path in live.values_list("pk", "name", "path").iterator()
            if name != canonical_name(name)
        ]
        # Deepest first, each row read fresh: renaming a folder rewrites the
        # rows inside it, which an instance loaded before would write back.
        for pk, path in sorted(decomposed, key=lambda row: -row[1].count("/")):
            node = File.objects.select_related("owner", "parent__owner").get(pk=pk)
            try:
                tree.rename(node, canonical_name(node.name))
                renamed += 1
            except ValueError as exc:
                refused.append(f"{pk} {path}: {exc}")
        self.stdout.write(f"Composed {renamed} decomposed name(s).")
        self._report("name(s) left decomposed", refused, limit)
        if not mirrored:
            return

        moved, replaced, repointed, kept = 0, 0, 0, []
        storage = File._meta.get_field("content").storage
        files = File.objects.filter(node_type=File.NodeType.FILE).select_related(
            "owner", "parent__owner"
        )
        for node in (
            files.exclude(content="").order_by("path").iterator(chunk_size=2000)
        ):
            name, expected = node.content.name, storage_ops.node_storage_path(node)
            if name == expected:
                continue
            if not storage.exists(expected):
                if storage.exists(name):
                    with transaction.atomic():
                        storage_ops.move_node_storage(node, name, expected)
                    moved += 1
            elif (
                not storage.exists(name)
                and not File.objects.filter(content=expected).exists()
            ):
                # The blob already sits at the tree path and nobody else's:
                # only the row was left behind.
                File.objects.filter(pk=node.pk).update(content=expected)
                repointed += 1
            elif (
                is_opaque(name)
                and storage.exists(name)
                and not File.objects.filter(content=expected).exists()
            ):
                # Written under an opaque key since this disk last held the
                # tree: what it kept at the tree path is an older version,
                # which no row names.
                with transaction.atomic():
                    storage_ops.move_node_storage(node, name, expected)
                moved += 1
                replaced += 1
            else:
                kept.append(f"{node.pk} {name}: {expected} is taken")
        self.stdout.write(
            f"Moved {moved} blob(s) onto their tree path, repointed {repointed} "
            "file(s) at the blob already there."
        )
        if replaced:
            self.stdout.write(
                f"{replaced} of the blobs moved replaced an older version of "
                "their file, left at its tree path."
            )
        self._report("blob(s) left off their tree path", kept, limit)

    def _settle_moves(self, settle_after, limit):
        settled = relocations.settle_stale(older_than=settle_after)
        self.stdout.write(
            f"Settled {settled.entries} unfinished move(s): dropped "
            f"{len(settled.dropped)} leftover(s), put {len(settled.restored)} "
            f"blob(s) back where their file points."
        )
        self._report(
            "blob(s) of those moves no file points at, kept", settled.undecided, limit
        )

    def _report(self, label, items, limit):
        self.stdout.write(f"{len(items)} {label}")
        for item in items[:limit]:
            self.stdout.write(f"  {scrub(item)}")
        if len(items) > limit:
            self.stdout.write(f"  ... and {len(items) - limit} more")
