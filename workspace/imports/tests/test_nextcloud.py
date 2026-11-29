from unittest.mock import patch

import httpx2
from django.test import SimpleTestCase

from workspace.imports.models import ImportConnection
from workspace.imports.providers.base import KIND_CONTACTS, KIND_FILES, ProviderError
from workspace.imports.providers.carddav import CardDavSource
from workspace.imports.providers.nextcloud import (
    NextcloudFileSource,
    NextcloudMetadataSource,
    NextcloudProvider,
    _instance_root,
    addressbook_home,
)
from workspace.imports.providers.webdav import WebDavProvider


def _connection(base_url):
    conn = ImportConnection(
        provider="nextcloud", name="nc", base_url=base_url, username="alice"
    )
    conn.set_secret("pw")
    return conn


class NormalizeBaseUrlTests(SimpleTestCase):
    def setUp(self):
        self.provider = NextcloudProvider()

    def test_instance_url_gets_the_per_user_dav_root(self):
        self.assertEqual(
            self.provider.normalize_base_url("https://cloud.example.org/", "alice"),
            "https://cloud.example.org/remote.php/dav/files/alice",
        )

    def test_instance_under_a_sub_path(self):
        self.assertEqual(
            self.provider.normalize_base_url("https://example.org/nextcloud", "alice"),
            "https://example.org/nextcloud/remote.php/dav/files/alice",
        )

    def test_full_dav_url_is_kept(self):
        url = "https://cloud.example.org/remote.php/dav/files/alice"
        self.assertEqual(self.provider.normalize_base_url(url + "/", "alice"), url)

    def test_dav_url_follows_a_username_change(self):
        self.assertEqual(
            self.provider.normalize_base_url(
                "https://cloud.example.org/remote.php/dav/files/alice/Photos", "bob"
            ),
            "https://cloud.example.org/remote.php/dav/files/bob/Photos",
        )

    def test_legacy_webdav_url_is_kept(self):
        url = "https://cloud.example.org/remote.php/webdav"
        self.assertEqual(self.provider.normalize_base_url(url, "alice"), url)


class InstanceRootTests(SimpleTestCase):
    def test_strips_the_dav_part(self):
        self.assertEqual(
            _instance_root("https://cloud.example.org/remote.php/dav/files/alice"),
            "https://cloud.example.org",
        )
        self.assertEqual(
            _instance_root("https://example.org/nc/remote.php/webdav/"),
            "https://example.org/nc",
        )


