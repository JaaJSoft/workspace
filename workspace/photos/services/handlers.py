"""Keep MediaItem rows, the faces found in photos and videos, their
embeddings, the photos' automatic tags and their sensitive-content verdicts
in step with the files.

All are upload processors (files.services.processors): the upload pipeline
runs them once an upload or a content replacement has committed, and the
hourly catch-up analyzes whatever that path missed. Moves and renames are
followed by subscribers of the events Files announces.
"""

from django.db import transaction
from django.db.models import F, Q

from workspace.core.events import on_event
from workspace.files.events import FileMoved, FileRenamed
from workspace.files.models import File
from workspace.files.services.processors import register_processor

from .analysis import (
    follow_tree,
    forget_media,
    is_media_candidate,
    pending_media_qs,
    redate_from_name,
    refresh_media_item,
)
from .appearances import (
    appearances_catch_up_enabled,
    pending_appearances_qs,
    refresh_appearances,
)
from .auto_tags import auto_tags_enabled, pending_auto_tags_qs, refresh_auto_tags
from .embedding.registry import get_embedding_backend
from .face_analysis import (
    faces_catch_up_enabled,
    forget_faces,
    is_face_candidate,
    pending_faces_qs,
    refresh_faces,
)
from .photo_embeddings import (
    embeddings_catch_up_enabled,
    forget_embedding,
    is_embedding_candidate,
    pending_embeddings_qs,
    refresh_embedding,
)
from .same_picture import (
    carry_over_appearances,
    carry_over_embeddings,
    carry_over_faces,
    carry_over_media_item,
    carry_over_sensitive,
)
from .sensitive_photos import (
    is_sensitive_candidate,
    pending_sensitive_qs,
    refresh_sensitive,
    sensitive_catch_up_enabled,
)


def _forget_photo(file_obj):
    # A photo overwritten with something else is no longer a photo.
    forget_media(file_obj)
    forget_faces(file_obj)


def _file_of(event):
    """The file *event* is about, None once it is gone for good."""
    return File.objects.filter(pk=event["data"]["uuid"]).first()


@on_event(FileMoved.type)
def follow_moved_photo(event):
    """A photo moved into a group folder, or given to another owner, takes
    its new tree on its MediaItem row and leaves its owner's face library.

    A folder's move is one event for the whole subtree, so the photos under
    it are looked up here. Those that become readable are left to the hourly
    catch-up: one event must not queue a task per photo of a large folder.
    """
    moved = _file_of(event)
    if moved is None:
        return
    follow_tree(File.objects.filter(moved._descendant_filter()))
    if moved.node_type == File.NodeType.FOLDER:
        for photo in File.objects.filter(
            moved._descendant_filter(),
            Q(group__isnull=False) | ~Q(owner_id=F("face_analysis__owner_id")),
            face_analysis__isnull=False,
        ):
            forget_faces(photo)
        return
    analysis = getattr(moved, "face_analysis", None)
    if analysis is not None and (
        moved.group_id is not None or analysis.owner_id != moved.owner_id
    ):
        forget_faces(moved)
    _queue_faces(moved)
    # Given to another owner: the vectors move to their partition.
    if moved.photo_embeddings.exclude(owner_id=moved.owner_id).exists():
        _queue_embedding(moved)


@on_event(FileRenamed.type)
def follow_renamed_photo(event):
    """A photo or a video dated by its name follows the new one."""
    renamed = _file_of(event)
    if renamed is not None and is_media_candidate(renamed):
        redate_from_name(renamed)


def _queue_analyses(file_obj, names):
    """Queue the models that read a file whose content just landed: running
    them in the pipeline would hold up every processor behind them.

    Each has a task of its own, except on a HEIC photo. One off a phone takes
    longer to decode than the models take to read it, and only decodes whole:
    a single task decodes it once for all of them.
    """
    if file_obj.type == "heif":
        # A model behind a network call would hold up the photos queued behind
        # this one, at the priority of the faces.
        together = [
            name
            for name in names
            if name != "embeddings" or not get_embedding_backend().remote
        ]
        if len(together) > 1:
            from ..tasks import analyze_photo

            uuid = str(file_obj.pk)
            transaction.on_commit(lambda: analyze_photo.delay(uuid, together))
            names = [name for name in names if name not in together]
    for name in names:
        _QUEUES[name](file_obj)


def _queue_faces(file_obj):
    if is_face_candidate(file_obj):
        from ..tasks import face_analysis_task

        task = face_analysis_task(file_obj.type)
        uuid = str(file_obj.pk)
        transaction.on_commit(lambda: task.delay(uuid))


def _queue_embedding(file_obj):
    if is_embedding_candidate(file_obj):
        from ..tasks import embedding_task

        task = embedding_task(file_obj.type)
        uuid = str(file_obj.pk)
        transaction.on_commit(lambda: task.delay(uuid))


def _queue_sensitive(file_obj):
    if is_sensitive_candidate(file_obj):
        from ..tasks import sensitive_task

        task = sensitive_task(file_obj.type)
        uuid = str(file_obj.pk)
        transaction.on_commit(lambda: task.delay(uuid))


_QUEUES = {
    "faces": _queue_faces,
    "embeddings": _queue_embedding,
    "sensitive": _queue_sensitive,
}


register_processor(
    "photos",
    applies_to=is_media_candidate,
    forget=_forget_photo,
    pending=pending_media_qs,
    process=refresh_media_item,
    carry_over=carry_over_media_item,
)
register_processor(
    "faces",
    applies_to=is_face_candidate,
    enqueue=_queue_analyses,
    pending=pending_faces_qs,
    process=refresh_faces,
    enabled=faces_catch_up_enabled,
    carry_over=carry_over_faces,
)
register_processor(
    "embeddings",
    applies_to=is_embedding_candidate,
    forget=forget_embedding,
    enqueue=_queue_analyses,
    pending=pending_embeddings_qs,
    process=refresh_embedding,
    enabled=embeddings_catch_up_enabled,
    carry_over=carry_over_embeddings,
)
# No applies_to: a photo is tagged by its embedding's task, once its vector
# is stored; the catch-up tags the ones that path missed, and the photos
# embedded before automatic tags existed.
register_processor(
    "auto_tags",
    pending=pending_auto_tags_qs,
    process=refresh_auto_tags,
    enabled=auto_tags_enabled,
)


# No applies_to: a photo is read for its people by its face task's follow-up
# (face_analysis.analyze_faces); the catch-up reads the ones that path missed,
# and the photos analyzed before people were found by their body.
register_processor(
    "appearances",
    pending=pending_appearances_qs,
    process=refresh_appearances,
    enabled=appearances_catch_up_enabled,
    carry_over=carry_over_appearances,
)


# After "photos": the verdict is written on the MediaItem row that one writes.
register_processor(
    "sensitive",
    applies_to=is_sensitive_candidate,
    enqueue=_queue_analyses,
    pending=pending_sensitive_qs,
    process=refresh_sensitive,
    enabled=sensitive_catch_up_enabled,
    carry_over=carry_over_sensitive,
)
