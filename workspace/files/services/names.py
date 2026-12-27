"""Who holds a name in a folder, and inserting a node under one."""

import gc
import logging
import posixpath
import uuid
from contextlib import contextmanager

from django.db import IntegrityError, transaction
from django.utils.translation import gettext, gettext_lazy

from workspace.common.logging import scrub
from workspace.common.text import caseless

from ..models import File, canonical_name, tree_q
from ..storage_layout import mirrors_tree, new_blob_key
from . import bucket_usage
from .folder_dates import touch_folders
from .storage_ops import blob_held_elsewhere, drop_blob, unique_copy_name
from .tree_locks import lock_in_tree

logger = logging.getLogger(__name__)

# Enough for every upload of a batch to lose the same name once.
CLAIM_ATTEMPTS = 20

# Under the storage root, so on the volume the tree lives on and a staged
# blob is renamed into place; outside ``files/``, so the disk sync never
# mistakes one for a file.
STAGING_DIR = "tmp/staged"


FILE_NAME_TAKEN = gettext_lazy(
    "A file with the same name already exists in this folder."
)
FOLDER_NAME_TAKEN = gettext_lazy(
    "A folder with the same name already exists in this folder."
)
GROUP_FOLDER_NAME_TAKEN = gettext_lazy("A group folder already has this name.")


class NameTaken(ValueError):
    """A live node of that folder already holds the name.

    ``among_group_roots``: the name was asked for a group's root folder, and
    the root folder of a group the caller may know nothing of can hold it.
    """

    def __init__(self, held_by_folder=False, *, among_group_roots=False):
        self.held_by_folder = held_by_folder
        self.among_group_roots = among_group_roots
        if among_group_roots:
            message = GROUP_FOLDER_NAME_TAKEN
        else:
            message = FOLDER_NAME_TAKEN if held_by_folder else FILE_NAME_TAKEN
        super().__init__(message)


class ParentGone(Exception):
    """The folder a node was to be created in is deleted or in the trash."""


def _taken(owner, parent, name, group=None):
    conflict = find_node_conflict(owner, parent, name, group=group)
    return NameTaken(
        held_by_folder=conflict is not None
        and conflict.node_type == File.NodeType.FOLDER,
        among_group_roots=_among_group_roots(parent, group),
    )


@contextmanager
def name_claim(owner, parent, name, *, group=None):
    """Run a row write that takes *name*, raising ``NameTaken`` if it is held.

    *group* as for :func:`sibling_nodes`.

    The block runs in its own savepoint, so a refused write leaves an
    enclosing transaction usable.
    """
    try:
        with transaction.atomic():
            yield
    except IntegrityError as error:
        markers = File.LIVE_NAME_CONSTRAINTS + File.LIVE_NAME_CLASH_MARKERS
        if not any(marker in str(error) for marker in markers):
            raise
        raise _taken(owner, parent, name, group) from error


class _Staged:
    """Bytes written to the staging area, waiting for their row."""

    def __init__(self, name):
        self.name = name


class _Stored:
    """Bytes written under the key their row will name, waiting for it."""

    def __init__(self, name):
        self.name = name
        self.named = False


@contextmanager
def _staged(content):
    """*content* written out before any transaction opens.

    The transaction that inserts the row holds SQLite's write lock from its
    first statement, so the bytes - a large copy, an upload spooled on another
    device - must not be written inside it.

    Where the layout mirrors the tree the blob's path derives from the name
    the INSERT is about to claim, so the bytes wait in the staging area and
    are renamed into place once the row holds the name. Under the opaque
    layout they go straight under their own key, which nothing can hold
    already, and stay there unless no row comes to name them.
    """
    if content is None:
        yield None
        return
    storage = File._meta.get_field("content").storage
    if not mirrors_tree():
        stored = _Stored(storage.save(new_blob_key(), content))
        try:
            yield stored
        finally:
            if not stored.named:
                drop_blob(stored.name)
        return
    staged = storage.save(posixpath.join(STAGING_DIR, uuid.uuid4().hex), content)
    try:
        yield _Staged(staged)
    finally:
        try:
            storage.delete(staged)  # nothing left once it moved into place
        except OSError:
            logger.warning("Could not remove staged blob %s", scrub(staged))


