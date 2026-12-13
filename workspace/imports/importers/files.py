"""Files importer: walks a remote file tree and writes it into the files module,
then brings over what the remote knows about those entries - favorites, tags.

Every phase keeps its pending work in the job stats, so a slice that runs out
of time resumes where it stopped instead of re-listing the whole tree.
"""

import logging
import shutil
import tempfile
from contextlib import contextmanager

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.core.files.base import File as DjangoFile
from django.db import DataError, IntegrityError, transaction
from django.db.models import Q
from django.template.defaultfilters import filesizeformat
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from rest_framework import serializers

from workspace.common.logging import scrub
from workspace.common.text import caseless
from workspace.files.models import File, canonical_name
from workspace.files.queries import can_create_in, tree_files_qs
from workspace.files.services import quota, tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.locking import LockConflict, StaleContent
from workspace.files.services.names import (
    available_file_name,
    find_name_conflict,
    find_node_conflict,
    sibling_nodes,
)
from workspace.files.services.quota import QuotaExceeded

from ..models import ImportJobItem
from ..providers.base import KIND_FILES, ProviderError
from ..serializers import RemotePathField
from ..services import file_metadata
from .base import (
    Importer,
    JobFailed,
    Outcome,
    StatsSerializer,
    consecutive_errors_failure,
)

logger = logging.getLogger(__name__)

ON_CONFLICT_SKIP = "skip"
ON_CONFLICT_RENAME = "rename"
ON_CONFLICT_REPLACE = "replace"

# Per policy: the wizard's option, then the job recap's short form.
ON_CONFLICT_LABELS = {
    ON_CONFLICT_RENAME: (
        gettext_lazy("Keep both (rename the imported one)"),
        gettext_lazy("keep both"),
    ),
    ON_CONFLICT_SKIP: (
        gettext_lazy("Keep mine (skip the imported one)"),
        gettext_lazy("keep mine"),
    ),
    ON_CONFLICT_REPLACE: (
        gettext_lazy("Replace mine with the imported one"),
        gettext_lazy("replace mine"),
    ),
}

# Remote bytes are spooled before they reach ``tree.create_file``, which needs a
# seekable stream (type detection, hashing and the storage write are three
# passes). Small files stay in memory, bigger ones go through a temp file.
_SPOOL_MAX_MEMORY = 8 * 1024 * 1024
# A transfer cut short by the slice limit is retried once, then given up.
_MAX_ENTRY_ATTEMPTS = 2
_MAX_NAME_LENGTH = File._meta.get_field("name").max_length
_MAX_MIME_LENGTH = File._meta.get_field("mime_type").max_length
_STORAGE_ERRORS = (
    OSError,
    ValueError,
    DataError,
    IntegrityError,
    ValidationError,
    SuspiciousFileOperation,
)


class FilesImportOptionsSerializer(serializers.Serializer):
    source_path = RemotePathField(help_text="The remote folder to import.")
    destination = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text=(
            "The folder to import into, in the caller's files or a group folder "
            "they can add to; null for the root of the caller's files."
        ),
    )
    on_conflict = serializers.ChoiceField(
        choices=list(ON_CONFLICT_LABELS),
        default=ON_CONFLICT_RENAME,
        help_text="What to do with a file whose name is already taken.",
    )
    create_root_folder = serializers.BooleanField(
        default=True,
        help_text="Whether everything lands in one new folder named after the connection.",
    )

    def validate_destination(self, value):
        if value is None:
            return None
        owner = self.context["owner"]
        folder = tree_files_qs(owner).filter(uuid=value).first()
        if folder is None or not can_create_in(owner, folder):
            raise serializers.ValidationError(_("Destination folder not found."))
        return str(value)


def safe_local_name(name: str) -> str:
    """A remote name the files module (and Django's storage) will accept."""
    cleaned = name.replace("/", "-").replace("\\", "-").replace("\x00", "").strip()
    if cleaned in ("", ".", ".."):
        cleaned = "untitled"
    return cleaned[:_MAX_NAME_LENGTH]


