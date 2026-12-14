"""Parse CHANGELOG.md into structured version entries with rendered HTML.

The file ships with the deployed code and only changes with a restart, so both
readers below are memoized for the life of the process.
"""

import re
from functools import cache
from itertools import batched
from pathlib import Path

import mistune
from django.conf import settings

_CHANGELOG_PATH = Path(settings.BASE_DIR) / "CHANGELOG.md"
_VERSION_HEADING = re.compile(r"^## +(.+)$", re.MULTILINE)
_TITLE_SEPARATORS = (" \u2014 ", " \u2013 ", " - ", ": ")


def parse_version(version):
    """Convert a version string like '0.20.0' to a comparable tuple ``(0, 20, 0)``.

    Returns an empty tuple for non-numeric values (e.g. ``'dev'``) so callers can
    detect them and skip ordered comparisons.
    """
    if not version or not isinstance(version, str):
        return ()
    parts = []
    for chunk in version.split("."):
        if not chunk.isdigit():
            return ()
        parts.append(int(chunk))
    return tuple(parts)


def _split_version_and_title(heading):
    """Split '0.18.0 — Performance' into ('0.18.0', 'Performance').

    Supports em-dash (—), en-dash (–), hyphen (-), and colon as separators.
    Returns an empty title when none is present.
    """
    for sep in _TITLE_SEPARATORS:
        if sep in heading:
            version, _, title = heading.partition(sep)
            return version.strip(), title.strip()
    return heading.strip(), ""


def _read_changelog():
    try:
        return _CHANGELOG_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _parse_changelog():
    """Parse CHANGELOG.md into a list of ``{version, title, html}`` dicts."""
    raw = _read_changelog()
    entries = []
    # re.split with a capturing group yields [preamble, heading1, body1, ...],
    # so dropping the preamble leaves clean (heading, body) pairs. batched
    # tolerates a missing trailing body without any bounds arithmetic.
    _preamble, *sections = _VERSION_HEADING.split(raw)
    md = mistune.create_markdown()
    for heading, *rest in batched(sections, 2, strict=False):
        version, title = _split_version_and_title(heading)
        body = rest[0] if rest else ""
        html = md(body.strip())
        entries.append({"version": version, "title": title, "html": html})

    return entries


@cache
def get_changelog_entries():
    """Return the parsed changelog entries, rendered once per process."""
    return _parse_changelog()


@cache
def get_latest_version():
    """Return the topmost (newest) version listed in CHANGELOG.md, or None.

    Releases are written newest-first, so the first heading is the latest. Read
    on every page render, so it never renders the Markdown the entries need.
    """
    heading = _VERSION_HEADING.search(_read_changelog())
    return _split_version_and_title(heading.group(1))[0] if heading else None
