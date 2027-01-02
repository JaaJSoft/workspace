"""The log of events of each user: what ``emit()`` queues and a stream reads.

A user has one log, whatever module an event comes from, and a reader keeps
one position in it. Reading takes nothing out: every stream of the user, and
later any other reader, follows the same log from where it stands.

A position is ``"<milliseconds>-<sequence>"``, the id Redis gives a stream
entry: the time it was added, by the server's clock. It only grows while a log
holds something, and a log only empties by expiring, minutes after its last
record, so a position kept from before never swallows what is queued after.
That holds as long as the clock of the server is not set back by more than a
log is kept.

Two stores answer the same three verbs, and ``core/tests/test_event_log.py``
holds both to the same contract:

- With Redis each log is a stream, and an event for any number of people is
  written in one round trip.
- Without it a process keeps its logs in memory. That is development and the
  tests, where there is nobody to share them with: Celery tasks then run in
  the process that serves the pages.
"""

import json
import threading
import time
from abc import ABC, abstractmethod
from collections import defaultdict, deque

import regex

from workspace.common.compact_json import dump_compact

# How long an event stays readable, and so what a log keeps: its events by
# their age, however many they are. A page that comes back later than that
# re-syncs by itself (``sse:reconnect``).
RETENTION_SECONDS = 300
# A fuse, not the limit. Only a flood reaches it (more than sixty events a
# second to one person, for as long as a log is kept), and then the oldest go
# early: one log must not eat the memory of the Redis that also holds the
# sessions and the task queue.
MAX_ENTRIES = 20_000
# A log is trimmed by this process's clock, where its positions are the
# server's: what is a little too old stays, and the reader leaves it out.
_CLOCK_SLACK_SECONDS = 60

# Before the first entry of any log.
START = "0-0"

# How often the in-memory store looks for logs to forget.
_SWEEP_SECONDS = 60

_POSITION = regex.compile(r"\d{1,19}-\d{1,19}")


def parse_position(raw):
    """*raw* as ``(milliseconds, sequence)``, None when it is no position."""
    if not isinstance(raw, str) or not _POSITION.fullmatch(raw):
        return None
    milliseconds, sequence = raw.split("-")
    return int(milliseconds), int(sequence)


def _oldest_kept(now, slack=0):
    """The position before which a log is no longer kept, at *now* seconds."""
    return f"{int((now - RETENTION_SECONDS - slack) * 1000)}-0"


def _following(position):
    """The smallest position after *position*."""
    milliseconds, sequence = parse_position(position)
    return f"{milliseconds}-{sequence + 1}"


class EventLog(ABC):
    """Where the logs are kept. A record is a JSON object."""

    @abstractmethod
    def append(self, user_ids, record):
        """Add *record* at the end of the log of each of *user_ids*."""

    @abstractmethod
    def read(self, user_id, after=None):
        """``[(position, record)]`` of *user_id*'s log past *after*, oldest
        first. Everything it still holds when *after* is None."""

    @abstractmethod
    def head(self, user_id):
        """The position of the last record of *user_id*'s log, ``START`` when
        it holds none."""


class RedisEventLog(EventLog):
    """One Redis stream per user."""

    def __init__(self, redis_factory, prefix="events:user:"):
        self._redis_factory = redis_factory
        self._prefix = prefix

    def _key(self, user_id):
        return f"{self._prefix}{user_id}"

    def append(self, user_ids, record):
        payload = dump_compact(record)
        oldest_kept = _oldest_kept(time.time(), _CLOCK_SLACK_SECONDS)
        pending = list(user_ids)
        # A log can run out between its commands and take the record with
        # it: EXPIRE then finds no key. The record is written again, to a log
        # that starts over and cannot run out that soon.
        for _attempt in range(2):
            pipeline = self._redis_factory().pipeline(transaction=False)
            for user_id in pending:
                key = self._key(user_id)
                # Both trims are approximate: Redis drops whole nodes, which
                # costs it next to nothing on every append.
                pipeline.xadd(key, {"record": payload}, minid=oldest_kept)
                pipeline.xtrim(key, maxlen=MAX_ENTRIES)
                pipeline.expire(key, RETENTION_SECONDS)
            kept = pipeline.execute()[2::3]
            pending = [
                user_id
                for user_id, alive in zip(pending, kept, strict=True)
                if not alive
            ]
            if not pending:
                return
        raise RuntimeError("A log ran out twice while a record was added to it")

    def read(self, user_id, after=None):
        # The exclusive form of a range, "(id", needs Redis 6.2.
        start = "-" if after is None else _following(after)
        entries = self._redis_factory().xrange(self._key(user_id), min=start, max="+")
        return [(_text(position), _record(fields)) for position, fields in entries]

    def head(self, user_id):
        last = self._redis_factory().xrevrange(self._key(user_id), count=1)
        return _text(last[0][0]) if last else START


