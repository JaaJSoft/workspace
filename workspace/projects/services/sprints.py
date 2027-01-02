from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from ..events import (
    SprintCompleted,
    SprintCreated,
    SprintDeleted,
    SprintStarted,
    SprintUpdated,
    TaskUpdated,
)
from ..models import Sprint, Task, TaskEvent, TaskStatus
from .announcements import announce, announce_each
from .events import task_event
from .members import ProjectRuleError
from .rows import write_columns
from .tasks import follow_up_moves, lock_column, move_tasks, next_position


class SprintStateError(ProjectRuleError):
    """The sprint is not in the state the transition requires."""


class ActiveSprintError(ProjectRuleError):
    """A project runs at most one active sprint at a time."""


class SprintTargetError(ProjectRuleError):
    """The sprint receiving tasks is missing or invalid."""


def _locked_sprint(project, sprint):
    """*sprint* as stored now, or None once it is gone.

    Takes the lock start_sprint and complete_sprint take - every sprint row
    of the project - so a decision made on the returned state holds until
    the transaction ends. Must be called inside one.
    """
    sprints = list(project.sprints.select_for_update())
    return next((s for s in sprints if s.pk == sprint.pk), None)


def _stored(sprints, sprint):
    """*sprint* among the locked *sprints*, as stored now."""
    current = next((s for s in sprints if s.pk == sprint.pk), None)
    if current is None:
        raise Sprint.DoesNotExist
    return current


def close_sprint(sprint):
    """Write the running *sprint* as closed today, its dates kept in order.

    ``end_date`` defaults to today when unset, and a start still ahead comes
    back to today: the sprint ran, so it has begun.
    """
    today = timezone.localdate()
    sprint.state = Sprint.State.CLOSED
    sprint.closed_at = timezone.now()
    if sprint.end_date is None:
        sprint.end_date = today
    if sprint.start_date is not None:
        sprint.start_date = min(sprint.start_date, today)
    sprint.save(update_fields=["state", "start_date", "end_date", "closed_at"])


def create_sprint(project, *, actor=None, **fields):
    sprint = Sprint.objects.create(project=project, **fields)
    announce(SprintCreated, project, actor=actor, uuid=sprint.pk)
    return sprint


@transaction.atomic
def update_sprint(sprint, changes, *, actor=None):
    """Write *changes* on *sprint*; a new name reaches the history rows that
    quote it, in the same transaction: a rename left without them would look
    done to a retry, which compares the names to know what to do."""
    old_name = sprint.name
    write_columns(sprint, changes)
    if sprint.name != old_name:
        propagate_sprint_rename(sprint)
    announce(SprintUpdated, sprint.project, actor=actor, uuid=sprint.pk)
    return sprint


def start_sprint(sprint, *, actor=None):
    """Activate a planned sprint and bring its tasks onto the board.

    Guards: only a planned sprint can start, and only while no other sprint
    of the project is active. ``start_date`` defaults to today when unset,
    and comes back to today when the sprint starts ahead of its plan.
    Sprint tasks still sitting in a backlog column move to the project's
    first active column (the scrum board excludes backlog columns, so they
    would otherwise stay invisible for the whole sprint). Raises
    ``Sprint.DoesNotExist`` when it was deleted meanwhile.
    """
    project = sprint.project
    with transaction.atomic():
        # Locking every sprint row serializes two concurrent starts, the
        # same way delete_status locks all columns.
        sprints = list(project.sprints.select_for_update())
        current = _stored(sprints, sprint)
        if current.state != Sprint.State.PLANNED:
            raise SprintStateError(_("Only a planned sprint can be started."))
        if any(s.state == Sprint.State.ACTIVE for s in sprints):
            raise ActiveSprintError(_("Another sprint is already active."))
        current.state = Sprint.State.ACTIVE
        # Without a planned start, an end already behind is the latest day it
        # can have begun.
        planned = current.start_date or current.end_date
        today = timezone.localdate()
        current.start_date = min(planned, today) if planned is not None else today
        current.save(update_fields=["state", "start_date"])
        target = (
            project.statuses.filter(category=TaskStatus.Category.ACTIVE)
            .order_by("position", "created_at")
            .first()
        )
        pending = list(
            current.tasks.filter(
                status__category=TaskStatus.Category.BACKLOG
            ).values_list("uuid", flat=True)
        )
        if target is not None and pending:
            move_tasks(project, target, pending, actor=actor)
        announce(SprintStarted, project, actor=actor, uuid=current.pk)
    return current


