import logging
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

import orjson
from django.core.cache import cache
from django.utils import timezone

from workspace.common.logging import scrub

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SSEProviderInfo:
    slug: str
    provider_cls: type  # subclass of SSEProvider


class SSEProvider(ABC):
    """Instantiated once per SSE connection per provider.

    A browser holds one connection for all its tabs (sse.js), so an event is
    for every page the user has open, never for the one that caused it.
    """

    def __init__(self, user, last_event_id: str | None):
        self.user = user
        self.last_event_id = last_event_id

    @abstractmethod
    def get_initial_events(self) -> list[tuple[dict, str | None]]:
        """Events sent immediately on connection.

        Also what a tab is given when it joins a stream that is already open
        (``stream_snapshot``), from a provider discarded right after: describe
        the current state, and consume nothing.

        Returns a list of ``(event, resume point or None)``, each event in the
        envelope of ``core.events``.
        """

    @abstractmethod
    def poll(self, cache_value: str | None) -> list[tuple[dict, str | None]]:
        """Called on every wake-up of the stream, and every few seconds without one.

        cache_value is non-None after a dirty notification (``notify_sse`` with
        ``dirty=True``), None on a timer tick or a clean wake-up.
        Returns a list of ``(event, resume point or None)``.
        """

    def resume_point(self) -> str | None:
        """Where a stream opened again resumes this provider, if it keeps a place.

        Named in every id the stream sends, before the provider has sent
        anything too: a page resumes from the id of the last event it applied,
        whichever provider that was.
        """
        return None


class SSERegistry:
    """Singleton thread-safe registry for SSE providers."""

    def __init__(self):
        self._providers: dict[str, SSEProviderInfo] = {}
        self._lock = threading.Lock()

    def register(self, provider_info: SSEProviderInfo):
        with self._lock:
            if provider_info.slug in self._providers:
                raise ValueError(
                    f"SSE provider with slug '{provider_info.slug}' is already registered"
                )
            self._providers[provider_info.slug] = provider_info

    def get(self, slug: str) -> SSEProviderInfo | None:
        return self._providers.get(slug)

    def get_all(self) -> dict[str, SSEProviderInfo]:
        return dict(self._providers)


sse_registry = SSERegistry()


def _get_redis():
    """Return a raw Redis connection, or None if Redis is not the cache backend."""
    try:
        from django_redis import get_redis_connection

        return get_redis_connection("default")
    except Exception:
        return None


def notify_sse(provider_slug: str, user_id: int, *, dirty: bool = True):
    """Notify an SSE provider that new data is available for a user.

    Uses Redis Pub/Sub for near-instant delivery when Redis is available,
    falls back to cache dirty flags for local dev without Redis.

    ``dirty=False`` is for state the provider reads on every poll anyway (a
    typing indicator, a cache mailbox): the stream polls right away, but as on
    a timer tick, so the provider skips its database work. The cache fallback
    polls on a timer already and has nothing to flag.
    """
    redis = _get_redis()
    if redis is not None:
        try:
            redis.publish(
                f"sse:user:{user_id}",
                orjson.dumps({"provider": provider_slug, "dirty": dirty}),
            )
            return
        except Exception:
            logger.warning(
                "Redis publish failed for SSE notify (provider=%s, user=%s), "
                "falling back to cache",
                provider_slug,
                scrub(user_id),
                exc_info=True,
            )

    # Fallback: cache dirty flag (local dev or Redis failure)
    if not dirty:
        return
    cache.set(
        f"sse:{provider_slug}:last_event:{user_id}",
        timezone.now().isoformat(),
        120,
    )


# -- per-user event mailbox ---------------------------------------------------
#
# Providers that fan out discrete events (a file changed, an import progressed)
# append them to a per-user log and wake the stream; every stream of that user
# reads the log from its own cursor. Reads are non-destructive, so two tabs both
# see the event instead of racing for it, and a stream that reconnects resumes
# from the sequence number it last received rather than from whatever is left.
#
# Each entry lives under its own cache key, numbered by an atomic counter: a
# push writes one key nobody else writes, a read only reads. There is no
# read-modify-write of a shared list, and therefore no mutex whose failure
# would silently drop an event.

_MAILBOX_ENTRY_KEY = "sse:{slug}:mailbox:{user_id}:{seq}"
_MAILBOX_SEQ_KEY = "sse:{slug}:mailbox:{user_id}:seq"
_MAILBOX_TTL = 300
# The counter must outlive the newest entry it numbered: were it to expire
# first, sequence numbers would restart below the cursor of a live stream.
_MAILBOX_SEQ_TTL = _MAILBOX_TTL * 12
# Ceiling on how far back a resuming stream replays, so one read stays bounded.
_MAILBOX_MAX_REPLAY = 500
# How long a push is given to write its entry once it has taken its number.
# Read against the clock of the process that pushed: a skew between hosts
# lengthens or shortens it by as much.
_MAILBOX_WRITE_GRACE = 2


def _entry_key(slug, user_id, seq):
    return _MAILBOX_ENTRY_KEY.format(slug=slug, user_id=user_id, seq=seq)


def _next_seq(slug, user_id):
    """Hand out the next sequence number for a mailbox, atomically."""
    key = _MAILBOX_SEQ_KEY.format(slug=slug, user_id=user_id)
    try:
        seq = cache.incr(key)
    except ValueError:
        # No counter yet, or it expired. Whoever loses the add counts on the
        # winner's.
        cache.add(key, 0, _MAILBOX_SEQ_TTL)
        seq = cache.incr(key)
    cache.touch(key, _MAILBOX_SEQ_TTL)
    return seq


