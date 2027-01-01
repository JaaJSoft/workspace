from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone
from django.utils.translation import gettext

from workspace.common.datetimes import earliest_local_date
from workspace.notifications.services.notifications import settle_sources

from ..events import TaskCreated, TaskDeleted, TaskReordered, TaskUpdated
from ..models import Project, Sprint, Task, TaskEvent, TaskStatus
from .announcements import announce, announce_each
from .assignments import notify_assigned
from .estimates import format_estimate
from .events import move_event_type, record_task_event, task_event
from .links import announce_links_going_with
from .members import ProjectRuleError
from .references import allocate_task_number
from .rows import write_columns
from .watchers import auto_watch, notify_status_changed


class ColumnGoneError(ProjectRuleError):
    """The column tasks were sent to was deleted by another writer.

    A view whose request named the column answers it like an unknown one
    (``gone_column_refused``).
    """


def due_move_settles(due_date):
    """Whether moving a deadline to *due_date* makes its reminder moot.

    True once the new date is in the future for at least one recipient,
    judged at the latest timezone rather than the editor's: the settle
    clears every recipient's reminder, and the hourly cron re-sends it to
    whoever the new date is still due or overdue for (its reminder rows
    are keyed on the old date).
    """
    return due_date is None or due_date > earliest_local_date()


def settle_task_notifications(tasks):
    """Settle the due reminders of resolved tasks for every recipient.

    Called when tasks complete (or their due date moves back): the reminder
    is moot, whoever it was for. Capped at "normal" so high/urgent rows
    (comment mentions) stay unread - resolving a task does not prove its
    mentions were seen.
    """
    settle_sources(tasks, max_priority="normal")


def settle_moved_due_dates(tasks):
    """Settle the reminders a due-date move made moot, among *tasks*.

    *tasks* carry their new due date. Every writer of a due date calls it,
    or a pushed-back deadline keeps nagging until the next cron pass.
    """
    settled = [task for task in tasks if due_move_settles(task.due_date)]
    if settled:
        settle_task_notifications(settled)


def _default_sprint(project, status):
    """Sprint a task entering *status* without one should default to.

    The scrum board only shows the selected sprint's tasks, so a task
    landing on a board column with no sprint would be invisible there; it
    joins the running sprint instead. Backlog columns and non-scrum
    projects never auto-assign.
    """
    if (
        project.type != Project.Type.SCRUM
        or status.category == TaskStatus.Category.BACKLOG
    ):
        return None
    return project.sprints.filter(state=Sprint.State.ACTIVE).first()


def _board_sprint_join(project, status):
    """The running sprint a task entering *status* joins, and what it leaves.

    Returns ``(sprint, leavable)``: *sprint* is ``_default_sprint``'s answer
    and *leavable* maps to its row each sprint id a task gives up for it -
    no sprint (None) and every planned sprint. The board only shows the
    running sprint, so a task planned for a later one and sent to the board
    would be on neither the board nor the backlog. A closed sprint is never
    left: a task moving between done columns keeps its history.
    """
    sprint = _default_sprint(project, status)
    if sprint is None:
        return None, {}
    leavable = {None: None}
    leavable.update(
        (planned.pk, planned)
        for planned in project.sprints.filter(state=Sprint.State.PLANNED)
    )
    return sprint, leavable


def _sprint_join(left, sprint):
    """The SPRINT event fields of a task leaving *left* (or no sprint) for *sprint*."""
    return {
        "type": TaskEvent.Type.SPRINT,
        "from_value": left.name if left is not None else "",
        "to_value": sprint.name,
        "from_ref": left.pk if left is not None else None,
        "to_ref": sprint.pk,
    }


def with_old_statuses(project, moved):
    """``[(task, old status id)]`` of *project* -> ``[(task, old status)]``,
    in one query."""
    statuses = project.statuses.in_bulk({status_id for _, status_id in moved})
    return [(task, statuses[status_id]) for task, status_id in moved]


def _move_events(moved, joined_sprint, status, sprint, actor):
    """One move event per ``(task, old status)`` of *moved*, then one SPRINT
    event per ``(task, sprint left)`` of *joined_sprint* entering *sprint*."""
    return [
        task_event(
            task,
            type=move_event_type(status),
            actor=actor,
            from_status=old_status,
            to_status=status,
        )
        for task, old_status in moved
    ] + [
        task_event(task, actor=actor, **_sprint_join(left, sprint))
        for task, left in joined_sprint
    ]


