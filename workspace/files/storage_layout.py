"""Where a file's blob sits on storage: one of two layouts, by backend.

A disk mirrors the tree:

    files/users/<username>/<tree path>    a user's personal tree
    files/groups/<tree path>              the groups' trees, each under its
                                          root folder

A node's blob or directory is its tree path under the root of its tree, name
as given: nothing else decides where a live node's bytes belong. Trashed
nodes live elsewhere (``services/trash_paths.py``). The tree is an interface
of its own there: a file dropped into it by hand is adopted by the sync, and a
copy of the directory is a copy of the files as files.

Object storage has no rename, so mirroring the tree in a bucket means copying
every blob a rename or a move touches. A blob gets an opaque key there:

    blobs/<uuid>    one write of one file's content

The key is minted for the write and says nothing of the node. The row
(``File.content``) is the only record of where a blob is, and nothing that
happens to the node afterwards - a rename, a move, a trip to the trash -
touches storage. A write never replaces a blob in place: it stores a new one
and repoints the row.

A blob is always read where its row says, whichever layout wrote it. That is
what lets ``copy_blobs`` move an instance between a disk and a bucket key for
key: a bucket filled from a disk holds the tree paths the disk had, until each
blob is written again or deleted.
"""

import posixpath

from django.core.files.storage import storages

from workspace.common.uuids import uuid_v7_or_v4

FILES_ROOT = "files"
USERS_ROOT = posixpath.join(FILES_ROOT, "users")
GROUPS_ROOT = posixpath.join(FILES_ROOT, "groups")
BLOBS_ROOT = "blobs"


def mirrors_tree():
    """Whether a blob sits at its node's tree path, and follows it there.

    True on a store that renames (a disk), False on one that moves a blob by
    copying it (a bucket). Asked when used, never kept: a test swaps the
    storage under the app.
    """
    return storages["files"].moves_by_rename()


def new_blob_key():
    """A key no blob holds, for one write under the opaque layout."""
    return posixpath.join(BLOBS_ROOT, str(uuid_v7_or_v4()))


def is_opaque(key):
    """Whether *key* was minted by the opaque layout."""
    return key.startswith(f"{BLOBS_ROOT}/")


def user_root(username):
    """The directory a user's personal tree hangs from."""
    return posixpath.join(USERS_ROOT, username)


def tree_root(node):
    """The directory *node*'s tree hangs from: the groups', or its owner's."""
    if node.group_id:
        return GROUPS_ROOT
    return user_root(node.owner.username)


def live_path(node):
    """Where *node* sits in the live tree, whatever its trash state.

    From the denormalized ``path``, which a node's save keeps up to date for
    itself and its subtree, so no parent is read.
    """
    return posixpath.join(tree_root(node), *node.get_path().split("/"))


def write_key(node):
    """The key the next write of *node*'s content goes under."""
    return live_path(node) if mirrors_tree() else new_blob_key()
