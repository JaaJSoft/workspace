"""Content-based file type detection using Google Magika."""

import codecs
import io
import json
import os
import threading
from dataclasses import dataclass
from importlib.util import find_spec

from .ebooks import EBOOK_FORMATS, ebook_label
from .jpeg_xl import is_jpeg_xl
from .raw_images import RAW_FORMATS, is_camera_raw, label_for_name

# Located without importing magika: the package pulls in onnxruntime and
# numpy, which every process importing the name helpers below would carry.
_KB_PATH = os.path.join(
    os.path.dirname(find_spec("magika").origin), "config", "content_types_kb.min.json"
)

_magika = None
_magika_lock = threading.Lock()


def _get_magika():
    """The process's Magika model, loaded on the first content detection."""
    global _magika
    if _magika is None:
        with _magika_lock:
            if _magika is None:
                _magika = _single_threaded_magika()
    return _magika


def load_model():
    """Load the detection model now rather than on the first detection."""
    _get_magika()


def _single_threaded_magika():
    """Magika, running its model on the calling thread alone.

    Left to itself, onnxruntime starts a pool of threads in every process that
    loads the model, one per core of the host whatever share of it the
    container may use. The pool does not survive the fork of the gunicorn
    master that loads the model for its workers, and its threads spin between
    detections: on one thread, a detection takes a few milliseconds longer and
    half the CPU.
    """
    import onnxruntime
    from magika import Magika

    class SingleThreadedMagika(Magika):
        # Magika takes no session options, so its private method that builds
        # the session is replaced. test_detection fails if that stops working.
        def _init_onnx_session(self):
            onnxruntime.disable_telemetry_events()
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            return onnxruntime.InferenceSession(
                self._model_path,
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )

    return SingleThreadedMagika()


def _load_kb():
    with open(_KB_PATH) as f:
        return json.load(f)


def _build_extension_map(kb):
    """``{".ext": (label, ...)}``: every label listing the extension, in KB order.

    An extension that is a label's own name is that label's alone: .tsv is
    tab-separated values, not the MPEG stream that lists it too.
    """
    mapping = {}
    for label, info in kb.items():
        for ext in info.get("extensions", []):
            dot_ext = (f".{ext}" if not ext.startswith(".") else ext).lower()
            labels = mapping.setdefault(dot_ext, [])
            if label not in labels:
                labels.append(label)
    for label, info in kb.items():
        if label in info.get("extensions", []):
            mapping[f".{label}"] = [label]
    return {ext: tuple(labels) for ext, labels in mapping.items()}


_KB = _load_kb()
# Magika files AVIF, a still image, under "video" next to the MP4 container
# it shares.
_KB["avif"]["group"] = "image"
# Magika knows no camera RAW (see _camera_raw).
for _label, (_mime_type, _extensions) in RAW_FORMATS.items():
    _KB[_label] = {
        "mime_type": _mime_type,
        "group": "image",
        "description": "Camera RAW image",
        "extensions": _extensions,
        "is_text": False,
    }
# Magika knows EPUB alone of the e-books the reader opens (see ebooks.py).
for _label, (_mime_type, _extensions, _description) in EBOOK_FORMATS.items():
    _KB[_label] = {
        "mime_type": _mime_type,
        "group": "document",
        "description": _description,
        "extensions": _extensions,
        "is_text": False,
    }
_EXT_TO_LABELS = _build_extension_map(_KB)

# MP4, QuickTime, HEIF and AVIF share the ISO base media container, and Magika
# reads a HEIC photo straight off an iPhone as mp4. The major brand of the
# leading ftyp box says which one the file is.
_ISOBMFF_LABELS = frozenset({"mp4", "qt", "3gp", "heif", "avif"})
_IMAGE_BRANDS = {
    b"heic": "heif",
    b"heix": "heif",
    b"heim": "heif",
    b"heis": "heif",
    b"hevc": "heif",
    b"hevx": "heif",
    b"avif": "avif",
    b"avis": "avif",
}
# Generic HEIF brands: the codec is in the compatible brands that follow.
_GENERIC_IMAGE_BRANDS = frozenset({b"mif1", b"msf1"})
_HEAD_SIZE = 64
_TEXT_CHUNK_SIZE = 64 * 1024


@dataclass(frozen=True)
class DetectionResult:
    label: str
    mime_type: str
    group: str
    score: float


