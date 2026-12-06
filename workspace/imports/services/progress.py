"""Saying where an import job stands, to the open pages of whoever runs it."""

from workspace.core.events import emit

from ..events import JobProgressed


def announce_progress(job, *, current=""):
    """Say that *job* moved: claimed, cancelled, ended, or working on
    *current*. The page reads the job itself from the API."""
    emit(JobProgressed, job, current=current)