def completion_stamp(status, completed_at, now):
    """The ``completed_at`` of a task entering *status*.

    A task is done exactly when it carries a stamp, and the stamp is when it
    first reached the done category: moving between two done columns keeps
    it, leaving the category clears it. *completed_at* is the stamp the row
    holds now - read under the row lock, or another writer's stamp is lost.
    """
    if status.category != TaskStatus.Category.DONE:
        return None
    return completed_at or now


def next_position(project, status):
    """Next free position at the end of *status*'s column."""
    last = project.tasks.filter(status=status).aggregate(last=Max("position"))["last"]
    return 0 if last is None else last + 1


def lock_column(status):
    """Lock *status*'s row for the rest of the transaction.

    Every writer takes a column's lock before any task row's, keeping the
    lock order deadlock-free: a transaction that writes a task and then
    moves it takes this first. Raises ``ColumnGoneError`` when the column
    was deleted since *status* was read.
    """
    stored = TaskStatus.objects.select_for_update().filter(pk=status.pk).first()
    if stored is None:
        raise ColumnGoneError(gettext("This column no longer exists."))


def _locked_tail_position(project, status):
    """next_position with the *status* row locked for the transaction.

    The tail is read with a plain aggregate, so two concurrent writers
    appending to the same column would otherwise read the same
    Max(position) and write duplicate positions. Locking the status row
    first serializes every append path on the column. Must be called
    inside a transaction, before any task-row locks (see ``lock_column``).
    """
    lock_column(status)
    return next_position(project, status)


def create_task(
    project,
    user,
    *,
    title,
    description="",
    status=None,
    priority=Task.Priority.MEDIUM,
    due_date=None,
    start_date=None,
    estimate=None,
    assignees=(),
    labels=(),
    epic=None,
    sprint=None,
):
    """Create a task; defaults to the end of the project's backlog column.

    On a scrum project, a task created straight on a board column joins
    the running sprint unless a sprint is passed explicitly.
    """
    # The API serializer scopes the epic and sprint per project; this
    # guards the direct callers (seeds, future tools) against cross-project
    # grouping.
    if epic is not None and epic.project_id != project.pk:
        raise ValueError("Epic belongs to another project.")
    if sprint is not None and sprint.project_id != project.pk:
        raise ValueError("Sprint belongs to another project.")
    if start_date is not None and due_date is not None and start_date > due_date:
        raise ValueError("Start date cannot be after the due date.")
    if status is None:
        status = (
            project.statuses.filter(category=TaskStatus.Category.BACKLOG)
            .order_by("position", "created_at")
            .first()
        ) or project.statuses.order_by("position", "created_at").first()
    if sprint is None:
        sprint = _default_sprint(project, status)
    with transaction.atomic():
        number = allocate_task_number(project)
        task = Task.objects.create(
            project=project,
            number=number,
            title=title,
            description=description,
            status=status,
            priority=priority,
            due_date=due_date,
            start_date=start_date,
            estimate=estimate,
            epic=epic,
            sprint=sprint,
            created_by=user,
            position=_locked_tail_position(project, status),
            completed_at=completion_stamp(status, None, timezone.now()),
        )
        if assignees:
            task.assignees.set(assignees)
        if labels:
            task.labels.set(labels)
        record_task_event(
            task,
            type=TaskEvent.Type.CREATED,
            actor=user,
            to_status=status,
            to_value=format_estimate(task.estimate),
        )
        if sprint is not None:
            # A born-in-sprint task still needs its own SPRINT row: the
            # CREATED event carries no sprint context and the reporting
            # trail must show when every task entered the sprint.
            record_task_event(
                task,
                type=TaskEvent.Type.SPRINT,
                actor=user,
                to_value=sprint.name,
                to_ref=sprint.pk,
            )
    if assignees:
        auto_watch(task, assignees)
        notify_assigned(task, user, assignees)
    announce(TaskCreated, project, actor=user, uuid=task.pk)
    return task


_UPDATE_EVENT_FIELDS = (
    "title",
    "description",
    "priority",
    "start_date",
    "due_date",
    "assignees",
    "labels",
)


def has_field_updates(task, validated_data):
    """True when *validated_data* would change a non-status field of *task*.

    Status changes are excluded on purpose: they get their own MOVED or
    COMPLETED event via change_task_status, and a no-op PATCH must not
    pollute the activity feed. Assignee additions are excluded for the same
    reason - they get their own ASSIGNED event, as are epic changes (EPIC)
    and estimate changes (ESTIMATED).
    """
    for field in _UPDATE_EVENT_FIELDS:
        if field not in validated_data:
            continue
        new = validated_data[field]
        if field == "assignees":
            # Additions get their own ASSIGNED event (see perform_update);
            # only removals count as a plain update.
            if {obj.pk for obj in task.assignees.all()} - {obj.pk for obj in new}:
                return True
        elif field == "labels":
            if {obj.pk for obj in new} != {obj.pk for obj in task.labels.all()}:
                return True
        elif getattr(task, field) != new:
            return True
    return False


