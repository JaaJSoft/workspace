"""AI tools for the Projects module."""

import json
import logging
import uuid
from datetime import date, timedelta

from pydantic import BaseModel, Field
from pydantic_ai import RunContext

from workspace.ai.tool_registry import ToolDeps, ToolError, ToolProvider, tool
from workspace.common.logging import scrub
from workspace.projects.events import CommentCreated, TaskCreated, TaskUpdated
from workspace.projects.services.announcements import announce

logger = logging.getLogger(__name__)


class ListMyTasksParams(BaseModel):
    project: str = Field(
        default="",
        description="Only tasks of this project (name or key, e.g. 'Website' "
        "or 'WEB'). Empty means every project.",
    )
    due_within_days: int = Field(
        default=0,
        description="Only tasks due within this many days, overdue included. "
        "0 means no due-date filter.",
    )
    limit: int = Field(
        default=30, description="Maximum number of tasks to return (default 30)."
    )


class SearchTasksParams(BaseModel):
    query: str = Field(
        description="The search term to look for in task titles and "
        "descriptions, or an exact task reference like WR-42."
    )
    project: str = Field(
        default="",
        description="Only tasks of this project (name or key). Optional.",
    )
    assignee: str = Field(
        default="",
        description="Only tasks assigned to this exact username. Optional.",
    )
    status: str = Field(
        default="",
        description="Only tasks in this status (column name). Optional.",
    )
    due_before: str = Field(
        default="",
        description="Only tasks due on or before this date (YYYY-MM-DD). Optional.",
    )


class CreateTaskParams(BaseModel):
    title: str = Field(max_length=255, description="The task title.")
    project: str = Field(
        default="",
        description="Project to create the task in (name or key). If omitted, "
        "the task goes to the user's personal project.",
    )
    description: str = Field(default="", description="Optional task description.")
    priority: str = Field(
        default="",
        description="Task priority: low, medium, high or urgent. Defaults to medium.",
    )
    due_date: str = Field(default="", description="Optional due date (YYYY-MM-DD).")
    assignee: str = Field(
        default="",
        description="Exact username of a project member to assign. Optional; "
        "use search_users first when the user names a person informally.",
    )


class MoveTaskParams(BaseModel):
    task_uuid: uuid.UUID = Field(
        description="UUID of the task, as returned by list_my_tasks, "
        "search_tasks or create_task."
    )
    status: str = Field(
        description="Name of the target status (board column). Statuses are "
        "per-project: take the name from list_projects, never guess it."
    )


class UpdateTaskParams(BaseModel):
    task_uuid: uuid.UUID = Field(
        description="UUID of the task, as returned by list_my_tasks, "
        "search_tasks or create_task."
    )
    assignee: str = Field(
        default="",
        description="Exact username of a project member to assign to the task. "
        "Optional; existing assignees are kept.",
    )
    due_date: str = Field(
        default="",
        description="New due date (YYYY-MM-DD), or 'none' to clear it. "
        "Optional; empty means unchanged.",
    )


class CommentOnTaskParams(BaseModel):
    task_uuid: uuid.UUID = Field(
        description="UUID of the task, as returned by list_my_tasks, "
        "search_tasks or create_task."
    )
    body: str = Field(description="The comment text (plain text or markdown).")


def _resolve_project(user, name):
    """Accessible, non-archived project matching *name* by key or name.

    Raises :class:`ToolError` naming the user's projects when none matches.
    """
    from .models import Project
    from .queries import user_project_ids

    accessible = Project.objects.filter(
        uuid__in=user_project_ids(user), archived_at__isnull=True
    )
    wanted = name.strip()
    project = (
        accessible.filter(key__iexact=wanted).first()
        or accessible.filter(name__iexact=wanted).first()
    )
    if project is None:
        names = ", ".join(p.name for p in accessible) or "(none)"
        raise ToolError(f'no project named "{wanted}". Your projects: {names}')
    return project


def _get_task(user, task_uuid):
    """Task visible to *user*, or None (unknown and inaccessible look alike)."""
    from .models import Task
    from .queries import user_project_ids

    return (
        Task.objects.filter(uuid=task_uuid, project_id__in=user_project_ids(user))
        .select_related("project", "status")
        .first()
    )


