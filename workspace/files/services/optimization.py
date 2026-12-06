"""Converting a file the user picked to a smaller format.

The node stays the same row: its shares, tags, albums, comments and faces
follow it. Its content and its extension change, and a copy of the original
goes to the trash, so a conversion the user regrets is undone by restoring it.
"""

import logging
import os
import posixpath
import tempfile

from django.core.files.base import File as DjangoFile
from django.db import transaction

from workspace.common.logging import scrub
from workspace.common.storage.backend import BlobTooLarge

from ..models import File
from . import storage_ops, tree
from .announcements import announce_replaced
from .content_writes import claim_content, update_content
from .conversions import ConversionFailed, conversion_for
from .hard_delete import delete_for_good
from .names import available_node_name
from .quota import check_write_allowed
from .refusals import Refusal, Refused, refusals, require_action, require_unlocked
from .transfers import Outcome
from .trash import soft_delete

logger = logging.getLogger(__name__)


def converted_name(name, extension):
    """*name* under the extension of its converted form."""
    stem, _ = posixpath.splitext(name)
    return f"{stem or name}.{extension}"


def optimize_item(user, node):
    """Convert *node* for *user*; ``Outcome.SKIPPED`` when it would not shrink."""
    require_action("optimize", user, node)
    require_unlocked(user, node)
    conversion = conversion_for(node)
    with tempfile.TemporaryDirectory(prefix="optimize-") as workdir:
        converted = os.path.join(workdir, f"converted.{conversion.extension}")
        _convert(node, conversion, converted)
        converted_size = os.path.getsize(converted)
        # The row's size, not the blob's: the row's hash is checked again
        # before the write, so it still describes what was converted.
        if converted_size >= node.size:
            return Outcome.SKIPPED
        with open(converted, "rb") as stream:
            _replace(user, node, conversion, DjangoFile(stream), converted_size)
    announce_replaced(node, user)
    return Outcome.DONE


def _convert(node, conversion, target):
    """Write the converted form of *node* at *target*, a local path."""
    storage = node.content.storage
    try:
        with storage.local_path(
            node.content.name, max_bytes=conversion.max_size
        ) as source:
            conversion.convert(source, target)
    except (ConversionFailed, BlobTooLarge) as exc:
        raise Refused(Refusal.NOT_CONVERTIBLE) from exc
    except FileNotFoundError:
        logger.warning("Blob missing while optimizing %s", scrub(node.content.name))
        raise Refused(Refusal.NO_CONTENT) from None


def _replace(user, node, conversion, content, converted_size):
    """Put *content* in place of *node*'s bytes, its original in the trash."""
    expected_hash = node.content_hash
    with refusals(), transaction.atomic():
        # Before anything moves: a write that landed during the conversion
        # must refuse this one while the blob is still where its row says.
        claim_content(node, user, expected_hash)
        # Read again once held: a rename or a trip to the trash during the
        # conversion moved the blob, and another file may have its old name.
        node.refresh_from_db()
        require_action("optimize", user, node)
        # The trashed original and the converted file are both kept until the
        # trash is emptied.
        check_write_allowed(
            owner=node.owner_id, group=node.group_id, additional_bytes=converted_size
        )
        original_name = node.name
        new_name = available_node_name(
            node.owner,
            node.parent,
            converted_name(original_name, conversion.extension),
            node.node_type,
        )
        # Renamed first, so the original's copy can take its name.
        tree.rename(node, new_name, acting_user=user)
        copy = storage_ops.copy_node(node, node.parent, node.owner, name=original_name)
        soft_delete(copy, acting_user=user)
    # Its own transaction: one rolled back after the bytes are written would
    # put the row back over the converted bytes, and the original's copy
    # would go with it.
    try:
        with refusals():
            update_content(
                node,
                content,
                acting_user=user,
                expected_hash=expected_hash,
                check_quota=False,
                bulk=True,
                converted_from=expected_hash,
            )
    except BaseException:
        _take_back(user, node, copy, original_name, expected_hash)
        raise


def _take_back(user, node, copy, original_name, expected_hash):
    """Undo the rename and the copy of a conversion whose bytes were not
    written: the file goes back to its name, and a copy of what it still
    holds leaves the trash. Best effort: what fails is logged, nothing is lost.
    """
    current = File.objects.filter(pk=node.pk).values_list("content_hash", flat=True)
    current = current.first()
    if current is None or (current != expected_hash and current == node.content_hash):
        # Gone, or converted after all: both versions stay as they are.
        return
    try:
        with transaction.atomic():
            node.refresh_from_db()
            tree.rename(node, original_name, acting_user=user)
            if current == expected_hash:
                delete_for_good(copy, acting_user=user)
    except Exception:
        logger.exception(
            "Could not take back the optimization of %s", scrub(node.content.name)
        )