@transaction.atomic
def update_task(task, changes, *, actor=None, add_assignees=()):
    """Apply *changes*, the validated fields of a request, to *task*.

    Each kind of change leaves its own row in the task's history, the
    assignees a task gains are notified and start watching it, and a move
    goes through the locked write of a column change. *task* is updated in
    place.

    ``assignees`` among *changes* replaces who the task is assigned to.
    *add_assignees* adds to them, for a caller that names one person and
    not the whole list: someone assigned since it read the task stays.
    """
    changes = dict(changes)
    old_due_date = task.due_date
    old_estimate = task.estimate
    old_epic = task.epic
    old_sprint = task.sprint
    old_assignee_ids = {user.pk for user in task.assignees.all()}
    # Compared before the write: afterwards the instance already carries the
    # new values and every edit would look like a no-op.
    fields_updated = has_field_updates(task, changes)
    # The status is not a column to write with the others: it moves together
    # with the position and completed_at, in the locked write of a move.
    new_status = changes.pop("status", None)
    if new_status is not None:
        # The write below holds the task's row lock until the commit.
        lock_column(new_status)
    # A sprint named in the same request is the caller's choice.
    keeps_sprint = changes.get("sprint") is not None
    assignees = changes.pop("assignees", None)
    labels = changes.pop("labels", None)
    write_columns(task, changes, also=["updated_at"])
    if assignees is not None:
        task.assignees.set(assignees)
    if add_assignees:
        task.assignees.add(*add_assignees)
    if labels is not None:
        task.labels.set(labels)
    # Recorded before the status move: a task entering a board column joins
    # the running sprint there, and the move records that join, which must
    # come after the change the request asked for.
    saved_sprint = task.sprint
    if saved_sprint != old_sprint:
        # Sprint names snapshotted, same rationale as the epic names.
        record_task_event(
            task,
            type=TaskEvent.Type.SPRINT,
            actor=actor,
            from_value=old_sprint.name if old_sprint else "",
            to_value=saved_sprint.name if saved_sprint else "",
            from_ref=old_sprint.pk if old_sprint else None,
            to_ref=saved_sprint.pk if saved_sprint else None,
        )
    if new_status is not None:
        # Even when it names the status loaded above: another writer may
        # have moved the task since, and the caller asked for this one.
        _move_to_column(task, new_status, actor=actor, keep_sprint=keeps_sprint)
    added_assignees = [
        user
        for user in (*(assignees or ()), *add_assignees)
        if user.pk not in old_assignee_ids
    ]
    if added_assignees:
        record_task_event(task, type=TaskEvent.Type.ASSIGNED, actor=actor)
        auto_watch(task, added_assignees)
        notify_assigned(task, actor, added_assignees)
    if fields_updated:
        record_task_event(task, type=TaskEvent.Type.UPDATED, actor=actor)
    if task.estimate != old_estimate:
        record_task_event(
            task,
            type=TaskEvent.Type.ESTIMATED,
            actor=actor,
            from_value=format_estimate(old_estimate),
            to_value=format_estimate(task.estimate),
        )
    if task.epic_id != (old_epic.pk if old_epic else None):
        # Epic *names* snapshotted, same rationale as the status names:
        # epics are renamable and deletable, a FK would rewrite history.
        record_task_event(
            task,
            type=TaskEvent.Type.EPIC,
            actor=actor,
            from_value=old_epic.name if old_epic else "",
            to_value=task.epic.name if task.epic else "",
        )
    if task.due_date != old_due_date:
        settle_moved_due_dates([task])
    announce(TaskUpdated, task.project, actor=actor, uuid=task.pk)
    return task


def change_task_status(task, status, *, actor=None, keep_sprint=False):
    """Move *task* to the end of *status*'s column and say so; return the
    column it left, None when the task already sits in *status*."""
    old_status = _move_to_column(task, status, actor=actor, keep_sprint=keep_sprint)
    if old_status is not None:
        announce(TaskUpdated, task.project, actor=actor, uuid=task.pk)
    return old_status


def first_done_status(project):
    """Where a task completed in one click lands: the first Done column."""
    return (
        project.statuses.filter(category=TaskStatus.Category.DONE)
        .order_by("position", "created_at")
        .first()
    )


