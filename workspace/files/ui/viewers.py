"""
File viewers system - Server-side rendering of file viewers.

Each viewer class is responsible for generating the HTML to display
a specific type of file in the browser.
"""

import re
from abc import ABC, abstractmethod

from django.conf import settings
from django.utils.html import escape
from django.utils.translation import gettext_lazy as _

from workspace.common.text_decoding import UTF_8, decode_text
from workspace.files.services.ebooks import EBOOK_LABELS
from workspace.users.services.settings import get_setting

# Default id the viewer panel hosts (files inline viewer, chat attachment
# viewer modal, notes editor pane) target with alpine-ajax. The client keeps an
# element with this id mounted at all times; every viewer response replaces it.
VIEWER_PANEL_ID = "viewer-panel"

# What an alpine-ajax target id may look like before it is written back into
# markup: the response wraps the viewer in the id the request names.
_TARGET_ID_RE = re.compile(r"[A-Za-z][\w-]{0,63}")


def requested_target(request):
    """The one element id an alpine-ajax request merges into, or None.

    alpine-ajax names its targets in ``X-Alpine-Target``. A page holding two
    viewer panels (the notes editor and a modal over it) gives each its own
    id, and the response has to carry the id of the one that asked.
    """
    if request is None:
        return None
    ids = request.headers.get("X-Alpine-Target", "").split()
    if len(ids) == 1 and _TARGET_ID_RE.fullmatch(ids[0]):
        return ids[0]
    return None


def render_viewer_panel(html: str, request=None) -> str:
    """Wrap viewer markup in the id-bearing element alpine-ajax merges by.

    The id is the one the request asked for, ``VIEWER_PANEL_ID`` otherwise.
    ``display: contents`` keeps the wrapper out of layout, so the host
    container's flex/overflow semantics apply to the viewer markup directly -
    the wrapper exists only as a merge anchor.
    """
    panel_id = escape(requested_target(request) or VIEWER_PANEL_ID)
    return f'<div id="{panel_id}" style="display: contents">{html}</div>'


def veil_sensitive(html: str, level, preference) -> str:
    """*html*, a rendered viewer, behind a "Sensitive content" cover when a
    file of sensitivity *level* (files.sensitivity.sensitive_level) is
    blurred under *preference*; unchanged otherwise."""
    from workspace.files.sensitivity import is_blurred

    if not is_blurred(level, preference):
        return html
    from django.template.loader import render_to_string
    from django.utils.safestring import mark_safe

    return render_to_string(
        "files/ui/partials/sensitive_viewer.html", {"viewer_html": mark_safe(html)}
    )


# The preview every file falls back to: an icon, its name and its size.
CARD_PREVIEW_TEMPLATE = "files/ui/viewers/previews/card.html"
PLACEHOLDER_PREVIEW_TEMPLATE = "files/ui/viewers/previews/placeholder.html"

# How many previews one <file-preview> batch may ask for.
MAX_PREVIEWS = 100


class AttachmentItem:
    """A chat message or task attachment, seen through the attributes the
    viewers read off a File."""

    def __init__(self, attachment):
        self.uuid = attachment.uuid
        self.name = attachment.original_name
        self.mime_type = attachment.mime_type
        self.type = attachment.type
        self.category = attachment.category
        self.size = attachment.size
        self.viewer = attachment.viewer
        self.content = attachment.file

    def is_viewable(self):
        return True


def viewer_class_for(item):
    """The viewer that opens *item*: its pinned one, else the one its content
    calls for; None when no viewer takes it."""
    from workspace.files.services.filetype import get_viewer_by_slug

    return get_viewer_by_slug(getattr(item, "viewer", "")) or ViewerRegistry.get_viewer(
        item.type, item.name
    )


def preview_context(
    item,
    *,
    content_url,
    thumbnail_url=None,
    sensitive_level=None,
    icon=None,
    openable=True,
):
    """What every preview template reads."""
    from workspace.files.services.filetype import get_icon

    item_type = getattr(item, "type", "") or ""
    return {
        "name": item.name,
        "type": item_type,
        "icon": icon or get_icon(item_type),
        "size": getattr(item, "size", None),
        "content_url": content_url,
        "thumbnail_url": thumbnail_url,
        "sensitive": sensitive_level or 0,
        "openable": openable,
    }


