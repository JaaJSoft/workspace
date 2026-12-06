"""Saying what happened in a project, to the pages that show it and to
whatever else reads the stream.

The services of this package are the only code that announces: each says what
it wrote, once, so a request, an assistant's tool and a task that all go
through one of them announce the same. A view never announces, and a service
calling another for part of its work leaves the announcing to it.
"""

from django.db import transaction

from workspace.core.events import emit

from ..queries import project_users


def project_readers(project):
    """Ids of the users who are told what happens in *project*."""
    return [user.pk for user in project_users(project)]


def announce(event_cls, project, *, actor=None, to=None, **about):
    """Announce that *event_cls* happened in *project*, by *actor*.

    *about* names what it happened to, by the fields of the event: ``uuid``
    for a row, ``task`` for the task a row belongs to, ``status`` for a
    column. *to* is for a caller that already read who is told.
    """
    emit(
        event_cls,
        {"uuid": None, "task": None, "status": None, **about, "project": project.pk},
        actor=actor,
        to=to,
        project=project,
    )


def announce_each(event_cls, project, uuids, *, actor=None, **about):
    """Announce *event_cls* of each row of *uuids*. Who is told is read once
    for them all, not once per row of a batch."""
    uuids = list(uuids)
    if not uuids:
        return

    def tell():
        told = project_readers(project)
        for uuid in uuids:
            announce(event_cls, project, actor=actor, to=told, uuid=uuid, **about)

    # Read once the write has committed, like the rest of an announcement:
    # failing to say it must not take the write back.
    transaction.on_commit(tell, robust=True)
