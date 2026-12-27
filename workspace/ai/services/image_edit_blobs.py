"""The pictures of an image edit task: the one it works from, the one it drew.

Kept in storage under the task's uuid, for as long as its row. A removal that
fails, or a picture written after the row went, is left to ``sweep_orphans``.
"""

import logging

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from workspace.common.logging import scrub
from workspace.common.uuids import parse_uuid_or_none

logger = logging.getLogger(__name__)

ROOT = "ai/image-edits"


def source_name(task_uuid):
    return f"{ROOT}/{task_uuid}/source.png"


def result_name(task_uuid):
    return f"{ROOT}/{task_uuid}/result.png"


def store(name, picture: bytes):
    default_storage.save(name, ContentFile(picture))


def read(name) -> bytes:
    with default_storage.open(name, "rb") as handle:
        return handle.read()


def delete(name):
    try:
        default_storage.delete(name)
    except OSError:
        logger.exception("AI picture not removed: %s", scrub(name))


def delete_task_pictures(task_uuid):
    # One by one: removing the folder stops at the first picture it cannot.
    delete(source_name(task_uuid))
    delete(result_name(task_uuid))
    try:
        default_storage.delete_prefix(f"{ROOT}/{task_uuid}")
    except OSError:
        logger.exception("AI pictures not removed: task=%s", scrub(task_uuid))


def sweep_orphans():
    """Remove the pictures of the tasks that have no row left."""
    from workspace.ai.models import AITask

    try:
        entries = default_storage.scan(ROOT)
    except FileNotFoundError:
        return 0
    except OSError:
        logger.exception("AI pictures not listed for the sweep")
        return 0
    # Listed before the rows are read: a row is written before its pictures.
    found = {
        task_uuid
        for entry in entries
        if (task_uuid := parse_uuid_or_none(entry.name)) is not None
    }
    kept = set(AITask.objects.filter(pk__in=found).values_list("pk", flat=True))
    for task_uuid in found - kept:
        delete_task_pictures(task_uuid)
    return len(found - kept)
