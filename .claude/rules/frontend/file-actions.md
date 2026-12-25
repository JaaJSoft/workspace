---
paths:
  - "workspace/*/actions/**"
  - "workspace/{files,notes,photos}/ui/**/*.{html,js}"
  - "workspace/chat/ui/**/*attachment*"
  - "workspace/files/services/batch_actions.py"
---

# File actions

## File Actions

Any frontend element that triggers an action on a file or folder (rename, delete, favorite, share, move, pin, download, etc.) **must** check availability against `POST /api/v1/files/available-actions` before letting the user click. Never hard-code availability rules in the frontend (no "is journal note?", no "is owner?", no "is shared with me?" checks duplicated client-side). The backend `ActionRegistry` (`workspace/files/actions/`) is the single source of truth, and `RenameAction.is_available()` / `DeleteAction.is_available()` / etc. already encode all the rules.

**Rules:**

- Context menus: fetch the action list for the target file(s) through `fileActions.fetchActions(uuids)` and render only the returned actions - never render a static list of menu items.
- Buttons, links, inline inputs (e.g., title input for rename): bind their `:disabled` / `:readonly` attribute to the presence of the corresponding action ID in the fetched list. Default to disabled while the list is loading (fail-safe).
- When implementing a new file-manipulating UI element, first check that an `is_available` entry exists for the action in `workspace/files/actions/`. If not, add it - don't ship the UI without it.
- Defence-in-depth: the JS handler that performs the action (e.g., `renameNote`, `deleteNote`) must also early-return if the action isn't in the cached list. Prevents stale state from producing a request the backend will 403 anyway.

**Endpoint contract:**

```js
// files/ui/js/file_actions.js, loaded by every page that shows files.
const actions = await window.fileActions.fetchActions([fileUuid]);
// actions[fileUuid] is an array of { id, label, icon, category, shortcut, css_class, bulk }
const actionIds = ((actions && actions[fileUuid]) || []).map(a => a.id);
```

On the wire the answer is not keyed by uuid alone, which is why pages go through the helper. The same dozen actions repeat for every file of a listing, so the endpoint answers a catalogue of the distinct ones and, per file, the keys that apply: `{"actions": {"rename": {...}, "toggle_favorite#2": {...}}, "files": {"<uuid>": ["rename", "toggle_favorite#2"]}}`. A key is the action id, suffixed with `#n` when the same action reads differently for some files (a toggle whose label follows the file's state). It is the one module whose answer differs from the shared `AvailableActionsView`, declared as `FILE_ACTIONS_SCHEMA` in `files/serializers.py`. A uuid the caller cannot reach comes back with an empty list, like everywhere else.

Use a race-protection counter (see `_actionsFetchGen` in `workspace/notes/ui/static/notes/ui/js/notes.js`) when the fetched list feeds reactive state that depends on the current selection - rapid selection changes otherwise lead to stale results being applied.

**A selection the page does not hold.** The select-all box of a listing with rows left to load selects the listing itself: `wholeListing` in `files/ui/js/table.js`, named by the query the footer embeds (`#listing-query-data`, `views._listing_query`), less the rows unticked since. No page is loaded for it. The unticked rows are kept in `_excluded`, not read back from the loaded rows: one that leaves them (renamed past the last loaded row) is still left out. The selection is bound to the query it was ticked on (`_wholeListingOf`) and ends when the footer names another, so it never follows the page to another listing. Its count is the one the server answers with its actions. `selection()` hands every bulk action `{uuids, count}` plus that `query`, and the action sends the query in place of the uuids (`POST /api/v1/files/batch`, `/operations`, `/download`: `ListingQuerySerializer`, resolved by `services/listing.queried_nodes`). What such a selection takes cannot be intersected from rows the page does not have: the bulk bar asks `fileActions.fetchBatchActions(selection)` (`POST /api/v1/files/batch/available-actions`, `services/batch_actions.shared_actions`), keeps its buttons disabled until the answer lands, and every path that acts on the selection - the bar, the context menu, the keyboard shortcuts, a drag - goes through `_bulkOffers(actionId)` first. A new bulk action is added to `BULK_TOGGLES` or `BULK_PLAIN_ACTIONS` and its handler in `browser.js` takes a selection, never a bare list of uuids.

**Scope:** applies to the `files` module and every module whose UI manipulates files (notes, mail attachments, chat attachments, etc.). If a module manipulates another kind of entity with its own action registry (not files), follow the same principle against that module's equivalent endpoint - `POST /api/v1/projects/available-actions` for projects and tasks, `POST /api/v1/vault/entries/available-actions` for vault entries and `POST /api/v1/vault/vaults/available-actions` for vaults. None of them answers 404 for a uuid out of reach: every uuid sent comes back with a key, and one the caller cannot reach comes back with an empty list, so a stale uuid does not cost the rest of the batch its answer.
