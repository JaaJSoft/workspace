"""The conversions that make a file smaller, by the content label they take.

A conversion rewrites a file in another format, under another extension. It
only runs when the user asks for it (``optimization.optimize_item``), so it may
change the bytes; one that also loses quality says so. This is the one list
the action, the runner, the API and the confirmation the user reads draw on:
a new conversion is one entry in ``CONVERSIONS``.

A conversion goes from a file to a file, so that one handing its input to an
external tool (ffmpeg) needs nothing more than one working in memory.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

from .jpeg_xl import MAX_JXL_SIZE, NotTranscodable, transcode_jpeg


class ConversionFailed(Exception):
    """The file could not be converted: it stays as it was."""


@dataclass(frozen=True)
class Conversion:
    id: str
    # Content labels (``File.type``) the conversion takes.
    labels: tuple[str, ...]
    # Extension of the converted file, without its dot.
    extension: str
    lossless: bool
    # Past this size a file is left alone: what the conversion can afford to read.
    max_size: int
    # One sentence for the user, saying what becomes of the file.
    description: str
    # Writes the converted form of the file at the first path to the second.
    convert: Callable[[str, str], None]


def _jpeg_to_jpeg_xl(source, target):
    with open(source, "rb") as stream:
        data = stream.read()
    try:
        converted = transcode_jpeg(data)
    except NotTranscodable as exc:
        raise ConversionFailed(str(exc)) from exc
    with open(target, "wb") as stream:
        stream.write(converted)


CONVERSIONS = (
    Conversion(
        id="jpeg_to_jpeg_xl",
        labels=("jpeg",),
        extension="jxl",
        lossless=True,
        max_size=MAX_JXL_SIZE,
        description=_(
            "A JPEG becomes a JPEG XL about a sixth smaller, without any loss "
            "of quality."
        ),
        convert=_jpeg_to_jpeg_xl,
    ),
)


def conversion_for(file_obj):
    """The conversion that takes *file_obj*, or None. Runs no query."""
    for conversion in CONVERSIONS:
        if (
            file_obj.type in conversion.labels
            and (file_obj.size or 0) <= conversion.max_size
        ):
            return conversion
    return None
