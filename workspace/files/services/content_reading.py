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


# The largest image a model is sent as it is, and the largest one it is sent a
# smaller picture of: a camera RAW weighs tens of megabytes.
IMAGE_MAX_BYTES = 10 * 1024 * 1024
DRAWN_IMAGE_MAX_BYTES = 100 * 1024 * 1024


class ImageTooLarge(ValueError):
    """The image is too large for a model to be shown even a smaller picture."""


def read_image_content(file_obj):
    """``(bytes, mime type)`` of an image file, for a model, or ``(None, None)``
    when it is no image that can be read.

    Always a whole picture: one too heavy to be sent as it is comes back scaled
    down, and one too heavy for that raises ImageTooLarge.
    """
    from workspace.ai.services.vision import SVG_MAX_BYTES, is_drawn_for_models

    from .ai_edits import PictureTooLarge, UnreadablePicture, compact_picture

    if file_obj.node_type != File.NodeType.FILE:
        return None, None
    if not file_obj.content or not file_obj.content.name:
        return None, None
    mime = file_obj.mime_type or ""
    if not mime.startswith("image/"):
        return None, None
    max_bytes = SVG_MAX_BYTES if mime == SVG_MIME_TYPE else DRAWN_IMAGE_MAX_BYTES
    try:
        with file_obj.content.open("rb") as fh:
            if fh.size > max_bytes:
                raise ImageTooLarge
            raw = fh.read()
    except OSError:
        return None, None
    if is_drawn_for_models(mime) or len(raw) <= IMAGE_MAX_BYTES:
        return raw, mime
    try:
        return compact_picture(raw)
    except PictureTooLarge:
        raise ImageTooLarge from None
    except UnreadablePicture:
        return None, None
