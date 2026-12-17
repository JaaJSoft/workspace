"""The revision a project's changes are numbered with.

A page renders at a revision and an event announces one: a page ignores a
change it already shows.
"""

import time

from django.core.cache import cache

_REVISION_KEY = "projects:revision:{project_uuid}"


def _revision_floor():
    # Counted from the clock in microseconds, so a counter the cache lost
    # restarts above every revision a page already shows instead of below it.
    return time.time_ns() // 1000


def project_revision(project_uuid):
    """The newest change announced for the project.

    A view reads it before anything else it loads, so the page it renders
    shows at least every change up to that revision: an event announcing one
    at or below it is already on screen.

    A project with no counter yet gets one at the clock, and keeps it: every
    page rendered until the next change shows the same revision, so the same
    bytes, whose ETag answers a 304.
    """
    key = _REVISION_KEY.format(project_uuid=project_uuid)
    revision = cache.get(key)
    if revision is None:
        cache.add(key, _revision_floor(), timeout=None)
        revision = cache.get(key)
    return revision or _revision_floor()


def next_revision(project_uuid):
    key = _REVISION_KEY.format(project_uuid=project_uuid)
    cache.add(key, _revision_floor(), timeout=None)
    try:
        return cache.incr(key)
    except ValueError:
        # Evicted between the add and the incr.
        cache.add(key, _revision_floor(), timeout=None)
        return cache.incr(key)
