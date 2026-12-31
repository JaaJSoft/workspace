---
paths:
  - "workspace/**/*{setting,preference}*"
---

# User settings

## User Settings - always go through `workspace.users.services.settings`

Per-user preferences live in the `UserSetting(user, module, key, value)` model and are wrapped by service helpers that maintain a **5-minute cache** on reads and **invalidate that cache on every write**. Never touch `UserSetting.objects` directly from views, serializers, tasks, or other services - the cache will go stale and subsequent reads will silently return the previous value until the TTL expires or the process restarts.

```python
from workspace.users.services.settings import (
    get_setting, set_setting, delete_setting, get_module_settings,
)

# Read with default (cached, 5-min TTL):
unit = get_setting(user, 'dashboard', 'temperature_unit', default='celsius')

# Write (updates DB AND invalidates cache):
set_setting(user, 'dashboard', 'temperature_unit', 'fahrenheit')

# Delete (DB row removed AND cache invalidated):
delete_setting(user, 'dashboard', 'temperature_unit')

# Read all keys for a module at once (cached 5 min, invalidated on any set/delete in that module):
prefs = get_module_settings(user, 'dashboard')
```

**Rules:**
- Never call `UserSetting.objects.create/update/delete/update_or_create` from application code - use `set_setting`/`delete_setting` instead. Raw ORM bypasses the cache invalidation and causes "F5 reverts my setting" bugs.
- Within a request, each `(user, module)` is read from the cache once: `SettingsReadOnceMiddleware` wraps the view in `read_once()`, so the middlewares, context processors and view reading the same module cost one round trip to Redis, not one each. A write through the service drops what the request read, so it reads its own writes back; a raw ORM write is not even seen by the rest of the request. Outside a request (a Celery task, a streaming body) every read reaches the cache, so a long-running reader sees changes made elsewhere. Each read hands back a copy: changing the dict a read returned changes no later read.
- The REST endpoint `PUT/DELETE /api/v1/settings/<module>/<key>` already delegates to these helpers - new UI that toggles a setting should just call it through `window.saveUserSetting(module, key, value)` (`core/static/core/js/user_settings.js`, loaded by `base.html` on every page), which rejects when the server refuses the value so the caller can roll back; the rejection carries the response as `error.response` when there was one. `window.saveUserSettings(module, values)` writes several keys of a module in one request. `window.deleteUserSetting(module, key)` removes one, so its readers get their default back. The public share pages load the helper too (`files/ui/shared_base.html`). Never hand-write the `fetch`. It only writes a setting its module declared - see below.
- A test needs no `cache.clear()` of its own. Django's `LocMemCache` is process-global and a rolled-back transaction leaves it as it was, while user ids repeat from one test to the next, so `TEST_RUNNER` (`workspace/test_runner.py`) empties every in-memory cache before each test: a setting or a kept figure written by an earlier test is never read by the next.

### Declaring a setting - each module owns its own, in `user_settings.py`

The settings API writes a key only when the module it belongs to declared it. A module describes its settings in `workspace/<module>/user_settings.py`, as a DRF serializer with one field per key, and registers it from its `AppConfig.ready()`:

```python
# workspace/photos/user_settings.py
class PhotosSettings(SidebarSettings):                 # SidebarSettings adds sidebar_collapsed
    tile_size = serializers.IntegerField(min_value=1, max_value=5)
    tile_shape = serializers.ChoiceField(choices=TILE_SHAPES)
    import_folder = serializers.UUIDField(read_only=True)   # written by the server only

# workspace/photos/apps.py, in ready()
user_settings_registry.register("photos", PhotosSettings)
```

`workspace/users/settings_registry.py` holds the registry and `write_settings(user, module, values)` (`users/services/settings.py`) is the one function a client's values go through: it checks them against the fields, stores what the fields made of them, and writes nothing when one is refused. `users` knows no module's rules, and never grows an `if module == ...`.

- **A new setting is a new field**, in the module that owns it, with the tightest type that fits: `ChoiceField` over the definition the reader already uses (`NOTIFY_MODES`, `Level.choices`), bounded `IntegerField`, `max_length` on every string and list. A setting nobody declared answers 404, and a page writing it with a fire-and-forget `fetch` never notices: `core/tests/test_user_settings.py` scans the scripts, templates and services and fails on any key they use that no module declares.
- **A setting the server writes is `read_only`** (`has_avatar`, `last_project`, `import_folder`): declared so a module's keys are all in one place, refused when a client sends it. `set_setting` itself checks nothing - it stores a value the server computed.
- **A value only good for some users** (one of their folders) is checked against `self.context["user"]`, in the declaring serializer. A folder already stored is let through even once it is gone, or every later save of that page's preferences is refused with it (`NotesPreferences`).
- **Null is unset.** A `null` value removes the row, in a single write and in a bulk one, so a reader's `default=` applies. No field takes `allow_null`.
- **Several options sent as one object** (a module's `preferences`) are a nested `Preferences` serializer. A write replaces the object; an option the schema does not declare is left out rather than refused, because an object stored before an option was retired still carries it.
- **A reader still falls back to its default** on a value it cannot use: rows written before a rule existed are still in the database.
- A module's settings are tested in its own `tests/test_user_settings.py`, on `SettingsApiTestCase` (`users/tests/settings_api.py`): `assertAccepts(key, values)` and `assertRefuses(key, values)`.
