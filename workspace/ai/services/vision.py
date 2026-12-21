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


def is_drawn_for_models(mime_type):
    """Whether an image of *mime_type* reaches a model as a PNG drawn of it."""
    return (mime_type or "").split(";", 1)[0].strip().lower() == SVG_MIME_TYPE


def seen_image(data, mime_type):
    """``(bytes, mime type)`` of the image a vision backend is sent for *data*,
    or None when it cannot be shown.

    Backends decode rasters only, and fail the whole request on anything else,
    so an SVG goes out as a PNG of itself.
    """
    if not is_drawn_for_models(mime_type):
        return data, mime_type
    if len(data) > SVG_MAX_BYTES:
        return None
    try:
        return rasterize_svg(data, max_side=RASTER_SIDE), "image/png"
    except SvgError as exc:
        logger.info("SVG not shown to the model: %s", scrub(str(exc)))
        return None


def image_part(data, mime_type):
    """*data* as the part of a prompt a vision model sees, or None."""
    seen = seen_image(data, mime_type)
    if seen is None:
        return None
    return BinaryContent(data=seen[0], media_type=seen[1])
