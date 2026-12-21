"""File type registry - maps content labels to display properties and viewers."""

import functools
import posixpath
from collections import defaultdict
from dataclasses import dataclass

from workspace.files.services.detection import (
    get_all_labels,
    has_extension,
    label_from_name,
    labels_from_name,
    reads_as_text,
)
from workspace.files.services.ebooks import EBOOK_LABELS

_KB = get_all_labels()

_GROUP_DEFAULTS = {
    "code": {"icon": "file-code", "color": "text-info"},
    "text": {"icon": "file-text", "color": "text-info"},
    "image": {"icon": "image", "color": "text-success"},
    "video": {"icon": "video", "color": "text-error"},
    "audio": {"icon": "music", "color": "text-secondary"},
    "document": {"icon": "file-text", "color": "text-base-content/60"},
    "archive": {"icon": "file-archive", "color": "text-warning"},
    "font": {"icon": "type", "color": "text-base-content/60"},
    "executable": {"icon": "binary", "color": "text-base-content/60"},
    "application": {"icon": "file", "color": "text-base-content/60"},
}

_LABEL_OVERRIDES = {
    "pdf": {"color": "text-error"},
    "csv": {"icon": "file-spreadsheet"},
    "tsv": {"icon": "file-spreadsheet"},
    "xlsx": {"icon": "file-spreadsheet"},
    "xls": {"icon": "file-spreadsheet"},
    "ods": {"icon": "file-spreadsheet"},
    "pptx": {"icon": "presentation"},
    "ppt": {"icon": "presentation"},
    "odp": {"icon": "presentation"},
    "json": {"icon": "file-json"},
    "jsonl": {"icon": "file-json"},
    "jsonc": {"icon": "file-json"},
    "dockerfile": {"icon": "container"},
    "svg": {"icon": "image"},
}
_LABEL_OVERRIDES.update({label: {"icon": "book-open"} for label in EBOOK_LABELS})
_LABEL_OVERRIDES["cbz"] = {"icon": "book-image"}

_DEFAULT_ICON = "file"
_DEFAULT_COLOR = "text-base-content/60"

# Reverse map: MIME type -> label (for callers that only have a MIME type, e.g. chat attachments)
_MIME_TO_LABEL = {}
for _label, _info in _KB.items():
    _mime = _info.get("mime_type", "")
    if _mime and _mime not in _MIME_TO_LABEL:
        _MIME_TO_LABEL[_mime] = _label


@dataclass(frozen=True)
class FileTypeInfo:
    icon: str
    color: str
    group: str
    viewer: type | None = None
    mime_type: str = "application/octet-stream"


def _normalize_group(label: str) -> str:
    info = _KB.get(label, {})
    group = info.get("group") or ""
    if group:
        return group
    if info.get("is_text"):
        return "code"
    return "unknown"


def _resolve_viewers(
    label: str,
    group: str,
    ext_label: str = "",
    ext_group: str = "",
    file_has_extension: bool = True,
):
    """Rank every viewer that can handle the content type and extension hint.

    Content detection stays primary; the extension only acts as a tiebreaker
    that can upgrade a generic content label (e.g. ``txt``) to a more specific
    viewer (e.g. MarkdownViewer for a ``.md`` file). Priority, strongest first:

      1. content label match   (viewer.handles_labels contains the content label)
      2. extension label match  (handles_labels contains the extension label)
      3. content group match    (viewer.handles_groups contains the content group)
      4. extension group match  (handles_groups contains the extension group)

    Within a tier, the lowest weight wins. Returns candidates from best to
    least good; the first entry is the winner.

    Viewers declaring ``requires_extension`` are skipped entirely when the file
    has no extension, so content-only detection never routes to them.
    """
    from workspace.files.ui.viewers import BaseViewer

    tiers = ([], [], [], [])
    for viewer_cls in BaseViewer.__subclasses__():
        if not hasattr(viewer_cls, "handles_labels"):
            continue
        if not viewer_cls.is_enabled():
            continue
        if getattr(viewer_cls, "requires_extension", False) and not file_has_extension:
            continue
        claimed = viewer_cls.claimed_labels()
        if label and label in claimed:
            tiers[0].append((viewer_cls.weight, viewer_cls))
        elif ext_label and ext_label in claimed:
            tiers[1].append((viewer_cls.weight, viewer_cls))
        elif group and group in viewer_cls.handles_groups:
            tiers[2].append((viewer_cls.weight, viewer_cls))
        elif ext_group and ext_group in viewer_cls.handles_groups:
            tiers[3].append((viewer_cls.weight, viewer_cls))

    ordered = []
    for candidates in tiers:
        # Sort on the weight alone: a plain sorted() over the (weight, cls)
        # tuples would compare classes on a tie and raise TypeError.
        ordered.extend(cls for _, cls in sorted(candidates, key=lambda x: x[0]))
    return ordered


