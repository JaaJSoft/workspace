"""User presence tracking service.

Uses Django cache as the fast path and syncs to DB periodically, through
the ``users.sync_presence`` task.
Thresholds:
  - online:  last activity < 2 min ago
  - away:    last activity < 10 min ago
  - offline: last activity >= 10 min ago

Cache keys:
  - ``presence:{user_id}``           - public ISO timestamp, TTL 600 s
  - ``presence:activity:{user_id}``  - real activity ISO timestamp (internal), TTL 600 s
  - ``presence:dbsync:{user_id}``    - throttle flag, TTL 30 s
  - ``presence:manual:{user_id}``    - manual status override, TTL 600 s
"""

import logging
from datetime import datetime, timedelta

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

ONLINE_THRESHOLD = timedelta(minutes=2)
AWAY_THRESHOLD = timedelta(minutes=10)
CACHE_TTL = 600  # seconds
DB_SYNC_TTL = 30  # seconds
# How often the public sighting moves while someone keeps making requests.
# Every answer showing it (a profile, a presence list) stays the same between
# two requests closer than that, so its ETag still answers a 304; well under
# ONLINE_THRESHOLD, so no status turns on it.
SIGHTING_STEP = timedelta(seconds=30)


def _cache_key(user_id: int) -> str:
    return f"presence:{user_id}"


def _activity_key(user_id: int) -> str:
    return f"presence:activity:{user_id}"


def _dbsync_key(user_id: int) -> str:
    return f"presence:dbsync:{user_id}"


def _manual_key(user_id: int) -> str:
    return f"presence:manual:{user_id}"


# Statuses that override automatic detection ('auto' and 'online' do not)
MANUAL_OVERRIDES = {"away", "busy", "invisible"}
VALID_MANUAL_STATUSES = {"auto", "online", "away", "busy", "invisible"}


def set_manual_status(user, status: str) -> None:
    """Set the status *user* chose to show, and tell whoever has them on
    screen what they now see."""
    from workspace.core.events import emit
    from workspace.users.events import PresenceChanged
    from workspace.users.models import UserPresence

    cache.set(_manual_key(user.pk), status, CACHE_TTL)
    UserPresence.objects.filter(user_id=user.pk).update(manual_status=status)
    now = timezone.now()
    emit(PresenceChanged, {user.pk: status_from(status, now, now)}, actor=user)


def get_manual_status(user_id: int) -> str:
    """Return the manual status for *user_id* (from cache, fallback to DB)."""
    cached = cache.get(_manual_key(user_id))
    if cached is not None:
        return cached
    from workspace.users.models import UserPresence

    try:
        ms = UserPresence.objects.values_list("manual_status", flat=True).get(
            user_id=user_id
        )
    except UserPresence.DoesNotExist:
        ms = "auto"
    cache.set(_manual_key(user_id), ms, CACHE_TTL)
    return ms


def touch(user_id: int) -> None:
    """Record activity for *user_id* (called by middleware on every request)."""
    now = timezone.now()
    iso = now.isoformat()

    # Always track real activity (internal only, never exposed)
    cache.set(_activity_key(user_id), iso, CACHE_TTL)

    # Public last_seen: frozen while the user forces away/invisible
    if get_manual_status(user_id) in ("invisible", "away"):
        return
    sighting = _parse_sighting(cache.get(_cache_key(user_id)))
    if sighting is None or now - sighting >= SIGHTING_STEP:
        cache.set(_cache_key(user_id), iso, CACHE_TTL)

    # Throttled DB sync - at most once per DB_SYNC_TTL seconds. Written by a
    # task, never by the request: on SQLite the write waits for the database
    # lock, and under gevent that wait freezes the whole web worker until
    # gunicorn kills it, whenever a Celery bulk job keeps the lock busy.
    if cache.get(_dbsync_key(user_id)) is None:
        cache.set(_dbsync_key(user_id), "1", DB_SYNC_TTL)
        from workspace.users.tasks import sync_presence

        sync_presence.delay(user_id, iso)


def sync_to_db(user_id: int, now: datetime) -> None:
    from workspace.users.models import UserPresence

    UserPresence.objects.update_or_create(
        user_id=user_id,
        defaults={"last_seen": now},
    )


