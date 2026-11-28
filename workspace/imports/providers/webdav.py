"""Plain WebDAV provider: PROPFIND to list, GET to stream.

Hand-rolled on httpx2 + xml.etree rather than a client library: an import
needs three verbs, the transport must stay under our control for the remote
URL guard, and our own WebDAV server emits the same XML.
"""

import io
import logging
import posixpath
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from urllib.parse import quote, unquote, urlparse
from xml.etree import ElementTree

import httpx2
from django.conf import settings
from django.utils.translation import gettext as _

from workspace.common.dav.xml import declares_dtd
from workspace.common.logging import scrub
from workspace.common.url_guard import guarded_transport

from ..services.network_policy import imports_network_policy
from .base import (
    KIND_FILES,
    AuthenticationFailed,
    ConnectionFailed,
    Provider,
    ProviderError,
    RemoteEntry,
    RemoteNotFound,
)

logger = logging.getLogger(__name__)

DAV = "{DAV:}"

_LIST_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<d:propfind xmlns:d="DAV:"><d:prop>'
    b"<d:resourcetype/><d:getcontentlength/><d:getlastmodified/>"
    b"<d:getetag/><d:getcontenttype/>"
    b"</d:prop></d:propfind>"
)
_QUOTA_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<d:propfind xmlns:d="DAV:"><d:prop>'
    b"<d:resourcetype/><d:quota-used-bytes/><d:quota-available-bytes/>"
    b"</d:prop></d:propfind>"
)

_USER_AGENT = "Workspace-Imports/1.0"


def build_client(
    connection, *, base_url=None, transport=None, **kwargs
) -> httpx2.Client:
    """HTTP client bound to the connection's credentials and, by default, its
    base URL, connecting only to addresses the URL guard accepts.

    Redirects are not followed: a redirect could point anywhere, and the
    credentials would follow it.
    """
    return httpx2.Client(
        base_url=base_url or connection.base_url,
        auth=httpx2.BasicAuth(connection.username, connection.get_secret()),
        timeout=settings.IMPORTS_HTTP_TIMEOUT,
        follow_redirects=False,
        headers={"User-Agent": _USER_AGENT, "Accept-Encoding": "identity"},
        transport=transport or guarded_transport(imports_network_policy()),
        **kwargs,
    )


def _raise_for_status(response, remote_path=""):
    code = response.status_code
    if code < 400:
        return
    if code in (401, 403):
        raise AuthenticationFailed(_("The server rejected the username or password."))
    if code == 404:
        raise RemoteNotFound(
            _("'%(path)s' does not exist on the server.") % {"path": remote_path or "/"}
        )
    raise ProviderError(_("The server answered with HTTP %(code)s.") % {"code": code})


def _not_webdav(host, code):
    return ProviderError(
        _("'%(host)s' is not a WebDAV server (HTTP %(code)s to PROPFIND).")
        % {"host": host, "code": code}
    )


@contextmanager
def _translate_transport_errors(host):
    try:
        yield
    except httpx2.TimeoutException as exc:
        raise ConnectionFailed(
            _("%(host)s did not answer in time.") % {"host": host}
        ) from exc
    except httpx2.TransportError as exc:
        raise ConnectionFailed(_("Could not reach %(host)s.") % {"host": host}) from exc


def multistatus_request(client, host, method, url, body, *, depth):
    """Send a PROPFIND or REPORT whose only acceptable answer is a 207 multistatus."""
    with _translate_transport_errors(host):
        response = client.request(
            method,
            url,
            content=body,
            headers={"Depth": depth, "Content-Type": "application/xml"},
        )
    _raise_for_status(response, url)
    if response.status_code != 207:
        raise ProviderError(
            _(
                "'%(host)s' answered HTTP %(code)s to %(method)s %(url)s "
                "instead of a multistatus."
            )
            % {
                "host": host,
                "code": response.status_code,
                "method": method,
                "url": url,
            }
        )
    return response


class _ResponseStream(io.RawIOBase):
    """File-like view over an httpx2 byte iterator - pulls one chunk at a time."""

    def __init__(self, chunks):
        self._chunks = chunks
        self._pending = b""

    def readable(self):
        return True

    def readinto(self, buffer):
        while not self._pending:
            try:
                self._pending = next(self._chunks)
            except StopIteration:
                return 0
        n = min(len(buffer), len(self._pending))
        buffer[:n] = self._pending[:n]
        self._pending = self._pending[n:]
        return n


