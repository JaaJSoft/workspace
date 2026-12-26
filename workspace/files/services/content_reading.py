"""What a reader is handed of a file's content."""

from workspace.common.svg import SVG_MIME_TYPE

from ..models import File
from .text_extraction import file_text


def read_text_content(file_obj, *, max_bytes=32_768):
    """Read and return the text content of a file, None when it holds none.

    A reader gets its own ceiling and the same parser as the index, so the two
    never disagree about which files hold words. The ceiling counts characters
    of prose rather than bytes of the blob, since a compressed document's size
    says nothing about how much there is to read.
    """
    return file_text(file_obj, max_chars=max_bytes) or None


# The most of an image that is read: of one a model is sent as it is, and of
# one it is sent a smaller picture of, a camera RAW weighing tens of megabytes.
# An SVG is drawn too, but only when it is far smaller than either.
IMAGE_MAX_BYTES = 10 * 1024 * 1024
DRAWN_IMAGE_MAX_BYTES = 100 * 1024 * 1024


def read_image_content(file_obj):
    """Read and return the raw bytes of an image file, for a model."""
    from workspace.ai.services.vision import is_drawn_for_models

    if file_obj.node_type != File.NodeType.FILE:
        return None, None
    if not file_obj.content or not file_obj.content.name:
        return None, None
    mime = file_obj.mime_type or ""
    if not mime.startswith("image/"):
        return None, None
    max_bytes = IMAGE_MAX_BYTES
    if is_drawn_for_models(mime) and mime != SVG_MIME_TYPE:
        max_bytes = DRAWN_IMAGE_MAX_BYTES
    try:
        with file_obj.content.open("rb") as fh:
            raw = fh.read(max_bytes)
        return raw, mime
    except OSError:
        return None, None