class FilesStatsSerializer(StatsSerializer):
    phase = serializers.ChoiceField(
        choices=["listing", "copying", "metadata", "done"],
        help_text="The step the import is at.",
    )
    files = serializers.IntegerField(help_text="Files copied.")
    updated = serializers.IntegerField(
        help_text="Files an earlier import brought over, replaced by a new version."
    )
    moved = serializers.IntegerField(
        help_text="Files and folders moved or renamed to follow the remote."
    )
    folders = serializers.IntegerField(help_text="Folders created.")
    unchanged = serializers.IntegerField(
        help_text="Files an earlier import already brought over."
    )
    skipped = serializers.IntegerField(help_text="Files left out.")
    favorites = serializers.IntegerField(help_text="Favorites carried over.")
    tags = serializers.IntegerField(help_text="Tags carried over.")
    bytes = serializers.IntegerField(help_text="Bytes copied.")
    total_bytes = serializers.IntegerField(help_text="Bytes found on the remote.")
    metadata_error = serializers.CharField(
        allow_blank=True,
        help_text="Why favorites and tags were not imported, when they were not.",
    )
    root_folder = serializers.UUIDField(
        allow_null=True, help_text="The folder the import created for itself."
    )


class FilesImporter(Importer):
    kind = KIND_FILES
    label = gettext_lazy("Files")
    description = gettext_lazy("Folders and files, with their dates.")
    option_serializer = FilesImportOptionsSerializer
    stats_serializer = FilesStatsSerializer
    counters = (
        "files",
        "updated",
        "moved",
        "folders",
        "unchanged",
        "skipped",
        "failed",
        "favorites",
        "tags",
        "bytes",
        "total_bytes",
    )

    def counted(self, stats):
        done = sum(
            stats.get(name, 0)
            for name in ("files", "updated", "unchanged", "skipped", "failed")
        )
        return done, stats.get("total_files", 0)

    def report(self, stats):
        return {
            **super().report(stats),
            "metadata_error": stats.get("metadata_error", ""),
            "root_folder": stats.get("root_folder"),
        }

    def target_url(self, target_uuid):
        return reverse("file-detail", args=[target_uuid])

    def run(self, ctx):
        # Before the remote is contacted: a group the user has left stops the
        # job before anything more is written.
        self._check_membership(ctx)
        source = ctx.provider.file_source(ctx.connection)
        try:
            if not ctx.stats.get("planned"):
                ctx.set_phase("listing")
                outcome = self._plan(ctx, source)
                if outcome is not None:
                    return outcome
            if not ctx.stats.get("copied"):
                ctx.set_phase("copying")
                outcome = self._copy(ctx, source)
                if outcome is not Outcome.DONE:
                    return outcome
                # Without this the next slice would rebuild the copy stack from
                # the source path and re-walk the whole tree to find nothing
                # left to do.
                ctx.stats["copied"] = True
            ctx.set_phase("metadata")
            outcome = self._apply_metadata(ctx)
            if outcome is Outcome.DONE:
                ctx.set_phase("done")
            return outcome
        finally:
            source.close()

    def live_targets(self, owner, target_uuids):
        return set(
            tree_files_qs(owner)
            .filter(uuid__in=set(target_uuids))
            .values_list("uuid", flat=True)
        )

    def summarize(self, stats):
        counters = {
            "files": lambda n: ngettext("%(count)s file", "%(count)s files", n),
            "updated": lambda n: ngettext("%(count)s updated", "%(count)s updated", n),
            "moved": lambda n: ngettext("%(count)s moved", "%(count)s moved", n),
            "unchanged": lambda n: ngettext(
                "%(count)s unchanged", "%(count)s unchanged", n
            ),
            "skipped": lambda n: ngettext("%(count)s skipped", "%(count)s skipped", n),
            "failed": lambda n: ngettext("%(count)s failed", "%(count)s failed", n),
            "favorites": lambda n: ngettext(
                "%(count)s favorite", "%(count)s favorites", n
            ),
            "tags": lambda n: ngettext("%(count)s tag", "%(count)s tags", n),
        }
        parts = [
            phrase(stats[key]) % {"count": stats[key]}
            for key, phrase in counters.items()
            if stats.get(key)
        ]
        summary = ", ".join(parts) or _("Nothing to import.")
        if stats.get("metadata_error"):
            return _("%(summary)s - favorites and tags not imported: %(reason)s") % {
                "summary": summary,
                "reason": stats["metadata_error"],
            }
        return summary

    # -- listing phase -------------------------------------------------

    def _plan(self, ctx, source):
        """Count files and bytes so the UI has a total and the import can be
        refused before anything is written when it would not fit. Entries
        already imported count as files but not as bytes: they will not be
        fetched."""
        stack = ctx.stats.setdefault(
            "plan_stack", [ctx.options.get("source_path", "/")]
        )
        ctx.stats.setdefault("total_files", 0)
        ctx.stats.setdefault("total_bytes", 0)
        ctx.stats.setdefault("unchanged", 0)
        while stack:
            if stop := ctx.should_stop():
                ctx.flush(force=True)
                return stop
            remote_dir = stack[-1]
            subdirs = []
            # Counted locally and applied once the listing is complete: a
            # slice cut in the middle of a directory (soft time limit, dead
            # worker) relists it, and half-applied counts would be added twice.
            files = unchanged = total_bytes = 0
            try:
                for entry in source.list_dir(remote_dir):
                    if entry.is_dir:
                        subdirs.append(entry.path)
                    else:
                        files += 1
                        if self._same_version(ctx, entry):
                            unchanged += 1
                        else:
                            total_bytes += self._incoming_bytes(ctx, entry)
            except ProviderError as exc:
                raise JobFailed(
                    _("Could not list '%(path)s': %(error)s")
                    % {"path": remote_dir, "error": exc.user_message}
                ) from exc
            ctx.stat("total_files", files)
            ctx.stat("unchanged", unchanged)
            ctx.stat("total_bytes", total_bytes)
            stack.pop()
            stack.extend(subdirs)
            ctx.flush()
        self._check_quota(ctx, ctx.stats["total_bytes"])
        ctx.stats["planned"] = True
        ctx.stats.pop("plan_stack", None)
        ctx.flush(force=True)
        return None

    def _check_quota(self, ctx, incoming_bytes):
        # Up-front only: the writes themselves are bounded by the files
        # module, this is what lets a hopeless import fail in seconds rather
        # than after hours of copying.
        destination = self._destination(ctx)
        remaining = quota.remaining_bytes(
            owner=ctx.owner, group=destination.group_id if destination else None
        )
        if remaining is not None and incoming_bytes > remaining:
            raise JobFailed(
                _(
                    "Not enough space: the import needs %(needed)s but only "
                    "%(left)s are left."
                )
                % {
                    "needed": filesizeformat(incoming_bytes),
                    "left": filesizeformat(max(remaining, 0)),
                }
            )

    # -- copying phase -------------------------------------------------

    def _copy(self, ctx, source):
        if "copy_stack" not in ctx.stats:
            root = self._resolve_root(ctx)
            ctx.stats["copy_stack"] = [
                [ctx.options.get("source_path", "/"), str(root.uuid) if root else None]
            ]
        stack = ctx.stats["copy_stack"]
        consecutive_errors = 0
        while stack:
            if stop := ctx.should_stop():
                ctx.flush(force=True)
                return stop
            remote_dir, local_parent_id = stack[-1]
            local_parent = self._folder(ctx, local_parent_id)
            try:
                entries = list(source.list_dir(remote_dir))
            except ProviderError as exc:
                ctx.report_item(
                    remote_dir, ImportJobItem.Status.FAILED, error=exc.user_message
                )
                ctx.stat("failed")
                consecutive_errors = self._bump_errors(ctx, consecutive_errors)
                stack.pop()
                continue
            subfolders = []
            for entry in entries:
                if entry.is_dir:
                    folder = self._place_folder(ctx, entry, local_parent)
                    subfolders.append([entry.path, str(folder.uuid)])
                    continue
                record = ctx.imported(entry.id, entry.path)
                # Done by this job, unless a move it was following stopped
                # short: then the record is still at the old remote path.
                if ctx.handled_here(entry.id) and (
                    record is None or record.path == entry.path
                ):
                    continue
                local = self._imported_node(ctx, record, File.NodeType.FILE)
                if local is not None and self._same_version(ctx, entry):
                    if record.remote_id != entry.id or record.path != entry.path:
                        self._record_known(ctx, entry, record, local_parent, local)
                    continue
                if stop := ctx.should_stop():
                    ctx.flush(force=True)
                    return stop
                ctx.current = entry.path
                if self._gave_up_on(ctx, entry):
                    continue
                try:
                    if local is not None:
                        self._update_file(
                            ctx, source, entry, record, local_parent, local
                        )
                    else:
                        self._import_file(ctx, source, entry, local_parent)
                except QuotaExceeded as exc:
                    # Every remaining entry would fail the same way.
                    ctx.stats.pop("in_flight", None)
                    ctx.flush(force=True)
                    raise JobFailed(str(exc.detail)) from exc
                except LockConflict as exc:
                    # Somebody has the file open in an editor. That says
                    # nothing about the remote's health, so it must not count
                    # towards the consecutive-error threshold that gives up on
                    # the whole job - a folder of files being edited would
                    # otherwise abort the import blaming the remote server.
                    ctx.stats.pop("in_flight", None)
                    logger.info(
                        "Import of %s skipped: %s",
                        scrub(entry.path[:200]),
                        scrub(str(exc)),
                    )
                    ctx.report_item(
                        entry.id,
                        ImportJobItem.Status.FAILED,
                        error=_("Could not store the file: it is open in an editor."),
                        fingerprint=entry.fingerprint,
                        remote_path=entry.path,
                    )
                    ctx.stat("failed")
                    continue
                except StaleContent:
                    # The user deleted the local file while its new version
                    # was on its way: the user's doing, not the remote's.
                    ctx.stats.pop("in_flight", None)
                    ctx.report_item(
                        entry.id,
                        ImportJobItem.Status.FAILED,
                        error=_(
                            "Could not store the file: it was deleted while "
                            "it was being imported."
                        ),
                        fingerprint=entry.fingerprint,
                        remote_path=entry.path,
                    )
                    ctx.stat("failed")
                    continue
                except (ProviderError, *_STORAGE_ERRORS) as exc:
                    ctx.stats.pop("in_flight", None)
                    message = getattr(exc, "user_message", None) or _storage_message(
                        exc
                    )
                    logger.warning(
                        "Import of %s failed: %s",
                        scrub(entry.path[:200]),
                        scrub(str(exc)),
                    )
                    ctx.report_item(
                        entry.id,
                        ImportJobItem.Status.FAILED,
                        error=message,
                        fingerprint=entry.fingerprint,
                        remote_path=entry.path,
                    )
                    ctx.stat("failed")
                    consecutive_errors = self._bump_errors(ctx, consecutive_errors)
                    continue
                ctx.stats.pop("in_flight", None)
                consecutive_errors = 0
            # This directory's files are done; its subfolders take its place.
            stack.pop()
            stack.extend(subfolders)
            ctx.flush()
        ctx.current = ""
        ctx.stats.pop("copy_stack", None)
        ctx.flush(force=True)
        return Outcome.DONE

    def _gave_up_on(self, ctx, entry):
        """Remember which entry is being transferred, and give up on one that
        keeps getting cut short.

        The marker survives a slice the soft time limit ended mid-transfer
        (the runner persists the stats); an entry found in flight at the next
        attempt was never finished, and after ``_MAX_ENTRY_ATTEMPTS`` it is
        reported failed instead of fetched again - otherwise a single file too
        big for one slice would be re-downloaded from scratch every slice,
        forever. The marker is written straight away for files the spool
        would put on disk, so a killed worker leaves the same trace.
        """
        in_flight = ctx.stats.get("in_flight") or {}
        attempts = 1
        if (
            in_flight.get("id") == entry.id
            and in_flight.get("fingerprint", "") == entry.fingerprint
        ):
            # Same entry, same version: the previous attempt was cut short. A
            # new version on the remote starts with a clean slate.
            attempts = in_flight.get("attempts", 0) + 1
        if attempts > _MAX_ENTRY_ATTEMPTS:
            ctx.stats.pop("in_flight", None)
            ctx.report_item(
                entry.id,
                ImportJobItem.Status.FAILED,
                error=ngettext(
                    "Gave up after %(count)s attempt: the transfer never finished "
                    "within one time slice.",
                    "Gave up after %(count)s attempts: the transfer never finished "
                    "within one time slice.",
                    attempts - 1,
                )
                % {"count": attempts - 1},
                fingerprint=entry.fingerprint,
                remote_path=entry.path,
            )
            ctx.stat("failed")
            return True
        ctx.stats["in_flight"] = {
            "id": entry.id,
            "fingerprint": entry.fingerprint,
            "attempts": attempts,
        }
        if entry.size is None or entry.size >= _SPOOL_MAX_MEMORY:
            ctx.save_stats()
        return False

    def _bump_errors(self, ctx, consecutive_errors):
        consecutive_errors += 1
        if consecutive_errors >= settings.IMPORTS_MAX_CONSECUTIVE_ERRORS:
            raise consecutive_errors_failure(consecutive_errors)
        return consecutive_errors

    def _folder(self, ctx, folder_id):
        if folder_id is None:
            return None
        folder = (
            tree_files_qs(ctx.owner)
            .filter(uuid=folder_id, node_type=File.NodeType.FOLDER)
            .first()
        )
        if folder is None:
            raise JobFailed(_("A destination folder disappeared while importing."))
        return folder

    def _check_membership(self, ctx):
        """Stop the job when it writes into the folder of a group the owner has
        left since. Asked at every slice, as the options were validated against
        the membership the owner had then. The import's own folder counts as
        well as the destination: the user may have moved it into a group."""
        folders = [
            uuid
            for uuid in (ctx.options.get("destination"), ctx.stats.get("root_folder"))
            if uuid
        ]
        if not folders:
            return
        group_ids = set(
            File.objects.filter(uuid__in=folders, group__isnull=False).values_list(
                "group_id", flat=True
            )
        )
        if ctx.owner.groups.filter(pk__in=group_ids).count() < len(group_ids):
            raise JobFailed(
                _(
                    "The files were to be imported into the folder of a group you "
                    "are no longer a member of."
                )
            )

    def _destination(self, ctx):
        """The folder the options name, in the owner's files or a group's; None
        for the root of the owner's files."""
        if not ctx.options.get("destination"):
            return None
        destination = (
            tree_files_qs(ctx.owner)
            .filter(uuid=ctx.options["destination"], node_type=File.NodeType.FOLDER)
            .first()
        )
        if destination is None:
            raise JobFailed(_("The destination folder no longer exists."))
        return destination

    def _resolve_root(self, ctx):
        """The local folder everything lands in. Created once and remembered in
        the stats so a later slice (or a retry) reuses it."""
        destination = self._destination(ctx)
        if not ctx.options.get("create_root_folder", True):
            return destination
        if ctx.stats.get("root_folder"):
            existing = (
                tree_files_qs(ctx.owner)
                .filter(uuid=ctx.stats["root_folder"], node_type=File.NodeType.FOLDER)
                .first()
            )
            if existing is not None:
                return existing
        # Not translated: later runs on the connection find the folder by this
        # name, and the owner may have switched language in between.
        root = self._ensure_folder(
            ctx, destination, safe_local_name(f"{ctx.connection.name} import")
        )
        ctx.stats["root_folder"] = str(root.uuid)
        ctx.flush(force=True)
        return root

    def _ensure_folder(self, ctx, parent, name):
        """Reuse a same-name folder rather than creating a second one.

        Matched caselessly, like the uniqueness rule it has to satisfy: a
        remote sharing 'Docs' and 'docs' side by side maps to one local
        folder, because on a case-insensitive filesystem the two would be one
        directory anyway. Looked up in *parent*'s own tree: at the root, a
        group's root folder is not in the owner's files.
        """
        name = safe_local_name(name)
        existing = (
            sibling_nodes(ctx.owner, parent)
            .filter(node_type=File.NodeType.FOLDER, name_key=caseless(name))
            .first()
        )
        if existing is not None:
            return existing
        folder = tree.create_folder(ctx.owner, name, parent, bulk=True)
        ctx.stat("folders")
        return folder

    # -- entries seen before ---------------------------------------------

    def _same_version(self, ctx, entry):
        """Whether the connection already imported this version of the entry,
        wherever it was on the remote then. An entry without a fingerprint is
        never the same version: nothing says it did not change."""
        record = ctx.imported(entry.id, entry.path)
        return (
            record is not None
            and bool(entry.fingerprint)
            and record.fingerprint == entry.fingerprint
        )

    def _incoming_bytes(self, ctx, entry):
        """What fetching the entry adds to the quota: all of it for a new file,
        only the growth for a new version, which replaces the file an earlier
        run made."""
        size = entry.size or 0
        local = self._imported_node(
            ctx, ctx.imported(entry.id, entry.path), File.NodeType.FILE
        )
        if local is None:
            return size
        return max(size - (local.size or 0), 0)

    def _imported_node(self, ctx, record, node_type):
        """The local node an earlier run produced for the entry, if it is still
        there and still the same kind of node."""
        if record is None:
            return None
        return (
            tree_files_qs(ctx.owner)
            .filter(uuid=record.target_uuid, node_type=node_type)
            .first()
        )

    def _place_folder(self, ctx, entry, parent):
        """The local folder for a remote one: the folder an earlier run made
        for it, following the remote if it was renamed or moved there, or a
        folder of that name under *parent*.

        Reported on every run, with no fingerprint so a folder is always walked
        again; the row is the remote id -> local node mapping the next run
        and the metadata phase read back.
        """
        record = ctx.imported(entry.id, entry.path)
        folder = self._imported_node(ctx, record, File.NodeType.FOLDER)
        if folder is not None:
            self._record_known(ctx, entry, record, parent, folder)
            return folder
        folder = self._ensure_folder(ctx, parent, entry.name)
        ctx.report_item(
            entry.id,
            ImportJobItem.Status.DONE,
            target_uuid=folder.uuid,
            remote_path=entry.path,
            target_parent=folder.parent_id,
            target_name=folder.name,
        )
        return folder

    def _record_known(self, ctx, entry, record, parent, node):
        """An entry imported before, met again under another path or id, or a
        folder met again at all: the local node follows it, and the entry is
        recorded where it is now, under the id it has now.

        A move that could not be made keeps the remote path it was made for,
        so the next run tries again.
        """

        def report(left_at, remote_path, pending=(None, "")):
            ctx.report_item(
                entry.id,
                ImportJobItem.Status.DONE,
                target_uuid=node.uuid,
                # A folder is never an entry already imported: it is walked
                # again on every run.
                fingerprint="" if entry.is_dir else entry.fingerprint,
                remote_path=remote_path,
                target_parent=left_at[0],
                target_name=left_at[1],
                pending_parent=pending[0],
                pending_name=pending[1],
            )

        def step_recorder(going_to):
            # Written before the step, rewritten after it: the record always
            # says where the import has the node, or is about to.
            report((node.parent_id, node.name), record.path, going_to)

        left_at, settled = self._follow(
            ctx, record, node, parent, entry, step_recorder=step_recorder
        )
        report(left_at, entry.path if settled else record.path)

    def _follow(self, ctx, record, node, parent, entry, *, step_recorder):
        """Put *node* where the remote has the entry now, if the remote moved or
        renamed it and the user has not moved or renamed the local copy since.

        Returns where the import leaves the node, ``(parent uuid, name)`` -
        what the next run compares the node with to tell the user's moves from
        its own - and whether the node is where it should be. A node the user
        moved keeps the location the import last gave it, so it is never
        taken back. Only what was recorded tells the two apart: a place alone
        says nothing of who put the node there.
        """
        # As stored now: the user may have moved it while the bytes came in.
        node.refresh_from_db(fields=["parent", "name"])
        here = (node.parent_id, node.name)
        left_at = _left_at(record, node)
        if record.pending_name and here == (record.pending_parent, record.pending_name):
            # A step the import announced and made, then lost the record of.
            left_at = here
        if here != left_at:
            return left_at, True
        if record.path == entry.path:
            return here, True
        wanted = (
            parent.pk if parent else None,
            canonical_name(safe_local_name(entry.name)),
        )
        if here != wanted:
            self._relocate(ctx, node, parent, wanted[1], entry, step_recorder)
        here = (node.parent_id, node.name)
        return here, here == wanted

    def _relocate(self, ctx, node, parent, name, entry, step_recorder):
        """Move and rename *node* to *name* under *parent*, or leave it where it
        is when the destination cannot take it - a name taken by another node
        there, a folder moved into itself.

        The move and the rename are two steps, each committed on its own:
        storage moves the bytes as a step runs, so a transaction around both
        could take a row back and leave its bytes behind. *step_recorder*
        records where each step is taking the node before it runs, and where
        it left it once it has, so the next run never takes a place the
        import gave the node, even one it never got to record, for a move
        the user made.
        """
        owner = ctx.owner
        moves = node.parent_id != (parent.pk if parent else None)
        renames = node.name != name
        if find_node_conflict(owner, parent, name, exclude_pk=node.pk) is not None:
            return
        # Each step needs its own name free: moving first keeps the old name
        # in the new folder, renaming first the new name in the old.
        move_first = not (
            moves
            and renames
            and find_node_conflict(owner, parent, node.name, exclude_pk=node.pk)
        )
        if not move_first and find_node_conflict(
            owner, node.parent, name, exclude_pk=node.pk
        ):
            return
        parent_id = parent.pk if parent else None
        steps = []
        if moves and move_first:
            steps.append(
                (
                    (parent_id, node.name),
                    lambda: tree.move(node, parent, acting_user=owner),
                )
            )
        if renames:
            steps.append(
                (
                    (parent_id if move_first else node.parent_id, name),
                    lambda: tree.rename(node, name, acting_user=owner),
                )
            )
        if moves and not move_first:
            steps.append(
                ((parent_id, name), lambda: tree.move(node, parent, acting_user=owner))
            )
        try:
            if moves:
                tree.validate_move_target(node, parent, owner)
            for going_to, step in steps:
                step_recorder(going_to)
                step()
                step_recorder((None, ""))
        except (
            QuotaExceeded,
            LockConflict,
            tree.MovedMeanwhile,
            *_STORAGE_ERRORS,
        ) as exc:
            node.refresh_from_db(fields=["parent", "name"])
            logger.info(
                "Import left %s in place: %s", scrub(entry.path[:200]), scrub(str(exc))
            )
            return
        ctx.stat("moved")

    # -- transfers -------------------------------------------------------

    @contextmanager
    def _download(self, source, entry, name):
        """The entry's bytes, spooled, as content the files module can store."""
        with tempfile.SpooledTemporaryFile(max_size=_SPOOL_MAX_MEMORY) as spool:
            with source.open(entry) as stream:
                shutil.copyfileobj(stream, spool, 1024 * 1024)
            size = spool.tell()
            spool.seek(0)
            content = DjangoFile(spool, name=name)
            content.size = size
            yield content

    def _update_file(self, ctx, source, entry, record, parent, node):
        """A new version of an entry imported before: it replaces the content
        of the local file that import produced, whatever the conflict policy -
        that file is the entry, not a file of the user's it collides with.

        The content first, recorded at the old path; then the file follows a
        rename, as an unchanged entry would. A transfer that fails leaves
        both for the next run.
        """
        left_at = _left_at(record, node)
        mime_type = entry.mime_type if len(entry.mime_type) <= _MAX_MIME_LENGTH else ""
        with self._download(source, entry, node.name) as content:
            with transaction.atomic():
                update_content(
                    node,
                    content,
                    name=node.name,
                    mime_type=mime_type or None,
                    acting_user=ctx.owner,
                    bulk=True,
                )
                ctx.stat("updated")
                ctx.stat("bytes", content.size)
                ctx.report_item(
                    entry.id,
                    ImportJobItem.Status.DONE,
                    target_uuid=node.uuid,
                    fingerprint=entry.fingerprint,
                    remote_path=record.path,
                    target_parent=left_at[0],
                    target_name=left_at[1],
                    # A step announced and never recorded stays announced:
                    # following the rename below settles it.
                    pending_parent=record.pending_parent,
                    pending_name=record.pending_name,
                )
        if record.path != entry.path:
            self._record_known(ctx, entry, ctx.imported(entry.id), parent, node)

    def _import_file(self, ctx, source, entry, parent):
        name = safe_local_name(entry.name)
        mime_type = entry.mime_type if len(entry.mime_type) <= _MAX_MIME_LENGTH else ""
        existing = find_name_conflict(ctx.owner, parent, name)
        on_conflict = ctx.options.get("on_conflict", ON_CONFLICT_RENAME)
        if existing is not None and on_conflict == ON_CONFLICT_SKIP:
            ctx.report_item(
                entry.id,
                ImportJobItem.Status.SKIPPED,
                fingerprint=entry.fingerprint,
                target_uuid=existing.uuid,
                remote_path=entry.path,
            )
            ctx.stat("skipped")
            return
        if existing is not None and on_conflict == ON_CONFLICT_RENAME:
            name = available_file_name(ctx.owner, parent, name)
            existing = None

        with self._download(source, entry, name) as content:
            # The local file and the DONE record commit together: a worker
            # dying between the two would leave a file the next slice cannot
            # recognise and would import a second time.
            with transaction.atomic():
                if existing is not None:
                    file_obj = update_content(
                        existing,
                        content,
                        name=name,
                        mime_type=mime_type or None,
                        acting_user=ctx.owner,
                        bulk=True,
                    )
                else:
                    file_obj = tree.create_file(
                        ctx.owner,
                        name,
                        parent,
                        content=content,
                        mime_type=mime_type or None,
                        bulk=True,
                    )
                    if entry.modified_at is not None:
                        # Keep the source's modification date on a brand-new
                        # row (nothing has cached it yet); auto_now only yields
                        # to a queryset update. A replaced file keeps its fresh
                        # stamp so ETags move forward.
                        File.objects.filter(pk=file_obj.pk).update(
                            updated_at=entry.modified_at
                        )
                ctx.stat("files")
                ctx.stat("bytes", content.size)
                ctx.report_item(
                    entry.id,
                    ImportJobItem.Status.DONE,
                    target_uuid=file_obj.uuid,
                    fingerprint=entry.fingerprint,
                    remote_path=entry.path,
                    target_parent=file_obj.parent_id,
                    target_name=file_obj.name,
                )

    # -- metadata phase ------------------------------------------------

    def _apply_metadata(self, ctx):
        """Bring over what the remote knows about the entries besides their
        bytes: favorites and tags.

        Best effort. The files are already imported by the time this runs, so a
        remote that cannot answer - an older server, the tags app disabled -
        costs a note in the stats rather than the whole job.
        """
        metadata = ctx.provider.file_metadata_source(ctx.connection)
        if metadata is None:
            return Outcome.DONE
        try:
            return self._read_metadata(ctx, metadata)
        except ProviderError as exc:
            logger.warning(
                "Favorites and tags skipped for connection %s: %s",
                scrub(str(ctx.connection.pk)),
                scrub(str(exc)),
            )
            ctx.stats["metadata_error"] = exc.user_message
            ctx.flush(force=True)
            return Outcome.DONE
        finally:
            metadata.close()

    def _read_metadata(self, ctx, metadata):
        if not ctx.stats.get("favorites_read"):
            targets = self._imported_targets(ctx, metadata.favorites())
            added = file_metadata.mark_favorites(ctx.owner, targets.values())
            if added:
                ctx.stat("favorites", added)
            ctx.stats["favorites_read"] = True
            ctx.flush(force=True)
        if "tag_stack" not in ctx.stats:
            ctx.stats["tag_stack"] = [[tag.id, tag.name] for tag in metadata.tags()]
            ctx.flush(force=True)
        stack = ctx.stats["tag_stack"]
        while stack:
            if stop := ctx.should_stop():
                ctx.flush(force=True)
                return stop
            # A queue, not a stack: tags are applied in the order the remote
            # listed them, so a run cut short leaves a prefix, not a suffix.
            tag_id, tag_name = stack[0]
            targets = self._imported_targets(ctx, metadata.tagged(tag_id))
            added = file_metadata.apply_tag(ctx.owner, tag_name, targets.values())
            if added:
                ctx.stat("tags", added)
            stack.pop(0)
            ctx.flush()
        ctx.stats.pop("tag_stack", None)
        ctx.flush(force=True)
        return Outcome.DONE

    def _imported_targets(self, ctx, remote_ids):
        """Remote id -> local node, for the entries this connection imported
        and whose local node is still there.

        Only what the job items still record can be matched: an entry whose row
        the retention purge dropped, or whose local file was deleted, is left
        alone rather than guessed at from its path.
        """
        remote_ids = set(remote_ids)
        rows = (
            ImportJobItem.objects.filter(
                Q(remote_id__in=remote_ids) | Q(remote_path__in=remote_ids),
                job__connection_id=ctx.connection.pk,
                kind=self.kind,
                status=ImportJobItem.Status.DONE,
            )
            .exclude(target_uuid=None)
            # Two imports of the same remote entry: the newest local copy
            # is the one the user is looking at.
            .order_by("created_at")
            .values_list("remote_id", "remote_path", "target_uuid")
        )
        found = {}
        for remote_id, remote_path, target in rows:
            # A server that could not give an entry's id names it by path.
            for key in (remote_id, remote_path):
                if key in remote_ids:
                    found[key] = target
        alive = self.live_targets(ctx.owner, set(found.values()))
        return {rid: target for rid, target in found.items() if target in alive}


def _left_at(record, node):
    """Where an earlier run left *node*, ``(parent uuid, name)``. A record from
    before locations were kept takes the node to be where it is now."""
    if not record.target_name:
        return (node.parent_id, node.name)
    return (record.target_parent, record.target_name)


def _storage_message(exc):
    if isinstance(exc, IntegrityError):
        return _("Could not store the file: it was imported concurrently.")
    if isinstance(exc, DataError | ValidationError | ValueError):
        return _("Could not store the file: the name or type is not accepted.")
    return _("Could not store the file.")