class WebDavFileSource:
    ROOT_PATH = "/"
    LIST_BODY = _LIST_BODY

    def __init__(self, connection, client=None):
        self._connection = connection
        self._client = client or build_client(connection)
        # Decoded, like the hrefs it is compared with: a folder address
        # copied from a browser spells a space "%20".
        self._base_path = unquote(urlparse(connection.base_url).path).rstrip("/")
        self._host = urlparse(connection.base_url).hostname or connection.base_url

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    # -- paths ---------------------------------------------------------

    def _url_for(self, path: str, *, collection=False) -> str:
        # The client's base_url carries the DAV root; entry paths are relative
        # to it. A collection URL ends with "/" so servers don't 301 us.
        # Paths are decoded names, so they are percent-encoded here in full:
        # handed over raw, a literal "%3A" in a name (Logseq writes those)
        # would be taken for an escape, and "?" or "#" for a query or a
        # fragment.
        path = quote(path.strip("/"), safe="/")
        url = "/" + path if path else "/"
        if collection and not url.endswith("/"):
            url += "/"
        return url

    def _entry_path_from_href(self, href: str) -> str:
        return entry_path_from_href(href, self._base_path)

    # -- FileSource ----------------------------------------------------

    def list_dir(self, path: str):
        url = self._url_for(path, collection=True)
        with _translate_transport_errors(self._host):
            response = self._client.request(
                "PROPFIND",
                url,
                content=self.LIST_BODY,
                headers={"Depth": "1", "Content-Type": "application/xml"},
            )
        _raise_for_status(response, path)
        if response.status_code != 207:
            raise _not_webdav(self._host, response.status_code)
        requested = "/" + path.strip("/")
        for entry in _parse_multistatus(
            response.content, self._entry_path_from_href, self.stable_id
        ):
            if entry.path == requested:
                continue  # the collection itself comes first in the response
            yield entry

    def stable_id(self, props) -> str:
        """An id for the entry that outlives a rename, read from its
        properties; empty when the server has none, and the path stands in."""
        return ""

    @contextmanager
    def open(self, entry: RemoteEntry):
        url = self._url_for(entry.path)
        with _translate_transport_errors(self._host):
            with self._client.stream("GET", url) as response:
                _raise_for_status(response, entry.path)
                if response.status_code not in (200, 206):
                    # Redirects are not followed on purpose; a 3xx body is
                    # not the file.
                    raise ProviderError(
                        _("The server answered HTTP %(code)s instead of the file.")
                        % {"code": response.status_code}
                    )
                yield io.BufferedReader(_ResponseStream(response.iter_raw()))

    # -- discovery -----------------------------------------------------

    def probe(self) -> dict:
        """PROPFIND Depth 0 on the root: proves auth and the DAV root, and
        reads the RFC 4331 quota properties when the server exposes them."""
        with _translate_transport_errors(self._host):
            response = self._client.request(
                "PROPFIND",
                self._url_for(self.ROOT_PATH, collection=True),
                content=_QUOTA_BODY,
                headers={"Depth": "0", "Content-Type": "application/xml"},
            )
        _raise_for_status(response, "/")
        if response.status_code != 207:
            raise _not_webdav(self._host, response.status_code)
        props = _first_ok_props(parse_dav_xml(response.content))
        if props is None or props.find(f"{DAV}resourcetype/{DAV}collection") is None:
            raise ProviderError(_("The URL does not point to a WebDAV folder."))
        return {
            "quota_used": _int_or_none(props.findtext(f"{DAV}quota-used-bytes")),
            "quota_available": _quota_available(
                props.findtext(f"{DAV}quota-available-bytes")
            ),
        }


def parse_dav_xml(content: bytes):
    # A remote server is no more trusted than a DAV client.
    if declares_dtd(content):
        raise ProviderError(_("The server sent an unreadable WebDAV response."))
    try:
        return ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise ProviderError(
            _("The server sent an unreadable WebDAV response.")
        ) from exc


def ok_props(response):
    """The ``<prop>`` a server reported 200 for on one ``<response>``, or None."""
    for propstat in response.findall(f"{DAV}propstat"):
        if " 200 " in (propstat.findtext(f"{DAV}status") or ""):
            return propstat.find(f"{DAV}prop")
    return None


def entry_path_from_href(href: str, base_path: str) -> str:
    """'/remote.php/dav/files/alice/Docs/a.txt' -> '/Docs/a.txt'."""
    path = unquote(urlparse(href).path)
    if base_path and path.startswith(base_path):
        path = path[len(base_path) :]
    return "/" + path.strip("/")


def _first_ok_props(multistatus):
    for response in multistatus.iter(f"{DAV}response"):
        props = ok_props(response)
        if props is not None:
            return props
    return None


def _parse_multistatus(content: bytes, to_entry_path, stable_id=None):
    for response in parse_dav_xml(content).iter(f"{DAV}response"):
        href = response.findtext(f"{DAV}href")
        if not href:
            continue
        props = ok_props(response)
        if props is None:
            continue
        path = to_entry_path(href)
        is_dir = props.find(f"{DAV}resourcetype/{DAV}collection") is not None
        yield RemoteEntry(
            id=(stable_id(props) if stable_id else "") or path,
            path=path,
            name=posixpath.basename(path) or "/",
            is_dir=is_dir,
            size=None
            if is_dir
            else _int_or_none(props.findtext(f"{DAV}getcontentlength")),
            modified_at=_parse_http_date(props.findtext(f"{DAV}getlastmodified")),
            etag=(props.findtext(f"{DAV}getetag") or "").strip(),
            mime_type=""
            if is_dir
            else (props.findtext(f"{DAV}getcontenttype") or "").strip(),
        )


def _int_or_none(value):
    try:
        return int(value) if value not in (None, "") else None
    except ValueError, TypeError:
        return None


def _quota_available(value):
    """RFC 4331 free space, or None when the server has no byte count to give.

    Nextcloud answers with negative sentinels instead: -1 not computed yet,
    -2 unknown, -3 unlimited (the default for a new account).
    """
    available = _int_or_none(value)
    return available if available is not None and available >= 0 else None


def _parse_http_date(value):
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except ValueError, TypeError:
        logger.debug("Unparseable getlastmodified %s", scrub(value[:40]))
        return None


class WebDavProvider(Provider):
    slug = "webdav"
    name = "WebDAV"
    kinds = frozenset({KIND_FILES})

    def test_connection(self, connection) -> dict:
        capabilities = {"kinds": sorted(self.kinds)}
        with WebDavFileSource(connection) as source:
            capabilities.update(source.probe())
        return capabilities

    def file_source(self, connection):
        return WebDavFileSource(connection)
