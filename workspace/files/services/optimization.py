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

from . import storage_ops, tree
from .announcements import announce_replaced
from .content_writes import claim_content, update_content
from .conversions import ConversionFailed, conversion_for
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
        original_size = _convert(node, conversion, converted)
        converted_size = os.path.getsize(converted)
        if converted_size >= original_size:
            return Outcome.SKIPPED
        with open(converted, "rb") as stream:
            _replace(user, node, conversion, DjangoFile(stream), converted_size)
    announce_replaced(node, user)
    return Outcome.DONE


def _convert(node, conversion, target):
    """Write the converted form of *node* at *target*, a local path, and
    answer the size of what was converted."""
    storage = node.content.storage
    try:
        with storage.local_path(
            node.content.name, max_bytes=conversion.max_size
        ) as source:
            conversion.convert(source, target)
            return os.path.getsize(source)
    except (ConversionFailed, BlobTooLarge) as exc:
        raise Refused(Refusal.NOT_CONVERTIBLE) from exc
    except FileNotFoundError:
        logger.warning("Blob missing while optimizing %s", scrub(node.content.name))
        raise Refused(Refusal.NO_CONTENT) from None


def _replace(user, node, conversion, content, converted_size):
    """Put *content* in place of *node*'s bytes, its original in the trash."""
    expected_hash = node.content_hash
    original_name = node.name
    with refusals(), transaction.atomic():
        # Before anything moves: a write that landed during the conversion
        # must refuse this one while the blob is still where its row says.
        claim_content(node, user, expected_hash)
        # The trashed original and the converted file are both kept until the
        # trash is emptied.
        check_write_allowed(
            owner=node.owner_id, group=node.group_id, additional_bytes=converted_size
        )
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
        update_content(
            node,
            content,
            acting_user=user,
            expected_hash=expected_hash,
            check_quota=False,
            bulk=True,
            lossless_conversion_of=expected_hash if conversion.lossless else None,
        )
