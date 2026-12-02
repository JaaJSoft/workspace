"""Job lifecycle: create (validated, enqueued), run in time slices, cancel,
retry, recover, purge."""

import logging
from datetime import timedelta

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from rest_framework import serializers

from workspace.common.logging import scrub
from workspace.common.task_locks import task_lock
from workspace.core.events import emit
from workspace.notifications.services.notifications import notify
from workspace.users.services.settings import get_user_language

from ..errors import REPORTED_ERRORS, ImportsError
from ..events import JobProgressed
from ..importers.base import ImportContext, JobFailed, Outcome, importer_registry
from ..models import ImportConnection, ImportJob, ImportJobItem
from .connections import get_available_provider

logger = logging.getLogger(__name__)


class InvalidJob(ImportsError):
    pass


class InvalidKinds(InvalidJob):
    """The kinds asked for cannot be imported from this connection."""


class JobStatusRefuses(ImportsError):
    """The job is not in a status that allows what was asked of it."""


class InvalidJobOptions(ImportsError):
    def __init__(self, errors):
        super().__init__(_("Invalid import options."))
        self.errors = errors


class JobAlreadyRunning(ImportsError):
    pass


def lock_ttl_seconds():
    return settings.IMPORTS_BATCH_SECONDS * 2


# -- creation ------------------------------------------------------------


def create_job(owner, connection, kinds, options=None):
    """Validate, persist and enqueue a job. ``options`` is ``{kind: {...}}``;
    each kind's importer validates its own part."""
    provider = get_available_provider(connection.provider)
    kinds = list(dict.fromkeys(kinds or []))
    if not kinds:
        raise InvalidKinds(_("Pick at least one thing to import."))
    ordered = [k for k in importer_registry.kinds() if k in kinds]
    unknown = set(kinds) - set(ordered)
    if unknown:
        raise InvalidKinds(
            _("This server cannot import %(kinds)s.")
            % {"kinds": ", ".join(sorted(unknown))}
        )
    unsupported = set(kinds) - provider.kinds
    if unsupported:
        raise InvalidKinds(
            _("%(provider)s cannot provide %(kinds)s.")
            % {"provider": provider.name, "kinds": ", ".join(sorted(unsupported))}
        )

    validated, errors = {}, {}
    for kind in ordered:
        importer = importer_registry.get(kind)
        ser = importer.option_serializer(
            data=(options or {}).get(kind, {}), context={"owner": owner}
        )
        try:
            ser.is_valid(raise_exception=True)
        except serializers.ValidationError as exc:
            errors[kind] = exc.detail
            continue
        validated[kind] = ser.validated_data
    if errors:
        raise InvalidJobOptions(errors)

    try:
        # The partial unique constraint on (connection, live status) is the
        # real guard; the atomic block keeps the IntegrityError from poisoning
        # the caller's transaction. The row lock serialises this with
        # delete_connection, whose live-job check must not be overtaken.
        with transaction.atomic():
            if not (
                ImportConnection.objects.select_for_update()
                .filter(pk=connection.pk)
                .exists()
            ):
                raise InvalidJob(_("This connection no longer exists."))
            job = ImportJob.objects.create(
                connection=connection, kinds=ordered, options=validated
            )
    except IntegrityError as exc:
        raise JobAlreadyRunning(
            _("An import is already running for this connection.")
        ) from exc
    # A broker outage leaves the job pending for recover_stale_jobs: the
    # request that stored it must not fail on it.
    transaction.on_commit(lambda: _enqueue(job), robust=True)
    return job


def _enqueue(job):
    from ..tasks import run_import_job

    run_import_job.delay(str(job.pk))


def cancel_job(job):
    if job.is_terminal:
        raise JobStatusRefuses(_("This import is already finished."))
    now = timezone.now()
    # A pending job, or a running one whose worker stopped reporting, has
    # nobody to notice the flag: end it right here. The CAS on status keeps a
    # worker that starts (or resumes) at the same instant honest - and a live
    # worker mistaken for a dead one still sees the flag at its next entry.
    ended = (
        ImportJob.objects.filter(pk=job.pk)
        .filter(Q(status=ImportJob.Status.PENDING) | _stale_running_q(now))
        .update(
            status=ImportJob.Status.CANCELLED, cancel_requested_at=now, finished_at=now
        )
    )
    if not ended:
        ImportJob.objects.filter(pk=job.pk).exclude(
            status__in=ImportJob.TERMINAL_STATUSES
        ).update(cancel_requested_at=now)
    job.refresh_from_db()
    emit(JobProgressed, job)
    return job


