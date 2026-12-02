"""Fixtures shared by the API test modules.

Every test that writes a record needs a real Ed25519 key and a real signature -
the views verify one, and a stubbed signature would only prove the stub agrees
with itself. Building that account in one place keeps the payload key sets
under test in the builders rather than copied across files.
"""

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth import get_user_model

from workspace.vault.models import AccountIdentity, Vault, VaultKeyWrap
from workspace.vault.services.metadata import (
    canonical_cbor,
    entry_metadata_payload,
    folder_metadata_payload,
    tag_metadata_payload,
    vault_metadata_payload,
)
from workspace.vault.tests.reference.encoding import to_base64url

User = get_user_model()

# The algorithm bytes the wire format prefixes its keys and signatures with.
PUBKEY_ALG_ED25519 = 0x02
SIG_ALG_ED25519 = 0x01

HPKE_SUITE = {"kem_id": 32, "kdf_id": 1, "aead_id": 2, "mode": 0}


def sealed(label: str, format_version: int = 2, key_version: int = 1) -> str:
    """A wire-format AES-256-GCM value whose body is *label*.

    The server checks a ciphertext's header on write and can never read its
    body, so this is all a write needs - and two labels give two values.
    """
    header = bytes([format_version, 1, 1, 0, key_version, 12])
    return to_base64url(header + bytes(12) + label.encode().ljust(16, b"\0"))


def sealed_envelope(label: str, format_version: int = 2) -> str:
    """A sealed account private key as onboarding writes it: direct KDF, key
    version zero, because the unwrap key seals it with no per-value derivation
    in between."""
    header = bytes([format_version, 1, 0, 0, 0, 12])
    return to_base64url(header + bytes(12) + label.encode().ljust(16, b"\0"))


def make_account(username="owner", password="pw"):
    """A user with an active vault identity, and the private key behind it."""
    user = User.objects.create_user(username=username, password=password)
    signer = Ed25519PrivateKey.generate()
    identity = AccountIdentity.objects.create(
        user=user,
        kdf_salt="SALT",
        state=AccountIdentity.State.ACTIVE,
        sig_public=to_base64url(
            bytes([PUBKEY_ALG_ED25519]) + signer.public_key().public_bytes_raw()
        ),
    )
    return user, signer, identity


def sign(signer, payload):
    """The wire form of *signer*'s signature over a canonically encoded
    payload: one algorithm byte, then the 64 raw bytes."""
    return to_base64url(bytes([SIG_ALG_ED25519]) + signer.sign(canonical_cbor(payload)))


def make_vault(owner, **overrides):
    """A stored vault. Its own signature is not re-verified on read, so the
    bytes only have to be non-empty."""
    fields = {
        "encrypted_name": sealed("sealed"),
        "metadata_sig": "AXNpZ25hdHVyZQ",
    }
    fields.update(overrides)
    return Vault.objects.create(owner=owner, **fields)


def make_key_wrap(vault, recipient, **overrides):
    """The row that makes *recipient* a member - not an owner - of *vault*."""
    fields = {"wrapped_key": "ZW5jfHdyYXA", "hpke_suite": HPKE_SUITE}
    fields.update(overrides)
    return VaultKeyWrap.objects.create(vault=vault, recipient=recipient, **fields)


def signed_update(row, signature, **changes):
    """The body of an update of *row*: *changes*, the signature *row* was
    read with and *signature*, the one it will be stored under."""
    return {**changes, "expected_sig": row.metadata_sig, "metadata_sig": signature}


def vault_signature(signer, identity, vault, **changes):
    """*signer*'s signature of *vault* as it will be stored once *changes*
    land: what a browser sends with a partial update."""
    values = {
        name: getattr(vault, name)
        for name in (
            "encrypted_name",
            "encrypted_description",
            "icon",
            "color",
            "key_version",
            "is_favorite",
        )
    } | changes
    payload = vault_metadata_payload(
        vault_uuid=vault.uuid, owner_account_uuid=identity.uuid, **values
    )
    return sign(signer, payload)


def folder_signature(signer, identity, folder, **changes):
    """The same for a folder. ``parent`` is a uuid or None."""
    values = {
        "parent": folder.parent_id,
        "position": folder.position,
        "encrypted_name": folder.encrypted_name,
    } | changes
    payload = folder_metadata_payload(
        folder_uuid=folder.uuid,
        vault_uuid=folder.vault_id,
        signer_account_uuid=identity.uuid,
        parent_uuid=values["parent"],
        position=values["position"],
        encrypted_name=values["encrypted_name"],
    )
    return sign(signer, payload)


def tag_signature(signer, identity, tag, **changes):
    values = {"encrypted_name": tag.encrypted_name, "color": tag.color} | changes
    payload = tag_metadata_payload(
        tag_uuid=tag.uuid,
        vault_uuid=tag.vault_id,
        signer_account_uuid=identity.uuid,
        **values,
    )
    return sign(signer, payload)


def entry_signature(signer, identity, entry, **changes):
    """The same for an entry. ``folder`` is a uuid or None, ``tags`` a list of
    uuids and ``fields`` a map; the two sets default to what *entry* stores."""
    values = {
        "type": entry.type,
        "folder": entry.folder_id,
        "is_favorite": entry.is_favorite,
        "encrypted_name": entry.encrypted_name,
        "encrypted_notes": entry.encrypted_notes,
    } | changes
    tags = values.pop("tags", None)
    if tags is None:
        tags = list(entry.tags.values_list("uuid", flat=True))
    fields = values.pop("fields", None)
    if fields is None:
        fields = dict(entry.fields.values_list("field_id", "encrypted_value"))
    payload = entry_metadata_payload(
        entry_uuid=entry.uuid,
        vault_uuid=entry.vault_id,
        signer_account_uuid=identity.uuid,
        entry_type=values["type"],
        folder_uuid=values["folder"],
        encrypted_name=values["encrypted_name"],
        encrypted_notes=values["encrypted_notes"],
        key_version=entry.key_version,
        entry_version=entry.entry_version,
        is_favorite=values["is_favorite"],
        tag_uuids=tags,
        fields=fields,
    )
    return sign(signer, payload)