def render_file_preview(
    request, item, *, content_url, thumbnail_url=None, sensitive_level=None
):
    """*item* (a File or an AttachmentItem) as its viewer previews it, or as
    the generic card when no viewer takes it.

    The host has already decided the user may open *item*; it hands in the
    URLs its own endpoints serve the bytes from.
    """
    from django.template.loader import render_to_string

    viewer_class = viewer_class_for(item)
    if viewer_class is None:
        return render_to_string(
            CARD_PREVIEW_TEMPLATE,
            preview_context(item, content_url=content_url),
            request=request,
        )
    viewer = viewer_class(item)
    viewer._content_url = content_url
    viewer._thumbnail_url = thumbnail_url
    viewer._sensitive_level = sensitive_level
    return viewer.render_preview(request)


def render_preview_placeholder(request, *, icon, message, name="", variant=""):
    """A preview standing in for a file that cannot be shown."""
    from django.template.loader import render_to_string

    return render_to_string(
        PLACEHOLDER_PREVIEW_TEMPLATE,
        {"icon": icon, "message": message, "name": name, "variant": variant},
        request=request,
    )


def preview_targets(request):
    """The ``(target id, uuid)`` pairs a <file-preview> batch asks for, in
    order, or None when the query is malformed.

    The batch names its slots in the query (``targets``) rather than through
    ``X-Alpine-Target`` alone: alpine-ajax shares one in-flight GET between
    identical URLs, so two batches with the same files must not look alike.
    """
    from workspace.common.uuids import parse_uuid_or_none

    uuids = [value for value in request.GET.get("uuids", "").split(",") if value]
    targets = [value for value in request.GET.get("targets", "").split(",") if value]
    if not uuids or len(uuids) != len(targets) or len(uuids) > MAX_PREVIEWS:
        return None
    pairs = []
    for target, raw in zip(targets, uuids, strict=True):
        parsed = parse_uuid_or_none(raw)
        if parsed is None or not _TARGET_ID_RE.fullmatch(target):
            return None
        pairs.append((target, parsed))
    return pairs


def previews_response(rendered):
    """The response to a <file-preview> batch: each preview in the slot it
    was asked for. A slot left out is a file the user may not open; the
    element shows its own placeholder there, the same as for one that does
    not exist."""
    from django.http import HttpResponse

    body = "".join(
        f'<div id="{escape(target)}" class="file-preview-slot">{html}</div>'
        for target, html in rendered.items()
    )
    return HttpResponse(body)


class ViewerRegistry:
    @classmethod
    def get_viewer(
        cls, file_type_or_mime: str, name: str = ""
    ) -> type[BaseViewer] | None:
        from workspace.files.services.filetype import get_viewer

        return get_viewer(file_type_or_mime or "", name or "")

    @classmethod
    def is_supported(cls, file_type_or_mime: str, name: str = "") -> bool:
        return cls.get_viewer(file_type_or_mime, name) is not None