def retry_job(job):
    """A fresh job with the same settings; entries already done are skipped
    by the importer, so only the failed and unprocessed ones run again."""
    if job.status not in (ImportJob.Status.FAILED, ImportJob.Status.CANCELLED):
        raise JobStatusRefuses(_("Only a failed or cancelled import can be retried."))
    return create_job(job.connection.owner, job.connection, job.kinds, job.options)


def purge_old_jobs():
    """Drop the per-entry error reports of old jobs. DONE items stay: they
    are the memory that keeps later runs on the same connection incremental."""
    cutoff = timezone.now() - timedelta(days=settings.IMPORTS_JOB_RETENTION_DAYS)
    deleted, _ = (
        ImportJobItem.objects.filter(
            job__status__in=ImportJob.TERMINAL_STATUSES, job__finished_at__lt=cutoff
        )
        .exclude(status=ImportJobItem.Status.DONE)
        .delete()
    )
    return deleted


def _stale_running_q(now):
    """Running jobs whose worker has not reported for a lock TTL - it is gone
    (killed, OOM, deploy, dev server restarted) and the job is orphaned."""
    cutoff = now - timedelta(seconds=lock_ttl_seconds())
    return Q(status=ImportJob.Status.RUNNING) & (
        Q(heartbeat_at__lt=cutoff) | Q(heartbeat_at__isnull=True, started_at__lt=cutoff)
    )


def _stale_pending_q(now):
    """Pending jobs no worker has claimed for a lock TTL - the enqueue after
    commit never reached the broker, or the delivery was lost. Left alone they
    stay pending forever and hold the connection's one live-job slot."""
    cutoff = now - timedelta(seconds=lock_ttl_seconds())
    return Q(status=ImportJob.Status.PENDING) & (
        Q(heartbeat_at__lt=cutoff) | Q(heartbeat_at__isnull=True, created_at__lt=cutoff)
    )


def recover_stale_jobs():
    """Re-enqueue jobs nobody is working on: running ones whose worker stopped
    reporting (killed, OOM, deploy...) and pending ones whose delivery never
    arrived. A running job's advisory lock has expired by then, so the new
    delivery picks the job up where the persisted stats left it."""
    now = timezone.now()
    stale_q = _stale_running_q(now) | _stale_pending_q(now)
    recovered = 0
    for job in ImportJob.objects.filter(stale_q):
        # Stamped conditionally, so of two overlapping scans only one enqueues,
        # and the next scan leaves the job alone for one TTL while the new
        # delivery makes its way to a worker.
        stamped = ImportJob.objects.filter(stale_q, pk=job.pk).update(
            heartbeat_at=timezone.now()
        )
        if not stamped:
            continue
        logger.warning("Re-enqueueing stale import job %s", job.pk)
        _enqueue(job)
        recovered += 1
    return recovered


# -- execution -----------------------------------------------------------


def run_job(job_uuid) -> Outcome:
    """Run one time slice of the job. ``PAUSED`` means call again; ``SKIPPED``
    means nothing to do (already finished, cancelled before it started, or
    running elsewhere)."""
    job = (
        ImportJob.objects.select_related("connection__owner")
        .filter(pk=job_uuid)
        .first()
    )
    if job is None:
        return Outcome.SKIPPED
    # A worker has no active language: what the job stores (its error, the
    # per-entry reports, the root folder's name) is written in the owner's.
    with translation.override(get_user_language(job.connection.owner)):
        return _run_claimed(job)


def _run_claimed(job) -> Outcome:
    if job.status == ImportJob.Status.PENDING:
        now = timezone.now()
        claimed = ImportJob.objects.filter(
            pk=job.pk, status=ImportJob.Status.PENDING
        ).update(status=ImportJob.Status.RUNNING, started_at=now, heartbeat_at=now)
        if not claimed:
            return Outcome.SKIPPED
        job.refresh_from_db()
        emit(JobProgressed, job)
    elif job.status != ImportJob.Status.RUNNING:
        return Outcome.SKIPPED

    with task_lock(f"imports:job:{job.pk}", lock_ttl_seconds()) as held:
        if not held:
            return Outcome.SKIPPED
        ImportJob.objects.filter(pk=job.pk).update(heartbeat_at=timezone.now())
        deadline = timezone.now() + timedelta(seconds=settings.IMPORTS_BATCH_SECONDS)
        try:
            outcome = _run_slice(job, deadline)
        except SoftTimeLimitExceeded:
            # One entry overran the slice; the next delivery resumes it.
            outcome = Outcome.PAUSED
        except REPORTED_ERRORS as exc:
            _finish(job, ImportJob.Status.FAILED, error=exc.user_message)
            return Outcome.FAILED
        except Exception:
            logger.exception("Import job %s crashed", job.pk)
            _finish(
                job,
                ImportJob.Status.FAILED,
                error=_("Unexpected error, see the server logs."),
            )
            return Outcome.FAILED

    if outcome is Outcome.DONE:
        _finish(job, ImportJob.Status.COMPLETED)
    elif outcome is Outcome.CANCELLED:
        _finish(job, ImportJob.Status.CANCELLED)
    else:
        ImportJob.objects.filter(pk=job.pk).update(
            stats=job.stats, heartbeat_at=timezone.now()
        )
    return outcome


