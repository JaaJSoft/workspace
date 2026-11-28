"""Imports against a real Nextcloud server.

Skipped unless WORKSPACE_NEXTCLOUD_URL points at a Nextcloud instance whose
admin password is in WORKSPACE_NEXTCLOUD_ADMIN_PASSWORD (the admin login
defaults to ``admin``, WORKSPACE_NEXTCLOUD_ADMIN_USER overrides it). The CI
job ``nextcloud-live`` runs one in a service container and also sets
WORKSPACE_NEXTCLOUD_TESTS=1, which turns a missing server into a failure
rather than a silent skip.

Each run provisions a fresh Nextcloud user, fills its address books over
CardDAV the way a phone would, and drives the real import code against it:
what the unit tests assume about Nextcloud's answers is checked here.
"""

import base64
import io
import json
import os
import re
import secrets
import unittest
from urllib.parse import urlparse

import httpx2
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase, override_settings
from PIL import Image

from workspace.common.booleans import is_truthy
from workspace.files.models import File, FileFavorite
from workspace.imports.models import ImportJob, ImportLoginFlow
from workspace.imports.providers.webdav import DAV, parse_dav_xml
from workspace.imports.services import connections, jobs, login_flows
from workspace.people.models import Person, PersonList

URL = os.environ.get("WORKSPACE_NEXTCLOUD_URL", "").rstrip("/")
ADMIN_USER = os.environ.get("WORKSPACE_NEXTCLOUD_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("WORKSPACE_NEXTCLOUD_ADMIN_PASSWORD", "")
REQUIRED = is_truthy(os.environ.get("WORKSPACE_NEXTCLOUD_TESTS"))

User = get_user_model()

_VCARD_TYPE = {"Content-Type": "text/vcard; charset=utf-8"}
_MKCOL_TEAM = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<d:mkcol xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
    b"<d:set><d:prop>"
    b"<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>"
    b"<d:displayname>Team</d:displayname>"
    b"<card:addressbook-description>Shared by the office</card:addressbook-description>"
    b"</d:prop></d:set></d:mkcol>"
)
_PROPFIND_TYPES = (
    b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:">'
    b"<d:prop><d:resourcetype/></d:prop></d:propfind>"
)


def _client(user, password):
    return httpx2.Client(
        base_url=URL, auth=httpx2.BasicAuth(user, password), timeout=60
    )


def _png(color):
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _vcard(uid, name, *lines):
    body = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{name}", *lines]
    return ("\r\n".join([*body, "END:VCARD"]) + "\r\n").encode()


class LiveNextcloudUserMixin:
    """A fresh Nextcloud user for the test class, deleted afterwards."""

    @classmethod
    def setUpClass(cls):
        if not (URL and ADMIN_PASSWORD):
            raise AssertionError(
                "WORKSPACE_NEXTCLOUD_TESTS=1 but WORKSPACE_NEXTCLOUD_URL or "
                "WORKSPACE_NEXTCLOUD_ADMIN_PASSWORD is not set."
            )
        cls.nc_user = f"ws-{secrets.token_hex(4)}"
        cls.nc_password = secrets.token_urlsafe(18)
        with _client(ADMIN_USER, ADMIN_PASSWORD) as admin:
            status = admin.get("/status.php").json()
            if not status.get("installed"):
                raise AssertionError(f"Nextcloud at {URL} is not installed: {status}")
            response = admin.post(
                "/ocs/v2.php/cloud/users",
                params={"format": "json"},
                data={"userid": cls.nc_user, "password": cls.nc_password},
                headers={"OCS-APIRequest": "true"},
            )
            if response.status_code != 200:
                raise AssertionError(
                    f"Could not create the Nextcloud user: {response.text[:500]}"
                )
        cls._seed()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        with _client(ADMIN_USER, ADMIN_PASSWORD) as admin:
            admin.delete(
                f"/ocs/v2.php/cloud/users/{cls.nc_user}",
                headers={"OCS-APIRequest": "true"},
            )

    @classmethod
    def _seed(cls):
        """Fill the new account."""