class BaseViewer(ABC):
    """Base class for all file viewers."""

    handles_groups: frozenset = frozenset()
    handles_labels: frozenset = frozenset()
    weight: int = 100
    # When True, this viewer is only selected if the filename has an extension.
    # Used by fragile viewers (e.g. the Milkdown WYSIWYG editor) that should
    # not run on files merely detected by content without the user's intent.
    requires_extension: bool = False
    # Stable identifier persisted by the `viewer` override columns. Survives a
    # class rename, unlike __name__.
    slug: str = ""
    # What the help calls the formats it opens, and the ones it names when
    # they are too many to list.
    format_family = ""
    format_examples: tuple = ()

    def __init__(self, file_obj):
        """
        Initialize viewer with file object.

        Args:
            file_obj: File model instance
        """
        self.file = file_obj

    @classmethod
    def is_enabled(cls) -> bool:
        """Whether this viewer may claim files right now.

        Checked on every resolution, so a viewer gated on deployment state
        (e.g. the WOPI editor being configured) turns whole file types
        viewable or download-only without any per-file migration. Must stay
        cheap: it runs once per viewer class per file in folder listings.
        """
        return True

    @classmethod
    def claimed_labels(cls) -> frozenset:
        """Labels this viewer claims right now.

        Defaults to the static ``handles_labels``; viewers whose coverage
        depends on deployment state (the WOPI editor's advertised formats)
        override this. Same cheapness constraint as ``is_enabled``.
        """
        return cls.handles_labels

    @abstractmethod
    def render(self, request) -> str:
        """
        Render the viewer HTML.

        Args:
            request: Django request object

        Returns:
            HTML string for the viewer
        """
        pass

    def can_edit(self) -> bool:
        """Check if this viewer supports editing."""
        return False

    def new_tab_url(self, content_url) -> str | None:
        """Where the header's "Open in new tab" takes the file, or None.

        Only a viewer whose file the browser shows on a page of its own
        offers one: its PDF reader, its player, an image it decodes. A text
        file, a Markdown note or an office document would come up as raw
        bytes or as a download, which the panel already does better.
        """
        return None

    def get_context(self, request) -> dict:
        """Get context data for template rendering."""
        can_edit = self.can_edit() and getattr(self, "_user_can_edit", True)
        lock_info = getattr(self, "_lock_info", None)
        if lock_info:
            can_edit = False  # Force read-only when locked by another user
        content_url = (
            getattr(self, "_content_url", None)
            or f"/api/v1/files/{self.file.uuid}/content"
        )
        return {
            "file": self.file,
            "can_edit": can_edit,
            "lock_info": lock_info,
            "content_url": content_url,
            "new_tab_url": self.new_tab_url(content_url),
        }

    # What render_preview draws: the generic card, unless the viewer shows
    # something of the file itself.
    preview_template = CARD_PREVIEW_TEMPLATE

    def render_preview(self, request) -> str:
        """A small, static rendering of the file, for a note, a message or a
        list; clicking it opens the full viewer (``render``).

        Reads the URLs the host set: ``_content_url``, ``_thumbnail_url``
        and ``_sensitive_level`` (see render_file_preview).
        """
        from django.template.loader import render_to_string

        content_url = (
            getattr(self, "_content_url", None)
            or f"/api/v1/files/{self.file.uuid}/content"
        )
        return render_to_string(
            self.preview_template,
            preview_context(
                self.file,
                content_url=content_url,
                thumbnail_url=getattr(self, "_thumbnail_url", None),
                sensitive_level=getattr(self, "_sensitive_level", None),
            ),
            request=request,
        )


def _larger_than(file_obj, limit) -> bool:
    """Whether *file_obj*'s blob is past *limit* bytes.

    Read off the stored blob rather than a ``size`` column: the chat and
    project attachment adapters have none.
    """
    try:
        size = file_obj.content.size
    except AttributeError, ValueError, OSError:
        return False
    return size > limit


def _too_large_to_embed(file_obj) -> bool:
    """Whether *file_obj* is past the size the text viewers embed."""
    return _larger_than(file_obj, settings.FILES_TEXT_VIEWER_MAX_BYTES)


def _render_too_large(viewer, request) -> str:
    from django.template.loader import render_to_string

    context = viewer.get_context(request)
    context["max_bytes"] = settings.FILES_TEXT_VIEWER_MAX_BYTES
    return render_to_string(
        "files/ui/viewers/text_viewer_too_large.html", context, request=request
    )


def _render_unreadable(viewer, request) -> str:
    from django.template.loader import render_to_string

    return render_to_string(
        "files/ui/viewers/text_viewer_unreadable.html",
        viewer.get_context(request),
        request=request,
    )


def _text_context(viewer, request, decoded) -> dict:
    """The context of an editor holding *decoded*, the text of the file.

    The editors save in UTF-8, over the whole file, so one in another encoding
    is read-only: a save would convert it, for good if the encoding was
    misjudged. Its lock goes unsaid, since the banner offers to take it and
    then lets the user type.
    """
    context = viewer.get_context(request)
    context["content"] = decoded.text
    context["read_only_encoding"] = None
    if decoded.encoding != UTF_8:
        if context["can_edit"] or context["lock_info"]:
            context["read_only_encoding"] = decoded.encoding
        context["can_edit"] = False
        context["lock_info"] = None
    return context


