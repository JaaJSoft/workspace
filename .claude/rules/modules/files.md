---
paths:
  - "workspace/files/**"
---

# Files

## Files - `workspace.files.queries`

```python
from workspace.files.queries import (
    accessible_files_q, can_access, get_permission, owned_files_qs, owned_share_links,
    reachable_files, reachable_hits, restorable_files_qs, tree_files_qs, user_files_qs,
    user_group_files_qs,
)

# All accessible files (owned + group + shared) - returns Q filter, does NOT filter deleted_at:
q = accessible_files_q(user)

# The live nodes the user can open, as a queryset: what the API lists and reads one from.
qs = reachable_files(user)

# The same nodes for a full-text search (mine=True: user_files_qs), access asked of each match:
qs = apply_fulltext(reachable_hits(user, mime_type="text/markdown"), query, index=FILES_FTS)

# Personal files only (owned, non-deleted, no group):
qs = user_files_qs(user)

# Nodes the user owns and still manages (personal + group nodes of groups they are still in), deleted_at NOT filtered:
qs = owned_files_qs(user)

# Public links the user manages: those of the live nodes they own (not a shared file's, not another member's):
links = owned_share_links(user)

# Trashed nodes the user may restore (personal + every node of their groups), deleted_at NOT filtered;
# trash_permission(user, file_obj) is get_permission with EDIT on the group's trashed nodes for its members:
qs = restorable_files_qs(user)

# Group files only (non-deleted, from user's groups):
qs = user_group_files_qs(user)

# Both: the live nodes of the user's trees, personal and groups', what they may change short of a share:
qs = tree_files_qs(user)

# Single-file permission check - returns FilePermission (MANAGE/EDIT/WRITE/VIEW) or None:
perm = get_permission(user, file_obj)

# Quick boolean access check:
if can_access(user, file_obj):
    ...
```

## Changing the tree - `workspace.files.services.tree_locks`

A node's path and blob name derive from the folders above it, which someone may be renaming. Code that adds, renames, moves, trashes or restores a node opens a transaction, calls `lock_in_tree(...)` with the pk of every node and destination folder it touches, and only then reads a path. `refresh_place(node)` brings the caller's copy up to date.

- `tree`, `trash`, `transfers` and `names` do it themselves. A caller that runs several of them in one transaction, or locks or updates a file's row before calling one, calls `lock_in_tree` first with everything it will touch: on PostgreSQL, taking a file's row and then its folder is a deadlock with whoever goes the other way.
- The race tests are in `files/tests/test_cleanup_races.py` (PostgreSQL only), those on a stale copy in `test_stale_places.py`.
