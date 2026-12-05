"""Start-up validation: how this instance runs its background tasks, and
what its event subscribers listen to."""

from django.conf import settings
from django.core.checks import Error
from django.core.exceptions import ImproperlyConfigured


def in_memory_broker_error():
    """The error to report when no task sent from here can ever run, else None.

    The ``memory://`` broker lives inside one process: what the web server or
    the scheduler puts in it never reaches the worker, which polls a queue of
    its own. Only eager mode (``DEBUG``) makes it work, by running each task
    inline in the process that sends it.
    """
    if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        return None
    if not settings.CELERY_BROKER_URL.startswith("memory://"):
        return None
    return Error(
        "Background tasks use the in-memory broker with DEBUG off: every task "
        "is dropped, since the web server, the worker and the scheduler each "
        "have a queue of their own.",
        hint="Set REDIS_URL to a Redis server all of them reach.",
        id="core.E001",
    )


def check_task_broker(app_configs, **kwargs):
    error = in_memory_broker_error()
    return [error] if error else []


def refuse_in_memory_broker():
    """Stop a process from starting when the tasks it sends would be dropped.

    Neither gunicorn nor a Celery worker or beat acts on the system checks, so
    each of them asks this before it starts serving.
    """
    error = in_memory_broker_error()
    if error:
        raise ImproperlyConfigured(f"{error.msg} {error.hint} ({error.id})")


def unheard_patterns():
    """``(subscriber, pattern)`` for each pattern no event can ever match.

    A type is a plain string on both sides: a subscriber to a type nothing
    declares, or to one that is only ever ephemeral, raises no error and is
    just never run.
    """
    # Imported here: wsgi.py loads this module before the apps are.
    from workspace.core.events import event_registry, matches, subscriber_registry

    reaching = [
        event_cls.type for event_cls in event_registry.all() if not event_cls.ephemeral
    ]
    return [
        (subscriber, pattern)
        for subscriber in subscriber_registry.all()
        for pattern in subscriber.patterns
        if not any(matches(pattern, event_type) for event_type in reaching)
    ]


def check_event_subscribers(app_configs, **kwargs):
    return [
        Error(
            f"{subscriber.name} subscribes to '{pattern}', which is the type "
            "of no event a subscriber is sent.",
            hint="Name a type declared in a module's events.py that is not ephemeral.",
            id="core.E002",
        )
        for subscriber, pattern in unheard_patterns()
    ]
