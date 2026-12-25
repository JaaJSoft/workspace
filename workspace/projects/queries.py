from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import (
    Case,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Value,
    When,
)
from django.utils import timezone

from workspace.common.datetimes import earliest_local_date

from .models import (
    Project,
    ProjectMember,
    Task,
    TaskEvent,
    TaskReminder,
    TaskStatus,
    TaskWatcher,
)

PRIORITIES_BY_URGENCY = list(reversed(Task.Priority))

# CharField priorities don't sort by urgency ('high' < 'urgent' alphabetically),
# so ordering needs an explicit rank. Lower rank = more urgent.
PRIORITY_RANK = Case(
    *(
        When(priority=priority, then=Value(rank))
        for rank, priority in enumerate(PRIORITIES_BY_URGENCY)
    ),
    output_field=IntegerField(),
)


def user_project_ids(user, *, role=None):
    """Return project UUIDs the user can access.

    ``role=None`` means any access: an active individual membership or
    membership of one of the project's attached auth.Groups.
    ``role='admin'`` narrows to projects where the user is an active admin
    member; group access never grants admin.

    Built as a UNION of two independently indexed queries for the same
    reason as ``calendar.queries.visible_calendar_ids``: an OR whose branch
    crosses a join defeats per-branch index use. The empty ``order_by()``
    is required on each branch (ORDER BY is invalid inside a compound
    subquery) and on the combined queryset (a combined queryset falls back
    to the first arm's ``Meta.ordering``; ``ProjectMember`` has none today,
    but the fallback would break the single-column result set the moment it
    grows one - see ``visible_calendar_ids``). UNION also dedups a project
    reachable through several of the user's groups.
    """
    memberships = ProjectMember.objects.filter(user=user, left_at__isnull=True)
    if role is not None:
        memberships = memberships.filter(role=role)
        return memberships.values_list("project_id", flat=True)
    member_ids = memberships.order_by().values_list("project_id", flat=True)
    group_ids = (
        Project.objects.filter(groups__in=user.groups.all())
        .order_by()
        .values_list("uuid", flat=True)
    )
    return list(member_ids.union(group_ids).order_by())


def visible_tasks(user):
    """The tasks of every project *user* can open, archived ones included."""
    return Task.objects.filter(project_id__in=user_project_ids(user))


_LINK_EVENT_TYPES = (TaskEvent.Type.LINKED, TaskEvent.Type.UNLINKED)


def visible_task_events_q(user):
    """Q filter on TaskEvent: the events *user* may read.

    An event is readable in a project the user can access. A link event also
    names the task at the other end of the link (its reference in
    ``to_value``), so it additionally needs that task's project - recorded in
    ``from_ref`` - to be accessible: the same rule ``links_for_task`` applies
    to the live link, whose existence must not leak. A link event whose other
    end was never resolved (``from_ref`` null) is hidden from everyone, since
    nobody can tell who may read it.
    """
    project_ids = user_project_ids(user)
    return Q(project_id__in=project_ids) & (
        ~Q(type__in=_LINK_EVENT_TYPES) | Q(from_ref__in=project_ids)
    )


def personal_project_ids(user):
    """UUID of the user's personal project, as a queryset of at most one row."""
    return Project.objects.filter(
        created_by=user, type=Project.Type.PERSONAL
    ).values_list("uuid", flat=True)


def due_open_tasks():
    """Open tasks across all projects due by tomorrow with someone to remind.

    Feeds the due-task notification cron: archived projects are excluded
    because nobody can act on their tasks anymore. The horizon runs one day
    past the server's date because a recipient's local date can be ahead of
    it - the cron re-checks each task against each recipient's timezone.
    Access is not filtered here - the cron resolves each task's audience per
    project.

    A task overdue in every timezone is left out once its assignees and its
    watchers were all told: a forgotten one would otherwise be read again
    every hour for as long as it stays open.
    """
    told = Exists(
        TaskReminder.objects.filter(
            task=OuterRef("task"),
            user=OuterRef("user"),
            kind=TaskReminder.Kind.OVERDUE,
            due_date=OuterRef(OuterRef("due_date")),
        )
    )
    watchers = TaskWatcher.objects.filter(task=OuterRef("task"), user=OuterRef("user"))
    assignee_to_tell = Task.assignees.through.objects.filter(
        ~Exists(watchers.filter(muted=True)), ~told, task=OuterRef("pk")
    )
    watcher_to_tell = TaskWatcher.objects.filter(
        ~told, task=OuterRef("pk"), muted=False
    )
    return (
        Task.objects.filter(
            Q(due_date__gte=earliest_local_date())
            | Exists(assignee_to_tell)
            | Exists(watcher_to_tell),
            project__archived_at__isnull=True,
            due_date__lte=timezone.localdate() + timedelta(days=1),
        )
        .exclude(status__category=TaskStatus.Category.DONE)
        .select_related("project")
    )


def assigned_open_tasks(user):
    """Open tasks assigned to *user*, most urgent first.

    Accessible, non-archived projects only, without a due-date cutoff:
    this feeds the dashboard task list, which also shows upcoming and
    undated work. Ordered by due
    date (overdue first, undated last), then priority, then age. Project
    and status are joined for ``task.reference`` and status display.
    """
    return (
        Task.objects.filter(
            assignees=user,
            project_id__in=user_project_ids(user),
            project__archived_at__isnull=True,
        )
        .exclude(status__category=TaskStatus.Category.DONE)
        .select_related("project", "status")
        .annotate(priority_rank=PRIORITY_RANK)
        .order_by(F("due_date").asc(nulls_last=True), "priority_rank", "created_at")
    )


def project_users(project):
    """Users who can access *project*: active individual members plus
    members of the attached auth.Groups, deduplicated, sorted by username.

    The reverse direction of ``user_project_ids``; keep the two in sync.
    """
    memberships = ProjectMember.objects.filter(
        project=project, left_at__isnull=True
    ).select_related("user")
    users = {m.user_id: m.user for m in memberships}
    group_users = (
        get_user_model()
        .objects.filter(groups__in=project.groups.all())
        .exclude(pk__in=users.keys())
        .distinct()
    )
    for user in group_users:
        users[user.pk] = user
    return sorted(users.values(), key=lambda u: u.username.lower())


def project_users_qs(project):
    """``project_users`` as a queryset, for a field that accepts one of them."""
    return (
        get_user_model()
        .objects.filter(
            Q(
                project_memberships__project=project,
                project_memberships__left_at__isnull=True,
            )
            | Q(groups__projects=project)
        )
        .distinct()
    )


def get_project_role(user, project):
    """Return the user's role on *project*: 'admin', 'member', or None.

    An active membership row wins over group access; group access grants
    'member' only.
    """
    return project_roles(user, [project])[project.pk]


def project_roles(user, projects):
    """``get_project_role`` for each of *projects* -> {project pk: role},
    in two queries at most whatever their number."""
    roles = dict.fromkeys(project.pk for project in projects)
    roles.update(
        ProjectMember.objects.filter(
            project__in=list(roles), user=user, left_at__isnull=True
        ).values_list("project_id", "role")
    )
    without_membership = [pk for pk, role in roles.items() if role is None]
    if without_membership:
        through_groups = Project.groups.through.objects.filter(
            project__in=without_membership, group__in=user.groups.all()
        ).values_list("project_id", flat=True)
        roles.update(dict.fromkeys(through_groups, ProjectMember.Role.MEMBER))
    return roles
