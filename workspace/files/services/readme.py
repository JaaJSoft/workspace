"""The README a folder explains itself with, shown above its listing."""

from __future__ import annotations

from workspace.common.text import caseless

from ..models import File
from .scanning.policy import is_blocked, with_scan

README_NAME = "README.md"

# Opening a folder must stay quick whatever its README holds, and a visitor of
# an upload link may have written it. The file's own viewer opens far more.
README_MAX_BYTES = 64 * 1024


def find_readme(nodes):
    """The README among *nodes*, what a reader sees of one folder, or None.

    None too when the malware policy denies its content.
    """
    readme = with_scan(
        nodes.filter(node_type=File.NodeType.FILE, name_key=caseless(README_NAME))
    ).first()
    if readme is None or is_blocked(readme):
        return None
    return readme


def readme_version(readme):
    """What tells a page the README it shows is no longer the folder's: empty
    without one."""
    if readme is None:
        return ""
    return f"{readme.pk}:{readme.content_hash or readme.updated_at.isoformat()}"
