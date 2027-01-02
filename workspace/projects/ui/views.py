from collections import defaultdict
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Case, Count, IntegerField, Q, Sum, Value, When
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateformat import format as format_date
from django.utils.html import escape
from django.utils.translation import gettext, gettext_lazy, pgettext, pgettext_lazy
from django.views.decorators.csrf import ensure_csrf_cookie

from workspace.common.charts import column_chart, gantt_chart, line_chart
from workspace.common.uuids import parse_uuid_or_none
from workspace.core.events import event_registry
from workspace.core.module_registry import registry
from workspace.core.services.activity import annotate_time_ago
from workspace.projects.actions import ProjectActionRegistry
from workspace.projects.filters import (
    InvalidTaskFilter,
    filter_tasks,
    task_filters_active,
)
from workspace.projects.models import (
    Project,
    ProjectMember,
    ProjectNotificationLevel,
    Sprint,
    Task,
    TaskAttachment,
    TaskStatus,
)
from workspace.projects.queries import (
    PRIORITIES_BY_URGENCY,
    get_project_role,
    project_users,
    user_project_ids,
    visible_task_events_q,
)
from workspace.projects.serializers import (
    TaskAttachmentSerializer,
    TaskFileLinkSerializer,
    TaskLinkSerializer,
)
from workspace.projects.services.analytics import (
    flow_summary,
    open_task_distribution,
    weekly_flow,
)
from workspace.projects.services.epics import epics_with_progress
from workspace.projects.services.estimates import format_estimate
from workspace.projects.services.events import events_for_project, serialize_task_event
from workspace.projects.services.file_links import file_links_for_task
from workspace.projects.services.history import (
    EventLog,
    cumulative_flow,
    duration_buckets,
    duration_summary,
    sprint_burndown,
    sprint_velocity,
    task_durations,
    velocity_summary,
)
from workspace.projects.services.links import annotate_blocked, links_for_task
from workspace.projects.services.notification_levels import module_level
from workspace.projects.services.projects import get_or_create_personal_project
from workspace.projects.services.references import REFERENCE_RE
from workspace.projects.services.rendering import render_task_description
from workspace.projects.services.revisions import project_revision, settle_revision
from workspace.projects.services.timeline import build_timeline, coerce_scale
from workspace.projects.sse_provider import SLUG
from workspace.projects.tasks import reminder_hour
from workspace.users.serializers import UserSummarySerializer
from workspace.users.services.settings import get_setting, set_setting

# The board, backlog and all-tasks views deliberately render whole columns
# (drag-and-drop and bulk selection need every row of a column in the DOM)
# instead of paginating, so this explicit cap is the bound on how much one
# request renders. The templates show a notice when it truncates.
TASK_RENDER_LIMIT = 500

VIEW_OVERVIEW = "overview"
VIEW_BOARD = "board"
VIEW_BACKLOG = "backlog"
VIEW_TASKS = "tasks"
VIEW_TIMELINE = "timeline"
VIEW_ANALYTICS = "analytics"
VIEW_SETTINGS = "settings"

# The two board models a project can be converted between, in the order the
# settings picker shows them. Personal projects are absent on purpose: their
# type carries the one-per-user constraint, not a board layout.
BOARD_MODELS = [
    {
        "value": Project.Type.KANBAN,
        "label": "Kanban",
        "icon": "square-kanban",
        "description": gettext_lazy(
            "A continuous board where every column is always visible."
        ),
    },
    {
        "value": Project.Type.SCRUM,
        "label": "Scrum",
        "icon": "timer",
        "description": gettext_lazy(
            "Timeboxed sprints; the board shows one sprint at a time."
        ),
    },
]


@login_required
def index(request):
    """Land on the last-opened project, falling back to the personal one."""
    last = parse_uuid_or_none(
        get_setting(request.user, "projects", "last_project", default="") or ""
    )
    if last is not None and last in user_project_ids(request.user):
        return redirect("projects_ui:project", project_uuid=last)
    project = get_or_create_personal_project(request.user)
    return redirect("projects_ui:project", project_uuid=project.uuid)


