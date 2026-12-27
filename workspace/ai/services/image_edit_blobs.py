"""The pictures of an image edit task: the one it works from, the one it drew.

Kept in storage under the task's uuid, for as long as its row.
"""

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage


def source_name(task_uuid):
    return f"ai/image-edits/{task_uuid}/source.png"


def result_name(task_uuid):
    return f"ai/image-edits/{task_uuid}/result.png"


def store(name, picture: bytes):
    default_storage.save(name, ContentFile(picture))


def read(name) -> bytes:
    with default_storage.open(name, "rb") as handle:
        return handle.read()


def delete(name):
    default_storage.delete(name)


def delete_task_pictures(task_uuid):
    delete(source_name(task_uuid))
    delete(result_name(task_uuid))
