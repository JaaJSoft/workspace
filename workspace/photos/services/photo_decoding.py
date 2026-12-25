"""Decode a library photo for a model: as displayed, scaled down, in RGB."""

import logging

from PIL import Image, ImageOps, UnidentifiedImageError

from workspace.common.logging import scrub

logger = logging.getLogger(__name__)


def decode_photo(file_obj, size, *, reader):
    """The photo as displayed, at most *size* on a side, as a PIL RGB image.

    None when the bytes are not a picture Pillow can read, False when the
    blob could not be opened at all. *reader* names the caller in the logs.
    """
    try:
        handle = file_obj.content.open("rb")
    except OSError as exc:
        logger.warning(
            "%s cannot read the blob of %s: %s",
            reader,
            scrub(file_obj.content.name),
            scrub(str(exc)),
        )
        return False
    try:
        with Image.open(handle) as img:
            # A JPEG decodes straight at a fraction of its size. Any other
            # format decodes whole, 50 to 200 MB of pixels for a phone's
            # photo: it is turned in place and only converted when it has to
            # be, each of the two making a copy otherwise.
            img.draft("RGB", (size, size))
            ImageOps.exif_transpose(img, in_place=True)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((size, size), Image.LANCZOS)
            # The scaled pixels alone: *img* may still be the open file, with
            # its decoder.
            return img.copy()
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        Image.DecompressionBombError,
    ) as exc:
        logger.info(
            "%s could not decode %s: %s",
            reader,
            scrub(file_obj.content.name),
            scrub(str(exc)),
        )
        return None
    finally:
        handle.close()
