"""Importer contract and the context a running job hands to it.

An importer moves one data *kind* from a provider into the module that owns
that kind. It is resumable by construction: a job runs in time slices, and
every slice calls ``run()`` again - the importer continues from the state it
persisted in ``ctx.stats`` and stops as soon as ``ctx.should_stop()`` says so.
"""

import logging
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum

from django.utils import timezone
from django.utils.translation import ngettext
from rest_framework import serializers

from workspace.core.events import emit

from ..errors import ImportsError
from ..events import JobProgressed
from ..models import ImportJob, ImportJobItem

logger = logging.getLogger(__name__)

_STATS_FLUSH_EVERY = 25
_CANCEL_POLL_SECONDS = 2
_PUSH_MIN_INTERVAL_SECONDS = 1.5


class JobFailed(ImportsError):
    """The importer cannot continue; the job ends as FAILED with this message."""


def consecutive_errors_failure(count):
    return JobFailed(
        ngettext(
            "Stopped after %(count)s consecutive error - the remote server looks "
            "unavailable.",
            "Stopped after %(count)s consecutive errors - the remote server looks "
            "unavailable.",
            count,
        )
        % {"count": count}
    )


class Outcome(Enum):
    DONE = "done"
    PAUSED = "paused"  # out of time for this slice, call run() again later
    CANCELLED = "cancelled"
    # Runner-level results, never returned by an importer.
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class ImportedEntry:
    """The latest record of a remote entry imported on the connection, whose
    local target still exists."""

    remote_id: str
    fingerprint: str
    target_uuid: uuid.UUID
    remote_path: str = ""
    target_parent: uuid.UUID | None = None
    target_name: str = ""
    pending_parent: uuid.UUID | None = None
    pending_name: str = ""

    @property
    def path(self) -> str:
        """Where the entry was on the remote. A row with no path of its own
        predates ids and paths being told apart: its id is the path."""
        return self.remote_path or self.remote_id

    @property
    def keyed_by_path(self) -> bool:
        return self.path == self.remote_id