def _editor_prefs(request):
    """The viewer's editor options, None for a visitor of a public share."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    return get_setting(user, "files", "editor")


class TextViewer(BaseViewer):
    """Viewer for text and code files with Monaco Editor."""

    handles_groups = frozenset({"code", "text"})
    weight = 100
    slug = "text"
    format_family = _("Text & code")
    format_examples = (
        "txt",
        "csv",
        "json",
        "xml",
        "yaml",
        "html",
        "css",
        "js",
        "ts",
        "py",
        "sh",
        "sql",
        "log",
    )

    def render(self, request) -> str:
        """Render Monaco Editor for text files."""
        from django.template.loader import render_to_string

        if _too_large_to_embed(self.file):
            return _render_too_large(self, request)

        file_handle = None
        try:
            file_handle = self.file.content.open("rb")
            data = file_handle.read()
        # An empty field and a vanished blob both mean "nothing to show" -
        # render an empty editor rather than failing the page.
        except AttributeError, ValueError, FileNotFoundError:
            data = b""
        finally:
            if file_handle:
                file_handle.close()

        decoded = decode_text(data)
        if decoded is None:
            return _render_unreadable(self, request)

        context = _text_context(self, request, decoded)
        context.update(
            {
                "language": self._detect_language(),
                "editor_prefs": _editor_prefs(request),
            }
        )

        return render_to_string(
            "files/ui/viewers/text_viewer.html", context, request=request
        )

    def can_edit(self) -> bool:
        """Text files can be edited."""
        return True

    _LABEL_TO_MONACO = {
        "shell": "shell",
        "batch": "bat",
        "cs": "csharp",
        "cpp": "cpp",
        "h": "c",
        "hpp": "cpp",
        "objectivec": "objective-c",
        "txt": "plaintext",
        "txtascii": "plaintext",
        "txtutf8": "plaintext",
        "txtutf16": "plaintext",
        "ini": "ini",
        "toml": "ini",
        "latex": "latex",
        "rst": "restructuredtext",
        "diff": "diff",
        "dockerfile": "dockerfile",
        "makefile": "makefile",
        "cmake": "cmake",
        "powershell": "powershell",
        "proto": "protobuf",
        "hcl": "hcl",
        "verilog": "systemverilog",
        "vhdl": "vhdl",
    }

    def _detect_language(self) -> str:
        label = self.file.type or ""
        return self._LABEL_TO_MONACO.get(label, label or "plaintext")


class ImageViewer(BaseViewer):
    """Viewer for image files."""

    handles_groups = frozenset({"image"})
    weight = 100
    slug = "image"
    format_family = _("Images")
    format_examples = (
        "jpg",
        "png",
        "gif",
        "webp",
        "svg",
        "heic",
        "avif",
        "jxl",
        "tiff",
        "bmp",
        "dng",
        "cr2",
        "nef",
    )
    preview_template = "files/ui/viewers/previews/image.html"

    def get_context(self, request) -> dict:
        from workspace.common.booleans import is_truthy

        context = super().get_context(request)
        parent_id = getattr(self.file, "parent_id", None)
        context["ai_edit_available"] = self._registry_allows("ai_edit_image", request)
        context["ai_edit_refine"] = context["ai_edit_available"] and get_setting(
            request.user, "files", "ai_edit_refine", default=True
        )
        context["file_uuid"] = str(self.file.uuid)
        context["file_parent"] = str(parent_id) if parent_id else ""
        context["file_name"] = self.file.name
        context["image_edit"] = getattr(self.file, "image_edit", None)
        context["fallback_decoder"] = self._fallback_decoder()
        context["image_edit_available"] = self._registry_allows("edit_image", request)
        context["start_editing"] = context["image_edit_available"] and is_truthy(
            request.GET.get("edit")
        )
        # The viewer's download button reads the raw bytes (the content
        # endpoint, which trashed files are previewed through); an edited
        # image downloads as it is shown instead. Files' viewer only: an album
        # names its own download, which applies the edit already.
        context["edited_download_url"] = (
            f"/api/v1/files/{self.file.uuid}/download"
            if getattr(self, "_permission", None) is not None
            and getattr(self.file, "deleted_at", None) is None
            else ""
        )
        return context

    def _fallback_decoder(self) -> str:
        """The vendored decoder the viewer converts the file with when the
        browser cannot draw it ("heif", "jxl" or "raw"), or ''."""
        from workspace.files.services.raw_images import RAW_LABELS

        if self.file.type in RAW_LABELS:
            return "raw"
        return self.file.type if self.file.type in ("heif", "jxl") else ""

    def new_tab_url(self, content_url) -> str | None:
        # A browser without the decoder would download the file in a tab.
        if self._fallback_decoder():
            return None
        return content_url

    def _registry_allows(self, action_id, request):
        """Whether the registry lets the viewer offer *action_id* on the file.
        Only the Files viewer passes the permission it resolved
        (``_permission``); the other hosts show an attachment or an album's
        copy, never edit it."""
        from workspace.files.actions import ActionRegistry

        permission = getattr(self, "_permission", None)
        return permission is not None and ActionRegistry.is_action_available(
            action_id, request.user, self.file, permission=permission
        )

    def render(self, request) -> str:
        """Render image viewer with zoom/rotate controls."""
        from django.template.loader import render_to_string

        return render_to_string(
            "files/ui/viewers/image_viewer.html",
            self.get_context(request),
            request=request,
        )


class MarkdownViewer(BaseViewer):
    """Viewer for Markdown files with rendered preview and raw editing."""

    handles_labels = frozenset({"markdown"})
    # The Crepe WYSIWYG editor throws on content it was not authored for, so
    # only claim files whose extension confirms markdown. Content-only
    # markdown (no extension) falls back to the robust TextViewer.
    requires_extension = True
    weight = 50
    slug = "markdown"
    format_family = _("Markdown")

    def render(self, request) -> str:
        """Render Milkdown Crepe WYSIWYG editor for Markdown files."""
        from django.template.loader import render_to_string

        if _too_large_to_embed(self.file):
            return _render_too_large(self, request)

        file_handle = None
        try:
            file_handle = self.file.content.open("rb")
            data = file_handle.read()
        except AttributeError:
            data = b""
        finally:
            if file_handle:
                file_handle.close()

        decoded = decode_text(data)
        if decoded is None:
            return _render_unreadable(self, request)

        context = _text_context(self, request, decoded)
        # Set by a page that shows the file among other things: the text
        # alone, as tall as it is.
        context["embedded"] = getattr(self, "_embedded", False)

        return render_to_string(
            "files/ui/viewers/markdown_viewer.html", context, request=request
        )

    def can_edit(self) -> bool:
        return True


class PDFViewer(BaseViewer):
    """Viewer for PDF files."""

    handles_labels = frozenset({"pdf"})
    weight = 50
    slug = "pdf"
    format_family = _("PDF")

    def new_tab_url(self, content_url) -> str | None:
        return content_url

    def render(self, request) -> str:
        """Render PDF viewer."""
        from django.template.loader import render_to_string

        return render_to_string(
            "files/ui/viewers/pdf_viewer.html",
            self.get_context(request),
            request=request,
        )


class EbookViewer(BaseViewer):
    """E-books, laid out page by page in the browser by foliate-js.

    The book is never rendered into the viewer panel: it opens in the
    reader page (``files_ui:ebook_reader``), framed here, whose
    Content-Security-Policy is what keeps the book's own scripts from
    running with the reader's session.
    """

    handles_labels = EBOOK_LABELS
    weight = 50
    slug = "ebook"
    format_family = _("E-books")

    def new_tab_url(self, content_url) -> str | None:
        from urllib.parse import urlencode

        from django.urls import reverse

        if _larger_than(self.file, settings.FILES_EBOOK_READER_MAX_BYTES):
            return None
        return (
            reverse("files_ui:ebook_reader")
            + "?"
            + urlencode({"src": content_url, "name": self.file.name})
        )

    def get_context(self, request) -> dict:
        context = super().get_context(request)
        context["reader_url"] = context["new_tab_url"]
        return context

    def render(self, request) -> str:
        from django.template.loader import render_to_string

        context = self.get_context(request)
        # The browser holds the whole book while it is open.
        if _larger_than(self.file, settings.FILES_EBOOK_READER_MAX_BYTES):
            context["max_bytes"] = settings.FILES_EBOOK_READER_MAX_BYTES
            return render_to_string(
                "files/ui/viewers/ebook_viewer_too_large.html",
                context,
                request=request,
            )
        return render_to_string(
            "files/ui/viewers/ebook_viewer.html", context, request=request
        )


def _render_media(viewer, request, *, is_audio: bool) -> str:
    """Shared body for the audio and video viewers.

    A module function rather than a shared base class on purpose: viewer
    resolution walks BaseViewer.__subclasses__(), which only yields direct
    subclasses, so an intermediate class would drop both viewers from the
    registry without any error.
    """
    from django.template.loader import render_to_string

    context = viewer.get_context(request)
    context["is_audio"] = is_audio
    context["is_video"] = not is_audio
    return render_to_string(
        "files/ui/viewers/media_viewer.html", context, request=request
    )


class AudioViewer(BaseViewer):
    """Viewer for audio files."""

    handles_groups = frozenset({"audio"})
    weight = 100
    slug = "audio"
    format_family = _("Audio")
    preview_template = "files/ui/viewers/previews/audio.html"

    def new_tab_url(self, content_url) -> str | None:
        return content_url

    def render(self, request) -> str:
        return _render_media(self, request, is_audio=True)


class VideoViewer(BaseViewer):
    """Viewer for video files."""

    handles_groups = frozenset({"video"})
    weight = 100
    slug = "video"
    format_family = _("Video")
    preview_template = "files/ui/viewers/previews/video.html"

    def new_tab_url(self, content_url) -> str | None:
        return content_url

    def render(self, request) -> str:
        return _render_media(self, request, is_audio=False)


class OfficeViewer(BaseViewer):
    """Office documents rendered by the deployer's WOPI editor.

    The iframe URL and the supported actions come from the editor's discovery
    XML; this class only decides view vs edit from the user's permission and
    hands the editor a signed access token. With no WOPI editor configured the
    viewer is disabled and office files stay download-only.
    """

    # Formats every WOPI editor speaks - claimed even while the discovery
    # document is unreachable. rtf is here despite Magika grouping it as
    # text: it is a word-processing format, and the text editor would show
    # its raw markup.
    handles_labels = frozenset(
        {"docx", "xlsx", "pptx", "odt", "ods", "odp", "doc", "xls", "ppt", "rtf"}
    )
    # Never claimed even when the editor advertises them: the browser's own
    # PDF renderer is lighter and needs no editor round-trip, and an e-book
    # opens in the e-book reader.
    _never_claimed = frozenset({"pdf"}) | EBOOK_LABELS
    weight = 50
    slug = "office"
    format_family = _("Office documents")

    @classmethod
    def is_enabled(cls) -> bool:
        from django.conf import settings

        return bool(settings.WOPI_DISCOVERY_URL)

    @classmethod
    def claimed_labels(cls) -> frozenset:
        """The static core, widened by whatever the editor advertises.

        Discovery keys are extensions; Magika labels for office formats are
        their extension, so intersecting the advertised set with the KB's
        ``document`` group claims exactly the document-family formats this
        deployment's editor can open (dotx, xlsb, legacy suites, ...) while
        text-family labels the code editor owns (csv, txt) stay with it.
        """
        from workspace.files.services.detection import get_all_labels
        from workspace.files.services.wopi import discovery

        extensions = discovery.supported_extensions()
        if not extensions:
            return cls.handles_labels
        kb = get_all_labels()
        advertised_documents = {
            label
            for label in extensions
            if kb.get(label, {}).get("group") == "document"
        }
        return (cls.handles_labels | advertised_documents) - cls._never_claimed

    def can_edit(self) -> bool:
        return True

    def _extension(self) -> str:
        name = self.file.name or ""
        if "." in name:
            return name.rsplit(".", 1)[1].lower()
        return self.file.type or ""

    def render(self, request) -> str:
        from django.conf import settings
        from django.template.loader import render_to_string
        from django.urls import reverse
        from django.utils import timezone

        from workspace.files.services.wopi import discovery
        from workspace.files.services.wopi.tokens import mint_access_token

        context = self.get_context(request)
        can_edit = context["can_edit"]
        action_url = discovery.get_action_url(
            self._extension(), "edit" if can_edit else "view"
        )
        if action_url is None and can_edit:
            # The editor only publishes a view action for this format
            # (legacy types often are view-only): open read-only rather
            # than not at all.
            action_url = discovery.get_action_url(self._extension(), "view")
            can_edit = False
        if not action_url:
            return render_to_string(
                "files/ui/viewers/office_viewer_unavailable.html",
                context,
                request=request,
            )

        host = settings.WOPI_HOST_URL or request.build_absolute_uri("/").rstrip("/")
        wopi_src = host + reverse("wopi-file", kwargs={"uuid": self.file.uuid})
        context.update(
            {
                "editor_url": discovery.build_editor_url(action_url, wopi_src),
                "access_token": mint_access_token(
                    request.user, self.file.uuid, can_edit
                ),
                # Absolute expiry in milliseconds since epoch, per the WOPI
                # token contract.
                "access_token_ttl": int(
                    (timezone.now().timestamp() + settings.WOPI_TOKEN_TTL) * 1000
                ),
            }
        )
        return render_to_string(
            "files/ui/viewers/office_viewer.html", context, request=request
        )