def _image_label_from_ftyp(head):
    """'heif' or 'avif' when *head* opens on an image ftyp box, else None."""
    if head[4:8] != b"ftyp":
        return None
    major = head[8:12]
    if major in _IMAGE_BRANDS:
        return _IMAGE_BRANDS[major]
    if major not in _GENERIC_IMAGE_BRANDS:
        return None
    box_end = min(int.from_bytes(head[:4], "big"), len(head))
    compatible = {head[i : i + 4] for i in range(16, box_end - 3, 4)}
    return "avif" if {b"avif", b"avis"} & compatible else "heif"


def _result(magika_result, head):
    label = magika_result.output.label
    mime_type = magika_result.output.mime_type
    # Magika's knowledge base has a jxl label its model never predicts: it
    # reads a JPEG XL as unknown, or a container as an ACE archive.
    if is_jpeg_xl(head):
        label = "jxl"
        mime_type = _KB[label]["mime_type"]
    elif label in _ISOBMFF_LABELS:
        image_label = _image_label_from_ftyp(head)
        if image_label and image_label != label:
            label = image_label
            mime_type = _KB[label]["mime_type"]
    return DetectionResult(
        label=label,
        mime_type=mime_type,
        group=_KB.get(label, {}).get("group") or magika_result.output.group or "",
        score=magika_result.score,
    )


def detect_from_bytes(content: bytes) -> DetectionResult:
    return _result(_get_magika().identify_bytes(content), content[:_HEAD_SIZE])


class _SeekableContent(io.BufferedIOBase):
    """A seekable binary file of any class, as the buffered stream Magika's
    identify_stream insists on.

    What detection is handed seldom is one: a Django File, the wrappers of
    tempfile, a SpooledTemporaryFile. Closing it leaves the file open.
    """

    def __init__(self, content):
        self._content = content

    def readable(self):
        return True

    def seekable(self):
        return True

    def read(self, size=-1, /):
        return self._content.read(size)

    def seek(self, offset, whence=io.SEEK_SET, /):
        self._content.seek(offset, whence)
        return self._content.tell()

    def tell(self):
        return self._content.tell()


def _camera_raw(result, stream, filename):
    """*result*, or the RAW *filename* names when LibRaw opens *stream*.

    Magika knows no camera RAW and reads most of them as TIFF, the container
    they share; no content signature tells them all apart, LibRaw does.
    """
    label = label_for_name(filename)
    if label is None or not is_camera_raw(stream):
        return result
    return DetectionResult(
        label=label,
        mime_type=_KB[label]["mime_type"],
        group="image",
        score=result.score,
    )


def _ebook(result, stream, filename):
    """*result*, or the e-book Magika took for something else (see ebooks.py)."""
    label = ebook_label(result.label, stream, filename)
    if label is None:
        return result
    return DetectionResult(
        label=label,
        mime_type=_KB[label]["mime_type"],
        group="document",
        score=result.score,
    )


def _is_utf8_text(stream):
    """Whether *stream* holds nothing but UTF-8 text; its position is kept.

    Stops at the first byte that is not, which in a binary comes early.
    """
    position = stream.tell()
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        stream.seek(0)
        while chunk := stream.read(_TEXT_CHUNK_SIZE):
            if b"\0" in chunk:
                return False
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    finally:
        stream.seek(position)
    return True


def _markdown(result, stream, filename):
    """*result*, or Markdown when *filename* says so and *stream* is text.

    Magika names a short note after what it quotes: a link is json or ini, a
    line of HTML html, a code block python, or even the archive "snap", which
    is why the bytes are asked and not only the label.
    """
    if result.label == "markdown" or label_from_name(filename) != "markdown":
        return result
    if not (reads_as_text(result.label) or _is_utf8_text(stream)):
        return result
    return DetectionResult(
        label="markdown",
        mime_type=_KB["markdown"]["mime_type"],
        group=_KB["markdown"]["group"],
        score=result.score,
    )


def detect_from_stream(stream, filename: str = "") -> DetectionResult:
    """The content type of *stream*; *filename* lets a camera RAW, a comic
    book or a zipped FictionBook be told from the container they share, and a
    Markdown note from the language it quotes."""
    if not hasattr(stream, "seek"):
        # Nothing can be sampled out of a stream that only goes forward.
        content = stream.read()
        result = _get_magika().identify_bytes(content)
        return _camera_raw(_result(result, content[:_HEAD_SIZE]), stream, filename)
    pos = stream.tell()
    # Samples the head and the tail, where identify_bytes would need the whole
    # file in memory.
    result = _get_magika().identify_stream(_SeekableContent(stream))
    stream.seek(pos)
    head = stream.read(_HEAD_SIZE)
    stream.seek(pos)
    result = _camera_raw(_result(result, head), stream, filename)
    result = _ebook(result, stream, filename)
    return _markdown(result, stream, filename)


