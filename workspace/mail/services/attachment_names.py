"""The name an attachment's blob is stored under."""

import posixpath

from django.utils.text import slugify

FALLBACK_NAME = "attachment"
# Longer than this and the tail is not an extension worth keeping.
_MAX_EXTENSION_LENGTH = 10
# What the storage adds to a name already taken: "_" and seven characters.
_CLASH_SUFFIX_LENGTH = 8


def attachment_blob_name(directory, filename, max_length):
    """The storage name, in *directory*, of the attachment *filename* names.

    *filename* is what a stranger wrote: a path, a sentence, or nothing a
    file can be called. The user reads it from ``MailAttachment.filename``,
    so what is kept here only has to be a name the storage takes, with room
    to tell it from a namesake in *max_length* characters.

    The stem holds no dot: the storage takes all that follows the first one
    for the extension, which it never shortens.
    """
    base = posixpath.basename(filename.replace("\\", "/").rstrip("/"))
    stem, extension = posixpath.splitext(base)
    if len(extension) > _MAX_EXTENSION_LENGTH + 1:
        stem, extension = base, ""
    extension = slugify(extension, allow_unicode=True)
    if extension:
        extension = f".{extension}"
    stem = slugify(stem.replace(".", " "), allow_unicode=True) or FALLBACK_NAME
    room = max_length - len(f"{directory}/{extension}") - _CLASH_SUFFIX_LENGTH
    return f"{directory}/{stem[:room]}{extension}"