class ImportContext:
    def __init__(self, job: ImportJob, provider, importer, *, deadline=None):
        self.job = job
        self.connection = job.connection
        self.owner = job.connection.owner
        self.provider = provider
        self.importer = importer
        self.kind = importer.kind
        self.options = (job.options or {}).get(self.kind, {})
        self.stats = job.stats.setdefault(self.kind, {})
        self._deadline = deadline
        self._dirty = 0
        self._last_cancel_poll = None
        self._last_push = None
        self._cancelled = False
        self._known = self._load_known()
        # Targets an id that is not a path already speaks for: a row keyed by
        # the path of the same entry no longer counts once it has been
        # matched (see ``imported``).
        self._claimed = {
            entry.target_uuid
            for entry in self._known.values()
            if not entry.keyed_by_path
        }
        # Entries this very job already completed, whatever their marker: a
        # slice that pauses mid-directory must not copy them a second time.
        self._done_here = set(
            ImportJobItem.objects.filter(
                job=self.job, kind=self.kind, status=ImportJobItem.Status.DONE
            ).values_list("remote_id", flat=True)
        )
        self.current = ""

    # -- progress ------------------------------------------------------

    def stat(self, name, delta=1):
        self.stats[name] = self.stats.get(name, 0) + delta

    def set_phase(self, phase):
        self.stats["phase"] = phase
        self.flush(force=True)

    def save_stats(self):
        """Persist the stats (with a liveness stamp) right now, without the
        progress push - for markers that must survive a dead worker."""
        ImportJob.objects.filter(pk=self.job.pk).update(
            stats=self.job.stats, heartbeat_at=timezone.now()
        )

    def flush(self, force=False):
        """Persist stats (with a liveness stamp) and push progress, batched."""
        self._dirty += 1
        if not force and self._dirty < _STATS_FLUSH_EVERY:
            return
        self._dirty = 0
        now = timezone.now()
        self.save_stats()
        if (
            force
            or self._last_push is None
            or (now - self._last_push).total_seconds() >= _PUSH_MIN_INTERVAL_SECONDS
        ):
            self._last_push = now
            emit(JobProgressed, self.job, current=self.current)

    # -- items ---------------------------------------------------------

    def _load_known(self):
        """remote_id -> ``ImportedEntry`` for the entries already imported
        *with the same options* on this connection and whose target still
        exists. That is what makes a re-run incremental and a retry skip the
        done part, without a second import into another folder being skipped
        wholesale."""
        job_ids = [
            j.pk
            for j in ImportJob.objects.filter(connection_id=self.connection.pk)
            .exclude(pk=self.job.pk)
            .only("pk", "options")
            if (j.options or {}).get(self.kind) == self.options
        ]
        job_ids.append(self.job.pk)
        rows = list(
            ImportJobItem.objects.filter(
                job_id__in=job_ids,
                kind=self.kind,
                status=ImportJobItem.Status.DONE,
                target_uuid__isnull=False,
            )
            .order_by("created_at")
            .values_list(
                "remote_id",
                "remote_etag",
                "target_uuid",
                "remote_path",
                "target_parent",
                "target_name",
                "pending_parent",
                "pending_name",
            )
        )
        targets = {row[2] for row in rows}
        alive = self.importer.live_targets(self.owner, targets) if targets else set()
        # Oldest first, so the latest record of an entry is the one kept.
        return {row[0]: ImportedEntry(*row) for row in rows if row[2] in alive}

    def handled_here(self, remote_id) -> bool:
        """Whether this very job already completed the entry."""
        return remote_id in self._done_here

    def already_done(self, remote_id, fingerprint="") -> bool:
        if remote_id in self._done_here:
            return True
        entry = self._known.get(remote_id)
        return (
            bool(fingerprint) and entry is not None and entry.fingerprint == fingerprint
        )

    def imported(self, remote_id, path="") -> ImportedEntry | None:
        """What the connection last imported for the entry, whatever its
        version, or None when it never did.

        Found by id, else by *path* among the rows that recorded the path as
        the id - the rows written before the provider handed out ids that
        survive a rename. Such a row answers until an id takes over its
        target: then the path is somebody else's, should another entry turn
        up there - an entry without an id of its own included.
        """
        entry = self._known.get(remote_id)
        if entry is None and path and path != remote_id:
            entry = self._known.get(path)
            if entry is not None and not entry.keyed_by_path:
                return None
        if (
            entry is not None
            and entry.keyed_by_path
            and entry.target_uuid in self._claimed
        ):
            return None
        return entry

    def report_item(
        self,
        remote_id,
        status,
        *,
        target_uuid=None,
        error="",
        fingerprint="",
        remote_path="",
        target_parent=None,
        target_name="",
        pending_parent=None,
        pending_name="",
    ):
        """Record what became of an entry. *remote_path* is only stored when
        it says more than the id."""
        remote_path = "" if remote_path == remote_id else remote_path
        ImportJobItem.objects.update_or_create(
            job=self.job,
            kind=self.kind,
            remote_id=remote_id,
            defaults={
                "status": status,
                "target_uuid": target_uuid,
                "error": error[:2000],
                "remote_etag": fingerprint,
                "remote_path": remote_path,
                "target_parent": target_parent,
                "target_name": target_name,
                "pending_parent": pending_parent,
                "pending_name": pending_name,
            },
        )
        if status == ImportJobItem.Status.DONE:
            self._done_here.add(remote_id)
            if target_uuid is not None:
                entry = ImportedEntry(
                    remote_id,
                    fingerprint,
                    target_uuid,
                    remote_path,
                    target_parent,
                    target_name,
                    pending_parent,
                    pending_name,
                )
                self._known[remote_id] = entry
                if not entry.keyed_by_path:
                    self._claimed.add(target_uuid)
        self.flush()

    # -- control -------------------------------------------------------

    def cancelled(self) -> bool:
        if self._cancelled:
            return True
        now = timezone.now()
        if (
            self._last_cancel_poll is None
            or (now - self._last_cancel_poll).total_seconds() >= _CANCEL_POLL_SECONDS
        ):
            self._last_cancel_poll = now
            self._cancelled = (
                ImportJob.objects.filter(pk=self.job.pk)
                .exclude(cancel_requested_at__isnull=True)
                .exists()
            )
        return self._cancelled

    def out_of_time(self) -> bool:
        return self._deadline is not None and timezone.now() >= self._deadline

    def should_stop(self):
        """``Outcome`` to return right now, or None to keep going."""
        if self.cancelled():
            return Outcome.CANCELLED
        if self.out_of_time():
            return Outcome.PAUSED
        return None


