"""Record the Celery tasks a block of code sends, with the priority of each."""

from contextlib import contextmanager
from unittest.mock import patch

from celery.app.task import Task


@contextmanager
def queued_tasks(run=(), label=None):
    """Yield the list of ``(task name, priority)`` sent inside the block.

    Nothing reaches a broker. The priority is the one Celery publishes: the
    call's ``priority=``, else the task's declared one. A task named in *run*
    also runs in place, so what it sends in turn is recorded as well.

    *label* names a task from ``(task, args)`` where its own name says too
    little: one task that runs whatever function its first argument names.
    """
    sent = []

    def apply_async(task, args=None, kwargs=None, **options):
        name = label(task, args) if label else task.name
        sent.append((name, options.get("priority", task.priority)))
        if name in run:
            task.run(*(args or ()), **(kwargs or {}))

    with patch.object(Task, "apply_async", autospec=True, side_effect=apply_async):
        yield sent