def complete_sprint(sprint, *, move_to=None, actor=None):
    """Close the active sprint, relocating its unfinished tasks.

    ``move_to=None`` returns them to the backlog: the sprint is cleared and
    any task not already in a backlog column moves to the project's first
    backlog column. ``move_to`` set to another non-closed sprint of the
    project carries them over with their board status untouched, so an
    in-progress task resumes where it stopped once that sprint starts.
    Done-column tasks keep the closed sprint - that history is what future
    velocity reports read. Raises ``Sprint.DoesNotExist`` when it was
    deleted meanwhile.
    """
    project = sprint.project
    with transaction.atomic():
        sprints = list(project.sprints.select_for_update())
        current = _stored(sprints, sprint)
        if current.state != Sprint.State.ACTIVE:
            raise SprintStateError(_("Only the active sprint can be completed."))
        if move_to is not None:
            target = next((s for s in sprints if s.pk == move_to.pk), None)
            if (
                target is None
                or target.pk == current.pk
                or target.state == Sprint.State.CLOSED
            ):
                raise SprintTargetError(
                    _("Target sprint must be another open sprint of this project.")
                )
            move_to = target
        backlog_status = None
        if move_to is None:
            backlog_status = (
                project.statuses.filter(category=TaskStatus.Category.BACKLOG)
                .order_by("position", "created_at")
                .first()
            )
            if backlog_status is not None:
                lock_column(backlog_status)
        unfinished = sorted(
            # of=("self",): the status is joined, and the row lock must not
            # spread to the joined rows.
            project.tasks.select_for_update(of=("self",))
            .select_related("status")
            .filter(sprint=current)
            .exclude(status__category=TaskStatus.Category.DONE),
            key=lambda t: (t.position, t.created_at),
        )
        now = timezone.now()
        moved = []
        if unfinished:
            fields = ["sprint", "updated_at"]
            for task in unfinished:
                task.sprint = move_to
                # bulk_update bypasses save(), so auto_now would leave
                # updated_at stale; stamp it by hand.
                task.updated_at = now
            if backlog_status is not None:
                to_backlog = [
                    task
                    for task in unfinished
                    if task.status.category != TaskStatus.Category.BACKLOG
                ]
                tail = next_position(project, backlog_status)
                for position, task in enumerate(to_backlog, start=tail):
                    moved.append((task, task.status))
                    task.status = backlog_status
                    task.position = position
                fields += ["status", "position"]
            Task.objects.bulk_update(unfinished, fields)
            TaskEvent.objects.bulk_create(
                [
                    task_event(
                        task,
                        type=TaskEvent.Type.MOVED,
                        actor=actor,
                        from_status=old_status,
                        to_status=backlog_status,
                    )
                    for task, old_status in moved
                ]
                + [
                    task_event(
                        task,
                        type=TaskEvent.Type.SPRINT,
                        actor=actor,
                        from_value=current.name,
                        to_value=move_to.name if move_to is not None else "",
                        from_ref=current.pk,
                        to_ref=move_to.pk if move_to is not None else None,
                    )
                    for task in unfinished
                ]
            )
        close_sprint(current)
        # The tasks it leaves behind changed sprint, some of them column.
        announce_each(
            TaskUpdated, project, [task.pk for task in unfinished], actor=actor
        )
        announce(SprintCompleted, project, actor=actor, uuid=current.pk)
    if moved:
        follow_up_moves(moved, backlog_status, actor)
    return current


