"""Versions a reader of the file tree keys its cache on.

Each tree - a user's personal files, a group's folder - has a version that
every change of a file in it moves: created, replaced, renamed, moved in or
out, trashed, restored, deleted for good, quarantined or let out. So do a
user's marks - the files they tagged or starred. A reader caching what it
counts from a tree tags its entries with these (``common.cache.cached``)
and needs to know nothing of who writes.

A module keeping rows of its own about the files of a tree, which its
readers count with them (the photo library's analysis), moves the tree's
version when it writes them.
"""

from workspace.common.cache import invalidate_tags

from ..models import File


def tree_tag(*, owner_id=None, group_id=None):
    """The version tag of a group's tree, or of a user's personal one."""
    if group_id is not None:
        return f"files:tree:group:{group_id}"
    return f"files:tree:user:{owner_id}"


def node_tree_tag(node):
    """The version tag of the tree *node* is in."""
    return tree_tag(owner_id=node.owner_id, group_id=node.group_id)


def marks_tag(user_id):
    """The version tag of the tags and favorites *user_id* put on files."""
    return f"files:marks:user:{user_id}"


def trees_changed(*nodes):
    """Move the version of the trees *nodes* are in."""
    invalidate_tags(*{node_tree_tag(node) for node in nodes})


def trees_of_changed(file_ids):
    """Move the version of the trees the files of *file_ids* are in."""
    trees = (
        File.objects.filter(pk__in=list(file_ids))
        .order_by()
        .values_list("owner_id", "group_id")
        .distinct()
    )
    invalidate_tags(
        *{tree_tag(owner_id=owner, group_id=group) for owner, group in trees}
    )


def marks_changed(*user_ids):
    """Move the version of the marks of *user_ids*."""
    invalidate_tags(*{marks_tag(user_id) for user_id in user_ids})