class StatsSerializer(serializers.Serializer):
    """What a job reports of one kind of data. A kind adds the steps it goes
    through, as ``phase``, and its own counters."""

    done = serializers.IntegerField(help_text="Entries dealt with so far.")
    total = serializers.IntegerField(
        help_text="Entries found on the remote; still growing while listing."
    )
    failed = serializers.IntegerField(help_text="Entries that could not be imported.")


class Importer(ABC):
    kind: str
    #: What the user calls the kind ("Files"), lazily translated.
    label: str
    #: One line telling the user what the kind brings over, lazily translated.
    description: str
    #: Serializer validating ``options[kind]``; instantiated with
    #: ``context={"owner": user}``.
    option_serializer: type
    #: Serializer of what ``report()`` answers, a ``StatsSerializer``.
    stats_serializer: type
    #: The counters of ``ctx.stats`` a job shows.
    counters: tuple

    @abstractmethod
    def run(self, ctx: ImportContext) -> Outcome:
        """Import everything not yet done, honouring ``ctx.should_stop()``.
        Raises ``JobFailed`` when the job cannot continue."""

    def live_targets(self, owner, target_uuids) -> set:
        """Subset of *target_uuids* that still exist for *owner*; entries whose
        target is gone are imported again."""
        return set(target_uuids)

    def summarize(self, stats) -> str:
        """One line for the end-of-job notification."""
        return ""

    @abstractmethod
    def counted(self, stats) -> tuple[int, int]:
        """``(done, total)``: the entries dealt with, out of the ones found."""

    def fraction(self, stats):
        """How far the kind is, between 0 and 1. None until the listing is
        over: both numbers grow while it lasts, and their ratio would show a
        retry almost finished before it copied anything."""
        if stats.get("phase") == "done":
            return 1.0
        if not stats.get("planned"):
            return None
        done, total = self.counted(stats)
        return min(1.0, done / total) if total else 1.0

    def report(self, stats) -> dict:
        """What a job shows of the kind's stats: its counters, without the
        bookkeeping a slice resumes from."""
        done, total = self.counted(stats)
        return {
            "phase": stats.get("phase", ""),
            "done": done,
            "total": total,
            **{name: stats.get(name, 0) for name in self.counters},
        }

    @abstractmethod
    def target_url(self, target_uuid) -> str:
        """The API path of the local object an entry became."""


class ImporterRegistry:
    def __init__(self):
        self._importers: dict[str, Importer] = {}

    def register(self, importer: Importer):
        if importer.kind in self._importers:
            raise ValueError(f"Importer for '{importer.kind}' is already registered")
        self._importers[importer.kind] = importer

    def get(self, kind: str) -> Importer | None:
        return self._importers.get(kind)

    def kinds(self) -> list[str]:
        """Registration order is run order."""
        return list(self._importers)


importer_registry = ImporterRegistry()


def register_builtin_importers():
    from .contacts import ContactsImporter
    from .files import FilesImporter

    # Registration order is run order.
    for importer in (FilesImporter(), ContactsImporter()):
        if importer_registry.get(importer.kind) is None:
            importer_registry.register(importer)
