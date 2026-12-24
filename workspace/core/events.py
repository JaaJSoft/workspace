"""What the app announces: one class per event type, and ``emit()``.

A module declares its events in ``<module>/events.py``, one serializer per
type, and registers them from its ``AppConfig.ready()``::

    class LockReleased(Event):
        type = "files.lock.released"

        file = serializers.UUIDField(source="uuid")

        @staticmethod
        def recipients(file, context):
            return users_reaching(file)

    event_registry.register_module(events)

The code that makes a change says what happened and to what; the class builds
the data and names who is told::

    emit(LockReleased, file_obj, actor=request.user)

An event goes out once its transaction commits, in the envelope every event of
the stream shares (the attribute names of CloudEvents)::

    {"specversion": "1.0", "id": "...", "type": "files.lock.released",
     "source": "/files", "subject": null, "time": "...Z",
     "actor": {...}, "data": {"file": "..."}}

``subject`` is the resource the event speaks of, always ``data.uuid``.
``actor`` is who did it, None when the server did it by itself.

A value the stream recounts instead of being told (an unread count) is built
with :func:`envelope` by the provider that sends it: same shape, no actor.

The stream is one reader of an event. Server code reads it too, by subscribing
to its type::

    @on_event("files.lock.released")
    def tell_whoever_waited(event):
        ...
"""

import inspect
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from workspace.common.compact_json import dump_compact
from workspace.common.logging import scrub
from workspace.common.task_priority import NORMAL_PRIORITY
from workspace.common.uuids import uuid_v7_or_v4
from workspace.users.serializers import UserSummarySerializer

from .sse_registry import push_event

logger = logging.getLogger(__name__)

SPEC_VERSION = "1.0"


class Event(serializers.Serializer):
    """One type of event: its ``data``, and who is told.

    The fields describe ``data``, read from the object handed to ``emit()``;
    what else the call passed is in ``self.context``.
    """

    # ``<module>.<resource>.<verb>``.
    type: str
    # Slug of the stream provider that carries it; the module's by default.
    stream: str | None = None
    # A signal nobody keeps (typing, WebRTC): it wakes the stream without
    # marking it dirty, and no server subscriber or webhook ever gets it.
    ephemeral = False
    # Seconds the event stays worth telling: a stream that resumes later (a
    # phone waking up) is not told someone was typing. None for as long as
    # the stream keeps events.
    lifetime: int | None = None
    # The actor is told like everyone else, so their other pages follow. True
    # where the echo would undo what their page just did.
    skip_actor = False
    # Field of ``data`` naming what the event is the latest news of: a newer
    # event with the same value replaces the queued ones.
    supersedes: str | None = None

    @staticmethod
    def recipients(instance, context):
        """Ids of the users who are told, when ``emit()`` names nobody."""
        raise NotImplementedError

    @classmethod
    def module(cls):
        return cls.type.split(".", 1)[0]

    @classmethod
    def stream_slug(cls):
        return cls.stream or cls.module()


class ActorField(serializers.Field):
    """The user behind the event, for a type whose data names them.

    Read from the ``actor`` handed to ``emit()``; null when there is none.
    """

    def __init__(self, **kwargs):
        super().__init__(source="*", read_only=True, **kwargs)

    def to_representation(self, instance):
        return user_summary(self.context.get("actor"))


def user_summary(user):
    """*user* as an event shows one, None for no user."""
    return dict(UserSummarySerializer(user).data) if user is not None else None


class EventRegistry:
    """Every event type of the app, by its ``type``."""

    def __init__(self):
        self._events: dict[str, type[Event]] = {}
        self._lock = threading.Lock()

    def register(self, *event_classes):
        with self._lock:
            for event_cls in event_classes:
                known = self._events.get(event_cls.type)
                if known is not None and known is not event_cls:
                    raise ValueError(f"Event '{event_cls.type}' is declared twice")
                self._events[event_cls.type] = event_cls

    def register_module(self, module):
        """Register every event class *module* defines."""
        self.register(
            *(
                value
                for value in vars(module).values()
                if inspect.isclass(value)
                and issubclass(value, Event)
                and value.__module__ == module.__name__
                and "type" in vars(value)
            )
        )

    def get(self, event_type):
        return self._events.get(event_type)

    def types(self):
        """The ``type`` of every event the app declares."""
        return list(self._events)

    def all(self):
        return list(self._events.values())

    def types_of(self, stream):
        """The types the provider registered as *stream* carries."""
        return frozenset(
            event_cls.type
            for event_cls in self._events.values()
            if event_cls.stream_slug() == stream
        )


event_registry = EventRegistry()


def matches(pattern, event_type):
    """Whether *event_type* is *pattern*, or under it when it ends in ``.*``:
    ``chat.*`` is every type of the chat, ``chat.message.*`` every type about
    a message."""
    if pattern.endswith(".*"):
        return event_type.startswith(pattern[:-1])
    return event_type == pattern


@dataclass(frozen=True)
class Subscriber:
    # What a queued task finds its function by: it outlives the process.
    name: str
    patterns: tuple[str, ...]
    handler: Callable
    priority: int

    def hears(self, event_type):
        return any(matches(pattern, event_type) for pattern in self.patterns)


class SubscriberRegistry:
    """The server code that reads events, by the name of its function."""

    def __init__(self):
        self._subscribers: dict[str, Subscriber] = {}
        self._lock = threading.Lock()

    def register(self, subscriber):
        with self._lock:
            known = self._subscribers.get(subscriber.name)
            if known is not None and known.handler is not subscriber.handler:
                raise ValueError(f"Subscriber '{subscriber.name}' is declared twice")
            self._subscribers[subscriber.name] = subscriber

    def get(self, name):
        return self._subscribers.get(name)

    def all(self):
        return list(self._subscribers.values())

    def hearing(self, event_type):
        return [
            subscriber
            for subscriber in self._subscribers.values()
            if subscriber.hears(event_type)
        ]


