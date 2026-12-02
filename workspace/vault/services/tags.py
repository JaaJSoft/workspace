"""Tags, the flat half of a vault's structure.

A tag's colour is plaintext, so the signature is the only thing covering it.
"""

from ..models import VaultTag
from .metadata import tag_metadata_payload
from .records import (
    expect_signature,
    lock_contents,
    minting,
    store_signed,
    verify_signature,
)


def _verify(tag, identity):
    payload = tag_metadata_payload(
        tag_uuid=tag.uuid,
        vault_uuid=tag.vault_id,
        signer_account_uuid=identity.uuid,
        encrypted_name=tag.encrypted_name,
        color=tag.color,
    )
    verify_signature(payload, identity, tag.metadata_sig)


def create_tag(identity, vault, data):
    tag = VaultTag(
        uuid=data["uuid"],
        vault=vault,
        encrypted_name=data["encrypted_name"],
        color=data["color"],
        metadata_sig=data["metadata_sig"],
    )
    _verify(tag, identity)
    with minting():
        lock_contents([vault.pk])
        tag.save(force_insert=True)
    return tag


def update_tag(identity, tag, changes, signature, expected):
    """Lay *changes* over *tag* and store them under *signature*, while the
    tag still carries *expected*."""
    expect_signature(tag, expected)
    for name, value in changes.items():
        setattr(tag, name, value)
    tag.metadata_sig = signature
    _verify(tag, identity)
    store_signed(tag, (*changes, "metadata_sig"), read_signature=expected)
