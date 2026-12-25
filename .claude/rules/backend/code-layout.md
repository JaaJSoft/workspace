---
paths:
  - "workspace/*/services/**"
  - "workspace/*/views.py"
  - "workspace/*/views/**"
---

# Services, views and imports

## Services

Business logic that doesn't belong in views, models, or tasks lives in **services**. Services are reusable across views, REST endpoints, Celery tasks, and management commands.

### Layout

Every module exposes its services through a `services/` **package** (directory with `__init__.py`), never a single `services.py` file:

```
workspace/<module>/
├── services/
│   ├── __init__.py    # empty - DO NOT re-export
│   ├── <name1>.py
│   └── <name2>.py
├── tests/
│   ├── test_<name1>.py
│   └── test_<name2>.py
└── ...
```

Examples in the codebase: `files/services/{tree,trash,content_writes,names,sharing,events}.py`, `chat/services/{conversations,notifications,rendering,avatar,posting,link_preview}.py`, `mail/services/{imap_connection,imap_folders,imap_mailbox,imap_messages,imap_parse,imap_sync,counts,smtp,oauth2}.py`.

### Naming rules

- File names describe **what the file contains** (a feature, an entity, an integration) - they **never contain the word "service"**. ✅ `chat/services/conversations.py` ❌ `chat/services/conversation_service.py`
- One distinct concern per file. If a single file mixes 3+ unrelated topics (membership / notifications / rendering), split it.
- Tests follow the same naming: `tests/test_<name>.py` - never `tests/test_<name>_service.py`.

### Imports

- Default: import from the explicit submodule - `from workspace.<module>.services.<name> import X`. Keep `__init__.py` empty.
- Re-exports in `__init__.py` are allowed **only** for a canonical class/value that defines the module's core entity. Never re-export functions you patch in tests - `@patch('workspace.X.services.fn')` would patch the alias in `__init__`, not the call site, and silently do nothing.
- Relative imports inside a service file must escape the `services/` package with `..`:
  ```python
  # In workspace/chat/services/conversations.py
  from ..models import Conversation, ConversationMember   # ✅
  from .models import Conversation                        # ❌ resolves to services/models - doesn't exist
  ```
- For unavoidable package-style imports (`from workspace.X import old_name_service`), alias to keep call sites unchanged:
  ```python
  from workspace.users.services import settings as settings_service
  ```
  Use this only when many call sites read `settings_service.X` and renaming all of them is out of scope.

### Test patches

`@patch('workspace.<module>.services.<name>.symbol')` patches the symbol at its **definition site**. Patch there, not at a re-export alias - patches at an alias site bind a different name and the actual call site keeps running unmocked.

## Views - one file while it fits, a `views/` package once it doesn't

A module starts with a flat `views.py`. The moment it needs a second view module, it becomes a
`views/` **package** with an empty `__init__.py` - never a sprawl of `views_<topic>.py` siblings at
the module root. Most modules are already there; one that still holds a single `views.py` has the
right shape until it needs a second.

```
workspace/<module>/
├── views/
│   ├── __init__.py    # empty - DO NOT re-export
│   ├── <topic1>.py
│   └── <topic2>.py
└── urls.py
```

- File names are the topic alone, never prefixed: `chat/views/messages.py`, not
  `chat/views/views_messages.py` and not `chat/views_messages.py`.
- The module's original `views.py` gets a name too, after what it actually holds
  (`chat/views/conversations.py`, `mail/views/accounts.py`, `files/views/files.py`). A file called
  `views/views.py` is never the answer.
- `urls.py` imports the submodules, not the package: `from .views import messages, pins`.
- Moving a view one directory deeper changes every relative import inside it - `from .models import X`
  becomes `from ..models import X`, including the lazy ones inside function bodies. Cross-app imports
  that were `from ..common.x import y` become absolute `from workspace.common.x import y` rather than
  growing a third dot.
- Sibling views import each other by their real module (`from .context import ConversationMixin`).
  `from ..views import ...` would resolve to the empty `__init__.py` and fail.
- The same applies to `@patch` targets: `workspace.people.views.persons.update_person`,
  never `workspace.people.views.update_person`. The latter raises `AttributeError` against the
  empty package, so a stale patch string fails loudly rather than silently - but only if a test
  exercises it.

## Re-exports - ask before adding

Re-exporting a symbol (via `__all__`, a top-level `from .x import y` whose only purpose is to surface `y` from a different module, or any other indirection that lets a caller `from workspace.A import X` when `X` is actually defined in `workspace.B`) creates a "where is this defined?" maze. It also breaks `@patch` at the call site (see *Test patches* above) and makes refactors that move the definition silently leak the old path.

**Never introduce a new re-export - even to preserve a single test import, even to keep a constant reachable from where it used to live - without explicit user approval.** Default: update the call sites (including tests) to import from the definition module directly. When you genuinely think a re-export is warranted (e.g. a canonical class that defines the module's core entity), say so and ask before adding it.
