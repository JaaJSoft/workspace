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
    at or below it is already on screen. It writes nothing: the view hands
    it to ``settle_revision`` once the caller is known to reach the project.
    """
    return cache.get(_REVISION_KEY.format(project_uuid=project_uuid)) or (
        _revision_floor()
    )


def settle_revision(project_uuid, revision):
    """The revision a page read with *revision* shows, with a counter kept
    for the pages after it.

    A project with no counter gets one, read from the clock now: every page
    rendered after this one and before the next change then shows the same
    revision, so the same bytes, whose ETag answers a 304. Never *revision*
    itself: the counter it was read from may have been lost since, after
    another page showed a newer one, and put back below that page it would
    number the next change at or under what the page shows. Called only for
    a project the caller reaches, so a uuid out of reach leaves no key
    behind. The lower of the two is shown: a page claiming an older revision
    only replays a change, where a newer one would skip a change it may not
    show.
    """
    key = _REVISION_KEY.format(project_uuid=project_uuid)
    cache.add(key, _revision_floor(), timeout=None)
    return min(cache.get(key) or revision, revision)


def next_revision(project_uuid):
    key = _REVISION_KEY.format(project_uuid=project_uuid)
    cache.add(key, _revision_floor(), timeout=None)
    try:
        return cache.incr(key)
    except ValueError:
        # Evicted between the add and the incr.
        cache.add(key, _revision_floor(), timeout=None)
        return cache.incr(key)