subscriber_registry = SubscriberRegistry()


def subscriber_name(handler):
    """What the subscriber *handler* is registered and queued under."""
    return f"{handler.__module__}.{handler.__qualname__}"


def on_event(*patterns, priority=NORMAL_PRIORITY):
    """Run the decorated function for every event of the types *patterns*
    name, whole or by prefix (``chat.message.created``, ``chat.*``).

    It is called as ``handler(event)``, with the event as the stream sends it,
    in a task of its own at *priority*, once the event's transaction has
    committed. It does its work there: it is already off the request, and a
    task that only queued another would double what a busy day sends. Best
    effort: a function that raises is logged and not run again, and an event
    whose task never got queued is lost. Never for what must happen with the
    change: that belongs to the service making it.

    An ephemeral event (someone typing) reaches no subscriber.
    """

    def decorator(handler):
        subscriber_registry.register(
            Subscriber(
                name=subscriber_name(handler),
                patterns=patterns,
                handler=handler,
                priority=priority,
            )
        )
        return handler

    return decorator


def run_subscriber(name, event):
    """Hand *event* to the subscriber called *name*."""
    subscriber = subscriber_registry.get(name)
    if subscriber is None:
        # Queued by a version of the app that still had it.
        logger.warning("No event subscriber is called %s", scrub(name))
        return
    try:
        subscriber.handler(event)
    except Exception:
        logger.exception(
            "Event subscriber %s failed on %s (%s)",
            subscriber.name,
            scrub(event.get("type")),
            scrub(event.get("id")),
        )


def _queue_subscribers(subscribers, event, priority, delay):
    if not subscribers:
        return
    from .tasks import run_event_subscriber

    for subscriber in subscribers:
        options = {"priority": subscriber.priority}
        if priority is not None:
            # The larger number is the less urgent level.
            options["priority"] = max(subscriber.priority, priority)
        if delay:
            options["countdown"] = delay
        try:
            run_event_subscriber.apply_async((subscriber.name, event), **options)
        except Exception:
            logger.exception(
                "Failed to queue event subscriber %s for %s",
                subscriber.name,
                event["type"],
            )


def envelope(event_cls, data, *, actor=None):
    """*data* as an event of type *event_cls*, made now."""
    return {
        "specversion": SPEC_VERSION,
        "id": str(uuid_v7_or_v4()),
        "type": event_cls.type,
        "source": f"/{event_cls.module()}",
        "subject": data.get("uuid") if isinstance(data, dict) else None,
        "time": timezone.now().isoformat().replace("+00:00", "Z"),
        "actor": user_summary(actor),
        "data": data,
    }


def describe(event_cls, instance, *, actor=None, **context):
    """The ``data`` of an *event_cls* about *instance*, as plain JSON values."""
    serializer = event_cls(instance, context={**context, "actor": actor})
    # Through JSON: what a serializer returns keeps a reference to it, which
    # the cache would pickle along, and a value JSON cannot carry fails here
    # rather than in the stream.
    return json.loads(dump_compact(serializer.data))


def emit(
    event_cls, instance, *, actor=None, to=None, priority=None, delay=None, **context
):
    """Announce that *event_cls* happened to *instance*, by *actor*.

    Sent once the transaction commits, so whoever is told reads the change
    already there. The data and the recipients are worked out then too.

    *to* names the recipients - a user, an id, or several - for an event
    meant for someone in particular (a WebRTC signal for one peer). Without
    it the type says who is told. An empty one tells no stream, and the
    subscribers still hear of it.

    *priority* and *delay* are about the subscribers alone, and no part of
    the event. *priority* is for an event of something nobody waits on (a
    bulk job): its subscribers run no sooner than that level, whatever
    their own. *delay* holds them back that many seconds, for a change that
    repeats (an editor saving while someone types): each then looks whether
    its event is still the latest news before it works.
    """
    # A failed announcement must not turn a write that committed into an error.
    transaction.on_commit(
        lambda: _deliver(event_cls, instance, actor, to, context, priority, delay),
        robust=True,
    )


def _user_ids(to):
    if isinstance(to, int) or hasattr(to, "pk"):
        to = [to]
    return {getattr(user, "pk", user) for user in to}


def _deliver(event_cls, instance, actor, to, context, priority=None, delay=None):
    context = {**context, "actor": actor}
    if to is None:
        recipients = set(event_cls.recipients(instance, context))
    else:
        recipients = _user_ids(to)
    if event_cls.skip_actor and actor is not None:
        recipients.discard(actor.pk)
    subscribers = (
        [] if event_cls.ephemeral else subscriber_registry.hearing(event_cls.type)
    )
    if not recipients and not subscribers:
        return

    event = envelope(event_cls, describe(event_cls, instance, **context), actor=actor)
    try:
        if recipients:
            _tell(event_cls, recipients, event)
    finally:
        # A stream that could not be told costs the subscribers nothing.
        _queue_subscribers(subscribers, event, priority, delay)


def _tell(event_cls, recipients, event):
    supersedes = None
    if event_cls.supersedes:
        supersedes = (event_cls.supersedes, event["data"][event_cls.supersedes])
    push_event(
        event_cls.stream_slug(),
        recipients,
        event,
        supersedes=supersedes,
        dirty=not event_cls.ephemeral,
        lifetime=event_cls.lifetime,
    )
