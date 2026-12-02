"""Writing an entry: one row, its fields, its tags, one signature.

All three in one transaction, because the signature covers all three. A write
split across requests would leave a stored signature matching nothing, and the
client that next opened the entry would read a legitimate half-write as
tampering.
"""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from ..models import EntryField, VaultEntry
from ..queries import visible_folders, visible_tags
from .metadata import entry_metadata_payload
from .records import (
    RecordChanged,
    expect_signature,
    expect_stored_signature,
    lock_contents,
    minting,
    store_signed,
    verify_signature,
)


class EntryWriteError(Exception):
    """A folder or a tag the caller named is not in this vault.

    Naming a row from another vault and naming one that does not exist raise
    the same subclass on purpose: telling those two apart would say whether a
    UUID exists somewhere the caller cannot see. Which *kind* of reference was
    bad is safe to report, and the view maps the subclass to its own wording
    rather than echoing an exception.
    """


class UnknownFolder(EntryWriteError):
    pass


class UnknownTag(EntryWriteError):
    pass


class Unstorable(EntryWriteError):
    """The model refused the row. ``resolve_folder`` already scoped the
    folder to the vault, so this is a floor that should never be reached."""


# What a write stores: the columns entry_signature_payload covers and the
# signature over them. The trash stamp and last use are outside the signature
# and belong to other writers; republishing them from the instance the request
# loaded would undo a trash that landed meanwhile.
SIGNED_ENTRY_COLUMNS = (
    "type",
    "folder",
    "encrypted_name",
    "encrypted_notes",
    "key_version",
    "entry_version",
    "is_favorite",
    "metadata_sig",
)


def entry_signature_payload(entry, *, signer_account_uuid, tag_uuids, fields):
    """The payload the signature covers, built from the row about to be
    written - never from what the request said it was writing."""
    return entry_metadata_payload(
        entry_uuid=entry.uuid,
        vault_uuid=entry.vault_id,
        signer_account_uuid=signer_account_uuid,
        entry_type=entry.type,
        folder_uuid=entry.folder_id,
        encrypted_name=entry.encrypted_name,
        encrypted_notes=entry.encrypted_notes,
        key_version=entry.key_version,
        entry_version=entry.entry_version,
        is_favorite=entry.is_favorite,
        tag_uuids=tag_uuids,
        fields=fields,
    )


def resolve_folder(user, vault, folder_uuid):
    """The folder, or None when none was named. Raises on anything else.

    ``visible_folders`` is scoped to the vault, so a folder from elsewhere and
    a folder that does not exist both come back empty.
    """
    if folder_uuid is None:
        return None
    folder = visible_folders(user, vault).filter(uuid=folder_uuid).first()
    if folder is None:
        raise UnknownFolder
    return folder


def resolve_tags(user, vault, tag_uuids):
    """The tags, in the order asked for. Raises unless every one is in *vault*.

    This is the check ``VaultEntry.clean()`` cannot make: Django validates a
    many-to-many only once the row exists, so a tag from another vault would
    otherwise be attached after the entry was already written.
    """
    wanted = list(dict.fromkeys(str(value) for value in tag_uuids))
    if not wanted:
        return []
    found = {
        str(tag.uuid): tag for tag in visible_tags(user, vault).filter(uuid__in=wanted)
    }
    missing = [value for value in wanted if value not in found]
    if missing:
        raise UnknownTag
    return [found[value] for value in wanted]


def stored_entry_data(entry):
    """What *entry* stores, in the words of a write: what a partial update
    is laid over. Reads the prefetched tags and fields."""
    return {
        "type": entry.type,
        "folder": entry.folder_id,
        "tags": [tag.uuid for tag in entry.tags.all()],
        "is_favorite": entry.is_favorite,
        "encrypted_name": entry.encrypted_name,
        "encrypted_notes": entry.encrypted_notes,
        "fields": {
            field.field_id: field.encrypted_value for field in entry.fields.all()
        },
    }


