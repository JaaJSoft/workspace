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
"""

import inspect
import logging
import threading

import orjson
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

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
    return orjson.loads(orjson.dumps(serializer.data))


def emit(event_cls, instance, *, actor=None, to=None, **context):
    """Announce that *event_cls* happened to *instance*, by *actor*.

    Sent once the transaction commits, so whoever is told reads the change
    already there. The data and the recipients are worked out then too.

    *to* names the recipients - a user, an id, or several - for an event
    meant for someone in particular (a WebRTC signal for one peer). Without
    it the type says who is told.
    """
    # A failed announcement must not turn a write that committed into an error.
    transaction.on_commit(
        lambda: _deliver(event_cls, instance, actor, to, context), robust=True
    )


def _user_ids(to):
    if isinstance(to, int) or hasattr(to, "pk"):
        to = [to]
    return {getattr(user, "pk", user) for user in to}


def _deliver(event_cls, instance, actor, to, context):
    context = {**context, "actor": actor}
    if to is None:
        recipients = set(event_cls.recipients(instance, context))
    else:
        recipients = _user_ids(to)
    if event_cls.skip_actor and actor is not None:
        recipients.discard(actor.pk)
    if not recipients:
        return

    event = envelope(event_cls, describe(event_cls, instance, **context), actor=actor)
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