def _resolve_member(project, username):
    """Project member matching *username*; raises :class:`ToolError` otherwise."""
    from .queries import project_users

    wanted = username.strip()
    member = next(
        (u for u in project_users(project) if u.username.lower() == wanted.lower()),
        None,
    )
    if member is None:
        raise ToolError(
            f'"{wanted}" is not a member of project "{project.name}". '
            "Use search_users to find the exact username."
        )
    return member


def _parse_date(value, field):
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ToolError(
            f'could not parse {field} "{value}". Use YYYY-MM-DD format.'
        ) from None


def _task_entry(task):
    return {
        "uuid": str(task.uuid),
        "reference": task.reference,
        "title": task.title,
        "project": task.project.name,
        "status": task.status.name,
        "priority": task.priority,
        "due_date": task.due_date.isoformat() if task.due_date else "",
        "start_date": task.start_date.isoformat() if task.start_date else "",
        "assignees": [u.username for u in task.assignees.all()],
    }


class ProjectsToolProvider(ToolProvider):
    instructions = (
        "## Projects and tasks\n"
        "You can read and act on the user's projects and kanban boards with the "
        "task tools. Ground rules:\n"
        "- Statuses (board columns) are per-project. Call list_projects before "
        "move_task or before filtering by status, and use a returned name - a "
        "guessed column name fails the call.\n"
        '- Use list_my_tasks for "what is on my plate" questions; use '
        "search_tasks to find tasks by keyword across all projects, including "
        "other people's tasks.\n"
        "- create_task without a project puts the task in the user's personal "
        "project - the right default when the user just wants something noted.\n"
        "- Assigning tasks needs the exact username: call search_users first "
        "when the user names a person informally.\n"
        "- move_task, update_task and comment_on_task need the task's UUID from "
        "list_my_tasks, search_tasks or create_task - never invent one."
    )

    @tool(
        badge_icon="📋",
        badge_label="Listed projects",
        badge_running_label="Listing projects",
        concurrent=True,
    )
    def list_projects(self, ctx: RunContext[ToolDeps]) -> str:
        """List the user's projects with their board statuses (column names). \
Call this before create_task, move_task or search_tasks when you need a real \
project name or status name - statuses are per-project, never guess them."""
        user = ctx.deps.user
        from .models import Project
        from .queries import user_project_ids

        projects = Project.objects.filter(
            uuid__in=user_project_ids(user), archived_at__isnull=True
        ).prefetch_related("statuses")
        results = [
            {
                "name": p.name,
                "key": p.key,
                "type": p.type,
                "statuses": [
                    s.name
                    for s in sorted(
                        p.statuses.all(), key=lambda s: (s.position, s.created_at)
                    )
                ],
            }
            for p in projects
        ]
        if not results:
            return "You have no projects yet."
        return json.dumps(results, ensure_ascii=False)

    @tool(
        badge_icon="✅",
        badge_label="Checked tasks",
        badge_running_label="Checking tasks",
        concurrent=True,
    )
    def list_my_tasks(self, ctx: RunContext[ToolDeps], args: ListMyTasksParams) -> str:
        """List the open tasks assigned to the user, most urgent first \
(overdue first, undated last). Call this when the user asks what is on their \
plate, what they should work on, or about their deadlines. Optionally filter \
by project or due window. For tasks assigned to other people use search_tasks."""
        user = ctx.deps.user
        from .queries import assigned_open_tasks

        qs = assigned_open_tasks(user)
        if args.project.strip():
            project = _resolve_project(user, args.project)
            qs = qs.filter(project=project)
        if args.due_within_days > 0:
            from django.utils import timezone

            from workspace.users.services.settings import get_user_timezone

            # The user's own timezone, not the active one: nothing activates
            # theirs in a Celery worker, and a tool running off the main
            # thread would not see it if anything did.
            today = timezone.localdate(timezone=get_user_timezone(user))
            qs = qs.filter(due_date__lte=today + timedelta(days=args.due_within_days))
        limit = max(1, min(args.limit, 50))
        tasks = qs.prefetch_related("assignees")[:limit]
        results = [_task_entry(t) for t in tasks]
        if not results:
            return "No open tasks assigned to you match these filters."
        return json.dumps(results, ensure_ascii=False)

    @tool(
        badge_icon="🔍",
        badge_label="Searched tasks",
        badge_running_label="Searching tasks",
        detail_key="query",
        concurrent=True,
    )
    def search_tasks(self, ctx: RunContext[ToolDeps], args: SearchTasksParams) -> str:
        """Search tasks by keyword or by reference (e.g. WR-42) across every \
project the user can access - not just their own tasks. Returns up to 20 \
matches with reference, title, project, status, priority, due date and \
assignees. Call this when the user asks about a task by topic or reference, \
or wants an overview like the overdue tasks of a project."""
        user = ctx.deps.user
        from django.db.models import Q, prefetch_related_objects

        from .services.search import combined_task_search

        query = args.query.strip()
        if not query:
            raise ToolError("query is required")

        extra = Q()
        if args.project.strip():
            project = _resolve_project(user, args.project)
            extra &= Q(project=project)
        if args.assignee.strip():
            extra &= Q(assignees__username__iexact=args.assignee.strip())
        if args.status.strip():
            extra &= Q(status__name__iexact=args.status.strip())
        if args.due_before.strip():
            due_before = _parse_date(args.due_before, "due_before")
            extra &= Q(due_date__lte=due_before)

        tasks, _ = combined_task_search(user, query, limit=20, extra_filter=extra)
        prefetch_related_objects(tasks, "assignees")
        results = [_task_entry(t) for t in tasks]
        if not results:
            return f'No tasks found matching "{query}".'
        return json.dumps(results, ensure_ascii=False)

    @tool(
        badge_icon="➕",
        badge_label="Created task",
        badge_running_label="Creating task",
        detail_key="title",
    )
    def create_task(self, ctx: RunContext[ToolDeps], args: CreateTaskParams) -> str:
        """Create a task on one of the user's project boards. Call this when \
the user asks to add, create, or note down a task or todo. Without a project \
the task goes to their personal project; when the user names a project, call \
list_projects first if unsure of its exact name. New tasks land in the \
project's backlog column."""
        user = ctx.deps.user
        from .models import Task
        from .services import tasks as task_service
        from .services.projects import get_or_create_personal_project

        title = args.title.strip()
        if not title:
            raise ToolError("title is required")

        if args.project.strip():
            project = _resolve_project(user, args.project)
        else:
            project = get_or_create_personal_project(user)

        priority = args.priority.strip().lower() or Task.Priority.MEDIUM
        if priority not in Task.Priority.values:
            choices = ", ".join(Task.Priority.values)
            raise ToolError(
                f'invalid priority "{args.priority}". Use one of: {choices}'
            )

        due_date = None
        if args.due_date.strip():
            due_date = _parse_date(args.due_date, "due_date")

        assignees = ()
        if args.assignee.strip():
            member = _resolve_member(project, args.assignee)
            assignees = (member,)

        task = task_service.create_task(
            project,
            user,
            title=title,
            description=args.description.strip(),
            priority=priority,
            due_date=due_date,
            assignees=assignees,
        )
        announce(TaskCreated, project, actor=user, uuid=task.uuid)
        logger.info(
            "AI created task %s in project %s for %s",
            scrub(task.reference),
            scrub(project.name),
            scrub(user.username),
        )
        assigned = f", assigned to {assignees[0].username}" if assignees else ""
        return (
            f'Created task {task.reference} "{title}" in project "{project.name}" '
            f"(status: {task.status.name}{assigned}, id: {task.uuid})."
        )

    @tool(
        badge_icon="🔀",
        badge_label="Moved task",
        badge_running_label="Moving task",
        detail_key="status",
    )
    def move_task(self, ctx: RunContext[ToolDeps], args: MoveTaskParams) -> str:
        """Move a task to another status (board column) of its project, e.g. \
mark it done or start working on it. Statuses are per-project: use the names \
returned by list_projects for the task's project. Find the task's UUID with \
list_my_tasks or search_tasks first."""
        user = ctx.deps.user
        from .services.tasks import change_task_status

        task = _get_task(user, args.task_uuid)
        if task is None:
            raise ToolError("task not found.")
        if task.project.is_archived:
            raise ToolError(f'project "{task.project.name}" is archived.')

        wanted = args.status.strip()
        target = next(
            (
                s
                for s in task.project.statuses.all()
                if s.name.lower() == wanted.lower()
            ),
            None,
        )
        if target is None:
            names = ", ".join(
                s.name for s in task.project.statuses.order_by("position", "created_at")
            )
            raise ToolError(
                f'project "{task.project.name}" has no status "{wanted}". '
                f"Its statuses: {names}"
            )
        if target.pk == task.status_id:
            return f'Task {task.reference} is already in "{target.name}".'

        old_status = change_task_status(task, target, actor=user)
        if old_status is None:
            return f'Task {task.reference} is already in "{target.name}".'
        announce(TaskUpdated, task.project, actor=user, uuid=task.uuid)
        logger.info(
            "AI moved task %s to %s for %s",
            scrub(task.reference),
            scrub(target.name),
            scrub(user.username),
        )
        return (
            f'Moved task {task.reference} "{task.title}" from '
            f'"{old_status.name}" to "{target.name}".'
        )

    @tool(
        badge_icon="✏️",
        badge_label="Updated task",
        badge_running_label="Updating task",
    )
    def update_task(self, ctx: RunContext[ToolDeps], args: UpdateTaskParams) -> str:
        """Assign a task to a project member and/or change its due date. Call \
this to reassign work or push a deadline; to change a task's status use \
move_task instead. Find the task's UUID with list_my_tasks or search_tasks \
first."""
        user = ctx.deps.user
        from .models import TaskEvent
        from .services.assignments import notify_assigned
        from .services.events import record_task_event
        from .services.tasks import settle_moved_due_dates
        from .services.watchers import auto_watch

        task = _get_task(user, args.task_uuid)
        if task is None:
            raise ToolError("task not found.")
        if task.project.is_archived:
            raise ToolError(f'project "{task.project.name}" is archived.')

        assignee = args.assignee.strip()
        raw_due = args.due_date.strip()
        if not assignee and not raw_due:
            raise ToolError("nothing to update - pass an assignee and/or a due_date.")

        changes = []
        if raw_due:
            if raw_due.lower() == "none":
                due_date = None
            else:
                due_date = _parse_date(raw_due, "due_date")
            if (
                due_date is not None
                and task.start_date is not None
                and due_date < task.start_date
            ):
                raise ToolError(
                    "due date cannot be before the task's start date "
                    f"({task.start_date.isoformat()})."
                )
            if task.due_date != due_date:
                task.due_date = due_date
                task.save(update_fields=["due_date", "updated_at"])
                record_task_event(task, type=TaskEvent.Type.UPDATED, actor=user)
                settle_moved_due_dates([task])
            changes.append(
                f"due date set to {due_date.isoformat()}"
                if due_date
                else "due date cleared"
            )

        if assignee:
            member = _resolve_member(task.project, assignee)
            if task.assignees.filter(pk=member.pk).exists():
                changes.append(f"{member.username} was already assigned")
            else:
                task.assignees.add(member)
                record_task_event(task, type=TaskEvent.Type.ASSIGNED, actor=user)
                auto_watch(task, [member])
                notify_assigned(task, user, [member])
                changes.append(f"assigned to {member.username}")

        announce(TaskUpdated, task.project, actor=user, uuid=task.uuid)
        logger.info(
            "AI updated task %s for %s", scrub(task.reference), scrub(user.username)
        )
        return f'Updated task {task.reference} "{task.title}": {"; ".join(changes)}.'

    @tool(
        badge_icon="💬",
        badge_label="Commented on task",
        badge_running_label="Commenting on task",
    )
    def comment_on_task(
        self, ctx: RunContext[ToolDeps], args: CommentOnTaskParams
    ) -> str:
        """Post a comment on a task, in the user's name. The task's watchers, \
assignees and prior commenters are notified; mention a project member with \
@username to ping them directly. Find the task's UUID with list_my_tasks or \
search_tasks first."""
        user = ctx.deps.user
        from .services.comments import add_comment

        task = _get_task(user, args.task_uuid)
        if task is None:
            raise ToolError("task not found.")
        if task.project.is_archived:
            raise ToolError(f'project "{task.project.name}" is archived.')

        body = args.body.strip()
        if not body:
            raise ToolError("body is required")

        comment = add_comment(task, user, body)
        announce(
            CommentCreated,
            task.project,
            actor=user,
            uuid=comment.uuid,
            task=task.uuid,
        )
        logger.info(
            "AI commented on task %s for %s",
            scrub(task.reference),
            scrub(user.username),
        )
        return f'Commented on task {task.reference} "{task.title}".'
