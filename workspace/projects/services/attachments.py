"""Task attachments: files stored on the task itself.

The blob belongs to the task - anyone who can open the task sees every
attachment. Attaching a workspace file copies its content, so the source
file's own lifecycle (trash, deletion, permission changes) never reaches
the task copy.
"""

import logging

from django.core.files.base import File as DjangoFile
from django.core.files.storage import default_storage
from django.db import transaction

from workspace.common.logging import scrub
from workspace.files.services.detection import detect_from_stream
from workspace.files.services.filetype import pin_viewer_for_upload

from ..events import AttachmentCreated, AttachmentDeleted
from ..models import TaskAttachment, TaskEvent
from .announcements import announce, announce_each
from .events import record_task_event

logger = logging.getLogger(__name__)

MAX_ATTACHMENTS_PER_REQUEST = 10
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def create_attachments(user, task, uploads, workspace_files):
    """Store *uploads* and copies of *workspace_files* on *task*.

    Workspace files are streamed into a fresh blob owned by the task.
    Raises ``OSError`` (incl. ``FileNotFoundError``) when a workspace
    file's content is unavailable; callers map that to a 4xx. One
    activity event covers the whole batch.

    Every blob is stored before the transaction writing the rows opens: a
    transaction holds the SQLite write lock from its first statement, and
    each blob can be 50 MB or a network round trip. All or nothing: a
    failure drops the blobs already stored, since storage does not roll back.
    """
    attempted = []
    try:
        for f in uploads:
            detection = detect_from_stream(f, f.name)
            attachment = TaskAttachment(
                task=task,
                original_name=f.name,
                mime_type=detection.mime_type,
                type=detection.label,
                category=detection.group or "unknown",
                viewer=pin_viewer_for_upload(detection.label, f.content_type),
                size=f.size,
                added_by=user,
            )
            attempted.append(attachment)
            attachment.file.save(f.name, f, save=False)
        for ws_file in workspace_files:
            attachment = TaskAttachment(
                task=task,
                original_name=ws_file.name,
                mime_type=ws_file.mime_type or "application/octet-stream",
                type=ws_file.type or "unknown",
                category=ws_file.category or "unknown",
                viewer=ws_file.viewer,
                size=ws_file.size or 0,
                added_by=user,
            )
            attempted.append(attachment)
            with ws_file.content.open("rb") as fh:
                attachment.file.save(
                    ws_file.name, DjangoFile(fh, name=ws_file.name), save=False
                )
        with transaction.atomic():
            for attachment in attempted:
                attachment.save()
            if attempted:
                record_task_event(task, type=TaskEvent.Type.ATTACHED, actor=user)
            announce_each(
                AttachmentCreated,
                task.project,
                [attachment.pk for attachment in attempted],
                actor=user,
                task=task.pk,
            )
    except BaseException:
        for attachment in attempted:
            # A save that never stored anything leaves the field empty.
            if attachment.file:
                _delete_blob(attachment.file.name)
        raise
    return attempted


@transaction.atomic
def remove_attachment(attachment, actor):
    """Delete *attachment* and its blob, recording the activity event."""
    # Its identifier is taken off the instance by the deletion.
    uuid, task = attachment.pk, attachment.task
    attachment.delete()
    record_task_event(task, type=TaskEvent.Type.DETACHED, actor=actor)
    announce(AttachmentDeleted, task.project, actor=actor, uuid=uuid, task=task.pk)


def discard_blob_on_delete(sender, instance, using, **kwargs):
    """``post_delete`` receiver: drop the blob of a deleted attachment.

    A signal rather than a step of each delete, because the row also goes
    with its task, its project or its uploader's account, through cascades
    no service sees. Storage does not roll back: the blob only goes once
    the deletion commits.
    """
    name = instance.file.name
    if name:
        transaction.on_commit(lambda: _delete_blob(name), using=using)


def _delete_blob(name):
    try:
        default_storage.delete(name)
    except OSError:
        logger.warning("Could not delete task attachment %s", scrub(name))
