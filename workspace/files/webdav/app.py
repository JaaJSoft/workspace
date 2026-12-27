"""Factory for the WsgiDAV application."""

import logging
from urllib.parse import urlparse

import redis
from django.conf import settings as django_settings
from django.core.signals import request_finished, request_started
from wsgidav.dav_error import (
    HTTP_FORBIDDEN,
    DAVError,
    PRECONDITION_CODE_PropfindFiniteDepth,
)
from wsgidav.default_conf import DEFAULT_CONFIG
from wsgidav.http_authenticator import HTTPAuthenticator
from wsgidav.lock_man.lock_manager import LockManager
from wsgidav.lock_man.lock_storage import LockStorageDict
from wsgidav.lock_man.lock_storage_redis import LockStorageRedis
from wsgidav.mw.base_mw import BaseMiddleware
from wsgidav.wsgidav_app import WsgiDAVApp

from workspace.common.stored_content import (
    is_active_content,
    stored_content_headers,
)

from .dc import DjangoBasicDomainController
from .provider import WorkspaceDAVProvider

logger = logging.getLogger(__name__)

# Windows Mini-Redirector can hold locks for a very long time on slow
# uploads, then retry - and the old lock blocks the new attempt (423).
# Capping the lock lifetime prevents stale locks from piling up.
# The wsgidav classes reference these as ClassName.LOCK_TIME_OUT_* so we patch
# the class attributes directly. The manager is the one that picks the default,
# for a LOCK without a Timeout header; the storages cap what they are handed.
_LOCK_TIMEOUT_DEFAULT = 180  # 3 minutes
_LOCK_TIMEOUT_MAX = 300  # 5 minutes

LockManager.LOCK_TIME_OUT_DEFAULT = _LOCK_TIMEOUT_DEFAULT
for _storage in (LockStorageDict, LockStorageRedis):
    _storage.LOCK_TIME_OUT_DEFAULT = _LOCK_TIMEOUT_DEFAULT
    _storage.LOCK_TIME_OUT_MAX = _LOCK_TIMEOUT_MAX


class _RedisUrlLockStorage(LockStorageRedis):
    """The Redis lock storage, connected from a URL.

    wsgidav's takes a host, a port and a password, which leaves out what else
    a URL says: TLS (``rediss://``), a user name, its query. redis-py reads it
    as it does for the cache and the sessions.
    """

    def __init__(self, url):
        super().__init__()
        self._url = url

    def open(self):
        self._redis = redis.Redis.from_url(self._url)


def _build_lock_storage():
    """Return a wsgidav lock storage adapted to the current deployment.

    In production we run several gunicorn workers, so the default
    in-memory ``LockStorageDict`` is unsafe: a LOCK token created on one
    worker is unknown to any other, which breaks Windows Mini-Redirector
    uploads (LOCK + PUT can span separate TCP connections and land on
    different workers - Explorer then reports "file too large").

    When ``settings.WEBDAV_LOCK_STORAGE_URL`` is set we back the lock
    table with Redis so all workers share it. In dev (no Redis) we keep
    the in-process dict, which is fine for a single-worker ``runserver``.
    """
    redis_url = getattr(django_settings, "WEBDAV_LOCK_STORAGE_URL", None)
    if not redis_url:
        logger.info("Using in-memory lock storage (dev mode)")
        return LockStorageDict()

    logger.info("Using Redis lock storage (host=%s)", urlparse(redis_url).hostname)
    return _RedisUrlLockStorage(redis_url)


class _RequestSignals:
    """Send ``request_started`` and ``request_finished``, as Django's handler does.

    /dav is served outside Django, so nothing else sends them, and they are
    what drops a connection once its request is over (``close_old_connections``
    is connected to both). Under gevent every request has a connection of its
    own, and one left open lingers until a garbage collection reaches it -
    with its page cache on SQLite, out of the pool on PostgreSQL.

    Sending the signals rather than closing the connections here leaves the
    test harness the hook Django's test client uses: it disconnects
    ``close_old_connections`` for the request, so the request runs on the
    connection holding the test's transaction instead of closing it.

    A generator, like the ``WsgiDAVApp`` it wraps: the server closes it when
    the response is sent or the client is gone, which runs the ``finally``.

    Pass-through ``__getattr__`` keeps the wrapped ``WsgiDAVApp`` introspectable
    (``.provider_map``, ``.config`` etc) - used by tests.
    """

    def __init__(self, app):
        self._app = app

    def __call__(self, environ, start_response):
        # Before authentication, which is the first query of a request.
        request_started.send(sender=self.__class__, environ=environ)
        try:
            yield from self._app(environ, start_response)
        finally:
            request_finished.send(sender=self.__class__)

    def __getattr__(self, name):
        return getattr(self._app, name)