def assign_tasks_to_sprint(project, sprint, task_uuids, *, actor=None):
    """Assign the listed tasks to *sprint*; None returns them to the pool.

    Backlog planning: tasks already on the target sprint and unknown UUIDs
    are skipped. Assigning into a planned sprint never touches the board
    status; assigning into the *running* sprint also moves backlog-column
    tasks to the first active column, mirroring start_sprint - a task of
    the running sprint left in a backlog column would be invisible on the
    sprint board. One SPRINT event per changed task with the sprint
    *names* snapshotted - sprints are renamable and deletable, a FK would
    rewrite history. Returns the changed tasks.
    """
    target_id = sprint.pk if sprint is not None else None
    with transaction.atomic():
        if sprint is not None:
            sprint = _locked_sprint(project, sprint)
            if sprint is None:
                raise SprintTargetError(_("Unknown sprint for this project."))
            if sprint.state == Sprint.State.CLOSED:
                raise SprintTargetError(
                    _("Tasks cannot be assigned to a closed sprint.")
                )
        board_status = None
        if sprint is not None and sprint.state == Sprint.State.ACTIVE:
            board_status = (
                project.statuses.filter(category=TaskStatus.Category.ACTIVE)
                .order_by("position", "created_at")
                .first()
            )
            if board_status is not None:
                lock_column(board_status)
        tasks = list(
            # of=("self",): select_related joins sprint and status rows,
            # and the row lock must not spread to them.
            project.tasks.select_for_update(of=("self",))
            .select_related("sprint", "status")
            .filter(uuid__in=task_uuids)
        )
        now = timezone.now()
        changed = []
        for task in tasks:
            if task.sprint_id == target_id:
                continue
            changed.append((task, task.sprint))
            task.sprint = sprint
            # bulk_update bypasses save(), so auto_now would leave
            # updated_at stale; stamp it by hand.
            task.updated_at = now
        if changed:
            Task.objects.bulk_update(
                [task for task, _ in changed], ["sprint", "updated_at"]
            )
        TaskEvent.objects.bulk_create(
            task_event(
                task,
                type=TaskEvent.Type.SPRINT,
                actor=actor,
                from_value=old_sprint.name if old_sprint is not None else "",
                to_value=sprint.name if sprint is not None else "",
                from_ref=old_sprint.pk if old_sprint is not None else None,
                to_ref=sprint.pk if sprint is not None else None,
            )
            for task, old_sprint in changed
        )
        to_board = []
        if board_status is not None:
            # Every listed task is on the running sprint by now (changed or
            # already there); pull the ones still in a backlog column onto
            # the board.
            to_board = [
                task.uuid
                for task in tasks
                if task.status.category == TaskStatus.Category.BACKLOG
            ]
            if to_board:
                move_tasks(project, board_status, to_board, actor=actor)
        # The move said it of the tasks it took to the board.
        announce_each(
            TaskUpdated,
            project,
            [task.pk for task, _ in changed if task.pk not in to_board],
            actor=actor,
        )
    return [task for task, _ in changed]


def delete_sprint(sprint, *, actor=None):
    """Delete a planned or closed sprint; its tasks return to the pool.

    The running sprint is completed, never deleted: its tasks are on the
    board and would vanish from it. A sprint already gone is left alone.
    """
    with transaction.atomic():
        current = _locked_sprint(sprint.project, sprint)
        if current is None:
            return
        if current.state == Sprint.State.ACTIVE:
            raise SprintStateError(
                _("The active sprint must be completed, not deleted.")
            )
        # Its identifier is taken off the instance by the deletion.
        uuid = current.pk
        current.delete()
        announce(SprintDeleted, sprint.project, actor=actor, uuid=uuid)


def propagate_sprint_rename(sprint):
    """Rewrite the name snapshots of the SPRINT events that refer to *sprint*
    to its current name.

    Events snapshot the sprint *name* so the activity feed still reads once
    the sprint is gone, and its *identity* so the reports never mistake a
    renamed or reused name for another sprint. After a rename the feed
    should name the sprint the board shows; the identity is what targets
    the rewrite, so a deleted sprint that once bore the name is left alone.
    """
    events = sprint.project.task_events.filter(type=TaskEvent.Type.SPRINT)
    events.filter(from_ref=sprint.pk).update(from_value=sprint.name)
    events.filter(to_ref=sprint.pk).update(to_value=sprint.name)
