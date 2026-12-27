"""What a vision model is shown of an image."""

import logging

from pydantic_ai.messages import BinaryContent

from workspace.common.logging import scrub
from workspace.common.svg import SVG_MIME_TYPE, SvgError, rasterize_svg

logger = logging.getLogger(__name__)

# Drawn again on every turn that shows it: past this, the image is described
# by its caption instead.
SVG_MAX_BYTES = 1_000_000
RASTER_SIDE = 1024
# The formats every OpenAI-style backend decodes, sent as they are.
NATIVE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})


def _bare(mime_type):
    return (mime_type or "").split(";", 1)[0].strip().lower()


def is_drawn_for_models(mime_type):
    """Whether an image of *mime_type* reaches a model as another picture,
    drawn of it."""
    return _bare(mime_type) not in NATIVE_MIME_TYPES


def seen_image(data, mime_type):
    """``(bytes, mime type)`` of the image a vision backend is sent for *data*,
    or None when it cannot be shown.

    Backends decode a few raster formats, and fail the whole request on
    anything else: an SVG goes out as a PNG of itself, a phone's HEIC, a TIFF
    or a camera RAW as a JPEG.
    """
    if not is_drawn_for_models(mime_type):
        return data, mime_type
    if _bare(mime_type) != SVG_MIME_TYPE:
        return _converted(data, mime_type)
    if len(data) > SVG_MAX_BYTES:
        return None
    try:
        return rasterize_svg(data, max_side=RASTER_SIDE), "image/png"
    except SvgError as exc:
        logger.info("SVG not shown to the model: %s", scrub(str(exc)))
        return None


def _converted(data, mime_type):
    from workspace.files.services.ai_edits import (
        PictureTooLarge,
        UnreadablePicture,
        compact_picture,
    )

    try:
        return compact_picture(data)
    except (PictureTooLarge, UnreadablePicture) as exc:
        logger.info(
            "Image (%s) not shown to the model: %s",
            scrub(mime_type),
            scrub(repr(exc.__cause__ or exc)),
        )
        return None


def image_part(data, mime_type):
    """*data* as the part of a prompt a vision model sees, or None."""
    seen = seen_image(data, mime_type)
    if seen is None:
        return None
    return BinaryContent(data=seen[0], media_type=seen[1])