def _resolve_label(label_or_mime: str) -> str:
    """Accept either a Magika label or a MIME type string and return the label."""
    if label_or_mime in _KB:
        return label_or_mime
    if "/" in label_or_mime:
        return _MIME_TO_LABEL.get(label_or_mime, label_or_mime)
    return label_or_mime


def _extension_hints(label: str, name: str) -> tuple[str, str, bool]:
    """Extension-derived label, group, and has-extension flag for viewer resolution.

    No name supplied means a label-only caller; don't suppress extension-gated
    viewers in that case. Only an explicit, extensionless filename does.
    """
    ext_label = ""
    ext_group = ""
    file_has_extension = has_extension(name) if name else True
    if name:
        # Content Magika could not place (``unknown``) is taken for binary:
        # a ".ts" it cannot read is the MPEG stream, not TypeScript.
        text = reads_as_text(label) if label else None
        candidate = label_from_name(name, text=text)
        if candidate and candidate != "unknown" and candidate != label:
            ext_label = candidate
            ext_group = _normalize_group(candidate)
    return ext_label, ext_group, file_has_extension


def _display(label: str) -> tuple[str, str, str, str]:
    """``(icon, color, group, mime_type)`` of a resolved label: no viewer involved."""
    group = _normalize_group(label)
    mime_type = _KB.get(label, {}).get("mime_type", "application/octet-stream")
    defaults = _GROUP_DEFAULTS.get(group, {})
    overrides = _LABEL_OVERRIDES.get(label, {})
    icon = overrides.get("icon", defaults.get("icon", _DEFAULT_ICON))
    color = overrides.get("color", defaults.get("color", _DEFAULT_COLOR))
    return icon, color, group, mime_type


def get_info(label: str, name: str = "") -> FileTypeInfo:
    """Resolve display properties and viewer for a content label.

    ``name`` is the optional filename; its extension supplements viewer
    resolution so that e.g. a ``.md`` file detected as plain ``txt`` still
    opens in the MarkdownViewer. Icon/color/group stay driven by the
    content label - the extension only influences which viewer handles it.
    """
    if not label and not name:
        return FileTypeInfo(icon=_DEFAULT_ICON, color=_DEFAULT_COLOR, group="unknown")

    label = _resolve_label(label)
    icon, color, group, mime_type = _display(label)
    ext_label, ext_group, file_has_extension = _extension_hints(label, name)

    viewers = _resolve_viewers(label, group, ext_label, ext_group, file_has_extension)
    viewer = viewers[0] if viewers else None

    return FileTypeInfo(
        icon=icon, color=color, group=group, viewer=viewer, mime_type=mime_type
    )


# Display lookups skip get_info: ranking the viewers is the expensive part of
# it, and a listing asks for an icon and a colour on every row.
def format_name(label: str, name: str = "") -> str:
    """What a person calls the file's format: its extension, else its label.

    The label is the detector's verdict on the content, which a person did not
    pick: a ``.json`` holding one object per line is ``jsonl`` to it.
    """
    extension = posixpath.splitext(name or "")[1][1:]
    if extension:
        return extension.upper()
    if not label or label == "unknown":
        return ""
    return _resolve_label(label).upper()