def status_from(manual_status: str, last_seen: datetime | None, now: datetime) -> str:
    """The status others see: ``"online"``, ``"away"``, ``"busy"`` or ``"offline"``.

    The one rule every reader applies, whether the sighting comes from the
    cache or from the presence table.
    """
    if manual_status in MANUAL_OVERRIDES:
        return "offline" if manual_status == "invisible" else manual_status
    if last_seen is None:
        return "offline"
    delta = now - last_seen
    if delta < ONLINE_THRESHOLD:
        return "online"
    if delta < AWAY_THRESHOLD:
        return "away"
    return "offline"


def _parse_sighting(raw) -> datetime | None:
    try:
        return datetime.fromisoformat(raw)
    except TypeError, ValueError:
        return None


def get_status(user_id: int) -> str:
    """Return ``"online"``, ``"away"``, ``"busy"`` or ``"offline"`` for a single user."""
    return status_from(
        get_manual_status(user_id),
        _parse_sighting(cache.get(_cache_key(user_id))),
        timezone.now(),
    )


def get_statuses(user_ids: list[int]) -> dict[int, str]:
    """Bulk status lookup via ``cache.get_many``."""
    if not user_ids:
        return {}

    # Bulk-load manual statuses from cache
    manual_keys = {_manual_key(uid): uid for uid in user_ids}
    manual_cached = cache.get_many(list(manual_keys.keys()))
    manual_map: dict[int, str] = {}
    missing_manual: list[int] = []
    for key, uid in manual_keys.items():
        val = manual_cached.get(key)
        if val is not None:
            manual_map[uid] = val
        else:
            missing_manual.append(uid)

    # DB fallback for missing manual statuses
    if missing_manual:
        from workspace.users.models import UserPresence

        db_vals = dict(
            UserPresence.objects.filter(user_id__in=missing_manual).values_list(
                "user_id", "manual_status"
            )
        )
        to_cache = {}
        for uid in missing_manual:
            ms = db_vals.get(uid, "auto")
            manual_map[uid] = ms
            to_cache[_manual_key(uid)] = ms
        if to_cache:
            cache.set_many(to_cache, CACHE_TTL)

    # Bulk-load activity timestamps
    keys = {_cache_key(uid): uid for uid in user_ids}
    cached = cache.get_many(list(keys.keys()))
    now = timezone.now()
    result = {}
    for key, uid in keys.items():
        result[uid] = status_from(
            manual_map.get(uid, "auto"), _parse_sighting(cached.get(key)), now
        )
    return result


def get_online_user_ids() -> list[int]:
    """Return user IDs that should appear in presence lists.

    Includes: auto-detected active users + busy/away manual users.
    Excludes: invisible users (they appear offline to others).
    Single query using Q objects.
    """
    from django.db.models import Q

    from workspace.users.models import UserPresence

    cutoff = timezone.now() - AWAY_THRESHOLD
    return list(
        UserPresence.objects.filter(
            Q(
                last_seen__gt=cutoff,
                manual_status__in=("auto", "online", "busy", "away"),
            )
            | Q(manual_status__in=("busy", "away"))
        ).values_list("user_id", flat=True)
    )


def is_active(user_id: int) -> bool:
    """Return True if *user_id* has been active within the last 30 seconds."""
    raw = cache.get(_activity_key(user_id))
    if raw is None:
        return False
    try:
        delta = timezone.now() - datetime.fromisoformat(raw)
    except TypeError, ValueError:
        return False
    return delta < timedelta(seconds=30)


def clear(user_id: int) -> None:
    """Remove presence data from cache so the user appears offline immediately."""
    cache.delete(_cache_key(user_id))
    cache.delete(_activity_key(user_id))
    cache.delete(_dbsync_key(user_id))
    cache.delete(_manual_key(user_id))


def get_last_seen(user_id: int) -> datetime | None:
    """Return the last-seen datetime, from cache first then DB fallback."""
    raw = cache.get(_cache_key(user_id))
    if raw is not None:
        try:
            return datetime.fromisoformat(raw)
        except TypeError, ValueError:
            pass
    from workspace.users.models import UserPresence

    try:
        return UserPresence.objects.values_list("last_seen", flat=True).get(
            user_id=user_id
        )
    except UserPresence.DoesNotExist:
        return None