def labels_from_name(filename: str) -> tuple:
    """Every Magika label a filename's extension may stand for, () for none."""
    if not filename:
        return ()
    _, ext = os.path.splitext(filename)
    return _EXT_TO_LABELS.get(ext.lower(), ())


def reads_as_text(label: str) -> bool:
    """Whether content of *label* is text a person edits; an empty file is."""
    return label == "empty" or bool(_KB.get(label, {}).get("is_text"))


def text_decides(filename: str) -> bool:
    """Whether the extension names a text format and a binary one (``.ts``)."""
    return len({reads_as_text(label) for label in labels_from_name(filename)}) > 1


def label_from_name(filename: str, text: bool | None = None) -> str:
    """Return the Magika label implied by a filename's extension, or 'unknown'.

    Extension-only lookup, no content inspection. Used as a supplementary hint
    when content detection yields a generic label (e.g. ``txt`` for a sparse
    Markdown file whose ``.md`` extension reveals the real intent).

    An extension two formats share (``.ts``: an MPEG stream and TypeScript)
    names the one whose content is text when *text* is True, the binary one
    when it is False. With *text* None, nothing is known of the content and
    the first one the knowledge base lists wins.
    """
    candidates = labels_from_name(filename)
    if not candidates:
        return "unknown"
    if text is not None:
        for label in candidates:
            if reads_as_text(label) == text:
                return label
    return candidates[0]


# Labels Magika emits when the content alone is inconclusive. For these, the
# filename extension is a better signal of the author's intent.
_GENERIC_CONTENT_LABELS = frozenset({"txt", "unknown", "empty"})


def refine_with_name(label: str, filename: str) -> str:
    """Refine an inconclusive content label using the filename extension.

    Magika classifies a sparse Markdown file (e.g. ``# Title``) as ``txt``; its
    ``.md`` extension reveals the real type. Only the generic labels in
    ``_GENERIC_CONTENT_LABELS`` are refined, and only toward another text-group
    label, so a confidently detected binary -- or a text blob misnamed
    ``.png`` -- is never rewritten.
    """
    if label not in _GENERIC_CONTENT_LABELS:
        return label
    ext_label = label_from_name(filename, text=True)
    if ext_label in _GENERIC_CONTENT_LABELS or ext_label == label:
        return label
    # Text, or nothing yet: any text format the extension names, code
    # included (a short ".ts" reads as txt). Content Magika could not place
    # may be binary: only a text-group label is safe to give it.
    if label in ("txt", "empty"):
        refined = reads_as_text(ext_label)
    else:
        refined = _KB.get(ext_label, {}).get("group") == "text"
    return ext_label if refined else label


def has_extension(filename: str) -> bool:
    """True if the filename carries a non-empty extension.

    Dotfiles like ``.gitignore`` count as having no extension (matching
    ``os.path.splitext``), which is the intended behaviour: a viewer that
    needs an explicit extension should not claim them.
    """
    if not filename:
        return False
    return bool(os.path.splitext(filename)[1])


def detect_from_name(filename: str, text: bool | None = None) -> DetectionResult:
    """Guess file type from filename extension when content is unavailable.

    *text* says the content will be text (a file created empty, one an AI
    writes), which settles an extension two formats share: see label_from_name.
    """
    if not filename:
        return DetectionResult(
            label="unknown", mime_type="application/octet-stream", group="", score=0.0
        )

    label = label_from_name(filename, text)
    info = _KB.get(label, {})
    return DetectionResult(
        label=label,
        # Magika lists formats it has no MIME type for (sqlite, gpx) with None.
        mime_type=info.get("mime_type") or "application/octet-stream",
        group=info.get("group") or "",
        score=1.0 if label != "unknown" else 0.0,
    )


def get_label_info(label: str) -> dict:
    """Return raw KB entry for a label. Used by filetype registry."""
    return _KB.get(label, {})


def get_all_labels() -> dict:
    """Return the full Magika KB dict. Used by filetype registry at init."""
    return _KB