@login_required
@ensure_csrf_cookie
def overview(request, project_uuid):
    project, role = _get_project_or_404(request.user, project_uuid)
    _record_visit(request.user, project_uuid)
    context = _base_context(request, project, role, VIEW_OVERVIEW)
    counts = project.tasks.aggregate(
        board_count=Count(
            "uuid", filter=Q(status__category=TaskStatus.Category.ACTIVE)
        ),
        backlog_count=Count(
            "uuid", filter=Q(status__category=TaskStatus.Category.BACKLOG)
        ),
        done_count=Count("uuid", filter=Q(status__category=TaskStatus.Category.DONE)),
    )
    context.update(counts)
    epics = list(epics_with_progress(project))
    context["open_epics"] = [e for e in epics if not e.is_closed]
    context["closed_epic_count"] = len([e for e in epics if e.is_closed])
    context["recent_events"] = events_for_project(request.user, project)
    return _render_project_view(request, context)


def _get_project_or_404(user, project_uuid):
    # Read before the project and everything the view loads after it: the
    # page then shows every change up to this revision, and its live updates
    # skip the events it already covers.
    revision = project_revision(project_uuid)
    # created_by is rendered by the overview card; joining it here spares
    # every project view a lazy fetch.
    project = get_object_or_404(
        Project.objects.select_related("created_by"), uuid=project_uuid
    )
    role = get_project_role(user, project)
    if role is None:
        raise Http404
    project.page_revision = settle_revision(project.uuid, revision)
    return project, role


