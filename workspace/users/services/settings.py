"""Convenience helpers for reading / writing user settings from any module.

Usage from another app::

    from workspace.users.services.settings import get_setting, set_setting

    theme = get_setting(request.user, 'core', 'theme', default='light')
    set_setting(request.user, 'core', 'theme', 'dark')

``set_setting`` stores a value the server computed, unchecked. What a client
sends goes through ``write_settings``, which checks it against the settings
its module declared (``workspace/users/settings_registry.py``).
"""

from __future__ import annotations

import copy
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import transaction
from django.utils import translation

from workspace.common.cache import cached, invalidate_tags
from workspace.common.datetimes import TIME_FORMATS
from workspace.users.models import UserSetting
from workspace.users.settings_registry import user_settings_registry

UTC = ZoneInfo("UTC")

_CACHE_TTL = 300  # 5 minutes


def _module_tag(user_id: int, module: str) -> str:
    return f"usetting_mod:{user_id}:{module}"


# What the current request already read, by (user id, module). A page reads
# the same module several times (two middlewares, the context processors, the
# view), each a round trip to the cache server otherwise. None outside
# read_once(): a Celery task or a stream left open for minutes always reads
# the cache, which a write in another process invalidates.
_reads: ContextVar[dict | None] = ContextVar("user_settings_reads", default=None)


@contextmanager
def read_once():
    """Read each module of settings at most once until the block ends.

    Writes through this module drop what was read, so a read after a write
    sees it. A write another process makes meanwhile is not seen before the
    block ends: keep the block as short as one request. A block opened inside
    another shares its reads.
    """
    if _reads.get() is not None:
        yield
        return
    token = _reads.set({})
    try:
        yield
    finally:
        _reads.reset(token)


def _invalidate(user_id: int, module: str) -> None:
    invalidate_tags(_module_tag(user_id, module))
    reads = _reads.get()
    if reads is not None:
        reads.pop((user_id, module), None)


def _zone_or_utc(tz_name) -> ZoneInfo:
    if not tz_name:
        return UTC
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError, KeyError, ValueError, TypeError:
        return UTC


def get_user_timezone(user) -> ZoneInfo:
    """Return the user's configured timezone, or UTC if unset/invalid."""
    return _zone_or_utc(get_setting(user, "core", "timezone"))


def _stored_core_values(user_ids, key) -> dict:
    return dict(
        UserSetting.objects.filter(
            user_id__in=user_ids, module="core", key=key
        ).values_list("user_id", "value")
    )


def get_user_timezones(user_ids) -> dict[int, ZoneInfo]:
    """Timezone of each of *user_ids*, in one query.

    The fan-out counterpart of :func:`get_user_timezone`, for work that runs
    for every user at once (a cron judging each user's local day), with the
    same cache trade-off as :func:`get_user_languages`.
    """
    stored = _stored_core_values(user_ids, "timezone")
    return {user_id: _zone_or_utc(stored.get(user_id)) for user_id in user_ids}


def get_user_time_formats(user_ids) -> dict[int, str]:
    """Clock (a TIME_FORMATS value) each of *user_ids* reads times on, in one query."""
    stored = _stored_core_values(user_ids, "time_format")
    return {
        user_id: stored[user_id]
        if stored.get(user_id) in TIME_FORMATS
        else TIME_FORMATS[0]
        for user_id in user_ids
    }


def get_user_language(user) -> str:
    """Return the user's interface language, or LANGUAGE_CODE if unset/unsupported.

    A stored code the deployment no longer offers (a language dropped from
    LANGUAGES) falls back like an unset one rather than reaching gettext.
    """
    code = get_setting(user, "core", "language")
    if code in dict(settings.LANGUAGES):
        return code
    return settings.LANGUAGE_CODE


def get_user_languages(user_ids) -> dict[int, str]:
    """Interface language of each of *user_ids*, in one query.

    For fan-outs (a notification to every member of a group), where calling
    :func:`get_user_language` per recipient would cost one query each on a
    cold cache. Reads the rows directly: a stale cache entry could only lag a
    write by its TTL, and the rows are what the cache is built from.
    """
    offered = dict(settings.LANGUAGES)
    stored = _stored_core_values(user_ids, "language")
    return {
        user_id: stored[user_id]
        if stored.get(user_id) in offered
        else settings.LANGUAGE_CODE
        for user_id in user_ids
    }


def in_recipient_languages(recipients):
    """Yield *recipients* grouped by the language they read, that language active.

    A notification is rendered once and stored as text, so its title has to
    be built inside the loop body for each group to get it in their own
    language rather than the actor's.
    """
    recipients = list(recipients)
    languages = get_user_languages([user.pk for user in recipients])
    by_language = defaultdict(list)
    for user in recipients:
        by_language[languages[user.pk]].append(user)
    for language, users in by_language.items():
        with translation.override(language):
            yield users