def complete_task(task, *, actor=None):
    """Move *task* to its project's first Done column and say so; return the
    column it left, None when it was already done.

    A task in any Done column stays where it is: completing it again must
    not shuffle it between done columns.
    """
    done = first_done_status(task.project)
    if done is None:
        raise ProjectRuleError(gettext("This project has no Done column."))
    old_status = _move_to_column(task, done, actor=actor, unless_done=True)
    if old_status is not None:
        announce(TaskUpdated, task.project, actor=actor, uuid=task.pk)
    return old_status


def _move_to_column(task, status, *, actor=None, keep_sprint=False, unless_done=False):
    """Move *task* to the end of *status*'s column; return the column it left.

    Announces nothing: the service that asked for the move does.

    The status, the position and ``completed_at`` land in one write under
    the task's row lock, decided from the row as stored rather than from
    *task*, which may have been loaded before another writer moved it. A
    task without a sprint, or planned for a later one, entering a board
    column joins the running sprint - unless *keep_sprint*, when the caller
    has just set the sprint on purpose. *task* is updated in place. Writes
    nothing and returns None when the task already sits in *status* - or,
    with *unless_done*, in any Done column.
    """
    with transaction.atomic():
        position = _locked_tail_position(task.project, status)
        stored = (
            Task.objects.select_for_update(of=("self",))
            .select_related("status")
            .get(pk=task.pk)
        )
        old_status = stored.status
        if old_status.pk == status.pk:
            return None
        if unless_done and old_status.category == TaskStatus.Category.DONE:
            return None
        now = timezone.now()
        changes = {
            "status": status,
            "position": position,
            "completed_at": completion_stamp(status, stored.completed_at, now),
            # A queryset update bypasses auto_now.
            "updated_at": now,
        }
        joined_sprint, leavable = _board_sprint_join(task.project, status)
        if not keep_sprint and stored.sprint_id in leavable:
            left_sprint = leavable[stored.sprint_id]
            changes["sprint"] = joined_sprint
        else:
            joined_sprint = None
        Task.objects.filter(pk=task.pk).update(**changes)
        for field, value in changes.items():
            setattr(task, field, value)
        record_task_event(
            task,
            type=move_event_type(status),
            actor=actor,
            from_status=old_status,
            to_status=status,
        )
        if joined_sprint is not None:
            record_task_event(
                task, actor=actor, **_sprint_join(left_sprint, joined_sprint)
            )
    follow_up_moves([(task, old_status)], status, actor)
    return old_status


def delete_task(task, actor=None):
    """Delete *task*, leaving a DELETED event whose title snapshot survives.

    The event is written first: the task FK on the event is then nulled by
    the delete (SET_NULL), which is exactly the wanted end state. File links
    are unlinked one by one rather than left to the cascade, so a project
    share a link created is revoked or handed over instead of orphaned.
    """
    from .file_links import drop_file_link

    # Its identifier is taken off the instance by the deletion.
    uuid, project = task.pk, task.project
    with transaction.atomic():
        for link in task.file_links.select_related("task", "share"):
            drop_file_link(link, actor=actor)
        record_task_event(task, type=TaskEvent.Type.DELETED, actor=actor)
        announce_links_going_with(project, [task], actor=actor)
        task.delete()
        announce(TaskDeleted, project, actor=actor, uuid=uuid)


def follow_up_moves(moved, status, actor):
    """Settle and send the notifications of tasks that entered *status*.

    *moved* is ``[(task, old status)]``. Called once the write is over.
    """
    if moved and status.category == TaskStatus.Category.DONE:
        settle_task_notifications([task for task, _ in moved])
    # After the settle: settling would immediately mark the fresh
    # status notification read on the done path.
    notify_status_changed(moved, actor)


def append_to_column(project, status, tasks, *, actor):
    """Write *tasks*, coming from other columns, at the end of *status*.

    Keeps ``completed_at`` and the sprint in line with the column they enter
    and records their history. Returns ``[(task, old status)]``, which the
    caller hands to ``follow_up_moves`` after its transaction. That
    transaction already holds the column's lock, then the tasks'.
    """
    if not tasks:
        return []
    default_sprint, leavable = _board_sprint_join(project, status)
    now = timezone.now()
    moved = []
    joined_sprint = []
    for position, task in enumerate(tasks, start=next_position(project, status)):
        moved.append((task, task.status_id))
        task.status = status
        task.position = position
        task.completed_at = completion_stamp(status, task.completed_at, now)
        if task.sprint_id in leavable:
            joined_sprint.append((task, leavable[task.sprint_id]))
            task.sprint = default_sprint
        # bulk_update bypasses save(), so auto_now would leave
        # updated_at stale; stamp it by hand.
        task.updated_at = now
    Task.objects.bulk_update(
        tasks, ["status", "position", "completed_at", "sprint", "updated_at"]
    )
    moved = with_old_statuses(project, moved)
    TaskEvent.objects.bulk_create(
        _move_events(moved, joined_sprint, status, default_sprint, actor)
    )
    return moved


