"""What wakes the SSE streams of a process: one hub, shared by all of them.

A notification names a user and a provider, nothing more: the stream it wakes
reads the news from the user's log (``core/event_log.py``).

With Redis it travels over Pub/Sub, since the process that announces is
rarely the one serving the user's stream. A stream stays open for up to half an
hour, and a Pub/Sub connection of its own for that long ties up one connection
per open tab, where the Redis client pool caps a process at a hundred: past
that, every cache read of the worker fails as well. The hub holds a single
pattern subscription to every user's channel instead, and wakes the streams of
the user each notification is for.

Every process therefore receives every user's notifications, and drops those
nobody it serves is waiting for. That is cheaper than subscribing and
unsubscribing per stream on a connection another thread is reading from.

Without Redis there is one process, and whoever announces wakes its streams
directly.
"""

import itertools
import json
import logging
import threading
import time
from collections import defaultdict

from workspace.common.compact_json import dump_compact
from workspace.common.logging import scrub

from .event_log import redis_factory
from .sse_registry import sse_registry

logger = logging.getLogger(__name__)

# A notification for a user is published on CHANNEL_PREFIX + their id.
CHANNEL_PREFIX = "sse:user:"

# Seconds before resubscribing after Redis dropped the connection.
_RECONNECT_DELAY = 5


class Subscription:
    """What one stream is waiting for: its user's provider notifications.

    Notifications for the same provider coalesce until the stream looks, which
    loses nothing: a provider reads its state from its own cursor, so one poll
    catches up on any number of notifications. The provider is dirty when any
    of them was (see ``notify_sse``).
    """

    def __init__(self, hub, user_id):
        self.user_id = user_id
        self._hub = hub
        self._lock = threading.Lock()
        self._pending = {}
        self._wakeup = threading.Event()

    def notify(self, *slugs, dirty=True):
        with self._lock:
            for slug in slugs:
                self._pending[slug] = self._pending.get(slug, False) or dirty
            self._wakeup.set()

    def wait(self, timeout):
        """``{slug: dirty}`` for the providers notified since the last call,
        waiting up to *timeout* seconds for the first one. Empty when none came."""
        self._wakeup.wait(timeout)
        with self._lock:
            self._wakeup.clear()
            notified, self._pending = self._pending, {}
        return notified

    def close(self):
        self._hub.unsubscribe(self)


class SSEHub:
    """Hands each notification to the streams of its user.

    ``redis_factory`` is what returns the Redis client notifications travel
    through, None for a process that keeps them to itself.
    """

    def __init__(self, redis_factory=None):
        self._redis_factory = redis_factory
        self._lock = threading.Lock()
        self._subscriptions = defaultdict(set)
        self._listener = None

    @property
    def transport(self):
        return "pubsub" if self._redis_factory else "memory"

    def publish(self, slug, user_ids, *, dirty=True):
        """Tell the streams of *user_ids*, wherever they are served, that
        provider *slug* has something for them.

        ``dirty`` is False when the news is all in the log and nothing is to
        be recounted (someone typing): the provider is polled as on a timer
        tick, and skips its database work.
        """
        if self._redis_factory is not None:
            try:
                payload = dump_compact({"provider": slug, "dirty": dirty})
                pipeline = self._redis_factory().pipeline(transaction=False)
                for user_id in user_ids:
                    pipeline.publish(f"{CHANNEL_PREFIX}{user_id}", payload)
                pipeline.execute()
                return
            except Exception:
                logger.warning(
                    "Redis publish failed for an SSE notification (provider=%s, "
                    "users=%s), waking the streams of this process only",
                    slug,
                    scrub(user_ids),
                    exc_info=True,
                )
        for user_id in user_ids:
            self.wake(user_id, slug, dirty=dirty)

    def wake(self, user_id, slug, *, dirty=True):
        """Wake the streams this process serves for *user_id*."""
        with self._lock:
            subscriptions = tuple(self._subscriptions.get(user_id, ()))
        for subscription in subscriptions:
            subscription.notify(slug, dirty=dirty)

    def subscribe(self, user_id):
        subscription = Subscription(self, user_id)
        with self._lock:
            self._subscriptions[user_id].add(subscription)
            if self._redis_factory is None:
                return subscription
            # Started with the first stream rather than with the process, and
            # restarted should it ever have stopped.
            if self._listener is None or not self._listener.is_alive():
                self._listener = threading.Thread(
                    target=self._listen, name="sse-hub", daemon=True
                )
                self._listener.start()
        return subscription

    def unsubscribe(self, subscription):
        with self._lock:
            subscriptions = self._subscriptions.get(subscription.user_id)
            if subscriptions is None:
                return
            subscriptions.discard(subscription)
            if not subscriptions:
                del self._subscriptions[subscription.user_id]

    def _listen(self):
        """Dispatch notifications until the subscription ends cleanly.

        A lost connection is not an end: the subscription is set up again, and
        the streams catch up once Redis confirms it.
        """
        while True:
            try:
                pubsub = self._redis_factory().pubsub()
                try:
                    pubsub.psubscribe(f"{CHANNEL_PREFIX}*")
                    for message in pubsub.listen():
                        if message["type"] == "psubscribe":
                            self._resync()
                        elif message["type"] == "pmessage":
                            self._dispatch(message)
                finally:
                    pubsub.close()
                return
            except Exception:
                logger.warning(
                    "SSE hub lost its Redis subscription, retrying in %ss",
                    _RECONNECT_DELAY,
                    exc_info=True,
                )
                time.sleep(_RECONNECT_DELAY)

    def _resync(self):
        """Wake every open stream for every provider.

        Run when Redis confirms the subscription: it drops whatever is published
        while nobody listens, which happens before the first confirmation and
        after a lost connection. Each provider then catches up from its own
        cursor, as on any notification.
        """
        slugs = tuple(sse_registry.get_all())
        with self._lock:
            subscriptions = tuple(
                itertools.chain.from_iterable(self._subscriptions.values())
            )
        for subscription in subscriptions:
            subscription.notify(*slugs)

    def _dispatch(self, message):
        channel = message.get("channel")
        try:
            if isinstance(channel, bytes):
                channel = channel.decode()
            user_id = int(channel.removeprefix(CHANNEL_PREFIX))
            payload = json.loads(message["data"])
            slug = payload["provider"]
            dirty = payload.get("dirty") is not False
        except Exception:
            logger.warning("Dropped a malformed SSE notification on %s", scrub(channel))
            return
        self.wake(user_id, slug, dirty=dirty)


_hub = None
_hub_lock = threading.Lock()


def get_hub():
    """The process's hub: over Redis when the cache is, else on its own."""
    global _hub
    if _hub is None:
        with _hub_lock:
            if _hub is None:
                _hub = SSEHub(redis_factory())
    return _hub
