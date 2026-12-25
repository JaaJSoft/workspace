"""Decode a library photo for a model: as displayed, scaled down, in RGB."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar

from PIL import Image, ImageOps, UnidentifiedImageError

from workspace.common.logging import scrub

logger = logging.getLogger(__name__)

# What decoded_once() shares: for each size it was given, the hash of the
# bytes last decoded whole and the photo at that size.
_shared: ContextVar[dict | None] = ContextVar("photos_decoded_once", default=None)


@contextmanager
def decoded_once(sizes):
    """Within the block, a photo ``decode_photo`` has to decode whole is
    decoded for the first of its readers, and scaled to all of *sizes* at once
    for the others.

    At once, because a phone's photo is 50 to 200 MB of pixels: they are gone
    before the first reader works on its own.
    """
    token = _shared.set(dict.fromkeys(sizes))
    try:
        yield
    finally:
        _shared.reset(token)


def decode_photo(file_obj, size, *, reader):
    """The photo as displayed, at most *size* on a side, as a PIL RGB image.
    Not to be changed in place: another reader may be handed the same one.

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
            # A JPEG decodes straight at a fraction of its size, any other
            # format whole.
            if img.draft("RGB", (size, size)) is None:
                return _from_whole(img, size, file_obj.content_hash)
            return _scaled(_upright(img), size)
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


def _from_whole(img, size, content_hash):
    """The open photo *img* at *size*, decoded whole unless it was for a
    reader before, from the same bytes (``decoded_once``)."""
    pictures = _shared.get()
    if pictures is None or size not in pictures:
        return _scaled(_upright(img), size)
    if pictures[size] is None or pictures[size][0] != content_hash:
        photo = _upright(img)
        for each in pictures:
            pictures[each] = content_hash, _scaled(photo, each)
    return pictures[size][1]


def _upright(img):
    """*img* as displayed, in RGB: turned in place, and only converted when it
    has to be, each of the two making a full-size copy otherwise."""
    ImageOps.exif_transpose(img, in_place=True)
    return img if img.mode == "RGB" else img.convert("RGB")


def _scaled(photo, size):
    """What ``photo.thumbnail((size, size))`` makes of *photo*, which is left
    as it is and shares nothing with it."""
    # Pillow's own rounding, read off a blank picture of that shape.
    outline = Image.new("1", photo.size, None)
    outline.thumbnail((size, size), Image.NEAREST, reducing_gap=None)
    return photo.resize(outline.size, Image.LANCZOS, reducing_gap=2.0)
