"""The folder a module keeps its files in until the user picks another one.

It is known by its name: the folder the user already has under that name is
adopted, whatever its case. When something else holds the name (a file, a
shortcut), the folder goes by the first copy name nothing else holds. Finding
and creating agree on that name, so a second call finds what the first made.
"""

from workspace.common.text import caseless

from ..models import File
from . import tree
from .names import find_node_conflict, sibling_nodes
from .storage_ops import unique_copy_name


def default_folder_name(user, name, parent=None):
    """The name *user*'s default folder *name* goes by in their *parent* folder."""
    held_by_others = (
        sibling_nodes(user, parent)
        .filter(name_key__startswith=caseless(name))
        .exclude(node_type=File.NodeType.FOLDER)
        .values_list("name", flat=True)
    )
    return unique_copy_name(name, File.NodeType.FOLDER, set(held_by_others))


def find_default_folder(user, name, parent=None):
    """*user*'s default folder *name* in their *parent* folder, or None."""
    node = find_node_conflict(user, parent, default_folder_name(user, name, parent))
    # A file can take the name between the two reads.
    if node is None or node.node_type != File.NodeType.FOLDER:
        return None
    return node


def ensure_default_folder(user, name, parent=None, *, icon, color):
    """:func:`find_default_folder`, creating the folder when it is missing.

    Called in a transaction: on SQLite it only begins once any other writer
    has committed, so what a request running alongside created is found.
    """
    return find_default_folder(user, name, parent) or tree.create_folder(
        user,
        default_folder_name(user, name, parent),
        parent=parent,
        icon=icon,
        color=color,
        acting_user=user,
    )