def purge_staged(before):
    """Delete the staged blobs last written before *before*; return how many.

    :func:`_staged` removes its blob however its request ends, but a worker
    killed inside it - a deploy, the OOM killer, a timeout - never gets that
    far, and the staging area is on the persistent volume, which no restart
    empties.
    """
    storage = File._meta.get_field("content").storage
    try:
        _dirs, names = storage.listdir(STAGING_DIR)
    except FileNotFoundError:
        return 0
    purged = 0
    for name in names:
        staged = posixpath.join(STAGING_DIR, name)
        try:
            if storage.get_modified_time(staged) >= before:
                continue
        except FileNotFoundError:
            continue  # its request finished in the meantime
        storage.delete(staged)
        purged += 1
    return purged


def _place(storage, staged, node):
    destination = node.content.name
    if blob_held_elsewhere(storage, destination, node):
        raise NameTaken()
    try:
        storage.move(staged.name, destination, overwrite=True)
    except PermissionError:
        # Windows refuses to replace a file a forgotten handle still holds,
        # and a free name's leftover blob can have one until the collector
        # runs. Nothing reachable is open there: no other row uses it.
        gc.collect()
        storage.move(staged.name, destination, overwrite=True)


def _hold_live(parent):
    """Hold *parent* for the insert below it, or raise ``ParentGone``."""
    held = File.objects.select_for_update(of=("self",)).filter(
        pk=parent.pk, deleted_at__isnull=True
    )
    if held.values_list("pk", flat=True).first() is None:
        raise ParentGone


def _insert(node, content, *, live_parent=False):
    """INSERT *node* over the bytes :func:`_staged` wrote out for it.

    Where the layout mirrors the tree the row goes first because it is what
    reserves the name: the blob path derives from the name and the storage
    overwrites in place, so bytes put there before a refused INSERT would
    land on the sibling that holds the name. The staged bytes are then moved
    to that path, and both commit together: a failed move takes the row with
    it. Under the opaque layout the bytes already sit under their key, and
    the row only has to name it.
    """
    field = File._meta.get_field("content")
    with transaction.atomic():
        # Before the path is read off the parent, here and in ``save``.
        lock_in_tree(node.parent_id)
        if live_parent and node.parent is not None:
            _hold_live(node.parent)
        if isinstance(content, _Stored):
            node.content = content.name
        elif content is not None:
            node.path = File._build_path_for(node.name, node.parent_id)
            node.content = field.storage.get_available_name(
                field.generate_filename(node, node.name),
                max_length=field.max_length,
            )
        with name_claim(node.owner, node.parent, node.name, group=node.group_id):
            node.save()
        touch_folders(node.parent_id)
        if isinstance(content, _Staged):
            _place(field.storage, content, node)
        if node.node_type == File.NodeType.FILE and node.size:
            bucket_usage.charge_row(node.owner_id, node.group_id, node.size)
    if isinstance(content, _Stored):
        content.named = True
    return node


def insert_node(node, content=None, *, live_parent=False):
    """INSERT *node* and put *content* in place, or raise ``NameTaken``.

    ``live_parent=True`` checks in the same transaction that the parent is
    still out of the trash, and raises ``ParentGone`` when it is not: for a
    long job, which picked the folder well before it writes into it.
    """
    with _staged(content) as staged:
        return _insert(node, staged, live_parent=live_parent)


def insert_node_keeping_both(node, content=None):
    """:func:`insert_node` under *node*'s name, or the first free copy name.

    A name free when it was picked can be taken before the INSERT lands; the
    loser picks again from what the folder holds then, with the bytes it
    staged once.
    """
    requested = node.name
    with _staged(content) as staged:
        for _ in range(CLAIM_ATTEMPTS):
            node.name = available_node_name(
                node.owner,
                node.parent,
                requested,
                node.node_type,
                group=node.group_id,
            )
            try:
                return _insert(node, staged)
            except NameTaken:
                continue
    raise _taken(node.owner, node.parent, node.name, node.group_id)


def _among_group_roots(parent, group):
    return parent is None and group is not None