@unittest.skipUnless(
    URL or REQUIRED, "set WORKSPACE_NEXTCLOUD_URL to run the live Nextcloud tests"
)
@override_settings(IMPORTS_ALLOWED_HOSTS=[urlparse(URL).hostname or ""])
class LiveNextcloudContactsTests(LiveNextcloudUserMixin, TestCase):
    @classmethod
    def _seed(cls):
        cls.home = f"/remote.php/dav/addressbooks/users/{cls.nc_user}"
        cards = {
            "contacts/ann.vcf": _vcard(
                "ann",
                "Ann Archer",
                "EMAIL;TYPE=work:ann@example.org",
                "CATEGORIES:Friends,Climbing",
                f"PHOTO;ENCODING=b;TYPE=PNG:{_png((37, 99, 235))}",
            ),
            "contacts/bob.vcf": _vcard(
                "bob", "Bob Baker", "EMAIL:bob@example.org", "CATEGORIES:Friends"
            ),
            "contacts/carol.vcf": _vcard("carol", "Carol Chen", "BDAY:1990-04-12"),
            "team/dave.vcf": _vcard(
                "dave",
                "Dave Dupont",
                "CATEGORIES:Suppliers",
                f"PHOTO;ENCODING=b;TYPE=PNG:{_png((219, 39, 119))}",
            ),
            # Nextcloud serves a card's photo at ?photo: a link to it is the
            # "photo given by URL" case, on the connection's own origin.
            "team/eve.vcf": _vcard(
                "eve",
                "Eve Evans",
                "CATEGORIES:Clients",
                f"PHOTO;VALUE=uri:{URL}{cls.home}/team/dave.vcf?photo",
            ),
        }
        with _client(cls.nc_user, cls.nc_password) as nc:
            # The first request to the home creates the default "contacts" book.
            nc.request("PROPFIND", f"{cls.home}/", headers={"Depth": "0"})
            created = nc.request(
                "MKCOL",
                f"{cls.home}/team/",
                content=_MKCOL_TEAM,
                headers={"Content-Type": "application/xml"},
            )
            if created.status_code != 201:
                raise AssertionError(f"MKCOL team: HTTP {created.status_code}")
            for path, body in cards.items():
                put = nc.put(f"{cls.home}/{path}", content=body, headers=_VCARD_TYPE)
                if put.status_code not in (201, 204):
                    raise AssertionError(f"PUT {path}: HTTP {put.status_code}")

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.office = Group.objects.create(name="Office")
        self.user.groups.add(self.office)
        self.conn = connections.create_connection(
            self.user,
            provider="nextcloud",
            name="Nextcloud",
            base_url=URL,
            username=self.nc_user,
            secret=self.nc_password,
        )

    def tearDown(self):
        cache.clear()

    def _import(self):
        options = {
            "contacts": {
                "books": [
                    {"remote_id": "/contacts", "group": None},
                    {"remote_id": "/team", "group": self.office.pk},
                ]
            }
        }
        job = jobs.create_job(self.user, self.conn, ["contacts"], options)
        jobs.run_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED, job.error)
        self.assertFalse(job.stats["contacts"].get("failed"), job.stats)
        return job.stats["contacts"]

    def test_the_connection_offers_contacts(self):
        self.assertIn("contacts", self.conn.capabilities["kinds"])
        self.assertTrue(self.conn.capabilities.get("server_version"))

    def test_only_the_users_own_address_books_are_offered(self):
        books = connections.browse_address_books(self.conn)
        self.assertEqual(
            [(b.id, b.name, b.description) for b in books],
            [("/contacts", "Contacts", ""), ("/team", "Team", "Shared by the office")],
        )
        # The server does list generated books next to them, so the filter
        # that hides them is what the assertion above exercises.
        with _client(self.nc_user, self.nc_password) as nc:
            listing = nc.request(
                "PROPFIND",
                f"{self.home}/",
                content=_PROPFIND_TYPES,
                headers={"Depth": "1", "Content-Type": "application/xml"},
            )
        hrefs = [h.text for h in parse_dav_xml(listing.content).iter(f"{DAV}href")]
        self.assertTrue(any("-generated--" in href for href in hrefs), hrefs)

    def test_contacts_are_imported_then_only_changes_are_fetched(self):
        first = self._import()

        mine = {p.display_name: p for p in Person.objects.filter(owner=self.user)}
        team = {p.display_name: p for p in Person.objects.filter(group=self.office)}
        self.assertLessEqual({"Ann Archer", "Bob Baker", "Carol Chen"}, set(mine))
        self.assertEqual(set(team), {"Dave Dupont", "Eve Evans"})
        self.assertTrue(mine["Ann Archer"].has_avatar)
        self.assertFalse(mine["Bob Baker"].has_avatar)
        self.assertTrue(team["Dave Dupont"].has_avatar)
        self.assertTrue(team["Eve Evans"].has_avatar)
        # Nextcloud gives every new user an example contact whose image is
        # followed by empty PHOTO lines.
        if "Leon Green" in mine:
            self.assertTrue(mine["Leon Green"].has_avatar)

        lists = {
            (pl.name, "mine" if pl.owner_id else "team"): sorted(
                pl.members.values_list("display_name", flat=True)
            )
            for pl in PersonList.objects.all()
        }
        self.assertEqual(
            lists,
            {
                ("Friends", "mine"): ["Ann Archer", "Bob Baker"],
                ("Climbing", "mine"): ["Ann Archer"],
                ("Suppliers", "team"): ["Dave Dupont"],
                ("Clients", "team"): ["Eve Evans"],
            },
        )

        again = self._import()
        self.assertEqual(again["unchanged"], first["total_cards"])
        self.assertFalse(again.get("created") or again.get("updated"), again)

        with _client(self.nc_user, self.nc_password) as nc:
            nc.put(
                f"{self.home}/contacts/bob.vcf",
                content=_vcard("bob", "Robert Baker", "EMAIL:bob@example.org"),
                headers=_VCARD_TYPE,
            )
        changed = self._import()
        self.assertEqual(changed.get("updated"), 1, changed)
        self.assertEqual(changed["unchanged"], first["total_cards"] - 1)
        self.assertTrue(
            Person.objects.filter(owner=self.user, display_name="Robert Baker").exists()
        )