def _text(value):
    return value.decode() if isinstance(value, bytes) else value


def _record(fields):
    """The record of a stream entry, whichever way the client decodes it."""
    payload = fields.get(b"record", fields.get("record"))
    return json.loads(payload) if payload is not None else None


class MemoryEventLog(EventLog):
    """The logs of one process, for a process that has no Redis."""

    def __init__(self):
        self._lock = threading.Lock()
        self._logs = defaultdict(lambda: deque(maxlen=MAX_ENTRIES))
        self._last = (0, 0)
        self._next_sweep = 0

    def _next_position(self, milliseconds):
        last_milliseconds, last_sequence = self._last
        # A clock set back must not hand out a position already passed.
        if milliseconds > last_milliseconds:
            self._last = (milliseconds, 0)
        else:
            self._last = (last_milliseconds, last_sequence + 1)
        return self._last

    def _drop_expired(self, milliseconds):
        """Forget the logs nobody added to for as long as one is kept, as
        Redis expires them: a process would otherwise hold the last events of
        everyone it ever told. ``_last`` stays, so positions keep growing."""
        if milliseconds < self._next_sweep:
            return
        self._next_sweep = milliseconds + _SWEEP_SECONDS * 1000
        oldest_kept = milliseconds - RETENTION_SECONDS * 1000
        for user_id in [
            user_id
            for user_id, log in self._logs.items()
            if not log or log[-1][0][0] < oldest_kept
        ]:
            del self._logs[user_id]

    def append(self, user_ids, record):
        # Kept as Redis keeps it: what JSON cannot carry fails here too, and a
        # reader never holds the object the writer goes on changing.
        payload = dump_compact(record)
        now = time.time()
        milliseconds = int(now * 1000)
        oldest_kept = parse_position(_oldest_kept(now))
        with self._lock:
            self._drop_expired(milliseconds)
            for user_id in user_ids:
                log = self._logs[user_id]
                while log and log[0][0] < oldest_kept:
                    log.popleft()
                log.append((self._next_position(milliseconds), payload))

    def read(self, user_id, after=None):
        floor = parse_position(after) if after is not None else (-1, -1)
        with self._lock:
            entries = [
                entry for entry in self._logs.get(user_id, ()) if entry[0] > floor
            ]
        return [
            (f"{position[0]}-{position[1]}", json.loads(payload))
            for position, payload in entries
        ]

    def head(self, user_id):
        with self._lock:
            log = self._logs.get(user_id)
            if not log:
                return START
            milliseconds, sequence = log[-1][0]
        return f"{milliseconds}-{sequence}"

    def clear(self):
        """Empty every log, keeping the positions growing: a test starts on
        nothing, and a position from the one before stays behind it."""
        with self._lock:
            self._logs.clear()


def redis_factory():
    """What returns the Redis client of the cache, None when it is not Redis."""
    try:
        from django_redis import get_redis_connection

        get_redis_connection("default")
    except Exception:
        return None
    return lambda: get_redis_connection("default")


_log = None
_log_lock = threading.Lock()


def get_event_log():
    """The log of this deployment: on Redis when the cache is, else in memory."""
    global _log
    if _log is None:
        with _log_lock:
            if _log is None:
                factory = redis_factory()
                _log = RedisEventLog(factory) if factory else MemoryEventLog()
    return _log
