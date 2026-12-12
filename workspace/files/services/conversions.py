"""The conversions that make a file smaller, by the content label they take.

A conversion rewrites a file in another format, under another extension: the
same document, picture or recording, smaller. It only runs when the user asks
for it (``optimization.optimize_item``), so it may change the bytes, and its
description says what the user gives up, if anything. This is the one list
the action, the runner, the API and the confirmation the user reads draw on:
a new conversion is one entry in ``CONVERSIONS``.

A conversion goes from a file to a file, so that one handing its input to an
external tool (ffmpeg) needs nothing more than one working in memory.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.db.models import Q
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
    # Past this size a file is left alone: what the conversion can afford to read.
    max_size: int
    # One sentence for the user, saying what becomes of the file.
    description: str
    # Share of a file's size the conversion usually saves: an estimate shown
    # before anything runs, never a promise.
    expected_saving: float
    # Writes the converted form of the file at the first path to the second.
    convert: Callable[[str, str], None]


def _jpeg_to_jpeg_xl(source, target):
    with open(source, "rb") as stream:
        # The bytes may have grown since the row was judged: read no further.
        data = stream.read(MAX_JXL_SIZE + 1)
    if len(data) > MAX_JXL_SIZE:
        msg = "too large to transcode"
        raise ConversionFailed(msg)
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
        max_size=MAX_JXL_SIZE,
        description=_(
            "A JPEG becomes a JPEG XL about a sixth smaller, without any loss "
            "of quality."
        ),
        expected_saving=1 / 6,
        convert=_jpeg_to_jpeg_xl,
    ),
)


def conversion_for(file_obj):
    """The conversion that takes *file_obj*, or None. Runs no query.

    A row of unknown size is left alone: nothing says it fits, nor what a
    conversion would save on it. So is one not hashed yet: the conversion
    checks it reads the bytes the row names, and says which it converted.
    """
    if file_obj.size is None or not file_obj.content_hash:
        return None
    for conversion in CONVERSIONS:
        if file_obj.type in conversion.labels and file_obj.size <= conversion.max_size:
            return conversion
    return None


def conversion_filters():
    """Each conversion with the filter of the rows ``conversion_for`` hands it.

    The same rule as a query: a row two conversions take goes to the first.
    """
    convertible = Q(size__isnull=False) & ~Q(content_hash="") & ~Q(content="")
    earlier = []
    for conversion in CONVERSIONS:
        own = Q(type__in=conversion.labels, size__lte=conversion.max_size)
        taken = convertible & own
        for previous in earlier:
            taken &= ~previous
        yield conversion, taken
        earlier.append(own)