_PROPPATCH_FAVORITE = (
    b'<?xml version="1.0"?>'
    b'<d:propertyupdate xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    b"<d:set><d:prop><oc:favorite>1</oc:favorite></d:prop></d:set>"
    b"</d:propertyupdate>"
)


@unittest.skipUnless(
    URL or REQUIRED, "set WORKSPACE_NEXTCLOUD_URL to run the live Nextcloud tests"
)
@override_settings(IMPORTS_ALLOWED_HOSTS=[urlparse(URL).hostname or ""])
class LiveNextcloudFilesTests(LiveNextcloudUserMixin, TestCase):
    """Files keep their identity across renames, moves and edits on the
    server: a second run never brings them over twice."""

    @classmethod
    def _seed(cls):
        cls.files = f"/remote.php/dav/files/{cls.nc_user}"
        with _client(cls.nc_user, cls.nc_password) as nc:
            for folder in ("Migration", "Migration/Docs"):
                created = nc.request("MKCOL", f"{cls.files}/{folder}/")
                if created.status_code != 201:
                    raise AssertionError(f"MKCOL {folder}: HTTP {created.status_code}")
            for path, body in (
                ("Migration/readme.txt", b"read me"),
                ("Migration/Docs/report.pdf", b"first version"),
            ):
                put = nc.put(f"{cls.files}/{path}", content=body)
                if put.status_code not in (201, 204):
                    raise AssertionError(f"PUT {path}: HTTP {put.status_code}")
            favorite = nc.request(
                "PROPPATCH",
                f"{cls.files}/Migration/Docs/report.pdf",
                content=_PROPPATCH_FAVORITE,
                headers={"Content-Type": "application/xml"},
            )
            if favorite.status_code != 207:
                raise AssertionError(f"PROPPATCH: HTTP {favorite.status_code}")

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.conn = connections.create_connection(
            self.user,
            provider="nextcloud",
            label="Nextcloud",
            base_url=URL,
            username=self.nc_user,
            secret=self.nc_password,
        )

    def tearDown(self):
        cache.clear()

    def _import(self):
        options = {"files": {"source_path": "/Migration"}}
        job = jobs.create_job(self.user, self.conn, ["files"], options)
        jobs.run_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED, job.error)
        self.assertFalse(job.stats["files"].get("failed"), job.stats)
        return job.stats["files"]

    def _move(self, source, destination):
        with _client(self.nc_user, self.nc_password) as nc:
            moved = nc.request(
                "MOVE",
                f"{self.files}/{source}",
                headers={"Destination": f"{URL}{self.files}/{destination}"},
            )
        self.assertIn(moved.status_code, (201, 204), moved.text[:500])

    def _local(self, name):
        return list(
            File.objects.filter(owner=self.user, name=name, deleted_at__isnull=True)
        )

    def test_entries_are_listed_by_file_id(self):
        entries = connections.browse_files(self.conn, "/Migration")
        self.assertEqual(
            sorted((e.path, e.id.isdigit()) for e in entries),
            [("/Migration/Docs", True), ("/Migration/readme.txt", True)],
        )

    def test_renamed_moved_and_edited_files_are_never_imported_twice(self):
        first = self._import()
        self.assertEqual(first["files"], 2)
        [report] = self._local("report.pdf")
        [docs] = self._local("Docs")
        self.assertTrue(FileFavorite.objects.filter(file=report).exists())

        self._move("Migration/Docs/report.pdf", "Migration/Docs/report-final.pdf")
        renamed = self._import()
        self.assertFalse(renamed.get("files"), renamed)
        self.assertEqual(self._local("report.pdf"), [])
        self.assertEqual(
            [f.uuid for f in self._local("report-final.pdf")], [report.uuid]
        )
        self.assertTrue(FileFavorite.objects.filter(file=report).exists())

        self._move("Migration/Docs/", "Migration/Documents/")
        self._move("Migration/readme.txt", "Migration/Documents/readme.txt")
        moved = self._import()
        self.assertFalse(moved.get("files"), moved)
        self.assertEqual(self._local("Docs"), [])
        self.assertEqual([f.uuid for f in self._local("Documents")], [docs.uuid])
        [readme] = self._local("readme.txt")
        self.assertEqual(readme.parent_id, docs.uuid)

        with _client(self.nc_user, self.nc_password) as nc:
            nc.put(
                f"{self.files}/Migration/Documents/report-final.pdf",
                content=b"second version",
            )
        edited = self._import()
        self.assertEqual(edited.get("updated"), 1, edited)
        self.assertFalse(edited.get("files"), edited)
        [final] = self._local("report-final.pdf")
        self.assertEqual(final.uuid, report.uuid)
        with final.content.open("rb") as fh:
            self.assertEqual(fh.read(), b"second version")
        self.assertEqual(
            File.objects.filter(
                owner=self.user, node_type=File.NodeType.FILE, deleted_at__isnull=True
            ).count(),
            2,
        )


