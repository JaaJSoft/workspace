"""Deleting folders and tags, and re-signing the entries they leave.

An entry's folder and its tags are inside its signature, so neither can go
without the entry being signed again by its writer. The entries arrive
re-signed with the deletion, and the whole of it lands in one transaction:
the server writes only signatures it verified, and never one on a client's
behalf.
"""

from django.db import IntegrityError, transaction

from ..models import VaultEntry, VaultFolder, VaultTag
from .entries import entry_signature_payload
from .folders import lock_tree
from .records import RecordChanged, store_signed, verify_signature

# The folders named leave one of their subfolders out.
SUBFOLDER_LEFT_OUT = "subfolder_left_out"
# The entries sent re-signed are not the ones the deletion changes.
ENTRIES_DIFFER = "entries_differ"
# What the deletion read moved before it was written.
MOVED_MEANWHILE = "moved_meanwhile"


class ContentsChanged(Exception):
    """The stored state is not what the request describes."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def descendant_ids(folder_ids):
    """The primary keys of every folder below *folder_ids*, at any depth."""
    found = set()
    frontier = set(folder_ids)
    while frontier:
        frontier = (
            set(
                VaultFolder.objects.filter(parent_id__in=frontier).values_list(
                    "pk", flat=True
                )
            )
            - found
        )
        found |= frontier
    return found


def _resign(identity, entry, signature, *, tag_uuids, columns=()):
    """Store *columns* of *entry* as they stand in memory, under *signature*.

    With no column of its own to write, the entry was not edited - a tag it
    carried went away - and it keeps its edit date.
    """
    read_signature = entry.metadata_sig
    entry.metadata_sig = signature
    # Built from the entry as it will be stored, not as it is on disk.
    payload = entry_signature_payload(
        entry,
        signer_account_uuid=identity.uuid,
        tag_uuids=tag_uuids,
        fields={field.field_id: field.encrypted_value for field in entry.fields.all()},
    )
    verify_signature(payload, identity, signature)
    try:
        store_signed(
            entry,
            (*columns, "metadata_sig"),
            read_signature=read_signature,
            touch=bool(columns),
        )
    except RecordChanged:
        raise ContentsChanged(MOVED_MEANWHILE) from None


@transaction.atomic
def delete_folders(identity, folders, resigned):
    """Delete *folders*, leaving their entries at the root of their vault.

    *folders* names every folder that goes: a subfolder is deleted with its
    parent, and one the caller never listed refuses the deletion rather than
    vanish with it. *resigned* maps each entry of those folders, trashed ones
    included, to its signature without a folder.
    """
    vaults = {folder.pk: folder.vault_id for folder in folders}
    lock_tree(set(vaults.values()))
    # Held before the entries are read: on PostgreSQL, filing an entry takes a
    # key-share lock on its folder's row, so none can land in these folders
    # between the read below and the delete.
    held = (
        VaultFolder.objects.select_for_update()
        .filter(pk__in=vaults)
        .values_list("pk", "vault_id")
    )
    # A uuid is its client's, and unique across vaults: one deleted and minted
    # again elsewhere since the caller named it is another vault's folder now.
    named = {pk for pk, vault_id in held if vaults[pk] == vault_id}
    if len(named) != len(vaults):
        raise ContentsChanged(MOVED_MEANWHILE)
    if not descendant_ids(named) <= named:
        raise ContentsChanged(SUBFOLDER_LEFT_OUT)
    # deleted_at is a view: a trashed entry still holds its folder.
    occupants = list(
        VaultEntry.objects.filter(folder_id__in=named).prefetch_related(
            "tags", "fields"
        )
    )
    if {entry.uuid for entry in occupants} != set(resigned):
        raise ContentsChanged(ENTRIES_DIFFER)
    for entry in occupants:
        entry.folder = None
        _resign(
            identity,
            entry,
            resigned[entry.uuid],
            tag_uuids=[tag.uuid for tag in entry.tags.all()],
            columns=("folder",),
        )
    try:
        VaultFolder.objects.filter(pk__in=named).delete()
    except IntegrityError:
        # An entry was filed in one of them after the read above.
        raise ContentsChanged(MOVED_MEANWHILE) from None


@transaction.atomic
def delete_unused_folder(folder):
    """Delete *folder* and its subfolders, none of which holds an entry.

    The subtree is read once the tree is held: one read before would describe
    a folder moved elsewhere since, and delete it where it now sits.
    """
    lock_tree([folder.vault_id])
    in_its_vault = VaultFolder.objects.filter(vault_id=folder.vault_id)
    if not in_its_vault.filter(pk=folder.pk).exists():
        raise ContentsChanged(MOVED_MEANWHILE)
    subtree = in_its_vault.filter(pk__in={folder.pk} | descendant_ids({folder.pk}))
    delete_folders(None, list(subtree), {})


@transaction.atomic
def delete_tags(identity, tags, resigned):
    """Delete *tags*, taking them off the entries that carry them.

    *resigned* maps each carrier, trashed ones included, to its signature
    without the tags that go.
    """
    doomed = {tag.pk for tag in tags}
    # Locked first: on PostgreSQL, linking an entry to a tag takes a key-share
    # lock on the tag's row, so no carrier can appear between the read below
    # and the delete.
    list(VaultTag.objects.select_for_update().filter(pk__in=doomed))
    carriers = list(
        VaultEntry.objects.filter(pk__in=_carrier_ids(doomed)).prefetch_related(
            "tags", "fields"
        )
    )
    if {entry.uuid for entry in carriers} != set(resigned):
        raise ContentsChanged(ENTRIES_DIFFER)
    links = 0
    for entry in carriers:
        kept = [tag.uuid for tag in entry.tags.all() if tag.pk not in doomed]
        links += len(entry.tags.all()) - len(kept)
        _resign(identity, entry, resigned[entry.uuid], tag_uuids=kept)
    unlinked, _ = VaultEntry.tags.through.objects.filter(vaulttag__in=doomed).delete()
    if unlinked != links:
        # An entry was tagged after the carriers were read.
        raise ContentsChanged(MOVED_MEANWHILE)
    VaultTag.objects.filter(pk__in=doomed).delete()


def _carrier_ids(tag_ids):
    return VaultEntry.tags.through.objects.filter(vaulttag__in=tag_ids).values(
        "vaultentry"
    )
