"""Celery tasks of the photos module: faces, photo and video embeddings,
sensitive content, filing imports by date, and reading files again."""

import logging
from uuid import UUID

from celery import shared_task
from django.db.models import F, Q

from workspace.common.task_priority import (
    BACKGROUND_PRIORITY,
    INTERACTIVE_PRIORITY,
    LOW_PRIORITY,
    NORMAL_PRIORITY,
)

logger = logging.getLogger(__name__)


@shared_task(
    name="photos.analyze_faces",
    priority=NORMAL_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def analyze_photo_faces(file_uuid):
    """Find the faces of one photo, unless they are already up to date.

    max_retries=0: a photo that failed is still pending, and the hourly
    catch-up (or ``manage.py catch_up faces``) comes back for it.
    """
    _analyze_pending(file_uuid)


@shared_task(
    name="photos.analyze_video_faces",
    priority=LOW_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def analyze_video_faces(file_uuid):
    """Find the people of one video, unless they are already up to date.

    Its own task, below the photos: a video takes seconds to minutes of
    decoding and detection, which must not hold up the photos queued behind
    it. max_retries=0 for the reason analyze_photo_faces gives.
    """
    _analyze_pending(file_uuid)


def _analyze_pending(file_uuid):
    from workspace.common.uuids import parse_uuid_or_none

    from .services.face_analysis import analyze_faces, pending_faces_qs

    file_obj = (
        pending_faces_qs()
        .select_related("owner")
        .filter(uuid=parse_uuid_or_none(file_uuid))
        .first()
    )
    if file_obj is not None:
        analyze_faces(file_obj)


@shared_task(
    name="photos.analyze_appearances",
    priority=LOW_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def analyze_photo_appearances(file_uuid):
    """Find the people of one photo by their body, unless they are already
    up to date. Below its faces: those name people, these only suggest.

    max_retries=0 for the reason analyze_photo_faces gives.
    """
    from workspace.common.uuids import parse_uuid_or_none

    from .services.appearances import analyze_appearances, pending_appearances_qs

    file_obj = (
        pending_appearances_qs()
        .select_related("owner")
        .filter(uuid=parse_uuid_or_none(file_uuid))
        .first()
    )
    if file_obj is not None:
        analyze_appearances(file_obj)


def face_analysis_task(file_type):
    """The task that reads a pending file of content label *file_type*."""
    from workspace.files.services.thumbnails.generation import VIDEO_LABELS

    return analyze_video_faces if file_type in VIDEO_LABELS else analyze_photo_faces


@shared_task(
    name="photos.embed_photo",
    priority=LOW_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def embed_photo(file_uuid):
    """Embed one photo, unless its embedding is already up to date.

    max_retries=0: a photo that failed is still pending, and the hourly
    catch-up (or ``manage.py catch_up embeddings``) comes back for it.
    """
    _embed_pending(file_uuid)


@shared_task(
    name="photos.embed_video",
    priority=LOW_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def embed_video(file_uuid):
    """Embed the key frames of one video, unless they are already up to date.

    Its own task, as analyze_video_faces: a video costs a whole decode and a
    dozen frames to embed, which a deployment may route to a worker of its
    own. max_retries=0 for the reason embed_photo gives.
    """
    _embed_pending(file_uuid)


def _embed_pending(file_uuid):
    from workspace.common.uuids import parse_uuid_or_none

    from .services.photo_embeddings import embed_file, pending_embeddings_qs

    file_obj = (
        pending_embeddings_qs().filter(uuid=parse_uuid_or_none(file_uuid)).first()
    )
    if file_obj is not None:
        embed_file(file_obj)


def embedding_task(file_type):
    """The task that embeds a pending file of content label *file_type*."""
    from workspace.files.services.thumbnails.generation import VIDEO_LABELS

    return embed_video if file_type in VIDEO_LABELS else embed_photo


@shared_task(
    name="photos.check_sensitive",
    priority=NORMAL_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def check_sensitive_photo(file_uuid):
    """Check one photo for sensitive content, unless it is already up to date.

    max_retries=0: a photo that failed is still pending, and the hourly
    catch-up (or ``manage.py catch_up sensitive``) comes back for it.
    """
    _check_pending_sensitive(file_uuid)


@shared_task(
    name="photos.check_sensitive_video",
    priority=LOW_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def check_sensitive_video(file_uuid):
    """Check the frames of one video for sensitive content, unless it is
    already up to date.

    Its own task, below the photos', as for faces and embeddings: a whole
    decode must not hold up the photos queued behind it, which show in clear
    until they are checked. max_retries=0 for the reason
    check_sensitive_photo gives.
    """
    _check_pending_sensitive(file_uuid)


def _check_pending_sensitive(file_uuid):
    from workspace.common.uuids import parse_uuid_or_none

    from .services.sensitive_photos import check_photo, pending_sensitive_qs

    file_obj = pending_sensitive_qs().filter(uuid=parse_uuid_or_none(file_uuid)).first()
    if file_obj is not None:
        check_photo(file_obj)


# In this order: a photo shows in clear until its sensitive check is done.
_PHOTO_ANALYSES = {
    "sensitive": _check_pending_sensitive,
    "faces": _analyze_pending,
    "embeddings": _embed_pending,
}


@shared_task(
    name="photos.analyze_photo",
    priority=NORMAL_PRIORITY,
    max_retries=0,
    ignore_result=True,
)
def analyze_photo(file_uuid, names):
    """Run the analyses *names*, named after their processors, on one photo
    decoded once for all of them.

    max_retries=0: an analysis that failed leaves the photo pending for it
    alone, and the hourly catch-up comes back for it.
    """
    from workspace.common.logging import scrub

    from .services.photo_decoding import decoded_once

    sizes = _decode_sizes()
    with decoded_once([sizes[name] for name in names]):
        for name, analyze in _PHOTO_ANALYSES.items():
            if name not in names:
                continue
            try:
                analyze(file_uuid)
            except Exception:
                logger.exception("Analysis %s failed on %s", name, scrub(file_uuid))


def _decode_sizes():
    """The size each analysis of a photo asks ``decode_photo`` for."""
    from django.conf import settings

    from .services.embedding.registry import get_embedding_backend
    from .services.sensitivity.registry import get_sensitive_backend

    return {
        "sensitive": get_sensitive_backend().decode_size,
        "faces": settings.PHOTOS_FACES_DECODE_SIZE,
        "embeddings": get_embedding_backend().decode_size,
    }


def sensitive_task(file_type):
    """The task that checks a pending file of content label *file_type*."""
    from workspace.files.services.thumbnails.generation import VIDEO_LABELS

    return check_sensitive_video if file_type in VIDEO_LABELS else check_sensitive_photo


@shared_task(
    name="photos.embed_query_text",
    priority=INTERACTIVE_PRIORITY,
    max_retries=0,
)
def embed_query_text(text):
    """The vector of a photo search's text: run here, where the model is
    loaded, rather than in the web process."""
    from .services.photo_embeddings import embed_query_text as embed

    return embed(text)


@shared_task(name="photos.queue_owner_faces", priority=LOW_PRIORITY, ignore_result=True)
def queue_owner_faces(user_id):
    """Queue every photo and video of a user who just turned face grouping on."""
    from .services.face_analysis import faces_catch_up_enabled, pending_faces_qs

    if not faces_catch_up_enabled():
        return 0
    # Read in full before sending: with tasks run inline (development), a
    # cursor held open across their writes makes SQLite report a locked
    # database.
    pending = list(
        pending_faces_qs().filter(owner_id=user_id).values_list("uuid", "type")
    )
    for uuid, file_type in pending:
        face_analysis_task(file_type).apply_async((str(uuid),), priority=LOW_PRIORITY)
    return len(pending)


@shared_task(name="photos.cluster_faces", priority=LOW_PRIORITY, ignore_result=True)
def cluster_faces(user_id):
    from .services.face_grouping import cluster_owner

    return cluster_owner(user_id)


@shared_task(
    name="photos.release_face_followers",
    priority=NORMAL_PRIORITY,
    ignore_result=True,
)
def release_face_followers(owner_id, cluster_id, face_ids):
    """The user took *face_ids* out of *cluster_id*: the faces that came in
    with them leave too, and the people around all of them are suggested
    again."""
    from .models import Face
    from .services import appearance_suggestions
    from .services.face_grouping import release_followers

    released = release_followers(owner_id, UUID(cluster_id), face_ids)
    file_ids = Face.objects.filter(pk__in=[*face_ids, *released]).values_list(
        "file_id", flat=True
    )
    appearance_suggestions.suggest_around_files(owner_id, set(file_ids))


@shared_task(
    name="photos.suggest_appearances_around",
    priority=NORMAL_PRIORITY,
    ignore_result=True,
)
def suggest_appearances_around(owner_id, face_ids):
    from .models import Face
    from .services import appearance_suggestions

    file_ids = Face.objects.filter(pk__in=face_ids).values_list("file_id", flat=True)
    appearance_suggestions.suggest_around_files(owner_id, set(file_ids))


@shared_task(
    name="photos.suggest_appearances", priority=LOW_PRIORITY, ignore_result=True
)
def suggest_appearances(owner_id):
    from .services.appearance_suggestions import suggest_owner
    from .services.face_followups import library_pass_started

    library_pass_started(owner_id)
    return suggest_owner(owner_id)


@shared_task(name="photos.cluster_all_faces", priority=BACKGROUND_PRIORITY)
def cluster_all_faces():
    """The nightly pass: tidy up, then queue a clustering run per user.

    Also the safety net of the purge and of moves: faces of a user who is no
    longer opted in, and faces of a photo that left its owner's library,
    are deleted here if the task that should have done it was lost.
    """
    from workspace.files.models import File

    from .models import Appearance, Face
    from .services.face_analysis import forget_faces
    from .services.face_preferences import faces_available, opted_in_owner_ids
    from .services.face_purge import purge_owner_faces

    opted_in = opted_in_owner_ids()
    for owner_id in {
        *Face.objects.exclude(owner_id__in=opted_in)
        .values_list("owner_id", flat=True)
        .distinct(),
        *Appearance.objects.exclude(owner_id__in=opted_in)
        .values_list("owner_id", flat=True)
        .distinct(),
    }:
        purge_owner_faces(owner_id)
    for file_obj in File.objects.filter(
        Q(faces__isnull=False)
        & (Q(group__isnull=False) | ~Q(owner_id=F("faces__owner_id")))
        | Q(appearances__isnull=False)
        & (Q(group__isnull=False) | ~Q(owner_id=F("appearances__owner_id")))
    ).distinct():
        forget_faces(file_obj)
    if not faces_available():
        return 0
    owners = list(
        Face.objects.filter(owner_id__in=opted_in)
        .values_list("owner_id", flat=True)
        .distinct()
    )
    for owner_id in owners:
        cluster_faces.delay(owner_id)
    return len(owners)


@shared_task(name="photos.purge_faces", priority=NORMAL_PRIORITY, ignore_result=True)
def purge_faces(user_id):
    """Delete everything face grouping computed for a user who turned it off."""
    from workspace.users.models import UserSetting

    from .services.face_preferences import FACES_ENABLED, MODULE
    from .services.face_purge import purge_owner_faces

    # Turned back on before this ran: the data is wanted again.
    if UserSetting.objects.filter(
        user_id=user_id, module=MODULE, key=FACES_ENABLED, value=True
    ).exists():
        return 0
    return purge_owner_faces(user_id)


@shared_task(
    name="photos.file_imports_by_date", priority=NORMAL_PRIORITY, ignore_result=True
)
def file_imports_by_date(user_id, file_uuids):
    """Sort a batch the Photos page just imported into year and month folders."""
    from django.contrib.auth import get_user_model

    from .services.import_by_date import file_by_date

    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        return 0
    return file_by_date(user, file_uuids)


@shared_task(
    name="photos.notify_album_additions",
    priority=NORMAL_PRIORITY,
    ignore_result=True,
)
def notify_album_additions(album_uuid):
    """Tell an album's members about the photos its last burst added."""
    from workspace.photos.services.album_notifications import announce_additions

    announce_additions(album_uuid)


@shared_task(name="photos.reread_media", priority=NORMAL_PRIORITY, ignore_result=True)
def reread_media(file_uuids):
    """Read the photos and videos *file_uuids* again, once a correction by
    hand was dropped: their own metadata dates and places them again."""
    from workspace.files.models import File

    from .services.analysis import analyze_media

    read = 0
    for file_obj in File.objects.alive().filter(uuid__in=file_uuids).iterator():
        read += analyze_media(file_obj) is not None
    return read
