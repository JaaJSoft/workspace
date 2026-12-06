from django.db.models import Count, F, Q

from ..events import EpicCreated, EpicDeleted, EpicUpdated
from ..models import Epic, TaskStatus
from .announcements import announce
from .rows import write_columns


def create_epic(project, *, actor=None, **fields):
    epic = Epic.objects.create(project=project, **fields)
    announce(EpicCreated, project, actor=actor, uuid=epic.pk)
    return epic


def update_epic(epic, changes, *, actor=None):
    changes = dict(changes)
    # A property over closed_at: the column it writes is that one.
    also = []
    if "is_closed" in changes:
        epic.is_closed = changes.pop("is_closed")
        also.append("closed_at")
    write_columns(epic, changes, also=also)
    announce(EpicUpdated, epic.project, actor=actor, uuid=epic.pk)
    return epic


def delete_epic(epic, *, actor=None):
    # Its identifier is taken off the instance by the deletion.
    uuid = epic.pk
    epic.delete()
    announce(EpicDeleted, epic.project, actor=actor, uuid=uuid)


def epics_with_progress(project):
    """The project's epics annotated with their done/total task counts,
    dated epics first by target date, then the undated ones by name.

    One reverse-FK join serves both counts; no distinct needed since no
    other multi-valued relation is joined here. Shared by the API, the
    overview and the timeline so the rollup has one definition.
    """
    return project.epics.annotate(
        task_count=Count("tasks"),
        done_task_count=Count(
            "tasks", filter=Q(tasks__status__category=TaskStatus.Category.DONE)
        ),
    ).order_by(F("target_date").asc(nulls_last=True), "name")
