"""Creating a vault, changing what its signature covers, and deleting it."""

from django.db import transaction

from ..models import Vault, VaultKeyWrap
from .metadata import vault_metadata_payload
from .records import (
    expect_signature,
    lock_contents,
    minting,
    store_signed,
    verify_signature,
)


def _payload(vault, identity):
    return vault_metadata_payload(
        vault_uuid=vault.uuid,
        owner_account_uuid=identity.uuid,
        encrypted_name=vault.encrypted_name,
        encrypted_description=vault.encrypted_description,
        icon=vault.icon,
        color=vault.color,
        key_version=vault.key_version,
        is_favorite=vault.is_favorite,
    )


def create_vault(user, identity, data):
    """Store the vault *data* describes, with its key sealed to *user*."""
    # key_version and is_favorite are the server's to set at creation, and
    # they are inside the signature: a client that signed anything else fails
    # here rather than writing a vault it cannot re-verify.
    vault = Vault(
        uuid=data["uuid"],
        owner=user,
        encrypted_name=data["encrypted_name"],
        encrypted_description=data["encrypted_description"],
        icon=data["icon"],
        color=data["color"],
        metadata_sig=data["metadata_sig"],
    )
    verify_signature(_payload(vault, identity), identity, data["metadata_sig"])
    with minting():
        vault.save(force_insert=True)
        VaultKeyWrap.objects.create(
            vault=vault,
            recipient=user,
            wrapped_key=data["wrapped_key"],
            key_version=vault.key_version,
            hpke_suite=data["hpke_suite"],
        )
    return vault


def vault_update_actions(vault, changes):
    """The registry actions writing *changes* over *vault* performs.

    One that changes nothing still re-signs the metadata: it counts as a
    rename.
    """
    actions = []
    if any(
        name in changes and changes[name] != getattr(vault, name)
        for name in ("encrypted_name", "encrypted_description")
    ):
        actions.append("rename")
    if any(
        name in changes and changes[name] != getattr(vault, name)
        for name in ("icon", "color")
    ):
        actions.append("set_appearance")
    if "is_favorite" in changes and changes["is_favorite"] != vault.is_favorite:
        actions.append("favorite" if changes["is_favorite"] else "unfavorite")
    return actions or ["rename"]


def update_vault(identity, vault, changes, signature, expected):
    """Lay *changes* over *vault* and store them under *signature*, while the
    vault still carries *expected*."""
    expect_signature(vault, expected)
    for name, value in changes.items():
        setattr(vault, name, value)
    vault.metadata_sig = signature
    # key_version comes from the row, never from the request: it moves on a
    # vault key rotation, which this does not perform.
    verify_signature(_payload(vault, identity), identity, signature)
    store_signed(vault, (*changes, "metadata_sig"), read_signature=expected)


@transaction.atomic
def delete_vault(vault):
    """Delete *vault* with everything it holds, and answer whether it was
    still there."""
    # A cascade deletes what a vault holds before the vault itself, the
    # other way round from every other write to it.
    lock_contents([vault.pk])
    # Under the owner it was read with: its uuid deleted and minted again by
    # someone else since is a vault nobody allowed this request to delete.
    deleted, _ = Vault.objects.filter(pk=vault.pk, owner_id=vault.owner_id).delete()
    return bool(deleted)