def viewable_extensions() -> dict:
    """``{viewer class: sorted extensions}`` of what opens in the browser now.

    Follows the viewers' state: an office editor turned on adds its formats.
    """
    from workspace.files.ui.viewers import BaseViewer

    state = tuple(
        (viewer, viewer.claimed_labels())
        for viewer in BaseViewer.__subclasses__()
        if viewer.is_enabled()
    )
    return _viewable_extensions(state)


@functools.cache
def _viewable_extensions(_state) -> dict:
    found = defaultdict(set)
    for label, info in _KB.items():
        for extension in info.get("extensions") or ():
            name = f"file.{extension}"
            # A label lists extensions other formats claim too (.tsv under
            # an MPEG stream): an extension counts where it names the label.
            if label not in labels_from_name(name):
                continue
            viewer = get_viewer(label, name)
            if viewer is not None:
                found[viewer].add(extension.lower())
    return {viewer: sorted(extensions) for viewer, extensions in found.items()}


def get_icon(label: str) -> str:
    return _display(_resolve_label(label))[0]


def get_color(label: str) -> str:
    return _display(_resolve_label(label))[1]


def get_group(label: str) -> str:
    return _display(_resolve_label(label))[2]


def get_viewer(label: str, name: str = ""):
    return get_info(label, name).viewer


def get_viewers(label: str, name: str = "") -> list:
    """Every applicable viewer, best first. get_viewer() returns the first."""
    label = _resolve_label(label)
    group = _normalize_group(label)
    ext_label, ext_group, file_has_extension = _extension_hints(label, name)
    return _resolve_viewers(label, group, ext_label, ext_group, file_has_extension)


def get_viewer_slug(label: str, name: str = "") -> str:
    """Slug of the viewer that would handle this content, or '' if none does."""
    viewer = get_viewer(label, name)
    return getattr(viewer, "slug", "") if viewer is not None else ""


def get_viewer_by_slug(slug: str):
    """Viewer class for a pinned slug, or None when the slug is unknown.

    Returning None rather than raising lets callers fall back to content-based
    resolution, so a pin left behind by a viewer that no longer exists degrades
    instead of breaking the page.
    """
    if not slug:
        return None
    from workspace.files.ui.viewers import BaseViewer

    for viewer_cls in BaseViewer.__subclasses__():
        if viewer_cls.slug == slug and viewer_cls.is_enabled():
            return viewer_cls
    return None


# Containers whose byte-level label cannot distinguish an audio-only payload
# from a video one. The declared media type is the only signal that can, and
# acting on it is a presentation decision - hence a pinned viewer rather than a
# rewritten content type. `ogg` is absent: the KB already groups it as audio.
_AUDIO_CAPABLE_CONTAINERS = frozenset({"webm", "mp4", "mkv", "3gp", "qt"})


def pin_viewer_for_upload(label: str, declared_mime: str | None) -> str:
    """Viewer slug to pin for an upload, or '' to derive it from the content.

    Magika identifies a container, not the tracks inside it: an audio-only WebM
    - what MediaRecorder produces - is reported as video. The client-declared
    media type is the only available signal, and it is consulted only for
    labels Magika already read as media containers, so declaring ``audio/webm``
    on arbitrary content pins nothing. The declared string is never stored.
    """
    from workspace.files.ui.viewers import AudioViewer

    if label in _AUDIO_CAPABLE_CONTAINERS and (declared_mime or "").startswith(
        "audio/"
    ):
        return AudioViewer.slug
    return ""


def get_mime_type(label: str) -> str:
    return get_info(label).mime_type


def is_viewable(label: str, name: str = "") -> bool:
    return get_info(label, name).viewer is not None


def label_from_mime(mime_type: str) -> str:
    """Convert a MIME type to a Magika label. Returns the input unchanged if no match."""
    return _resolve_label(mime_type)
