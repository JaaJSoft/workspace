"""Task-to-file links: a workspace file shared with the project and pinned
on a task.

Linking a file creates (or reuses) the ``FileShare`` addressing the task's
project and records which task it hangs on. The link points at the share,
so revoking the share or deleting the file takes the link with it, and
every project member sees every linked file by construction. Nothing is
copied: renames and edits follow through.
"""

from django.db import IntegrityError, transaction
from django.utils.translation import gettext, gettext_noop

from workspace.files.actions import ActionRegistry
from workspace.files.models import FileShare
from workspace.files.queries import get_permissions_bulk
from workspace.files.services.sharing import share_file, unshare_file

from ..events import FileLinkCreated, FileLinkDeleted
from ..models import Task, TaskEvent, TaskFileLink
from .announcements import announce, announce_each
from .events import record_task_event
from .members import ProjectRuleError

_CANNOT_SHARE_DETAIL = gettext_noop(
    "One or more files cannot be shared with the project."
)


def link_files(user, task, files, *, permission=FileShare.Permission.READ_ONLY):
    """Share each of *files* with *task*'s project and pin it on *task*.

    *user* must be allowed to share every file (the files ``share`` action
    decides), or ProjectRuleError is raised and nothing is written. A file
    already shared with the project keeps its share and permission, and no
    link owns that share; a file already linked to the task is skipped. One
    FILE_LINKED event per new link, snapshotting the file name and uuid so
    the entry outlives the file.

    The task row is locked for the duration so two concurrent calls
    serialize on the "already linked" check, and an existing share row is
    locked so a concurrent last unlink cannot revoke it underneath. The
    unique constraint is the backstop on backends where the locks do not
    serialize, and a duplicate is then skipped rather than surfaced.
    """
    permissions = get_permissions_bulk(user, files)
    for file_obj in files:
        if not ActionRegistry.is_action_available(
            "share", user, file_obj, permission=permissions.get(file_obj.pk)
        ):
            raise ProjectRuleError(gettext(_CANNOT_SHARE_DETAIL))
    created = []
    with transaction.atomic():
        list(Task.objects.select_for_update().filter(pk=task.pk))
        project = task.project
        linked = set(
            TaskFileLink.objects.filter(task=task).values_list(
                "share__file_id", flat=True
            )
        )
        for file_obj in files:
            if file_obj.pk in linked:
                continue
            share = (
                FileShare.objects.select_for_update()
                .filter(file=file_obj, shared_with_project=project)
                .first()
            )
            owns_share = False
            if share is not None:
                # Cached for the answer: a join would extend the row lock to the file.
                share.file = file_obj
            else:
                share, owns_share, _ = share_file(
                    file_obj,
                    target_project=project,
                    permission=permission,
                    acting_user=user,
                )
            try:
                with transaction.atomic():
                    link = TaskFileLink.objects.create(
                        task=task, share=share, owns_share=owns_share, created_by=user
                    )
            except IntegrityError:
                continue
            linked.add(file_obj.pk)
            created.append(link)
            record_task_event(
                task,
                type=TaskEvent.Type.FILE_LINKED,
                actor=user,
                to_value=file_obj.name[:100],
                to_ref=file_obj.uuid,
            )
        announce_each(
            FileLinkCreated,
            project,
            [link.pk for link in created],
            actor=user,
            task=task.pk,
        )
    return created


def unlink_file(link, *, actor=None):
    """Remove *link* from its task, and say so."""
    # Its identifier is taken off the instance by the deletion.
    uuid, task = link.pk, link.task
    if drop_file_link(link, actor=actor):
        announce(FileLinkDeleted, task.project, actor=actor, uuid=uuid, task=task.pk)


def drop_file_link(link, *, actor=None):
    """Remove *link*, leaving a FILE_UNLINKED event on the task. Whether it
    was still there to remove.

    Announces nothing: ``unlink_file`` does, and a task that is deleted
    speaks for the links that go with it.

    A share the link flow created (``owns_share``) is revoked once its last
    link goes: while other links remain, the flag moves to the oldest of
    them. A share that predates every link is left alone. The share row is
    locked first so two concurrent last unlinks cannot both see the other's
    link and leave the share behind. Whether *link* owns the share is read
    once that lock is held: a concurrent unlink may have handed it over since
    *link* was loaded.
    """
    with transaction.atomic():
        share = (
            # Only the share row: PostgreSQL refuses to lock the nullable
            # side of the outer join select_related builds.
            FileShare.objects.select_for_update(of=("self",))
            .select_related("file", "shared_with_project")
            .filter(pk=link.share_id)
            .first()
        )
        owns_share = (
            TaskFileLink.objects.filter(pk=link.pk)
            .values_list("owns_share", flat=True)
            .first()
        )
        if share is None or owns_share is None:
            # Unlinked meanwhile, by a concurrent call that already did it all.
            return False
        file_obj = share.file
        record_task_event(
            link.task,
            type=TaskEvent.Type.FILE_UNLINKED,
            actor=actor,
            to_value=file_obj.name[:100],
            to_ref=file_obj.uuid,
        )
        link.delete()
        if not owns_share:
            return True
        heir = (
            TaskFileLink.objects.filter(share=share)
            .order_by("created_at", "uuid")
            .first()
        )
        if heir is not None:
            heir.owns_share = True
            heir.save(update_fields=["owns_share"])
            return True
        unshare_file(
            file_obj, target_project=share.shared_with_project, acting_user=actor
        )
    return True


def file_links_for_task(task):
    """*task*'s file links, oldest first, with what describing them reads.

    No per-viewer filtering: the share behind each link addresses the
    project, so every member can open the file. A trashed file stays listed,
    so the row can say why it no longer opens.
    """
    return task.file_links.select_related("share__file", "created_by").order_by(
        "created_at", "uuid"
    )