def get_setting(user, module: str, key: str, *, default: Any = None) -> Any:
    """Return the value of a single setting, or *default* if it does not exist.

    Reads through :func:`get_module_settings` so every key in a module shares a
    single cache entry: the first read of any key warms the whole module, and
    subsequent reads of any other key - present or absent - are served from that
    cached dict without touching the database. A key stored with the value
    ``None`` is distinguished from an absent key (``dict.get`` only falls back
    to *default* when the key is missing), preserving the previous semantics.
    """
    return get_module_settings(user, module).get(key, default)


def get_setting_of_active_users(module: str, key: str) -> dict[int, Any]:
    """What each active user stored under *key*, by user id, in one query.

    For a periodic task acting on whoever turned an option on. Users who
    stored nothing are left out, and the rows are read past the cache.
    """
    return dict(
        UserSetting.objects.filter(
            module=module, key=key, user__is_active=True
        ).values_list("user_id", "value")
    )


def set_setting(user, module: str, key: str, value: Any) -> UserSetting:
    """Create or update a setting and return the model instance.

    Skips the database write entirely when the stored value already matches
    *value*. Saves one write transaction per click in flows that fire the
    same value repeatedly (clicking the active theme, double-submitted
    forms, click-spam, ...), which on SQLite means one less acquisition of
    the writer-lock per redundant call.

    The pre-check goes through the cached ``get_module_settings`` helper so
    a cache hit costs zero DB hits in the value lookup. If the cache says
    we're already at the target value we re-fetch the model instance and
    **re-verify the value from the DB** before treating as a no-op: this
    closes the race where the cache holds a stale snapshot equal to our
    target value while the DB has been moved to something else by a
    concurrent writer (invalidate-after-commit can be lost or delayed
    across processes). Without the second check we would silently drop
    the write and leave the DB at the concurrent writer's value. With it,
    we fall through to ``update_or_create`` and honour the caller's
    intent.
    """
    module_settings = get_module_settings(user, module)
    if key in module_settings and module_settings[key] == value:
        try:
            existing = UserSetting.objects.get(user=user, module=module, key=key)
        except UserSetting.DoesNotExist:
            pass  # row deleted out-of-band; fall through to create
        else:
            if existing.value == value:
                return existing  # confirmed no-op against fresh DB read
            # else: stale cache, DB drifted; fall through to write

    obj, _ = UserSetting.objects.update_or_create(
        user=user,
        module=module,
        key=key,
        defaults={"value": value},
    )
    _invalidate(user.pk, module)
    return obj


def delete_setting(user, module: str, key: str) -> bool:
    """Delete a setting. Return ``True`` if it existed."""
    deleted, _ = UserSetting.objects.filter(
        user=user,
        module=module,
        key=key,
    ).delete()
    _invalidate(user.pk, module)
    return deleted > 0


def write_settings(user, module: str, values) -> dict[str, Any]:
    """Store what a client sent for *module*, a ``{key: value}`` mapping.

    Every value is checked against the setting the module declared
    (``settings_registry``); a null removes its key. Nothing is written when
    one is refused. Returns what was stored, None for a removed key. Raises
    UnknownModule, or a ValidationError keyed by setting.
    """
    cleaned = user_settings_registry.clean(module, values, user=user)
    try:
        with transaction.atomic():
            for key, value in cleaned.items():
                if value is None:
                    delete_setting(user, module, key)
                else:
                    set_setting(user, module, key, value)
    finally:
        # Again once the transaction ended: a read between two writes caches
        # a value the commit may publish late, or the rollback take back.
        _invalidate(user.pk, module)
    return cleaned


def get_module_settings(user, module: str) -> dict[str, Any]:
    """Return all settings for a given module as a ``{key: value}`` dict.

    The dict is the caller's own: changing it changes no later read.
    """
    reads = _reads.get()
    if reads is None:
        return _cached_module_settings(user, module)
    key = (user.pk, module)
    if key not in reads:
        reads[key] = _cached_module_settings(user, module)
    return copy.deepcopy(reads[key])


@cached(
    key=lambda user, module: f"usetting_mod:{user.pk}:{module}",
    ttl=_CACHE_TTL,
    tags=lambda user, module: [_module_tag(user.pk, module)],
)
def _cached_module_settings(user, module: str) -> dict[str, Any]:
    return {
        s.key: s.value for s in UserSetting.objects.filter(user=user, module=module)
    }