@unittest.skipUnless(
    URL or REQUIRED, "set WORKSPACE_NEXTCLOUD_URL to run the live Nextcloud tests"
)
@override_settings(IMPORTS_ALLOWED_HOSTS=[urlparse(URL).hostname or ""])
class LiveNextcloudLoginFlowTests(TestCase):
    """Login Flow v2 end to end. The flow is approved the way a desktop client
    already signed in approves one, with a device password: nothing here can
    type into Nextcloud's own sign-in page."""

    @classmethod
    def setUpClass(cls):
        if not (URL and ADMIN_PASSWORD):
            raise AssertionError(
                "WORKSPACE_NEXTCLOUD_TESTS=1 but WORKSPACE_NEXTCLOUD_URL or "
                "WORKSPACE_NEXTCLOUD_ADMIN_PASSWORD is not set."
            )
        cls.nc_user = f"ws-{secrets.token_hex(4)}"
        cls.nc_password = secrets.token_urlsafe(18)
        with _client(ADMIN_USER, ADMIN_PASSWORD) as admin:
            response = admin.post(
                "/ocs/v2.php/cloud/users",
                params={"format": "json"},
                data={"userid": cls.nc_user, "password": cls.nc_password},
                headers={"OCS-APIRequest": "true"},
            )
            if response.status_code != 200:
                raise AssertionError(
                    f"Could not create the Nextcloud user: {response.text[:500]}"
                )
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        with _client(ADMIN_USER, ADMIN_PASSWORD) as admin:
            admin.delete(
                f"/ocs/v2.php/cloud/users/{cls.nc_user}",
                headers={"OCS-APIRequest": "true"},
            )

    def setUp(self):
        self.owner = User.objects.create_user(username="alice", password="pw")

    def _approve(self, login_url):
        """Grant the flow; answers the client name Nextcloud showed for it."""
        with _client(self.nc_user, self.nc_password) as nc:
            device_password = nc.get(
                "/ocs/v2.php/core/getapppassword",
                headers={"OCS-APIRequest": "true", "Accept": "application/json"},
            ).json()["ocs"]["data"]["apppassword"]
        with httpx2.Client(follow_redirects=True, timeout=60) as browser:
            page = browser.get(login_url).text
            states = dict(
                re.findall(r'id="initial-state-([^"]+)" value="([^"]+)"', page)
            )
            flow_page = json.loads(base64.b64decode(states["core-loginFlowAuth"]))
            request_token = re.search(r'data-requesttoken="([^"]+)"', page).group(1)
            granted = browser.post(
                flow_page["appTokenUrl"],
                data={
                    "stateToken": flow_page["stateToken"],
                    "user": self.nc_user,
                    "password": device_password,
                    "requesttoken": request_token,
                },
            )
        self.assertEqual(granted.status_code, 200)
        return flow_page["client"]

    def test_an_approved_flow_saves_a_working_connection(self):
        flow = login_flows.start_login_flow(
            self.owner, provider="nextcloud", name="Old cloud", base_url=f"{URL}/"
        )
        flow = login_flows.advance_login_flow(flow)
        self.assertEqual(flow.status, ImportLoginFlow.Status.PENDING, flow.error)

        client_name = self._approve(flow.login_url)
        ImportLoginFlow.objects.filter(pk=flow.pk).update(polled_at=None)
        flow = login_flows.advance_login_flow(ImportLoginFlow.objects.get(pk=flow.pk))

        # What the user reads, and revokes, in their Nextcloud devices.
        self.assertEqual(client_name, "Workspace")
        self.assertEqual(flow.status, ImportLoginFlow.Status.COMPLETED, flow.error)
        connection = flow.connection
        self.assertEqual(connection.username, self.nc_user)
        self.assertEqual(
            connection.base_url, f"{URL}/remote.php/dav/files/{self.nc_user}"
        )
        self.assertNotEqual(connection.get_secret(), self.nc_password)
        connections.test_connection(connection)
        self.assertEqual(connection.last_error, "")