def mailbox_head(slug, user_id):
    """Highest sequence number handed out for this mailbox (0 when empty)."""
    return cache.get(_MAILBOX_SEQ_KEY.format(slug=slug, user_id=user_id)) or 0


def _refuse_undeclared(slug, event_type):
    """Pages listen to the types declared for a provider: an event of any
    other type would reach nobody, silently.

    A slug nobody registered has no provider to hold it to its types.
    """
    from .events import event_registry

    if sse_registry.get(slug) is None:
        return
    declared = event_registry.get(event_type)
    if declared is None or declared.stream_slug() != slug:
        raise ValueError(
            f"No event of type {event_type!r} is declared for the '{slug}' stream"
        )


def push_event(slug, user_ids, event, *, supersedes=None, dirty=True, lifetime=None):
    """Queue *event* for each of *user_ids* on provider *slug* and wake their
    streams.

    The storage under ``core.events.emit``, which is what application code
    calls: *event* is an envelope it built.

    ``supersedes=(field, value)`` drops earlier queued events whose data
    carries the same value - for progress-style events where only the newest
    matters. The collapse happens when a stream reads, so it costs the push
    nothing and applies to every reader independently.

    ``dirty`` as in ``notify_sse``: False when the event is all there is to
    tell, and nothing changed in the database.

    ``lifetime`` is how many seconds the event stays worth telling: a stream
    that reads it later is not told. None for as long as the mailbox keeps it.
    """
    _refuse_undeclared(slug, event["type"])
    entry = {"at": time.time(), "event": event}
    if supersedes is not None:
        field, value = supersedes
        entry["supersedes"] = [field, value]
    if lifetime is not None:
        entry["lifetime"] = lifetime
    user_ids = list(user_ids)
    entries = {}
    for user_id in user_ids:
        seq = _next_seq(slug, user_id)
        entries[_entry_key(slug, user_id, seq)] = {"seq": seq, **entry}
    # One write for every recipient, where the cache can batch them.
    cache.set_many(entries, _MAILBOX_TTL)
    for user_id in user_ids:
        notify_sse(slug, user_id, dirty=dirty)


def push_user_event(slug, user_id, event, **options):
    """:func:`push_event` for one user."""
    push_event(slug, [user_id], event, **options)


def _collapse_superseded(entries):
    """Drop entries a later one supersedes, keeping the survivors in order."""
    kept = []
    for entry in entries:
        supersedes = entry.get("supersedes")
        if supersedes:
            field, value = supersedes
            kept = [e for e in kept if e["event"]["data"].get(field) != value]
        kept.append(entry)
    return [(entry["seq"], entry["event"]) for entry in kept]


def _outlived(entry, now):
    """Whether *entry* was queued longer ago than its event is worth telling."""
    lifetime = entry.get("lifetime")
    return lifetime is not None and now - entry.get("at", now) > lifetime


def read_user_events(slug, user_id, cursor):
    """Return ``(entries, new_cursor)`` for what was queued after *cursor*.

    ``entries`` is a list of ``(seq, event)`` in queue order. The read leaves
    the mailbox untouched: the caller advances its own cursor and every other
    stream of the same user still sees the same entries.
    """
    head = mailbox_head(slug, user_id)
    if head < cursor:
        # The counter expired and restarted; a cursor from the previous
        # incarnation would swallow every event until it caught up again.
        cursor = 0
    if head == cursor:
        return [], cursor
    low = max(cursor, head - _MAILBOX_MAX_REPLAY)
    keys = [_entry_key(slug, user_id, seq) for seq in range(low + 1, head + 1)]
    found = cache.get_many(keys)
    entries = sorted(
        (e for e in found.values() if isinstance(e, dict) and "seq" in e),
        key=lambda e: e["seq"],
    )
    # A push takes its sequence number first and writes its entry second, so a
    # number can be taken while its entry is still in flight, below entries
    # that are already there as well as above them. The cursor stops under
    # such a number and leaves it, with what follows, for the next read. A
    # number whose entry expired, or whose push died, has nothing coming: it
    # is stepped over once an entry queued after it has been there longer
    # than a push takes to write, and `low` floors the walk.
    now = time.time()
    new_cursor = low
    for entry in entries:
        numbers_missing_below = entry["seq"] > new_cursor + 1
        if numbers_missing_below and now - entry.get("at", 0) < _MAILBOX_WRITE_GRACE:
            break
        new_cursor = entry["seq"]
    # An entry without an event was queued by another version of the app,
    # while two of them run: its number is taken, and it says nothing here.
    # Neither does a signal read long after it was true (someone typing,
    # replayed to a phone that slept through it).
    readable = [
        entry
        for entry in entries
        if entry["seq"] <= new_cursor and "event" in entry and not _outlived(entry, now)
    ]
    return _collapse_superseded(readable), new_cursor


class MailboxSSEProvider(SSEProvider):
    """Provider whose events all come from the per-user mailbox.

    Subclasses only set ``slug``. The cursor lives on the connection: it
    resumes from the id the browser replays on a reconnect, and otherwise
    starts at the head, because a page that has just rendered from the database
    already reflects everything queued before it opened the stream.
    """

    slug: str

    def __init__(self, user, last_event_id):
        super().__init__(user, last_event_id)
        try:
            self._cursor = max(int(last_event_id), 0)
            # Whether the page said where it stood, as opposed to just loaded.
            self.resumed = True
        except TypeError, ValueError:
            self._cursor = mailbox_head(self.slug, self.user.id)
            self.resumed = False

    def resume_point(self):
        return str(self._cursor)

    def get_initial_events(self):
        return self._read()

    def poll(self, cache_value):
        return self._read()

    def _read(self):
        entries, self._cursor = read_user_events(self.slug, self.user.id, self._cursor)
        return [(event, str(seq)) for seq, event in entries]
