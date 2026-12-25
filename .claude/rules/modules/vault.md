---
paths:
  - "workspace/vault/**"
---

# Vault

## Vault - `workspace.vault.queries`

```python
from workspace.vault.models import VaultEntry, EntryField, VaultFolder, VaultTag
from workspace.vault.queries import (
    accessible_entries_q, accessible_entry_fields_q, accessible_folders_q, accessible_tags_q,
    active_identity, get_vault_role, reachable_vault, user_vault_ids, visible_folders, visible_tags,
)

vault_ids = user_vault_ids(user)              # vaults the user can open
vault = reachable_vault(user, vault_uuid)     # the vault or None - 404 on None
role = get_vault_role(user, vault)            # 'owner' | 'member' | None
qs = VaultEntry.objects.filter(accessible_entries_q(user))  # does NOT filter deleted_at
fields = EntryField.objects.filter(accessible_entry_fields_q(user))   # trashed entries included
folders = VaultFolder.objects.filter(accessible_folders_q(user))  # every vault, not just one
tags = VaultTag.objects.filter(accessible_tags_q(user))           # every vault, not just one
folders = visible_folders(user, vault)        # empty queryset when the vault is out of reach
tags = visible_tags(user, vault)              # empty queryset when the vault is out of reach
identity = active_identity(user)              # the user's finished AccountIdentity, or None
```

`accessible_entries_q` does not filter `deleted_at` - the trash is a legitimate view, and the caller decides.

`active_identity` excludes a pending `AccountIdentity`: `POST /api/v1/vault/account` created the row but the browser never came back with the sealed private keys, so the account can seal nothing and open nothing yet. A write that needs one answers 409 (`require_identity` in `vault/views/context.py`).

**A vault record is signed whole, and the server cannot sign.** A vault, a folder, a tag and an entry each carry `metadata_sig`, the browser's signature over their own attributes, so every change of a signed attribute arrives re-signed. That shapes the vault's writes:

- An update (`PATCH`, and `PUT` on an entry) carries the fields that change and, always, two signatures: `expected_sig`, the one the record was read with, and `metadata_sig`, over the record as it will be stored. The service refuses the write once the row no longer carries `expected_sig` (409, `services/records.py::expect_signature`), lays the body over the stored columns, rebuilds the payload from them and verifies (`verify_signature`), then writes where the row still carries that signature (`store_signed`). `metadata_sig` alone is no precondition: two clients changing the same field each sign a record the server would accept, and the second would silently replace the first.
- Never verify bytes the client chose, and never store a column the payload was not rebuilt from.
- Deleting a folder or a tag changes the entries that held it, so they travel re-signed with the deletion, in the batch (`POST /api/v1/vault/folders/batch`, `/tags/batch`, `data.entries`), and all of it lands in one transaction (`services/removals.py`). A plain `DELETE` only takes a folder or a tag no entry uses, and answers 409 otherwise.
- A folder tree and the entries filed in it are checked as a whole (no cycle, no subfolder left behind, every entry of a deleted folder re-signed) and written one row at a time. Every write to what a vault holds - an entry created or changed, a folder or a tag created, a folder moved or deleted, a tag deleted - takes `services/records.py::lock_contents` inside its transaction before it reads. Without it two changes checked side by side put A under B and B under A; taken first, it is also the one lock order, so a move that holds its entry and needs its folder cannot deadlock with a deletion that holds the folder and needs the entry. `vault/tests/test_write_races.py` races them on PostgreSQL, the only place the lock acts.
- The trash is outside the signature: trashing, restoring and destroying an entry are unsigned (`services/trash.py`).
- The wording of a refusal is a literal chosen in `views/context.py` (`refusals()`), never an exception's text and never a value the caller chose.
