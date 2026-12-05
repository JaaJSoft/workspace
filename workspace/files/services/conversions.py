"""The conversions that make a file smaller, by the content label they take.

A conversion rewrites a file in another format, under another extension. It
only runs when the user asks for it (``optimization.optimize_item``), so it may
change the bytes; one that also loses quality says so. This is the one list
the action, the runner and the pages read: a new conversion is one entry in
``CONVERSIONS``.
"""

from collections.abc import Callable
from dataclasses import dataclass

from .jpeg_xl import MAX_JXL_SIZE, NotTranscodable, transcode_jpeg


class ConversionFailed(Exception):
    """The file could not be converted: it stays as it was."""


@dataclass(frozen=True)
class Conversion:
    # Content labels (``File.type``) the conversion takes.
    labels: frozenset[str]
    # Extension of the converted file, without its dot.
    extension: str
    lossless: bool
    # The conversion reads the whole file into memory: past this, it is left alone.
    max_size: int
    convert: Callable[[bytes], bytes]


def _jpeg_to_jpeg_xl(data):
    try:
        return transcode_jpeg(data)
    except NotTranscodable as exc:
        raise ConversionFailed(str(exc)) from exc


CONVERSIONS = (
    Conversion(
        labels=frozenset({"jpeg"}),
        extension="jxl",
        lossless=True,
        max_size=MAX_JXL_SIZE,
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
