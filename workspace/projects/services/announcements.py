"""Saying what happened in a project, to the pages that show it and to
whatever else reads the stream."""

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
