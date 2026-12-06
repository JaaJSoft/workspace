from django.db import IntegrityError, transaction
from django.utils import timezone, translation
from django.utils.translation import gettext, gettext_noop, pgettext

from workspace.core.events import emit
from workspace.users.services.settings import get_user_language

from ..events import ProjectCreated, ProjectDeleted, ProjectUpdated
from ..models import Project, ProjectMember, TaskStatus
from .announcements import announce, project_readers
from .links import announce_links_going_with
from .references import generate_base_key, personal_key_base, unique_project_key
from .rows import write_columns

# Colors come from the shared tag-chip palette (TAG_CHIP_COLORS) so the
# column settings picker highlights them as the selected swatch. The names
# are written in the creator's language when the project is created, and are
# plain data from then on: a column is never renamed when someone reads it.
DEFAULT_STATUSES = [
    (gettext_noop("Backlog"), TaskStatus.Category.BACKLOG, "#a855f7"),
    (gettext_noop("To do"), TaskStatus.Category.ACTIVE, "#3b82f6"),
    (gettext_noop("In progress"), TaskStatus.Category.ACTIVE, "#eab308"),
    (gettext_noop("Done"), TaskStatus.Category.DONE, "#22c55e"),
]


def create_project(
    user,
    *,
    name,
    description="",
    groups=None,
    project_type=Project.Type.KANBAN,
    key_base=None,
    done_retention_days=None,
    estimate_unit="",
    archived=False,
):
    """Create a project with its key, default statuses and creator as admin.

    *key_base* overrides the key seed for projects whose display name is
    not distinctive (personal projects are all named "Personal").
    """
    with transaction.atomic():
        project = _create_project_row(
            user,
            name=name,
            description=description,
            project_type=project_type,
            key_base=key_base,
            done_retention_days=done_retention_days,
            estimate_unit=estimate_unit,
            archived_at=timezone.now() if archived else None,
        )
        if groups:
            project.groups.set(groups)
        # A worker (an AI tool) creates projects too, where no language is
        # active: the creator's setting decides, not the request's.
        with translation.override(get_user_language(user)):
            TaskStatus.objects.bulk_create(
                TaskStatus(
                    project=project,
                    name=gettext(status_name),
                    category=category,
                    color=color,
                    position=i,
                )
                for i, (status_name, category, color) in enumerate(DEFAULT_STATUSES)
            )
        ProjectMember.objects.create(
            project=project, user=user, role=ProjectMember.Role.ADMIN
        )
        announce(ProjectCreated, project, actor=user)
    return project


def update_project(project, changes, *, actor=None):
    """Write *changes*, the validated fields of a request, on *project*."""
    changes = dict(changes)
    groups = changes.pop("groups", None)
    if "is_archived" in changes:
        archived = changes.pop("is_archived")
        if archived != project.is_archived:
            changes["archived_at"] = timezone.now() if archived else None
    write_columns(project, changes, also=["updated_at"])
    if groups is not None:
        project.groups.set(groups)
    announce(ProjectUpdated, project, actor=actor)
    return project


def delete_project(project, *, actor=None):
    """Delete *project* with all it holds."""
    # Both are gone once the rows are: its identifier off the instance, and
    # who could open it with its members.
    uuid, told = project.pk, project_readers(project)
    with transaction.atomic():
        announce_links_going_with(project, project.tasks.all(), actor=actor)
        project.delete()
        emit(ProjectDeleted, {"project": uuid}, actor=actor, to=told)


def _create_project_row(
    user, *, name, description, project_type, key_base=None, **columns
):
    """Insert the project row with a free key, retrying on key collisions.

    The unique constraint arbitrates concurrent creates: a loser regenerates
    against an updated taken set behind a savepoint. The last attempt runs
    without a net so a persistent IntegrityError (e.g. the personal-project
    constraint) propagates to get_or_create_personal_project unchanged.
    """
    base = key_base or generate_base_key(name)
    taken = set(Project.objects.values_list("key", flat=True))
    taken.discard(None)
    for _ in range(2):
        key = unique_project_key(base, taken=taken)
        try:
            with transaction.atomic():
                return Project.objects.create(
                    name=name,
                    description=description,
                    type=project_type,
                    created_by=user,
                    key=key,
                    **columns,
                )
        except IntegrityError:
            taken.add(key)
    return Project.objects.create(
        name=name,
        description=description,
        type=project_type,
        created_by=user,
        key=unique_project_key(base, taken=taken),
        **columns,
    )


def get_or_create_personal_project(user):
    """Return the user's personal project, creating it on first access.

    Race-safe through the partial unique constraint on (created_by) where
    type='personal': a concurrent create loses with IntegrityError and we
    re-read the winner's row.
    """
    project = Project.objects.filter(
        created_by=user, type=Project.Type.PERSONAL
    ).first()
    if project is not None:
        return project
    with translation.override(get_user_language(user)):
        name = pgettext("personal project name", "Personal")
    try:
        return create_project(
            user,
            name=name,
            project_type=Project.Type.PERSONAL,
            key_base=personal_key_base(user.username),
        )
    except IntegrityError:
        return Project.objects.get(created_by=user, type=Project.Type.PERSONAL)