def sibling_nodes(owner, parent, *, group=None):
    """Live nodes that share a namespace with a node *owner* puts in *parent*.

    Both node types, because the storage layout mirrors the tree: a file and
    a folder of the same name in the same parent resolve to one path, and so
    do two folders. Names are unique per folder within a group, and per owner
    otherwise.

    At the root the two namespaces are separate directories - ``files/users/
    <username>`` and ``files/groups`` - so a personal node never competes
    with a group root folder the same user happens to own. The root folders of
    every group do compete with one another, since they all sit in the one
    directory: with *group* (a group or its id) and no *parent*, the siblings
    are the other groups' roots. They are only good for comparing names: the
    caller may have no access to them.
    """
    if _among_group_roots(parent, group):
        return File.objects.filter(
            group__isnull=False, parent__isnull=True, deleted_at__isnull=True
        )
    owner_id = getattr(owner, "pk", owner)
    group_id = parent.group_id if parent else None
    return File.objects.filter(
        tree_q(owner_id, group_id), parent=parent, deleted_at__isnull=True
    )


def sibling_files(owner, parent):
    """The file half of :func:`sibling_nodes`.

    Only for the replace-on-conflict flows, which need the row they would be
    overwriting: replacing a folder with a file is not a thing. So it never
    reaches the other groups' roots, which are not the caller's to overwrite.
    """
    return sibling_nodes(owner, parent).filter(node_type=File.NodeType.FILE)


def find_name_conflict(owner, parent, name, *, exclude_pk=None):
    """Return the live *file* already using *name* in that folder, or None."""
    qs = sibling_files(owner, parent).filter(name_key=caseless(name))
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    return qs.first()


def find_node_conflict(owner, parent, name, *, group=None, exclude_pk=None):
    """Return the live file *or folder* already using *name*, or None.

    *group* as for :func:`sibling_nodes`.
    """
    qs = sibling_nodes(owner, parent, group=group).filter(name_key=caseless(name))
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    return qs.first()


def check_name_available(
    owner, parent, name, node_type, *, group=None, exclude_pk=None
):
    """Raise ``ValueError`` if the name is taken in that folder.

    Caseless, across both node types, ignoring soft-deleted records (a
    trashed node's bytes are moved out of the tree, so its name is free).
    For group folders, uniqueness is scoped to the group rather than the
    owner, and a group's root folder (*group*, without a parent) competes
    with those of the other groups.
    """
    conflict = find_node_conflict(
        owner, parent, name, group=group, exclude_pk=exclude_pk
    )
    if conflict is None:
        return
    raise NameTaken(
        held_by_folder=conflict.node_type == File.NodeType.FOLDER,
        among_group_roots=_among_group_roots(parent, group),
    )


def available_node_name(owner, parent, name, node_type, *, group=None, avoiding=()):
    """*name*, or the first free ``name (Copy N)`` variant in that folder.

    *avoiding* lists further folders whose names must not be reused either -
    a file renamed before it moves must fit both its old and its new folder.
    *group* as for :func:`sibling_nodes`.
    """
    taken = set(
        sibling_nodes(owner, parent, group=group).values_list("name", flat=True)
    )
    for other in avoiding:
        taken.update(sibling_nodes(owner, other).values_list("name", flat=True))
    return unique_copy_name(canonical_name(name), node_type, taken)


def available_file_name(owner, parent, name, *, avoiding=()):
    """:func:`available_node_name` for a file."""
    return available_node_name(
        owner, parent, name, File.NodeType.FILE, avoiding=avoiding
    )


def _tree_of(node):
    """What tells the tree of *node* from the others, as ``tree_q`` does."""
    if node.group_id:
        return ("group", node.group_id)
    return ("user", node.owner_id)


def is_below(node, folder):
    """Whether *node* is somewhere inside *folder*, going by their paths.

    Within one tree only: a personal folder and a group's can have the same
    path, and neither holds what is in the other.
    """
    return _tree_of(node) == _tree_of(folder) and node.path.startswith(
        f"{folder.path}/"
    )


def validate_move_target(file_obj, new_parent):
    """Raise ``ValueError`` if *new_parent* would put a folder inside itself.

    The structural half of ``tree.validate_move_target``, which also
    decides whether the caller may write there.
    """
    if file_obj.node_type == File.NodeType.FOLDER:
        if new_parent.pk == file_obj.pk:
            raise ValueError(gettext("Cannot move a folder into itself."))
        if is_below(new_parent, file_obj):
            raise ValueError(
                gettext("Cannot move a folder into one of its descendants.")
            )
