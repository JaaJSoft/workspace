"""Converting a file the user picked to a smaller format.

The node stays the same row: its shares, tags, albums, comments and faces
follow it. Its content and its extension change, and a copy of the original
goes to the trash, so a conversion the user regrets is undone by restoring it.
"""

import logging
import posixpath

from django.core.files.base import ContentFile
from django.db import transaction

from workspace.common.logging import scrub

from . import storage_ops, tree
from .announcements import announce_replaced
from .content_writes import update_content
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
    expected_hash = node.content_hash
    try:
        # Through the storage: a FieldFile opened and closed here could not be
        # reopened by the copy below.
        with node.content.storage.open(node.content.name, "rb") as stream:
            original = stream.read()
    except OSError:
        logger.warning("Blob missing while optimizing %s", scrub(node.content.name))
        raise Refused(Refusal.NO_CONTENT) from None
    try:
        converted = conversion.convert(original)
    except ConversionFailed as exc:
        raise Refused(Refusal.NOT_CONVERTIBLE) from exc
    if len(converted) >= len(original):
        return Outcome.SKIPPED

    original_name = node.name
    with refusals(), transaction.atomic():
        # The trashed original and the converted file are both kept until the
        # trash is emptied.
        check_write_allowed(
            owner=node.owner_id, group=node.group_id, additional_bytes=len(converted)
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
            ContentFile(converted, name=new_name),
            acting_user=user,
            expected_hash=expected_hash,
            check_quota=False,
            bulk=True,
            same_picture=conversion.lossless,
        )
    announce_replaced(node, user)
    return Outcome.DONE