def move_tasks(project, status, task_uuids, *, actor=None):
    """Move the listed tasks to the end of *status*, in their current order.

    Backlog bulk "send to board": unlike reorder_tasks this appends after
    the column's existing tasks instead of prepending. Tasks already in
    *status* and unknown UUIDs are skipped. Maintains ``completed_at`` from
    the status category and records one move event per moved task.
    Returns the moved tasks.
    """
    with transaction.atomic():
        lock_column(status)
        tasks = sorted(
            project.tasks.select_for_update().filter(uuid__in=task_uuids),
            key=lambda t: (t.position, t.created_at),
        )
        moved = append_to_column(
            project,
            status,
            [task for task in tasks if task.status_id != status.pk],
            actor=actor,
        )
    follow_up_moves(moved, status, actor)
    announce_each(TaskUpdated, project, [task.pk for task, _ in moved], actor=actor)
    return [task for task, _ in moved]


def reorder_tasks(project, status, ordered_uuids, *, actor=None):
    """Apply a manual order to *status*'s column.

    Listed tasks from other statuses move into *status* (kanban cross-column
    drop); tasks of the column that the caller did not mention keep their
    previous relative order after the listed ones (pinned-folders precedent:
    handles concurrent creates/deletes gracefully). Unknown UUIDs are
    skipped. Idempotent: replaying the same payload yields the same state.

    The backlog is one list whatever number of backlog columns the project
    has: reordering it orders every backlog task and leaves each in its own
    backlog column.
    """
    with transaction.atomic():
        if status.category == TaskStatus.Category.BACKLOG:
            column_ids = set(
                project.statuses.filter(
                    category=TaskStatus.Category.BACKLOG
                ).values_list("pk", flat=True)
            )
        else:
            column_ids = {status.pk}
        # Status rows first (same lock order as _locked_tail_position): the
        # task-row locks below don't serialize writers when the column is
        # empty, since there are then no rows to lock.
        columns = list(
            TaskStatus.objects.select_for_update()
            .filter(pk__in=column_ids)
            .order_by("pk")
        )
        if status not in columns:
            raise ColumnGoneError(gettext("This column no longer exists."))
        # One locking query for both the column and the listed tasks: two
        # separate SELECT FOR UPDATE passes would leave a window between
        # them where a concurrent reorder locks the other half first.
        tasks = list(
            project.tasks.select_for_update().filter(
                Q(status_id__in=column_ids) | Q(uuid__in=ordered_uuids)
            )
        )
        in_status = sorted(
            (t for t in tasks if t.status_id in column_ids),
            key=lambda t: (t.position, t.created_at),
        )
        by_uuid = {t.uuid: t for t in tasks}

        sequence = []
        seen = set()
        for u in ordered_uuids:
            task = by_uuid.get(u)
            if task is not None and u not in seen:
                sequence.append(task)
                seen.add(u)
        for t in in_status:
            if t.uuid not in seen:
                sequence.append(t)
                seen.add(t.uuid)

        now = timezone.now()
        default_sprint, leavable = _board_sprint_join(project, status)
        to_update = []
        moved = []
        joined_sprint = []
        for i, task in enumerate(sequence):
            changed = False
            if task.status_id not in column_ids:
                moved.append((task, task.status_id))
                task.status = status
                task.completed_at = completion_stamp(status, task.completed_at, now)
                if task.sprint_id in leavable:
                    joined_sprint.append((task, leavable[task.sprint_id]))
                    task.sprint = default_sprint
                changed = True
            if task.position != i:
                task.position = i
                changed = True
            if changed:
                # bulk_update bypasses save(), so auto_now would leave
                # updated_at stale; stamp it by hand.
                task.updated_at = now
                to_update.append(task)
        if to_update:
            Task.objects.bulk_update(
                to_update,
                ["status", "position", "completed_at", "sprint", "updated_at"],
            )
        if moved:
            moved = with_old_statuses(project, moved)
            TaskEvent.objects.bulk_create(
                _move_events(moved, joined_sprint, status, default_sprint, actor)
            )
    follow_up_moves(moved, status, actor)
    if to_update:
        announce(TaskReordered, project, actor=actor, status=status.pk)
    # A task dropped in from another column changed more than its place.
    announce_each(TaskUpdated, project, [task.pk for task, _ in moved], actor=actor)
