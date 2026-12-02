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

import re
import threading
import time
from abc import ABC, abstractmethod
from collections import defaultdict, deque

import orjson

# How long an event stays readable. A page that comes back later than that
# re-syncs by itself (``sse:reconnect``).
RETENTION_SECONDS = 300
# The most a log holds, and so the most one read replays.
MAX_ENTRIES = 500

# Before the first entry of any log.
START = "0-0"

_POSITION = re.compile(r"\d{1,19}-\d{1,19}")


def parse_position(raw):
    """*raw* as ``(milliseconds, sequence)``, None when it is no position."""
    if not isinstance(raw, str) or not _POSITION.fullmatch(raw):
        return None
    milliseconds, sequence = raw.split("-")
    return int(milliseconds), int(sequence)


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
        payload = orjson.dumps(record)
        pipeline = self._redis_factory().pipeline(transaction=False)
        for user_id in user_ids:
            key = self._key(user_id)
            pipeline.xadd(key, {"record": payload}, maxlen=MAX_ENTRIES)
            pipeline.expire(key, RETENTION_SECONDS)
        pipeline.execute()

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
    return orjson.loads(payload) if payload is not None else None


class MemoryEventLog(EventLog):
    """The logs of one process, for a process that has no Redis."""

    def __init__(self):
        self._lock = threading.Lock()
        self._logs = defaultdict(lambda: deque(maxlen=MAX_ENTRIES))
        self._last = (0, 0)

    def _next_position(self):
        milliseconds = int(time.time() * 1000)
        last_milliseconds, last_sequence = self._last
        # A clock set back must not hand out a position already passed.
        if milliseconds > last_milliseconds:
            self._last = (milliseconds, 0)
        else:
            self._last = (last_milliseconds, last_sequence + 1)
        return self._last

    def append(self, user_ids, record):
        # Kept as Redis keeps it: what JSON cannot carry fails here too, and a
        # reader never holds the object the writer goes on changing.
        payload = orjson.dumps(record)
        with self._lock:
            for user_id in user_ids:
                self._logs[user_id].append((self._next_position(), payload))

    def read(self, user_id, after=None):
        floor = parse_position(after) if after is not None else (-1, -1)
        with self._lock:
            entries = [
                entry for entry in self._logs.get(user_id, ()) if entry[0] > floor
            ]
        return [
            (f"{position[0]}-{position[1]}", orjson.loads(payload))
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