class _StoredContentHeaders:
    """Send a file's bytes with the headers the content endpoints send.

    WebDAV serves them on the app's origin too, outside Django's middleware,
    and a browser that once sent the Basic credentials keeps sending them: an
    HTML file opened under /dav/ would otherwise run as a page of the app.
    """

    def __init__(self, app):
        self._app = app

    def __call__(self, environ, start_response):
        if environ.get("REQUEST_METHOD") not in ("GET", "HEAD"):
            return self._app(environ, start_response)

        def secured_start_response(status, headers, exc_info=None):
            if status.startswith(("200", "206")):
                content_type = next(
                    (v for h, v in headers if h.lower() == "content-type"), ""
                )
                added = stored_content_headers(content_type)
                if is_active_content(content_type):
                    added.append(("Content-Disposition", "attachment"))
                replaced = {name.lower() for name, _ in added}
                headers = [
                    (h, v) for h, v in headers if h.lower() not in replaced
                ] + added
            return start_response(status, headers, exc_info)

        return self._app(environ, secured_start_response)

    def __getattr__(self, name):
        return getattr(self._app, name)


class _FiniteDepthPropfind(BaseMiddleware):
    """Refuse PROPFIND at Depth: infinity, as RFC 4918 9.1 allows.

    wsgidav answers it by collecting every descendant and building the whole
    multistatus in memory, so one request on /dav/ holds the user's entire
    library. A missing Depth header means infinity. Placed after the
    authenticator so an anonymous client still gets its 401 challenge.
    """

    def __call__(self, environ, start_response):
        if (
            environ.get("REQUEST_METHOD") == "PROPFIND"
            and environ.get("HTTP_DEPTH", "infinity").strip().lower() == "infinity"
        ):
            raise DAVError(
                HTTP_FORBIDDEN, err_condition=PRECONDITION_CODE_PropfindFiniteDepth
            )
        return self.next_app(environ, start_response)


def _middleware_stack():
    stack = list(DEFAULT_CONFIG["middleware_stack"])
    stack.insert(stack.index(HTTPAuthenticator) + 1, _FiniteDepthPropfind)
    return stack


def create_webdav_app():
    """Build and return a configured ``WsgiDAVApp``."""
    config = {
        "mount_path": "/dav",
        "provider_mapping": {"/": WorkspaceDAVProvider()},
        "middleware_stack": _middleware_stack(),
        "http_authenticator": {
            "domain_controller": DjangoBasicDomainController,
            "accept_basic": True,
            "accept_digest": False,
            "default_to_digest": False,
        },
        "verbose": 1,
        "logging": {
            "enable": True,
            "enable_loggers": [],
        },
        "property_manager": False,
        # No lock storage in the config: WsgiDAVApp would wrap it in a plain
        # LockManager, and the storage classes refuse to be opened twice, so
        # the manager we actually want has to be the first one built over it.
        "lock_storage": None,
        "dir_browser": {
            "enable": False,
        },
    }
    app = WsgiDAVApp(config)
    _install_app_lock_manager(app, _build_lock_storage())
    return _RequestSignals(_StoredContentHeaders(app))


def _install_app_lock_manager(app, storage):
    """Give *app* the lock manager that mirrors DAV locks onto ``File.locked_by``.

    Both the app and every provider hold a reference; the provider's is the
    one each resource reads, and its presence is also what makes OPTIONS
    advertise ``DAV: 1,2``.
    """
    from .locks import AppLockManager

    manager = AppLockManager(storage)
    app.lock_manager = manager
    for provider in app.provider_map.values():
        provider.set_lock_manager(manager)