@transaction.atomic
def write_entry(entry, *, tags, fields, read_signature=None):
    """Store *entry*, its tag set and its complete field set.

    A new entry is inserted, and a uuid already taken raises IntegrityError
    instead of overwriting the row that holds it. An existing one is written
    where *read_signature* still stands.

    The field set is replaced wholesale rather than diffed: the signature
    covers the whole set, so a diff would be an optimisation of the one
    operation whose atomicity is the point.
    """
    try:
        entry.full_clean(exclude=["uuid"])
    except ValidationError:
        raise Unstorable from None
    if read_signature is None:
        entry.save(force_insert=True)
    else:
        # The row first: under PostgreSQL its lock serialises this write with
        # another one before a tag or a field moves.
        store_signed(entry, SIGNED_ENTRY_COLUMNS, read_signature=read_signature)
    entry.tags.set(tags)
    entry.fields.all().delete()
    EntryField.objects.bulk_create(
        EntryField(entry=entry, field_id=field_id, encrypted_value=value)
        for field_id, value in fields.items()
    )
    return entry


def _filled(entry, user, identity, data):
    """Lay *data* on *entry* and check its signature: the tags to store.

    Nothing touches the database before the signature verifies: the payload
    is built from the instance carrying exactly the columns about to be
    written.
    """
    folder = resolve_folder(user, entry.vault, data["folder"])
    tags = resolve_tags(user, entry.vault, data["tags"])
    entry.type = data["type"]
    entry.folder = folder
    entry.is_favorite = data["is_favorite"]
    entry.encrypted_name = data["encrypted_name"]
    entry.encrypted_notes = data["encrypted_notes"]
    entry.metadata_sig = data["metadata_sig"]
    payload = entry_signature_payload(
        entry,
        signer_account_uuid=identity.uuid,
        tag_uuids=[tag.uuid for tag in tags],
        fields=data["fields"],
    )
    verify_signature(payload, identity, data["metadata_sig"])
    return tags


def create_entry(user, identity, vault, data):
    # The generation the vault key is on right now, never the column default:
    # an entry created after a rotation would otherwise sign a key generation
    # it was not encrypted under.
    entry = VaultEntry(uuid=data["uuid"], vault=vault, key_version=vault.key_version)
    with minting():
        # Before the folder and the tags are looked up: a deletion of either
        # then waits for this write, or this write finds them gone.
        lock_contents([vault.pk])
        tags = _filled(entry, user, identity, data)
        write_entry(entry, tags=tags, fields=data["fields"])
    return entry


def update_entry(user, identity, entry, data):
    """Store *data*, every signed attribute of *entry*, over it, while the
    entry still carries the signature *data* expects."""
    expected = data["expected_sig"]
    expect_signature(entry, expected)
    try:
        with transaction.atomic():
            # Before the entry's row is touched: see create_entry.
            lock_contents([entry.vault_id])
            # A deletion that finished while this waited took the folder or
            # a tag away and re-signed the entry: it changed, which is not
            # the same answer as naming a folder that does not exist.
            expect_stored_signature(entry, expected)
            tags = _filled(entry, user, identity, data)
            write_entry(
                entry, tags=tags, fields=data["fields"], read_signature=expected
            )
    except IntegrityError:
        # A row it names went away all the same: a foreign key is checked
        # when the transaction ends.
        raise RecordChanged from None


def entry_queryset():
    """Entries with everything a listing renders, in a fixed number of queries."""
    return VaultEntry.objects.select_related("folder", "vault").prefetch_related(
        "fields", "tags"
    )


def required_entry_actions(entry, data):
    """The registry actions a write of *data* over *entry* amounts to.

    *data* names every signed attribute - a partial update was laid over the
    stored ones first - so what it asks for is what differs from the stored
    row. A write that differs from nothing requires nothing,
    which is why re-sending a trashed entry unchanged stays harmless. Reads
    the prefetched tags and fields: no query of its own.
    """
    required = []
    if data["folder"] != entry.folder_id:
        required.append("move")
    if {tag.uuid for tag in entry.tags.all()} != set(data["tags"]):
        required.append("set_tags")
    if data["is_favorite"] != entry.is_favorite:
        required.append("favorite" if data["is_favorite"] else "unfavorite")
    stored_fields = {
        field.field_id: field.encrypted_value for field in entry.fields.all()
    }
    if (
        data["type"] != entry.type
        or data["encrypted_name"] != entry.encrypted_name
        or data["encrypted_notes"] != entry.encrypted_notes
        or data["fields"] != stored_fields
    ):
        required.append("edit")
    return required
