"""Live progress for the imports page, through the shared per-user SSE mailbox."""

from workspace.core.sse_registry import push_user_event

SLUG = "imports"
# The stream prefixes it with the slug: the page listens to sse:imports.job.
JOB = "job"


def job_payload(job, *, current=""):
    """What tells the page a job moved; it reads the job itself from the API."""
    return {
        "type": JOB,
        "job": str(job.pk),
        "status": job.status,
        "current": current,
        "error": job.error,
    }


def push_job_progress(job, *, current=""):
    """Queue the job's latest state for its owner; an older queued payload for
    the same job is superseded (the UI only needs the newest)."""
    push_user_event(
        SLUG,
        job.connection.owner_id,
        job_payload(job, current=current),
        supersedes=("job", str(job.pk)),
    )
