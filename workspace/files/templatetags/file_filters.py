import re

from django import template
from django.utils.html import conditional_escape, format_html_join
from django.utils.safestring import mark_safe

from workspace.files.sensitivity import (
    DEFAULT_BLUR,
    blur_from,
    blur_settings,
    sensitivity_available,
)
from workspace.files.services.operations import MAX_ITEMS
from workspace.files.services.storage_alerts import THRESHOLDS, level_for
from workspace.files.services.thumbnails.generation import (
    THUMBNAIL_MAX_SIZE,
    THUMBNAIL_SIZES,
)
from workspace.files.services.thumbnails.versions import versioned_thumbnail_url

register = template.Library()


@register.simple_tag
def operation_item_limit():
    """The most items one file operation takes."""
    return MAX_ITEMS


@register.simple_tag
def default_blur_from():
    """The lowest sensitivity level the default BlurPreference blurs."""
    return blur_from(DEFAULT_BLUR)


@register.simple_tag(takes_context=True)
def sensitive_blur_settings(context):
    """The signed-in user's blur preferences (files.sensitivity.blur_settings),
    None when nothing on this instance can be sensitive."""
    request = context.get("request")
    if request is None or not sensitivity_available():
        return None
    return blur_settings(request.user)


@register.filter
def storage_level(percent):
    """How full a bucket at *percent* of its quota is: "warning" from the first
    alert threshold, "critical" from the last, else "" (no quota included)."""
    reached = 0 if percent is None else level_for(percent, 100)
    if not reached:
        return ""
    return "critical" if reached == THRESHOLDS[-1] else "warning"


@register.filter
def media_duration(seconds):
    """A length as a player shows it: "0:07", "12:34", "1:02:03"."""
    total = max(round(seconds), 1)
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


_CODEC_NAMES = {
    "h264": "H.264",
    "hevc": "HEVC",
    "vp8": "VP8",
    "vp9": "VP9",
    "av1": "AV1",
    "mpeg4": "MPEG-4",
    "prores": "ProRes",
    "opus": "Opus",
    "vorbis": "Vorbis",
}


@register.filter
def codec_name(codec):
    """ffprobe's codec name as people know it: "hevc" reads "HEVC"."""
    return _CODEC_NAMES.get(codec, str(codec or "").upper())


# The help lists the families in this order, and names every extension of a
# family up to that many.
_HELP_FAMILY_ORDER = (
    "image",
    "video",
    "audio",
    "pdf",
    "office",
    "ebook",
    "markdown",
    "text",
)
_HELP_EXTENSION_LIMIT = 24


@register.simple_tag
def viewable_formats():
    """What the help says opens in the browser, family by family."""
    from workspace.files.services.filetype import viewable_extensions

    rows = []
    for viewer, extensions in viewable_extensions().items():
        shown = extensions
        if len(extensions) > _HELP_EXTENSION_LIMIT:
            shown = [e for e in viewer.format_examples if e in extensions]
        rows.append(
            {
                "slug": viewer.slug,
                "family": viewer.format_family,
                "extensions": [e.upper() for e in shown],
                "more": len(extensions) - len(shown),
            }
        )
    order = {slug: index for index, slug in enumerate(_HELP_FAMILY_ORDER)}
    return sorted(rows, key=lambda row: order.get(row["slug"], len(order)))


@register.filter
def format_name(file_obj):
    """The file's format as a person names it (``JSON``), see filetype.format_name."""
    from workspace.files.services.filetype import format_name as name_of

    return name_of(getattr(file_obj, "type", "") or "", getattr(file_obj, "name", ""))


@register.filter
def type_to_icon(file_type):
    from workspace.files.services.filetype import get_icon

    return get_icon(file_type or "")


@register.filter
def type_to_color(file_type):
    from workspace.files.services.filetype import get_color

    return get_color(file_type or "")


@register.filter
def thumbnail_url(file_obj):
    """The authenticated API URL for *file_obj*'s thumbnail, or '' without one."""
    if not getattr(file_obj, "has_thumbnail", False):
        return ""
    return versioned_thumbnail_url(f"/api/v1/files/{file_obj.uuid}/thumbnail", file_obj)


@register.filter
def thumbnail_srcset(url):
    """A srcset offering the thumbnail at *url* in every size it comes in."""
    separator = "&" if "?" in url else "?"
    return ", ".join(
        f"{url} {size}w"
        if size == THUMBNAIL_MAX_SIZE[0]
        else f"{url}{separator}size={size} {size}w"
        for size in THUMBNAIL_SIZES
    )


@register.filter
def smallest_thumbnail(url):
    """The thumbnail at *url* in its smallest size, '' without one."""
    if not url:
        return ""
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}size={THUMBNAIL_SIZES[0]}"


@register.filter(needs_autoescape=True)
def highlight(text, needle, autoescape=True):
    """Wrap every case-insensitive occurrence of *needle* in *text* in <mark>.

    Both the text and the needle are escaped; only the <mark> tags are
    trusted markup. With an empty needle the escaped text comes back as is.
    """
    text = str(text or "")
    if not needle:
        return conditional_escape(text) if autoescape else text
    parts = re.split(f"({re.escape(str(needle))})", text, flags=re.IGNORECASE)
    needle_lower = str(needle).lower()
    return format_html_join(
        "",
        "{}",
        (
            (
                mark_safe(
                    '<mark class="bg-warning/30 text-inherit rounded-xs">'
                    + conditional_escape(part)
                    + "</mark>"
                )
                if part.lower() == needle_lower
                else part,
            )
            for part in parts
            if part
        ),
    )