def _sidebar_projects(user):
    return (
        Project.objects.filter(uuid__in=user_project_ids(user))
        .annotate(
            open_task_count=Count(
                "tasks",
                filter=~Q(tasks__status__category=TaskStatus.Category.DONE),
            )
        )
        .order_by(
            Case(
                When(type=Project.Type.PERSONAL, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            "name",
        )
    )


def _sidebar_counts(project):
    """Whole-project counts, never the filtered slice a view renders."""
    return project.tasks.aggregate(
        backlog=Count("uuid", filter=Q(status__category=TaskStatus.Category.BACKLOG)),
        open=Count("uuid", filter=~Q(status__category=TaskStatus.Category.DONE)),
    )


def _deep_link_panel(request, project, role, members):
    """Panel context for a valid ?task= deep link (UUID or WR-42), else empty."""
    raw = (request.GET.get("task") or "").strip()
    if not raw:
        return {}
    qs = project.tasks.select_related("status", "created_by", "epic").prefetch_related(
        "assignees", "labels"
    )
    task_uuid = parse_uuid_or_none(raw)
    if task_uuid is not None:
        task = qs.filter(uuid=task_uuid).first()
    else:
        task = _task_by_reference(qs, project, raw)
    if task is None:
        return {}
    return _task_panel_context(request.user, project, role, task, members=members)


def _task_by_reference(qs, project, raw):
    """Resolve WR-42 within *project*. A key mismatch or unknown number
    resolves to nothing, mirroring the unknown-UUID behavior so existence
    is never leaked."""
    match = REFERENCE_RE.match(raw)
    if match is None or match.group(1).upper() != project.key:
        return None
    return qs.filter(number=int(match.group(2))).first()


# The icon of each priority in the pickers, with its colour class.
_PRIORITY_ICONS = {
    Task.Priority.URGENT: ("flame", "text-error"),
    Task.Priority.HIGH: ("arrow-up", "text-warning"),
    Task.Priority.MEDIUM: ("equal", "text-info"),
    Task.Priority.LOW: ("arrow-down", "opacity-60"),
}


def _priorities_data():
    """The priorities the pickers offer, most urgent first."""
    return [
        {
            "value": priority.value,
            "label": str(priority.label),
            "icon": _PRIORITY_ICONS[priority][0],
            "icon_class": _PRIORITY_ICONS[priority][1],
        }
        for priority in PRIORITIES_BY_URGENCY
    ]


def _base_context(request, project, role, view):
    statuses = list(project.statuses.order_by("position", "created_at"))
    members = project.members.filter(left_at__isnull=True).select_related("user")
    context = {
        "project": project,
        "role": role,
        "view": view,
        "writable": not project.is_archived,
        # Whether rows and cards offer to complete a task in one click.
        "can_complete": ProjectActionRegistry.is_action_available(
            "move",
            request.user,
            Task(project=project),
            role=role,
            archived=project.is_archived,
        ),
        "today": timezone.localdate(),
        "statuses": statuses,
        # In both render paths: the task dialog and the open panel sit outside
        # #project-content, and their status list follows each swap.
        "statuses_data": _statuses_data(statuses),
        "members": members,
        "labels_data": [
            {"uuid": str(label.uuid), "name": label.name, "color": label.color}
            for label in project.labels.all()
        ],
        "epics_data": _epics_data(project),
        "priorities_data": _priorities_data(),
        # What the page listens to, to follow changes made elsewhere.
        "project_event_types": sorted(event_registry.types_of(SLUG)),
        # In both render paths: the sidebar sits outside #project-content,
        # so every swap carries fresh counts for the shell to pick up after
        # a task moved in or out of the backlog.
        "sidebar_counts": _sidebar_counts(project),
        # In both render paths: the header bell re-renders on every
        # alpine-ajax view swap and must reflect the current state.
        "notification_level": {
            "override": ProjectNotificationLevel.objects.filter(
                project=project, user=request.user
            )
            .values_list("level", flat=True)
            .first()
            or "",
            "module_level": module_level(request.user),
        },
    }
    if not request.headers.get("X-Alpine-Request"):
        # Resolved once and handed down to the deep-link panel: project_users
        # costs two queries and the panel needs the same list.
        project_members = project_users(project)
        context["members_data"] = UserSummarySerializer(project_members, many=True).data
        context["projects"] = _sidebar_projects(request.user)
        context["projects_prefs"] = {
            "reminder_hour": reminder_hour(request.user),
            "notify_level": module_level(request.user),
            "auto_watch": bool(
                get_setting(request.user, "projects", "auto_watch", default=True)
            ),
        }
        context["reminder_hours"] = [(h, f"{h:02d}:00") for h in range(24)]
        context.update(_deep_link_panel(request, project, role, project_members))
    return context


def _statuses_data(statuses):
    return [
        {
            "uuid": str(status.uuid),
            "name": status.name,
            "category": status.category,
            "color": status.color,
        }
        for status in statuses
    ]


def _epics_data(project):
    # is_closed rides along so the pickers can offer open epics only while
    # closed ones still resolve to a name and color on cards and chips.
    return [
        {
            "uuid": str(epic.uuid),
            "name": epic.name,
            "color": epic.color,
            "is_closed": epic.is_closed,
            "target_date": epic.target_date.isoformat() if epic.target_date else "",
        }
        for epic in project.epics.all()
    ]


def _filtered_tasks(request, qs):
    """Apply the shared task filters and the render cap to a task queryset.

    Returns (tasks, truncated); the one extra fetched row is what detects
    truncation without a COUNT query.
    """
    qs = filter_tasks(qs, request).distinct()
    tasks = list(qs[: TASK_RENDER_LIMIT + 1])
    return tasks[:TASK_RENDER_LIMIT], len(tasks) > TASK_RENDER_LIMIT


def _estimate_totals(request, project, qs):
    """Per-status estimate sums for the tasks of *qs* matching the filters.

    Aggregated over the full filtered queryset, not the rendered slice, so
    the totals stay true past the render cap. The uuid subquery flattens the
    M2M joins the filters may add - summing over duplicated rows would
    inflate the totals. A status whose tasks are all unestimated maps to
    None; callers fall back to 0.
    """
    if not project.estimate_unit:
        return {}
    filtered = filter_tasks(qs, request).values("uuid")
    return dict(
        project.tasks.filter(uuid__in=filtered)
        .values_list("status_id")
        .annotate(total=Sum("estimate"))
        .values_list("status_id", "total")
    )


def _record_visit(user, project_uuid):
    set_setting(user, "projects", "last_project", str(project_uuid))


def _render_project_view(request, context):
    if request.headers.get("X-Alpine-Request"):
        return render(request, "projects/ui/partials/_content.html", context)
    return render(request, "projects/ui/project.html", context)


# Activity rows the task panel lists, newest first.
PANEL_EVENT_LIMIT = 20


def _task_panel_context(user, project, role, task, *, members=None):
    visible_events = task.events.filter(visible_task_events_q(user))
    events = [
        serialize_task_event(ev)
        for ev in visible_events.select_related("actor", "project")[:PANEL_EVENT_LIMIT]
    ]
    event_count = len(events)
    if event_count == PANEL_EVENT_LIMIT:
        event_count = visible_events.count()
    for event in events:
        event["source_color"] = registry.get("projects").color
    annotate_time_ago(events)
    action_ids = [
        action["id"]
        for action in ProjectActionRegistry.get_available_actions(
            user, task, role=role, archived=project.is_archived
        )
    ]
    # Same send-time scope as the notification fan-out: watchers who lost
    # project or group access keep their row but are not shown.
    if members is None:
        members = project_users(project)
    allowed_ids = {u.pk for u in members if u.is_active}
    watch_rows = [
        w for w in task.watchers.select_related("user") if w.user_id in allowed_ids
    ]
    mine = next((w for w in watch_rows if w.user_id == user.pk), None)
    return {
        "panel_task": task,
        "panel_events": events,
        "panel_event_count": event_count,
        "panel_action_ids": action_ids,
        "panel_watch_state": (
            "" if mine is None else ("muted" if mine.muted else "watching")
        ),
        "panel_watchers": [
            {"id": w.user_id, "username": w.user.username}
            for w in watch_rows
            if not w.muted
        ],
        "panel_can_comment": "comment" in action_ids,
        "panel_comment_count": task.comments.filter(deleted_at__isnull=True).count(),
        "panel_attachments": TaskAttachmentSerializer(
            task.attachments.select_related("added_by"), many=True
        ).data,
        "panel_description_html": render_task_description(task.description, user),
        "panel_links": TaskLinkSerializer(links_for_task(user, task), many=True).data,
        "panel_file_links": TaskFileLinkSerializer(
            file_links_for_task(task), many=True
        ).data,
        "panel_task_data": {
            "uuid": str(task.uuid),
            "project": str(project.uuid),
            "links_url": reverse("project-task-links", args=[task.uuid]),
            "file_links_url": reverse("project-task-file-links", args=[task.uuid]),
            "link_search_url": reverse("project-all-tasks"),
            "title": task.title,
            "description": task.description,
            "status": str(task.status_id),
            "priority": task.priority,
            "due_date": task.due_date.isoformat() if task.due_date else "",
            "start_date": task.start_date.isoformat() if task.start_date else "",
            "estimate": format_estimate(task.estimate),
            "assignees": [u.pk for u in task.assignees.all()],
            "assignee_users": [
                {"id": u.pk, "username": u.username} for u in task.assignees.all()
            ],
            "labels": [str(label.uuid) for label in task.labels.all()],
            "epic": str(task.epic_id) if task.epic_id else "",
            "subtasks": [
                {"uuid": str(s.uuid), "title": s.title, "is_done": s.done}
                for s in task.subtasks.all()
            ],
            "subtasks_url": reverse("project-task-subtasks", args=[task.uuid]),
        },
    }


@login_required
def task_panel(request, project_uuid, task_uuid):
    project, role = _get_project_or_404(request.user, project_uuid)
    task = get_object_or_404(
        project.tasks.select_related("status", "created_by", "epic").prefetch_related(
            "assignees", "labels"
        ),
        uuid=task_uuid,
    )
    context = {
        "project": project,
        "role": role,
        "writable": not project.is_archived,
        "statuses_data": _statuses_data(
            project.statuses.order_by("position", "created_at")
        ),
        "labels_data": [
            {"uuid": str(label.uuid), "name": label.name, "color": label.color}
            for label in project.labels.all()
        ],
        "epics_data": _epics_data(project),
        "priorities_data": _priorities_data(),
    }
    context.update(_task_panel_context(request.user, project, role, task))
    return render(request, "projects/ui/partials/task_panel.html", context)


@login_required
def task_card(request, project_uuid, task_uuid):
    """Compact task card for the hover popover (calendar overlay, and any
    other surface that shows a task it cannot render in full)."""
    project, _role = _get_project_or_404(request.user, project_uuid)
    task = get_object_or_404(
        project.tasks.select_related("status", "epic").prefetch_related(
            "assignees", "labels"
        ),
        uuid=task_uuid,
    )
    return render(
        request,
        "projects/ui/partials/_task_popover_card.html",
        {
            "project": project,
            "task": task,
            "assignees": list(task.assignees.all())[:5],
            "today": timezone.localdate(),
        },
    )


def _switchable_sprints(request, sprints_qs):
    """The sprints a switcher offers and the one ``?sprint=`` picks.

    Returns ``(sprints, switchable, selected)``: every sprint oldest first,
    the switchable ones - active first, then closed history newest first,
    so a retrospective opens the last sprint rather than sprint 1 - and the
    switchable sprint the query names, or None. Planned sprints have no
    board and no burndown yet, so they stay out of the switcher; each
    caller applies its own fallback when nothing was picked.
    """
    sprints = list(sprints_qs.order_by("created_at"))
    active = [s for s in sprints if s.state == Sprint.State.ACTIVE]
    closed = [s for s in sprints if s.state == Sprint.State.CLOSED]
    switchable = active + closed[::-1]
    selected = None
    param = parse_uuid_or_none(request.GET.get("sprint") or "")
    if param is not None:
        selected = next((s for s in switchable if s.uuid == param), None)
    return sprints, switchable, selected


def _sprint_context(request, project):
    """Sprint switcher context for the scrum board.

    The selection comes from ``?sprint=`` (active or closed sprints only -
    a planned sprint has no board yet), defaulting to the running sprint.
    No selectable sprint at all renders the empty state instead of the
    columns, and a closed selection renders read-only.
    """
    if project.type != Project.Type.SCRUM:
        return {}
    sprints, switchable, selected = _switchable_sprints(
        request, project.sprints.annotate(task_count=Count("tasks"))
    )
    if selected is None:
        selected = next((s for s in sprints if s.state == Sprint.State.ACTIVE), None)
    context = {
        "sprints": switchable,
        "has_closed_sprints": any(s.state == Sprint.State.CLOSED for s in sprints),
        "selected_sprint": selected,
        "sprint_read_only": selected is not None
        and selected.state == Sprint.State.CLOSED,
        "planned_sprints": [s for s in sprints if s.state == Sprint.State.PLANNED],
    }
    if selected is not None:
        # Read fresh by completeSprint() at dialog time: the island re-renders
        # with every board swap, unlike the page-load data islands.
        context["sprint_data"] = {
            "uuid": str(selected.uuid),
            "name": selected.name,
            "state": selected.state,
            "unfinished_count": selected.tasks.exclude(
                status__category=TaskStatus.Category.DONE
            ).count(),
            "planned": [
                {"uuid": str(s.uuid), "name": s.name}
                for s in context["planned_sprints"]
            ],
        }
    return context


@login_required
@ensure_csrf_cookie
def board(request, project_uuid):
    project, role = _get_project_or_404(request.user, project_uuid)
    _record_visit(request.user, project_uuid)
    context = _base_context(request, project, role, VIEW_BOARD)
    context.update(_sprint_context(request, project))
    board_tasks = project.tasks.exclude(status__category=TaskStatus.Category.BACKLOG)
    if project.type == Project.Type.SCRUM:
        if context["selected_sprint"] is not None:
            board_tasks = board_tasks.filter(sprint=context["selected_sprint"])
        else:
            # No sprint to show: the template renders the empty state, and
            # an unfiltered queryset must not leak into the columns.
            board_tasks = board_tasks.none()
    tasks_qs = annotate_blocked(
        board_tasks.select_related("status", "epic")
        .prefetch_related("assignees", "labels")
        # distinct=True: the task filters may join M2Ms, and duplicated rows
        # would otherwise inflate the checklist counters on the cards.
        .annotate(
            subtask_count=Count("subtasks", distinct=True),
            subtask_done_count=Count(
                "subtasks", filter=Q(subtasks__done=True), distinct=True
            ),
        )
        .order_by("position", "created_at"),
        request.user,
    )
    hidden_counts = {}
    # A closed sprint is browsed as history: retention hiding would blank
    # out exactly the done tasks the reader came to see.
    if project.done_retention_days is not None and not context.get("sprint_read_only"):
        cutoff = timezone.now() - timedelta(days=project.done_retention_days)
        # completed_at__lt is null-safe: a done task missing its timestamp
        # never matches and stays visible.
        expired = Q(status__category=TaskStatus.Category.DONE, completed_at__lt=cutoff)
        hidden_counts = dict(
            board_tasks.filter(expired)
            .values_list("status_id")
            .annotate(n=Count("uuid"))
            .values_list("status_id", "n")
        )
        tasks_qs = tasks_qs.exclude(expired)
    try:
        tasks, truncated = _filtered_tasks(request, tasks_qs)
        estimate_totals = _estimate_totals(request, project, tasks_qs)
    except InvalidTaskFilter as exc:
        return HttpResponseBadRequest(f"Invalid {exc.field} parameter.")
    context["filters_active"] = task_filters_active(request.GET)
    context["tasks_truncated"] = truncated
    context["task_render_limit"] = TASK_RENDER_LIMIT
    tasks_by_status = defaultdict(list)
    for task in tasks:
        tasks_by_status[task.status_id].append(task)
    context["columns"] = [
        {
            "status": s,
            "tasks": tasks_by_status[s.pk],
            "hidden_count": hidden_counts.get(s.pk, 0),
            "estimate_total": estimate_totals.get(s.pk) or 0,
        }
        for s in context["statuses"]
        if s.category != TaskStatus.Category.BACKLOG
    ]
    return _render_project_view(request, context)


@login_required
@ensure_csrf_cookie
def backlog(request, project_uuid):
    project, role = _get_project_or_404(request.user, project_uuid)
    _record_visit(request.user, project_uuid)
    context = _base_context(request, project, role, VIEW_BACKLOG)
    backlog_statuses = [
        s for s in context["statuses"] if s.category == TaskStatus.Category.BACKLOG
    ]
    context["backlog_status"] = backlog_statuses[0] if backlog_statuses else None
    if project.type == Project.Type.SCRUM:
        planning_sprints = list(
            project.sprints.exclude(state=Sprint.State.CLOSED).order_by("created_at")
        )
        context["planning_sprints"] = planning_sprints
        has_active_sprint = any(
            s.state == Sprint.State.ACTIVE for s in planning_sprints
        )
        # Gates the per-row board shortcut (the bulk bar is sprint-only on
        # scrum): without a running sprint the board shows nothing, so
        # sending a task there would make it invisible.
        context["hide_send_to_board"] = not has_active_sprint
        # ?sprint= scopes the list like the board switcher: an open sprint's
        # UUID, or the literal "none" for the unplanned pool. Anything else
        # (closed, foreign, malformed) falls back to the whole backlog.
        scope_param = request.GET.get("sprint") or ""
        if scope_param == "none":
            context["backlog_scope"] = "none"
        else:
            parsed = parse_uuid_or_none(scope_param)
            context["backlog_scope"] = next(
                (s for s in planning_sprints if s.uuid == parsed), None
            )
    backlog_qs = (
        project.tasks.filter(status__category=TaskStatus.Category.BACKLOG)
        .select_related("status", "epic", "sprint")
        .prefetch_related("assignees", "labels")
        .order_by("position", "created_at")
    )
    if context.get("backlog_scope") == "none":
        backlog_qs = backlog_qs.filter(sprint__isnull=True)
    elif context.get("backlog_scope"):
        backlog_qs = backlog_qs.filter(sprint=context["backlog_scope"])
    try:
        backlog_tasks, truncated = _filtered_tasks(request, backlog_qs)
        estimate_totals = _estimate_totals(request, project, backlog_qs)
    except InvalidTaskFilter as exc:
        return HttpResponseBadRequest(f"Invalid {exc.field} parameter.")
    context["backlog_tasks"] = backlog_tasks
    context["estimate_total"] = sum(
        total for total in estimate_totals.values() if total
    )
    context["filters_active"] = task_filters_active(request.GET)
    context["tasks_truncated"] = truncated
    context["task_render_limit"] = TASK_RENDER_LIMIT
    return _render_project_view(request, context)


@login_required
@ensure_csrf_cookie
def all_tasks(request, project_uuid):
    project, role = _get_project_or_404(request.user, project_uuid)
    _record_visit(request.user, project_uuid)
    context = _base_context(request, project, role, VIEW_TASKS)
    try:
        all_tasks_list, truncated = _filtered_tasks(
            request,
            project.tasks.select_related("status", "epic", "sprint")
            .prefetch_related("assignees", "labels")
            .order_by(
                "status__position", "status__created_at", "position", "created_at"
            ),
        )
    except InvalidTaskFilter as exc:
        return HttpResponseBadRequest(f"Invalid {exc.field} parameter.")
    context["all_tasks"] = all_tasks_list
    context["filters_active"] = task_filters_active(request.GET)
    context["tasks_truncated"] = truncated
    context["task_render_limit"] = TASK_RENDER_LIMIT
    return _render_project_view(request, context)


SCALE_OPTIONS = [
    ("week", pgettext_lazy("timeline scale", "Week")),
    ("month", pgettext_lazy("timeline scale", "Month")),
    ("quarter", pgettext_lazy("timeline scale", "Quarter")),
]


@login_required
@ensure_csrf_cookie
def timeline(request, project_uuid):
    project, role = _get_project_or_404(request.user, project_uuid)
    _record_visit(request.user, project_uuid)
    context = _base_context(request, project, role, VIEW_TIMELINE)
    scale = coerce_scale(request.GET.get("scale"))
    try:
        tasks, truncated = _filtered_tasks(
            request,
            project.tasks.select_related("project", "status", "epic"),
        )
    except InvalidTaskFilter as exc:
        return HttpResponseBadRequest(f"Invalid {exc.field} parameter.")
    epics = list(epics_with_progress(project))
    sprints = list(project.sprints.all()) if project.type == Project.Type.SCRUM else []
    result = build_timeline(
        tasks,
        epics,
        sprints,
        scale=scale,
        today=context["today"],
    )
    has_rows = any(group["rows"] for group in result["groups"])
    context.update(
        {
            "scale": scale,
            "scale_options": [
                (value, label, _with_param(request, "scale", value))
                for value, label in SCALE_OPTIONS
            ],
            "timeline": result,
            "timeline_is_empty": not has_rows and not epics and not result["bands"],
            "timeline_chart": gantt_chart(
                result["start"],
                result["end"],
                scale,
                result["groups"],
                result["markers"],
                result["bands"],
                context["today"],
            ),
            "filters_active": task_filters_active(request.GET),
            "tasks_truncated": truncated,
            "task_render_limit": TASK_RENDER_LIMIT,
        }
    )
    return _render_project_view(request, context)


def _with_param(request, key, value):
    """The current URL with one query parameter replaced, every other one
    kept, so a zoom or grouping change never drops the active filters."""
    params = request.GET.copy()
    params[key] = value
    return f"{request.path}?{params.urlencode()}"


@login_required
@ensure_csrf_cookie
def analytics(request, project_uuid):
    project, role = _get_project_or_404(request.user, project_uuid)
    _record_visit(request.user, project_uuid)
    context = _base_context(request, project, role, VIEW_ANALYTICS)
    flow = weekly_flow(project)
    summary = flow_summary(flow)
    distribution = {
        key: _with_bar_maximum(entries)
        for key, entries in open_task_distribution(project).items()
    }
    open_count = sum(entry["count"] for entry in distribution["by_priority"])
    context.update(
        {
            "flow_summary": summary,
            "flow_chart": column_chart(
                [_day_label(row["week_start"]) for row in flow],
                [
                    {
                        "name": pgettext("tasks chart series", "Created"),
                        "css_class": "fill-info",
                        "values": [row["created"] for row in flow],
                    },
                    {
                        "name": pgettext("tasks chart series", "Completed"),
                        "css_class": "fill-success",
                        "values": [row["completed"] for row in flow],
                    },
                ],
            ),
            "distribution": distribution,
            "open_count": open_count,
        }
    )
    # One read of the event log serves every report on the page.
    log = EventLog(project)
    if project.type == Project.Type.SCRUM:
        context.update(_sprint_reports_context(request, project, log))
    # A board with nothing open and no movement in the window has nothing
    # to chart - unless it is a scrum project whose sprint history is
    # older than the window: velocity is still worth showing.
    context["is_empty"] = (
        open_count == 0
        and summary["created"] == 0
        and summary["completed"] == 0
        and not context.get("report_sprints")
    )
    if not context["is_empty"]:
        context.update(_flow_reports_context(project, log))
    return _render_project_view(request, context)


def _flow_reports_context(project, log):
    """Cycle/lead time and cumulative flow, both replayed from the event log."""
    durations = task_durations(project, log=log)
    buckets = duration_buckets(durations)
    flow = cumulative_flow(project, log=log)
    return {
        "duration_stats": duration_summary(durations),
        "duration_chart": column_chart(
            buckets["labels"],
            [
                {
                    "name": pgettext("chart series", "Lead time"),
                    "css_class": "fill-info",
                    "values": buckets["lead"],
                },
                {
                    "name": pgettext("chart series", "Cycle time"),
                    "css_class": "fill-success",
                    "values": buckets["cycle"],
                },
            ],
        ),
        # Done at the bottom, backlog on top: the band a task crosses when
        # it progresses is the one below it, so work flows downwards.
        "cumulative_flow_chart": line_chart(
            [_day_label(row["date"]) for row in flow],
            [
                {
                    "name": pgettext("status category", "Done"),
                    "css_class": "stroke-success",
                    "fill_class": "fill-success",
                    "values": [row["done"] for row in flow],
                },
                {
                    "name": pgettext("status category", "Active"),
                    "css_class": "stroke-info",
                    "fill_class": "fill-info",
                    "values": [row["active"] for row in flow],
                },
                {
                    "name": pgettext("status category", "Backlog"),
                    "css_class": "stroke-neutral",
                    "fill_class": "fill-neutral",
                    "values": [row["backlog"] for row in flow],
                },
            ],
            stacked=True,
        ),
    }


def _sprint_reports_context(request, project, log):
    """Burndown of the sprint picked with ``?sprint=`` (the running one by
    default, else the latest closed) and velocity over the closed sprints."""
    _, switchable, selected = _switchable_sprints(request, project.sprints)
    if selected is None and switchable:
        selected = switchable[0]
    context = {"report_sprints": switchable, "report_sprint": selected}
    burndown = (
        sprint_burndown(project, selected, log=log) if selected is not None else None
    )
    if burndown is not None:
        context["burndown"] = burndown
        context["burndown_chart"] = line_chart(
            [_day_label(day["date"]) for day in burndown["days"]],
            [
                {
                    "name": pgettext("burndown series", "Ideal"),
                    "css_class": "stroke-base-content",
                    "dashed": True,
                    "values": [_plain_number(day["ideal"]) for day in burndown["days"]],
                },
                {
                    "name": pgettext("burndown series", "Remaining"),
                    "css_class": "stroke-module",
                    "fill_class": "fill-module",
                    "values": [
                        _plain_number(day["remaining"]) for day in burndown["days"]
                    ],
                },
            ],
        )
    velocity = sprint_velocity(project, log=log)
    context.update(
        {
            "velocity": velocity,
            "velocity_summary": velocity_summary(velocity),
            "velocity_unit": project.estimate_unit or "tasks",
            "velocity_chart": column_chart(
                [row["sprint"].name for row in velocity],
                [
                    {
                        "name": pgettext("velocity chart series", "Completed"),
                        "css_class": "fill-module",
                        "values": [_plain_number(row["completed"]) for row in velocity],
                    },
                    {
                        "name": pgettext("velocity chart series", "3-sprint average"),
                        "css_class": "fill-neutral",
                        "values": [_plain_number(row["average"]) for row in velocity],
                    },
                ],
            ),
        }
    )
    return context


def _day_label(date):
    # Translators: a PHP-style date format (Django's date filter) for a day
    # on a chart axis, e.g. "Oct 05".
    return format_date(date, pgettext("chart day label format", "M d"))


def _plain_number(value):
    """Chart-friendly number: Decimals as float because the chart geometry
    mixes them with floats. None passes through as a gap."""
    return None if value is None else float(value)


def _with_bar_maximum(entries):
    """Bar widths are relative to the busiest row, and {% widthratio %}
    cannot compute that itself. Floors at 1 so an all-zero breakdown
    divides safely."""
    top = max((entry["count"] for entry in entries), default=0)
    return [{**entry, "max_count": top or 1} for entry in entries]


@login_required
@ensure_csrf_cookie
def settings_view(request, project_uuid):
    """Admin-only settings; 404 for everyone else so nothing leaks."""
    project, role = _get_project_or_404(request.user, project_uuid)
    if role != ProjectMember.Role.ADMIN:
        raise Http404
    _record_visit(request.user, project_uuid)
    context = _base_context(request, project, role, VIEW_SETTINGS)
    counts = dict(
        project.tasks.values_list("status_id")
        .annotate(n=Count("uuid"))
        .values_list("status_id", "n")
    )
    context["columns_data"] = [
        {
            "uuid": str(s.uuid),
            "name": s.name,
            "category": s.category,
            "color": s.color,
            "task_count": counts.get(s.pk, 0),
        }
        for s in context["statuses"]
    ]
    context["project_data"] = {
        "name": project.name,
        "description": project.description,
        "key": project.key,
        "done_retention_days": project.done_retention_days,
        "estimate_unit": project.estimate_unit,
        "groups": [
            {"id": group.pk, "name": group.name}
            for group in project.groups.order_by("name")
        ],
        "type": project.type,
        "archived": project.is_archived,
    }
    context["board_models"] = BOARD_MODELS
    context["retention_presets"] = Project.DONE_RETENTION_PRESETS
    return _render_project_view(request, context)


def _attachment_content_url(attachment):
    return reverse("project-attachment-content", args=[attachment.uuid])


@login_required
def view_attachment(request, attachment_uuid):
    """Render viewer HTML for a task attachment (read-only)."""
    attachment = (
        TaskAttachment.objects.select_related("task")
        .filter(uuid=attachment_uuid)
        .first()
    )
    if attachment is None or attachment.task.project_id not in user_project_ids(
        request.user
    ):
        raise Http404

    from django.http import HttpResponse

    from workspace.files.ui.viewers import (
        AttachmentItem,
        render_viewer_panel,
        viewer_class_for,
    )

    item = AttachmentItem(attachment)
    # A pinned viewer wins; an unknown pin degrades to content-based
    # resolution rather than breaking the modal.
    ViewerClass = viewer_class_for(item)
    if not ViewerClass:
        return HttpResponse(
            render_viewer_panel(
                '<div class="p-8 text-center text-error">'
                + escape(
                    gettext("No viewer available for %(type)s")
                    % {"type": attachment.type}
                )
                + "</div>",
                request,
            ),
            status=400,
        )

    viewer = ViewerClass(item)
    viewer._user_can_edit = False
    viewer._content_url = _attachment_content_url(attachment)
    return HttpResponse(render_viewer_panel(viewer.render(request), request))
