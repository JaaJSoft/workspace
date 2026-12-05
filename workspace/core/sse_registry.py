import logging
import threading
import time
from dataclasses import dataclass

import orjson

from .event_log import MAX_ENTRIES, RETENTION_SECONDS, get_event_log

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SSEProviderInfo:
    slug: str
    provider_cls: type  # subclass of SSEProvider


class SSEProvider:
    """What one module adds to a stream, once per connection.

    The events a module emits reach the stream by themselves, from the user's
    log: a provider registers the slug they are queued under, and that is all
    most of them do. One adds only what nobody emits: a count on connect and
    when something changed, a state the clock alone moves.

    A browser holds one connection for all its tabs (sse.js), so an event is
    for every page the user has open, never for the one that caused it.
    """

    slug: str

    def __init__(self, user, resumed=False):
        self.user = user
        # Whether the page said where it stood, as opposed to just loaded.
        self.resumed = resumed

    def get_initial_events(self):
        """Events sent immediately on connection, each in the envelope of
        ``core.events``.

        Also what a tab is given when it joins a stream that is already open
        (``stream_snapshot``), from a provider discarded right after: describe
        the current state, and consume nothing.
        """
        return []

    def relay(self, event, *, replayed=False):
        """An emitted event of this provider is about to go out: False holds
        it back.

        ``replayed`` says it was queued before this connection opened, and is
        sent because the page resumes from before it.
        """
        return True

    def poll(self, dirty):
        """Called when the provider is notified, and every few seconds without
        a notification. Returns the events to add to the stream.

        ``dirty`` is true after a notification that something changed, false
        on a timer tick and when the news was all in the log.
        """
        return []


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


def notify_sse(provider_slug: str, user_id: int, *, dirty: bool = True):
    """Have the streams of *user_id* poll provider *provider_slug* now.

    For what a provider recounts and nobody emits (a count after a read, the
    statuses of ids newly watched). An event wakes its stream by itself.

    ``dirty=False`` polls as on a timer tick, the provider skipping its
    database work.
    """
    from .sse_hub import get_hub

    get_hub().publish(provider_slug, [user_id], dirty=dirty)


# -- queueing and reading events ---------------------------------------------
#
# An event is queued once per recipient in their log (``core/event_log.py``),
# with the slug of the provider it belongs to, and the streams of each are
# woken. A read takes nothing out of the log.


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
    """Queue *event* for each of *user_ids* under provider *slug* and wake
    their streams.

    The storage under ``core.events.emit``, which is what application code
    calls: *event* is an envelope it built.

    ``supersedes=(field, value)`` drops earlier queued events of the provider
    whose data carries the same value - for progress-style events where only
    the newest matters. The collapse happens when a stream reads, so it costs
    the push nothing and applies to every reader independently.

    ``dirty`` as in ``notify_sse``: False when the event is all there is to
    tell, and nothing changed in the database.

    ``lifetime`` is how many seconds the event stays worth telling: a stream
    that reads it later is not told. None for as long as the log keeps it.
    """
    from .sse_hub import get_hub

    _refuse_undeclared(slug, event["type"])
    record = {"slug": slug, "at": time.time(), "event": event}
    if supersedes is not None:
        field, value = supersedes
        record["supersedes"] = [field, value]
    if lifetime is not None:
        record["lifetime"] = lifetime
    user_ids = list(user_ids)
    get_event_log().append(user_ids, record)
    get_hub().publish(slug, user_ids, dirty=dirty)


def push_user_event(slug, user_id, event, **options):
    """:func:`push_event` for one user."""
    push_event(slug, [user_id], event, **options)


def log_head(user_id):
    """Where *user_id*'s log ends now: a read from there returns what is
    queued afterwards."""
    return get_event_log().head(user_id)


def _outlived(record, now):
    """Whether *record* was queued longer ago than its event is worth telling."""
    age = now - record.get("at", now)
    lifetime = record.get("lifetime")
    return age > RETENTION_SECONDS or (lifetime is not None and age > lifetime)


def read_events(user_id, after=None):
    """Return ``(entries, position)`` for what was queued after *after*.

    ``entries`` is a list of ``(position, slug, event)`` in queue order, and
    ``position`` where the read ended: *after* when nothing was queued. From
    the start of the log when *after* is None.

    Left out: an event queued longer ago than it is worth telling (someone
    typing, replayed to a phone that slept through it), one a later event
    supersedes, and a record another version of the app queued in a shape
    this one cannot read, while two of them run.
    """
    records = get_event_log().read(user_id, after)
    now = time.time()
    kept = []
    # (slug, field, value) -> where in ``kept`` the last event that replaces
    # the earlier ones about that value stands.
    replaced_at = {}
    # The fields a slug's events are replaced by: one or two per slug.
    fields = {}
    for position, record in records:
        if (
            not isinstance(record, dict)
            or "event" not in record
            or "slug" not in record
        ):
            continue
        if _outlived(record, now):
            continue
        slug, event = record["slug"], record["event"]
        if supersedes := record.get("supersedes"):
            field, value = supersedes
            fields.setdefault(slug, set()).add(field)
            replaced_at[slug, field, _hashable(value)] = len(kept)
        kept.append((position, slug, event))
    # One pass, whatever the log holds: a flood of progress events, each
    # replacing the last, must not cost a read the square of their number.
    kept = [
        entry
        for index, entry in enumerate(kept)
        if not any(
            replaced_at.get((entry[1], field, _hashable(_value(entry[2], field))), -1)
            > index
            for field in fields.get(entry[1], ())
        )
    ]
    position = records[-1][0] if records else after
    return kept[-MAX_ENTRIES:], position


def _value(event, field):
    data = event.get("data") if isinstance(event, dict) else None
    return data.get(field) if isinstance(data, dict) else None


def _hashable(value):
    """*value* as a dictionary key: JSON gives lists and objects too."""
    if isinstance(value, (list, dict)):
        return orjson.dumps(value, option=orjson.OPT_SORT_KEYS)
    return value


def read_user_events(slug, user_id, after=None):
    """:func:`read_events` narrowed to the events of provider *slug*, each as
    ``(position, event)``."""
    entries, position = read_events(user_id, after or None)
    return [
        (at, event) for at, entry_slug, event in entries if entry_slug == slug
    ], position
