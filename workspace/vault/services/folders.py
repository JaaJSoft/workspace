"""Folders, the only structure a vault has.

A folder's parent and position are plaintext, so the signature is the only
thing that covers them: the payload is rebuilt from the columns about to be
written, and anything else is refused.
"""

from django.core.exceptions import ValidationError
from django.db import transaction

from ..models import Vault, VaultFolder
from ..queries import visible_folders
from .metadata import folder_metadata_payload
from .records import expect_signature, minting, store_signed, verify_signature


class UnknownParent(Exception):
    """The parent named is not a folder of this vault. One from another vault
    and one that does not exist raise alike."""


class FolderInsideItself(Exception):
    """The parent named sits below the folder it would hold."""


def lock_tree(vault_ids):
    """Hold the folder trees of *vault_ids* until the transaction ends.

    A tree is checked as a whole - no cycle, no subfolder left behind - and
    written one row at a time, so two changes checked side by side can each be
    right alone and wrong together: A moved under B while B moves under A.
    Every change to the shape of a tree takes this first, then reads.
    """
    list(
        Vault.objects.select_for_update()
        .filter(pk__in=vault_ids)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _parent(user, vault, parent_uuid):
    if parent_uuid is None:
        return None
    parent = visible_folders(user, vault).filter(uuid=parent_uuid).first()
    if parent is None:
        raise UnknownParent
    return parent


def _checked(folder, identity):
    payload = folder_metadata_payload(
        folder_uuid=folder.uuid,
        vault_uuid=folder.vault_id,
        signer_account_uuid=identity.uuid,
        parent_uuid=folder.parent_id,
        position=folder.position,
        encrypted_name=folder.encrypted_name,
    )
    verify_signature(payload, identity, folder.metadata_sig)
    try:
        folder.full_clean(exclude=["uuid"])
    except ValidationError:
        # The parent was found in the vault, so what is left is a cycle.
        raise FolderInsideItself from None


@transaction.atomic
def create_folder(user, identity, vault, data):
    if data["parent"] is not None:
        lock_tree([vault.pk])
    folder = VaultFolder(
        uuid=data["uuid"],
        vault=vault,
        parent=_parent(user, vault, data["parent"]),
        encrypted_name=data["encrypted_name"],
        position=data["position"],
        metadata_sig=data["metadata_sig"],
    )
    _checked(folder, identity)
    with minting():
        folder.save(force_insert=True)
    return folder


@transaction.atomic
def update_folder(user, identity, folder, changes, signature, expected):
    """Lay *changes* over *folder* and store them under *signature*, while
    the folder still carries *expected*: a rename, a move and a new position
    are one write."""
    expect_signature(folder, expected)
    if "parent" in changes:
        lock_tree([folder.vault_id])
        folder.parent = _parent(user, folder.vault, changes["parent"])
    for name in ("encrypted_name", "position"):
        if name in changes:
            setattr(folder, name, changes[name])
    folder.metadata_sig = signature
    _checked(folder, identity)
    store_signed(folder, (*changes, "metadata_sig"), read_signature=expected)