class DiscoveryTests(SimpleTestCase):
    def _discover(self, handler):
        provider = NextcloudProvider()
        conn = _connection("https://cloud.example.org/remote.php/dav/files/alice")
        from unittest.mock import patch

        from workspace.imports.providers import webdav

        def fake_build_client(connection, *, base_url=None, **kwargs):
            return httpx2.Client(
                base_url=base_url or connection.base_url,
                transport=httpx2.MockTransport(handler),
            )

        with (
            patch.object(webdav, "build_client", fake_build_client),
            patch(
                "workspace.imports.providers.nextcloud.build_client", fake_build_client
            ),
        ):
            return provider._discover(conn)

    def test_reads_version_and_apps_from_ocs(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["ocs"] = request.headers.get("OCS-APIRequest")
            return httpx2.Response(
                200,
                json={
                    "ocs": {
                        "data": {
                            "version": {"major": 31, "string": "31.0.2"},
                            "capabilities": {"files": {}, "deck": {}, "notes": {}},
                        }
                    }
                },
            )

        result = self._discover(handler)
        self.assertEqual(
            result, {"server_version": "31.0.2", "apps": ["deck", "files", "notes"]}
        )
        self.assertTrue(
            seen["url"].startswith(
                "https://cloud.example.org/ocs/v1.php/cloud/capabilities"
            )
        )
        self.assertEqual(seen["ocs"], "true")

    def test_non_200_is_silently_empty(self):
        self.assertEqual(self._discover(lambda r: httpx2.Response(404)), {})

    def test_unexpected_payload_is_silently_empty(self):
        self.assertEqual(
            self._discover(lambda r: httpx2.Response(200, json={"x": 1})), {}
        )

    def test_transport_error_is_silently_empty(self):
        def handler(request):
            raise httpx2.ConnectError("down")

        self.assertEqual(self._discover(handler), {})

    def test_logged_failure_text_is_scrubbed(self):
        from unittest.mock import patch

        def handler(request):
            raise httpx2.ConnectError("line one\r\nFORGED line")

        with patch(
            "workspace.imports.providers.nextcloud.scrub", side_effect=lambda v: v
        ) as scrub:
            self._discover(handler)
        scrubbed = [str(call.args[0]) for call in scrub.call_args_list]
        self.assertTrue(any("Could not reach" in s for s in scrubbed), scrubbed)


class TestConnectionTests(SimpleTestCase):
    def test_merges_webdav_probe_and_ocs_discovery(self):
        from unittest.mock import patch

        provider = NextcloudProvider()
        conn = _connection("https://cloud.example.org/remote.php/dav/files/alice")
        with (
            patch(
                "workspace.imports.providers.webdav.WebDavFileSource.probe",
                return_value={"quota_used": 1, "quota_available": 2},
            ),
            patch.object(
                provider, "_discover", return_value={"server_version": "31.0.2"}
            ),
        ):
            capabilities = provider.test_connection(conn)
        self.assertEqual(
            capabilities,
            {
                "kinds": ["contacts", "files"],
                "quota_used": 1,
                "quota_available": 2,
                "server_version": "31.0.2",
            },
        )


def _multistatus(*hrefs):
    body = "".join(
        f"<d:response><d:href>{href}</d:href>"
        "<d:propstat><d:status>HTTP/1.1 200 OK</d:status>"
        "<d:prop><d:getetag>&quot;e&quot;</d:getetag></d:prop></d:propstat></d:response>"
        for href in hrefs
    )
    return (
        '<?xml version="1.0"?>'
        '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
        f"{body}</d:multistatus>"
    )


def _files_with_ids(*members):
    """A filter-files answer giving each ``(href, file id)`` its id."""
    body = "".join(
        f"<d:response><d:href>{href}</d:href>"
        "<d:propstat><d:status>HTTP/1.1 200 OK</d:status>"
        f"<d:prop><oc:fileid>{file_id}</oc:fileid></d:prop></d:propstat></d:response>"
        for href, file_id in members
    )
    return (
        '<?xml version="1.0"?>'
        '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
        f"{body}</d:multistatus>"
    )


def _systemtags(*tags):
    body = "".join(
        f"<d:response><d:href>/remote.php/dav/systemtags/{tag_id}</d:href>"
        "<d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>"
        f"<oc:id>{tag_id}</oc:id><oc:display-name>{name}</oc:display-name>"
        f"<oc:user-visible>{visible}</oc:user-visible>"
        "</d:prop></d:propstat></d:response>"
        for tag_id, name, visible in tags
    )
    return (
        '<?xml version="1.0"?>'
        '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
        f"{body}</d:multistatus>"
    )


class MetadataSourceTests(SimpleTestCase):
    BASE = "https://cloud.example.org/remote.php/dav/files/alice"

    def _source(self, handler, base_url=None):
        conn = _connection(base_url or self.BASE)
        client = httpx2.Client(
            base_url=_instance_root(conn.base_url),
            transport=httpx2.MockTransport(handler),
        )
        return NextcloudMetadataSource(conn, client=client)

    def test_favorites_are_read_as_entry_ids_relative_to_the_files_root(self):
        seen = {}

        def handler(request):
            seen["method"] = request.method
            seen["url"] = str(request.url)
            seen["body"] = request.content.decode()
            return httpx2.Response(
                207,
                content=_multistatus(
                    "/remote.php/dav/files/alice/Docs/",
                    "/remote.php/dav/files/alice/Docs/re%20port.pdf",
                ),
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.favorites()), ["/Docs", "/Docs/re port.pdf"])
        self.assertEqual(seen["method"], "REPORT")
        self.assertEqual(
            seen["url"], "https://cloud.example.org/remote.php/dav/files/alice/"
        )
        self.assertIn("<oc:favorite>1</oc:favorite>", seen["body"])

    def test_favorites_are_read_as_the_file_ids_the_listing_gives(self):
        seen = {}

        def handler(request):
            seen["body"] = request.content.decode()
            return httpx2.Response(
                207,
                content=_files_with_ids(
                    ("/remote.php/dav/files/alice/Docs/", "17"),
                    ("/remote.php/dav/files/alice/Docs/report.pdf", "42"),
                ),
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.favorites()), ["17", "42"])
        self.assertIn("<oc:fileid/>", seen["body"])

    def test_tags_skip_the_ones_the_user_cannot_see(self):
        def handler(request):
            self.assertEqual(request.method, "PROPFIND")
            self.assertEqual(
                str(request.url),
                "https://cloud.example.org/remote.php/dav/systemtags/",
            )
            self.assertEqual(request.headers["Depth"], "1")
            return httpx2.Response(
                207,
                content=_systemtags(
                    ("4", "Invoices", "true"),
                    ("7", "Hidden", "false"),
                    ("9", "Photos", "true"),
                ),
            )

        with self._source(handler) as source:
            self.assertEqual(
                [(t.id, t.name) for t in source.tags()],
                [("4", "Invoices"), ("9", "Photos")],
            )

    def test_a_hidden_tag_is_skipped_however_the_server_spells_the_flag(self):
        def handler(request):
            return httpx2.Response(
                207,
                content=_systemtags(
                    ("1", "Zero", "0"),
                    ("2", "No", "no"),
                    ("3", "False", "False"),
                    ("4", "One", "1"),
                ),
            )

        with self._source(handler) as source:
            self.assertEqual([t.name for t in source.tags()], ["One"])

    def test_a_tag_without_the_visibility_property_is_skipped(self):
        """Fail closed: a server that will not say the tag is the user's own
        imports nothing rather than someone else's tag."""

        def handler(request):
            return httpx2.Response(
                207,
                content=(
                    '<?xml version="1.0"?>'
                    '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                    "<d:response><d:href>/remote.php/dav/systemtags/4</d:href>"
                    "<d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>"
                    "<oc:id>4</oc:id><oc:display-name>Invoices</oc:display-name>"
                    "</d:prop></d:propstat></d:response></d:multistatus>"
                ),
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.tags()), [])

    def test_tags_without_a_numeric_id_or_a_name_are_skipped(self):
        def handler(request):
            return httpx2.Response(
                207,
                content=_systemtags(("../4", "Evil", "true"), ("5", "", "true")),
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.tags()), [])

    def test_tagged_filters_on_the_tag_id(self):
        seen = {}

        def handler(request):
            seen["body"] = request.content.decode()
            return httpx2.Response(
                207, content=_multistatus("/remote.php/dav/files/alice/a.txt")
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.tagged("4")), ["/a.txt"])
        self.assertIn("<oc:systemtag>4</oc:systemtag>", seen["body"])

    def test_tagged_entries_are_read_as_file_ids(self):
        def handler(request):
            return httpx2.Response(
                207,
                content=_files_with_ids(("/remote.php/dav/files/alice/a.txt", "9")),
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.tagged("4")), ["9"])

    def test_a_member_reporting_its_own_error_is_not_a_match(self):
        def handler(request):
            return httpx2.Response(
                207,
                content=(
                    '<?xml version="1.0"?>'
                    '<d:multistatus xmlns:d="DAV:">'
                    "<d:response><d:href>/remote.php/dav/files/alice/kept.txt</d:href>"
                    "<d:propstat><d:status>HTTP/1.1 200 OK</d:status>"
                    "<d:prop><d:getetag>&quot;e&quot;</d:getetag></d:prop>"
                    "</d:propstat></d:response>"
                    "<d:response><d:href>/remote.php/dav/files/alice/gone.txt</d:href>"
                    "<d:status>HTTP/1.1 404 Not Found</d:status></d:response>"
                    "</d:multistatus>"
                ),
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.favorites()), ["/kept.txt"])

    def test_a_member_whose_property_lookup_failed_is_still_a_match(self):
        """The filter matched the resource; the 404 is about the file id we
        asked for alongside, so dropping it would lose a real favorite - the
        path stands in for the id, as it does in the listing."""

        def handler(request):
            return httpx2.Response(
                207,
                content=(
                    '<?xml version="1.0"?>'
                    '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                    "<d:response><d:href>/remote.php/dav/files/alice/a.txt</d:href>"
                    "<d:propstat><d:status>HTTP/1.1 404 Not Found</d:status>"
                    "<d:prop><oc:fileid/></d:prop></d:propstat></d:response>"
                    "</d:multistatus>"
                ),
            )

        with self._source(handler) as source:
            self.assertEqual(list(source.favorites()), ["/a.txt"])

    def test_a_tag_id_that_is_not_a_number_never_reaches_the_server(self):
        def handler(request):  # pragma: no cover - must not be called
            raise AssertionError("no request expected")

        with self._source(handler) as source:
            self.assertEqual(list(source.tagged("4</oc:systemtag><evil/>")), [])

    def test_the_files_root_is_read_from_the_connection_sub_path(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            return httpx2.Response(207, content=_multistatus())

        source = self._source(
            handler, base_url="https://example.org/nc/remote.php/dav/files/alice"
        )
        with source:
            list(source.favorites())
        self.assertEqual(
            seen["url"], "https://example.org/nc/remote.php/dav/files/alice/"
        )

    def test_a_server_without_the_tags_endpoint_raises(self):
        with self._source(lambda r: httpx2.Response(404)) as source:
            with self.assertRaises(ProviderError):
                list(source.tags())

    def test_a_non_multistatus_answer_raises(self):
        with self._source(lambda r: httpx2.Response(200, content=b"ok")) as source:
            with self.assertRaises(ProviderError):
                list(source.favorites())

    def test_the_provider_offers_the_source(self):
        conn = _connection(self.BASE)
        source = NextcloudProvider().file_metadata_source(conn)
        self.assertIsInstance(source, NextcloudMetadataSource)
        source.close()


class AddressBookHomeTests(SimpleTestCase):
    def test_derived_from_the_files_url(self):
        self.assertEqual(
            addressbook_home(
                "https://cloud.example.org/remote.php/dav/files/alice", "alice"
            ),
            "https://cloud.example.org/remote.php/dav/addressbooks/users/alice/",
        )

    def test_keeps_the_sub_path_of_the_instance(self):
        self.assertEqual(
            addressbook_home(
                "https://example.org/nextcloud/remote.php/dav/files/alice/Docs", "alice"
            ),
            "https://example.org/nextcloud/remote.php/dav/addressbooks/users/alice/",
        )

    def test_encodes_the_username(self):
        self.assertEqual(
            addressbook_home(
                "https://cloud.example.org/remote.php/webdav", "a b@x.org"
            ),
            "https://cloud.example.org/remote.php/dav/addressbooks/users/a%20b%40x.org/",
        )


def _addressbook_multistatus(*entries):
    """``entries``: ``(path segment, displayname)`` pairs, rooted at alice's
    address book home."""
    body = "".join(
        f"<d:response><d:href>/remote.php/dav/addressbooks/users/alice/{segment}/"
        "</d:href><d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>"
        "<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>"
        f"<d:displayname>{name}</d:displayname>"
        "</d:prop></d:propstat></d:response>"
        for segment, name in entries
    )
    return (
        '<?xml version="1.0"?>'
        '<d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
        f"{body}</d:multistatus>"
    ).encode()


class ContactSourceTests(SimpleTestCase):
    def test_nextcloud_offers_contacts_and_plain_webdav_does_not(self):
        self.assertEqual(
            NextcloudProvider.kinds, frozenset({KIND_CONTACTS, KIND_FILES})
        )
        self.assertNotIn(KIND_CONTACTS, WebDavProvider.kinds)

    def test_the_source_is_rooted_at_the_address_book_home(self):
        conn = _connection("https://cloud.example.org/remote.php/dav/files/alice")
        with NextcloudProvider().contact_source(conn) as source:
            self.assertIsInstance(source, CardDavSource)
            self.assertEqual(
                source.root_url,
                "https://cloud.example.org/remote.php/dav/addressbooks/users/alice/",
            )

    def test_the_source_hides_nextclouds_generated_books(self):
        def handler(request):
            return httpx2.Response(
                207,
                content=_addressbook_multistatus(
                    ("contacts", "Contacts"),
                    ("z-server-generated--system", ""),
                    ("z-app-generated--contactsinteraction", ""),
                ),
            )

        def fake_build_client(connection, *, base_url=None, **kwargs):
            return httpx2.Client(
                base_url=base_url or connection.base_url,
                transport=httpx2.MockTransport(handler),
            )

        conn = _connection("https://cloud.example.org/remote.php/dav/files/alice")
        with patch(
            "workspace.imports.providers.carddav.build_client", fake_build_client
        ):
            with NextcloudProvider().contact_source(conn) as source:
                books = list(source.address_books())
        self.assertEqual([b.id for b in books], ["/contacts"])


_LISTING = b"""<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">
  <d:response>
    <d:href>/remote.php/dav/files/alice/Docs/</d:href>
    <d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>
      <d:resourcetype><d:collection/></d:resourcetype><oc:fileid>10</oc:fileid>
    </d:prop></d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/files/alice/Docs/report.pdf</d:href>
    <d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>
      <d:resourcetype/><d:getetag>&quot;e1&quot;</d:getetag>
      <oc:fileid>12</oc:fileid>
    </d:prop></d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/files/alice/Docs/Archive/</d:href>
    <d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>
      <d:resourcetype><d:collection/></d:resourcetype><oc:fileid>13</oc:fileid>
    </d:prop></d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/files/alice/Docs/no-id.txt</d:href>
    <d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>
      <d:resourcetype/>
    </d:prop></d:propstat>
    <d:propstat><d:status>HTTP/1.1 404 Not Found</d:status><d:prop>
      <oc:fileid/>
    </d:prop></d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/files/alice/Docs/odd-id.txt</d:href>
    <d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop>
      <d:resourcetype/><oc:fileid>/etc/passwd</oc:fileid>
    </d:prop></d:propstat>
  </d:response>
</d:multistatus>
"""


class FileSourceTests(SimpleTestCase):
    BASE = "https://cloud.example.org/remote.php/dav/files/alice"

    def _list(self, path):
        seen = {}

        def handler(request):
            seen["body"] = request.content.decode()
            seen["url"] = str(request.url)
            return httpx2.Response(207, content=_LISTING)

        conn = _connection(self.BASE)
        client = httpx2.Client(
            base_url=conn.base_url, transport=httpx2.MockTransport(handler)
        )
        with NextcloudFileSource(conn, client=client) as source:
            return list(source.list_dir(path)), seen

    def test_entries_are_identified_by_their_file_id(self):
        entries, seen = self._list("/Docs")
        self.assertEqual(
            [(e.id, e.path) for e in entries[:2]],
            [("12", "/Docs/report.pdf"), ("13", "/Docs/Archive")],
        )
        self.assertIn("<oc:fileid/>", seen["body"])
        self.assertEqual(seen["url"], f"{self.BASE}/Docs/")

    def test_the_listed_folder_itself_is_left_out(self):
        entries, _seen = self._list("/Docs")
        self.assertNotIn("/Docs", [e.path for e in entries])

    def test_an_entry_without_a_usable_file_id_is_identified_by_its_path(self):
        entries, _seen = self._list("/Docs")
        self.assertEqual(
            [(e.id, e.path) for e in entries[2:]],
            [
                ("/Docs/no-id.txt", "/Docs/no-id.txt"),
                ("/Docs/odd-id.txt", "/Docs/odd-id.txt"),
            ],
        )

    def test_the_provider_lists_files_through_it(self):
        source = NextcloudProvider().file_source(_connection(self.BASE))
        self.assertIsInstance(source, NextcloudFileSource)
        source.close()
