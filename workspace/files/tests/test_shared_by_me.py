"""What a user handed out: the shares they made and the public links on what
they own, listed across their files and revoked from there."""

import uuid
from datetime import timedelta
from unittest import skipUnless
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.files.actions import ActionRegistry
from workspace.files.models import (
    File,
    FileEvent,
    FileScan,
    FileShare,
    FileShareLink,
)
from workspace.files.queries import get_permission, owned_share_links, sent_shares
from workspace.files.services import trash, tree
from workspace.files.services.sharing import (
    _revoke_links,
    create_share_link,
    revoke_expired_share_links,
    revoke_share_link,
    share_file,
)
from workspace.files.tests.plans import instance_walks
from workspace.files.ui.views import SENT_PAGE_SIZE
from workspace.notifications.models import Notification
from workspace.projects.services.projects import create_project

User = get_user_model()

SHARES = "/api/v1/files/shares"
LINKS = "/api/v1/files/share-links"
REVOKE_EXPIRED = f"{LINKS}/revoke-expired"
PAGE = "/files/shared-by-me"


class HandedOutFixture:
    """Alice shares and links her files; Bob, of the same team, his own."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.carol = User.objects.create_user(
            username="carol", password="pw", last_name="Martin"
        )
        self.team = Group.objects.create(name="Team")
        self.alice.groups.add(self.team)
        self.bob.groups.add(self.team)
        self.team_root = tree.create_folder(self.bob, "TeamRoot", group=self.team)
        self.report = self.file(self.alice, "report.txt")
        self.bobs = self.file(self.bob, "bobs.txt")

    def file(self, owner, name, parent=None):
        return tree.create_file(
            owner, name, parent=parent, content=ContentFile(b"hello", name=name)
        )

    def give(self, file_obj, by, permission="ro", **target):
        return share_file(file_obj, permission=permission, acting_user=by, **target)[0]

    def link(self, file_obj, by, **options):
        return create_share_link(file_obj, acting_user=by, **options)

    def expired_link(self, file_obj, by):
        return self.link(file_obj, by, expires_at=timezone.now() - timedelta(minutes=1))


class SentSharesTests(HandedOutFixture, TestCase):
    def test_every_share_made_and_nothing_else(self):
        project = create_project(self.alice, name="Roadmap")
        mine = {
            self.give(self.report, self.alice, target_user=self.carol),
            self.give(self.report, self.alice, target_group=self.team),
            self.give(self.report, self.alice, target_project=project),
        }
        self.give(self.bobs, self.bob, target_user=self.alice)

        self.assertEqual(set(sent_shares(self.alice)), mine)

    def test_a_member_lists_what_they_shared_of_the_group_not_what_others_did(self):
        teams = self.file(self.bob, "teams.txt", parent=self.team_root)
        mine = self.give(teams, self.alice, target_user=self.carol)
        others = self.give(teams, self.bob, target_group=Group.objects.create(name="X"))

        self.assertEqual(list(sent_shares(self.alice)), [mine])
        self.assertEqual(list(sent_shares(self.bob)), [others])

    def test_a_file_out_of_the_users_hands_is_left_out(self):
        teams = self.file(self.bob, "teams.txt", parent=self.team_root)
        self.give(teams, self.alice, target_user=self.carol)
        self.give(self.report, self.alice, target_user=self.carol)
        self.link(self.report, self.alice)
        trash.soft_delete(self.report, acting_user=self.alice)
        # Without the signal that revokes a leaver's shares.
        self.alice.groups.through.objects.filter(user=self.alice).delete()

        self.assertFalse(sent_shares(self.alice).exists())
        self.assertFalse(owned_share_links(self.alice).exists())

    def test_every_file_listed_offers_the_share_action(self):
        """The page puts its controls on every row without asking the registry."""
        teams = self.file(self.bob, "teams.txt", parent=self.team_root)
        for file_obj in (self.report, teams):
            self.give(file_obj, self.alice, target_user=self.carol)

        shares = list(sent_shares(self.alice))

        self.assertEqual(len(shares), 2)
        for share in shares:
            self.assertTrue(
                ActionRegistry.is_action_available(
                    "share",
                    self.alice,
                    share.file,
                    permission=get_permission(self.alice, share.file),
                )
            )

    @skipUnless(connection.vendor == "sqlite", "SQLite query plans")
    def test_no_live_file_of_the_instance_is_walked(self):
        self.give(self.report, self.alice, target_user=self.carol)
        self.link(self.report, self.alice)

        self.assertEqual(instance_walks(lambda: list(sent_shares(self.alice))), [])
        self.assertEqual(
            instance_walks(lambda: list(owned_share_links(self.alice))), []
        )
        # The shape to avoid, which the check has to see.
        self.assertTrue(
            instance_walks(
                lambda: list(
                    File.objects.filter(
                        pk__in=FileShare.objects.filter(shared_by=self.alice).values(
                            "file_id"
                        ),
                        deleted_at__isnull=True,
                    )
                )
            )
        )


class SentSharesApiTests(HandedOutFixture, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.alice)

    def uuids(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        return [row["uuid"] for row in response.json()]

    def test_the_shares_latest_first_each_with_its_file(self):
        first = self.give(self.report, self.alice, target_user=self.carol)
        second = self.give(
            self.report, self.alice, permission="rw", target_group=self.team
        )
        self.give(self.bobs, self.bob, target_user=self.alice)

        rows = self.client.get(SHARES).json()

        self.assertEqual(
            [row["uuid"] for row in rows], [str(second.uuid), str(first.uuid)]
        )
        self.assertEqual(
            rows[0]["file"],
            {
                "uuid": str(self.report.uuid),
                "name": "report.txt",
                "node_type": "file",
                "type": self.report.type,
            },
        )
        self.assertEqual(
            rows[0],
            self.client.get(f"/api/v1/files/{self.report.uuid}/shares").json()[1],
        )

    def test_the_shares_are_filtered(self):
        project = create_project(self.alice, name="Roadmap")
        other = self.file(self.alice, "Réunion.txt")
        user = self.give(self.report, self.alice, target_user=self.carol)
        group = self.give(
            self.report, self.alice, permission="rw", target_group=self.team
        )
        in_project = self.give(other, self.alice, target_project=project)

        for query, expected in (
            ("q=reunion", in_project),
            ("q=carol", user),
            ("q=martín", user),
            ("q=tea", group),
            ("q=roadm", in_project),
            (f"file={other.uuid}", in_project),
            (f"user={self.carol.pk}", user),
            ("user_username=CAROL", user),
            (f"group={self.team.pk}", group),
            ("group_name=team", group),
            (f"project={project.uuid}", in_project),
            (f"project_key={project.key}", in_project),
            ("permission=rw", group),
        ):
            with self.subTest(query):
                self.assertEqual(self.uuids(f"{SHARES}?{query}"), [str(expected.uuid)])
        self.assertEqual(
            self.uuids(f"{SHARES}?ordering=created_at"),
            [str(user.uuid), str(group.uuid), str(in_project.uuid)],
        )
        self.assertEqual(self.client.get(f"{SHARES}?permission=x").status_code, 400)

    def test_the_links_of_every_file_and_folder(self):
        folder = tree.create_folder(self.alice, "Drop")
        plain = self.link(self.report, self.alice)
        drop = self.link(folder, self.alice, mode="drop", password="secret")
        old = self.expired_link(self.report, self.alice)
        self.link(self.bobs, self.bob)
        self.link(self.team_root, self.bob)

        rows = self.client.get(LINKS).json()

        self.assertEqual(
            [(row["uuid"], row["file"]["name"], row["is_expired"]) for row in rows],
            [
                (str(old.uuid), "report.txt", True),
                (str(drop.uuid), "Drop", False),
                (str(plain.uuid), "report.txt", False),
            ],
        )
        self.assertNotIn("password", rows[1])
        for query, expected in (
            ("expired=true", [old]),
            ("expired=false", [drop, plain]),
            ("has_password=true", [drop]),
            ("has_password=false", [old, plain]),
            ("mode=drop", [drop]),
            ("q=drop", [drop]),
            (f"file={self.report.uuid}", [old, plain]),
            ("ordering=expires_at", [old, plain, drop]),
        ):
            with self.subTest(query):
                self.assertEqual(
                    self.uuids(f"{LINKS}?{query}"),
                    [str(link.uuid) for link in expected],
                )
        self.assertEqual(self.client.get(f"{LINKS}?expired=soon").status_code, 400)

    def test_both_lists_are_paged(self):
        for _ in range(3):
            self.link(self.report, self.alice)

        response = self.client.get(f"{LINKS}?limit=2&count=true")

        self.assertEqual(len(response.json()), 2)
        self.assertEqual(response["X-Has-More"], "true")
        self.assertEqual(response["X-Total-Count"], "3")

    def test_a_file_out_of_reach_filters_like_one_that_does_not_exist(self):
        share = self.give(self.bobs, self.bob, target_user=self.carol)
        self.link(self.bobs, self.bob)

        for url in (SHARES, LINKS):
            hidden = self.client.get(f"{url}?file={share.file_id}")
            unknown = self.client.get(f"{url}?file={uuid.uuid4()}")
            self.assertEqual(
                (hidden.status_code, hidden.content),
                (unknown.status_code, unknown.content),
            )

    def test_the_lists_need_a_user(self):
        self.client.force_authenticate(None)
        for response in (
            self.client.get(SHARES),
            self.client.get(LINKS),
            self.client.post(REVOKE_EXPIRED),
        ):
            self.assertIn(response.status_code, (401, 403))


class RevokeExpiredLinksTests(HandedOutFixture, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.alice)

    def test_only_the_callers_expired_links_go(self):
        expired = [self.expired_link(self.report, self.alice) for _ in range(2)]
        kept = {
            self.link(self.report, self.alice),
            self.link(
                self.report,
                self.alice,
                expires_at=timezone.now() + timedelta(days=1),
            ),
            self.expired_link(self.bobs, self.bob),
            self.expired_link(self.team_root, self.bob),
        }

        response = self.client.post(REVOKE_EXPIRED)

        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertEqual(set(FileShareLink.objects.all()), kept)
        revoked = FileEvent.objects.filter(action=FileEvent.Action.LINK_REVOKED)
        self.assertEqual(
            {(event.actor, event.metadata["link_uuid"]) for event in revoked},
            {(self.alice, str(link.uuid)) for link in expired},
        )

    def test_a_link_revoked_since_it_was_read_is_not_revoked_twice(self):
        gone, held = (self.expired_link(self.report, self.alice) for _ in range(2))
        read = list(owned_share_links(self.alice).select_related("file"))
        revoke_share_link(self.report, link_uuid=gone.uuid, acting_user=self.alice)

        self.assertEqual(_revoke_links(read, acting_user=self.alice), 1)

        revoked = FileEvent.objects.filter(action=FileEvent.Action.LINK_REVOKED)
        self.assertCountEqual(
            [event.metadata["link_uuid"] for event in revoked],
            [str(gone.uuid), str(held.uuid)],
        )

    def test_nothing_expired_writes_nothing(self):
        self.link(self.report, self.alice)

        with CaptureQueriesContext(
            connection,
        ) as captured:
            self.assertEqual(revoke_expired_share_links(self.alice), 0)

        self.assertEqual(len(captured), 1)


class SharedByMePageTests(HandedOutFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)

    def lists(self, url=PAGE):
        response = self.client.get(url, headers={"X-Alpine-Request": "true"})
        self.assertEqual(response.status_code, 200)
        return response.context["sent_shares"], response.context["sent_links"]

    def test_the_page_lists_what_the_user_handed_out(self):
        share = self.give(self.report, self.alice, target_user=self.carol)
        link = self.link(self.report, self.alice)
        others_share = self.give(self.bobs, self.bob, target_user=self.alice)
        others_link = self.link(self.bobs, self.bob)

        response = self.client.get(PAGE)

        self.assertTemplateUsed(response, "files/ui/index.html")
        self.assertContains(response, f'data-share="{share.uuid}"')
        self.assertContains(response, f'data-share-link="{link.uuid}"')
        self.assertNotContains(response, others_share.uuid)
        self.assertNotContains(response, others_link.uuid)
        self.assertContains(response, 'data-sidebar-active="shared_by_me"')

    def test_nothing_shared(self):
        self.assertContains(self.client.get(PAGE), "Nothing shared yet")

    def test_the_expired_links_are_revoked_in_one_go_only_when_there_are_some(self):
        self.link(self.report, self.alice)
        self.assertNotContains(self.client.get(PAGE), "Revoke expired links")

        self.expired_link(self.report, self.alice)
        self.assertContains(self.client.get(PAGE), "Revoke expired links")

    def test_a_list_opens_on_a_page_and_grows_by_one(self):
        for _ in range(SENT_PAGE_SIZE + 3):
            self.link(self.report, self.alice)
        self.give(self.report, self.alice, target_user=self.carol)

        shares, links = self.lists()
        self.assertEqual((len(shares["rows"]), shares["more_url"]), (1, ""))
        self.assertEqual(len(links["rows"]), SENT_PAGE_SIZE)
        self.assertEqual(links["total"], SENT_PAGE_SIZE + 3)

        _shares, links = self.lists(links["more_url"])
        self.assertEqual(len(links["rows"]), SENT_PAGE_SIZE + 3)
        self.assertEqual(links["more_url"], "")

    def test_the_filter_narrows_both_lists(self):
        notes = self.file(self.alice, "Réunion.txt")
        to_carol = self.give(self.report, self.alice, target_user=self.carol)
        to_team = self.give(notes, self.alice, target_group=self.team)
        report_link = self.link(self.report, self.alice)
        notes_link = self.link(notes, self.alice)

        for query, expected_shares, expected_links in (
            ("reunion", [to_team], [notes_link]),
            ("carol", [to_carol], []),
            ("  ", [to_team, to_carol], [notes_link, report_link]),
            ("\0", [to_team, to_carol], [notes_link, report_link]),
            ("nowhere", [], []),
        ):
            with self.subTest(query):
                shares, links = self.lists(f"{PAGE}?{urlencode({'q': query})}")
                self.assertEqual(shares["rows"], expected_shares)
                self.assertEqual(shares["total"], len(expected_shares))
                self.assertEqual(links["rows"], expected_links)

    def test_a_filter_that_matches_nothing_does_not_read_as_nothing_shared(self):
        self.link(self.report, self.alice)

        response = self.client.get(f"{PAGE}?q=nowhere")

        self.assertContains(response, "No matching items")
        self.assertNotContains(response, "Nothing shared yet")
        self.assertNotContains(response, "You are not sharing any file")

    def test_more_rows_of_a_filtered_list_stay_filtered(self):
        for _ in range(SENT_PAGE_SIZE + 1):
            self.link(self.report, self.alice)
        self.link(self.file(self.alice, "other.txt"), self.alice)

        _shares, links = self.lists(f"{PAGE}?q=report")
        _shares, links = self.lists(links["more_url"])

        self.assertEqual({row.file.name for row in links["rows"]}, {"report.txt"})
        self.assertEqual(len(links["rows"]), SENT_PAGE_SIZE + 1)

    def test_every_expired_link_is_not_revoked_from_a_part_of_them(self):
        self.expired_link(self.report, self.alice)

        self.assertNotContains(
            self.client.get(f"{PAGE}?q=report"), "Revoke expired links"
        )

    @skipUnless(connection.vendor == "sqlite", "SQLite query plans")
    def test_the_filtered_lists_walk_no_live_file_of_the_instance(self):
        self.give(self.report, self.alice, target_user=self.carol)
        self.link(self.report, self.alice)

        self.assertEqual(instance_walks(lambda: self.lists(f"{PAGE}?q=report")), [])

    def test_an_unreadable_length_opens_on_a_page(self):
        self.link(self.report, self.alice)
        for value in ("x", "-1", "0", "", "9" * 30):
            with self.subTest(value):
                _shares, links = self.lists(f"{PAGE}?links={value}")
                self.assertEqual(len(links["rows"]), 1)

    def test_the_queries_do_not_grow_with_the_rows(self):
        def hand_out(number):
            folder = tree.create_folder(self.alice, f"Folder {number}")
            file_obj = self.file(self.alice, f"file {number}.txt", parent=folder)
            self.give(file_obj, self.alice, target_user=self.carol)
            self.give(file_obj, self.alice, target_group=self.team)
            self.give(
                file_obj,
                self.alice,
                target_project=create_project(self.alice, name=f"P{number}"),
            )
            self.link(file_obj, self.alice)
            self.link(folder, self.alice)

        def count():
            with CaptureQueriesContext(connection) as captured:
                self.lists()
            return len(captured)

        hand_out(0)
        count()
        few = count()
        for number in range(1, 6):
            hand_out(number)

        self.assertEqual(count(), few)

    def test_a_share_revoked_there_is_gone_everywhere(self):
        share = self.give(self.report, self.alice, target_user=self.carol)
        carol = self.client_class()
        carol.force_login(self.carol)
        received = "/files?shared=1"
        properties = reverse("files_ui:properties", args=[self.report.uuid])
        self.assertContains(carol.get(received), "report.txt")
        self.assertContains(self.client.get(properties), "carol")

        response = self.client.delete(f"{SHARES}/{share.uuid}")

        self.assertEqual(response.status_code, 204)
        self.assertNotContains(self.client.get(PAGE), share.uuid)
        self.assertNotContains(self.client.get(properties), "carol")
        self.assertNotContains(carol.get(received), "report.txt")
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.carol, title__contains="revoked your access"
            ).exists()
        )

    def test_a_link_revoked_there_is_gone_everywhere(self):
        link = self.link(self.report, self.alice)
        public = f"/api/v1/files/shared/{link.token}"
        self.assertEqual(self.client.get(public).status_code, 200)

        response = self.client.delete(f"{LINKS}/{link.uuid}")

        self.assertEqual(response.status_code, 204)
        self.assertNotContains(self.client.get(PAGE), link.uuid)
        self.assertEqual(self.client.get(public).status_code, 404)

    @override_settings(
        FILES_MALWARE_SCAN_ENABLED=True, FILES_MALWARE_ON_DETECTION="block"
    )
    def test_a_quarantined_file_is_marked_and_does_not_open(self):
        self.give(self.report, self.alice, target_user=self.carol)
        opens = reverse("files_ui:view_file", args=[self.report.uuid])
        self.assertContains(self.client.get(PAGE), opens)

        FileScan.objects.create(
            file=self.report,
            status=FileScan.Status.INFECTED,
            scanned_at=timezone.now(),
        )

        response = self.client.get(PAGE)
        self.assertContains(response, "report.txt")
        self.assertContains(response, "Quarantined: the malware scanner")
        self.assertNotContains(response, opens)

    def test_the_page_needs_a_user(self):
        self.client.logout()
        self.assertEqual(self.client.get(PAGE).status_code, 302)
