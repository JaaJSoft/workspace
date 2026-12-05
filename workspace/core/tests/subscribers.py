"""Test helpers for the server code that subscribes to events."""

from contextlib import contextmanager
from dataclasses import dataclass
from unittest.mock import patch

from workspace.core.events import envelope, run_subscriber
from workspace.core.tasks import run_event_subscriber


def about(event_cls, uuid, **data):
    """An event of *event_cls* about *uuid*, as a subscriber is handed it."""
    return envelope(event_cls, {"uuid": str(uuid), **data})


def by_subscriber(task, args):
    """The subscriber a task runs, else the task's own name: the ``label`` that
    has ``queued_tasks`` tell the subscribers apart."""
    return args[0] if task.name == run_event_subscriber.name else task.name


@dataclass
class Held:
    name: str
    event: dict
    # What the task was queued with: ``priority``, and ``countdown`` if any.
    options: dict

    def run(self):
        run_subscriber(self.name, self.event)


@contextmanager
def held_subscribers():
    """Yield the subscribers a block queues, as ``Held``, without running one."""
    held = []

    def hold(args, **options):
        held.append(Held(args[0], args[1], options))

    with patch.object(run_event_subscriber, "apply_async", side_effect=hold):
        yield held