def _run_slice(job, deadline):
    # A job runs with its owner's identity for as long as it takes, resumed
    # slice after slice: an account deactivated meanwhile stops it.
    if not job.connection.owner.is_active:
        raise JobFailed(_("The account this import runs for is no longer active."))
    provider = get_available_provider(job.connection.provider)
    for kind in job.kinds:
        if job.stats.get(kind, {}).get("phase") == "done":
            continue
        importer = importer_registry.get(kind)
        if importer is None:
            raise JobFailed(_("This server cannot import %(kinds)s.") % {"kinds": kind})
        ctx = ImportContext(job, provider, importer, deadline=deadline)
        outcome = importer.run(ctx)
        if outcome is not Outcome.DONE:
            return outcome
    return Outcome.DONE


def _finish(job, status, *, error=""):
    # CAS on RUNNING: a stop that ended the job while this worker was taken
    # for dead must not be overwritten by the worker's own ending - the user
    # asked for cancelled, cancelled it stays. The final stats are kept either
    # way.
    ended = ImportJob.objects.filter(pk=job.pk, status=ImportJob.Status.RUNNING).update(
        status=status, error=error, finished_at=timezone.now(), stats=job.stats
    )
    if not ended:
        ImportJob.objects.filter(pk=job.pk).update(stats=job.stats)
    job.refresh_from_db()
    emit(JobProgressed, job)
    if ended:
        _notify_owner(job)


def _notify_owner(job):
    owner = job.connection.owner
    name = {"name": job.connection.name}
    with translation.override(get_user_language(owner)):
        if job.status == ImportJob.Status.COMPLETED:
            title = _("Import from %(name)s finished") % name
            body = summarize(job)
        elif job.status == ImportJob.Status.FAILED:
            title = _("Import from %(name)s failed") % name
            body = job.error
        else:
            title = _("Import from %(name)s cancelled") % name
            body = summarize(job)
    try:
        notify(
            recipient=owner,
            origin="imports",
            title=title,
            body=body,
            url=f"/imports?job={job.pk}",
        )
    except Exception:
        logger.exception("Could not notify about import job %s", scrub(str(job.pk)))


def summarize(job):
    lines = []
    for kind in job.kinds:
        importer = importer_registry.get(kind)
        if importer is None:
            continue
        line = importer.summarize(job.stats.get(kind) or {})
        if line:
            lines.append(
                line
                if len(job.kinds) == 1
                else _("%(kind)s: %(summary)s")
                % {"kind": importer.label, "summary": line}
            )
    return " - ".join(lines) or _("Nothing to import.")


def progress_of(job):
    """How far the job is, between 0 and 1. None while nothing tells: before
    it starts, and until its first kind has listed what there is to bring.
    A job that failed or was stopped keeps the point it reached."""
    if job.status == ImportJob.Status.COMPLETED:
        return 1.0
    fractions = []
    for kind in job.kinds:
        importer = importer_registry.get(kind)
        stats = (job.stats or {}).get(kind)
        fractions.append(importer.fraction(stats) if importer and stats else None)
    if all(fraction is None for fraction in fractions):
        return None
    return round(sum(fraction or 0 for fraction in fractions) / len(fractions), 4)


def stats_of(job):
    """``{kind: counters}`` for the kinds the job has started; the
    bookkeeping its slices resume from stays out."""
    reports = {}
    for kind, stats in (job.stats or {}).items():
        importer = importer_registry.get(kind)
        if importer is not None and stats:
            reports[kind] = importer.report(stats)
    return reports


def failed_job_count(since):
    """Number of jobs that failed since *since*.

    Filters on ``finished_at`` (stamped when the job turns terminal), not
    ``created_at``: a long-running job that fails today is today's failure.
    """
    return ImportJob.objects.filter(
        status=ImportJob.Status.FAILED, finished_at__gte=since
    ).count()
