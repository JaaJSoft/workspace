import datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.storage import default_storage
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from PIL import Image

from workspace.common.tests.parameter_limit import sqlite_expression_depth
from workspace.people.models import SOURCE_IMPORT, SOURCE_MANUAL, Person, PersonList
from workspace.people.services.avatar import avatar_path, save_avatar
from workspace.people.services.lists import add_members, create_list
from workspace.people.services.persons import create_person
from workspace.people.services.vcard import VCardError
from workspace.people.services.vcard_export import export_vcards
from workspace.people.services.vcard_import import import_vcards

User = get_user_model()
FIXTURES = Path(__file__).parent / "vcards"


def read_fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def tiny_png(width=6, height=4):
    buf = BytesIO()
    Image.new("RGB", (width, height), (20, 120, 220)).save(buf, format="PNG")
    return buf.getvalue()


def bomb_png():
    """A PNG whose declared size trips Pillow's decompression-bomb guard, a
    few KB on disk regardless (a 1-bit image compresses to nothing)."""
    buf = BytesIO()
    Image.new("1", (14000, 14000)).save(buf, format="PNG")
    return buf.getvalue()


def card(*lines):
    return "BEGIN:VCARD\nVERSION:4.0\n" + "\n".join(lines) + "\nEND:VCARD\n"


def person_cards(prefix, count, *lines):
    return "".join(
        card(
            f"UID:{prefix}-{i}",
            f"FN:{prefix} {i}",
            f"EMAIL:{prefix}{i}@example.com",
            *lines,
        )
        for i in range(count)
    )


class ImportTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        self.team = Group.objects.create(name="team")

    def test_ios_file_creates_person_and_list(self):
        report = import_vcards(read_fixture("ios.vcf"), owner=self.alice)
        self.assertEqual(report.as_dict(), {"created": 1, "updated": 0, "lists": 1})
        jane = Person.objects.get(owner=self.alice)
        self.assertEqual(jane.display_name, "Dr. Jane Marie Doe PhD")
        self.assertEqual(jane.source, SOURCE_IMPORT)
        self.assertEqual(jane.import_uid, "1B7C0F3A-2E5D-4C8B-9F1E-3A2B1C0D9E8F")
        self.assertEqual(jane.birthday, datetime.date(1985, 4, 12))
        self.assertIn("X-SOCIALPROFILE", jane.extra_properties)
        friends = PersonList.objects.get(owner=self.alice, name="Friends")
        # The second member uid names nobody: the list holds the one it found.
        self.assertEqual(list(friends.members.all()), [jane])

    def test_reimport_updates_instead_of_duplicating(self):
        import_vcards(read_fixture("ios.vcf"), owner=self.alice)
        report = import_vcards(read_fixture("ios.vcf"), owner=self.alice)
        self.assertEqual(report.as_dict(), {"created": 0, "updated": 1, "lists": 1})
        self.assertEqual(Person.objects.filter(owner=self.alice).count(), 1)
        friends = PersonList.objects.get(owner=self.alice, name="Friends")
        self.assertEqual(friends.members.count(), 1)

    def test_reimport_applies_the_new_values(self):
        import_vcards(card("UID:u1", "FN:Old Name", "TITLE:Dev"), owner=self.alice)
        import_vcards(card("UID:u1", "FN:New Name"), owner=self.alice)
        person = Person.objects.get(owner=self.alice)
        self.assertEqual(person.display_name, "New Name")
        self.assertEqual(person.title, "")

    def test_match_on_email_adopts_the_uid(self):
        existing = create_person(
            owner=self.alice,
            display_name="Jane",
            emails=[{"value": "Jane@Acme.example", "type": "work"}],
        )
        report = import_vcards(read_fixture("ios.vcf"), owner=self.alice)
        self.assertEqual(report.created, 0)
        self.assertEqual(report.updated, 1)
        existing.refresh_from_db()
        self.assertEqual(existing.import_uid, "1B7C0F3A-2E5D-4C8B-9F1E-3A2B1C0D9E8F")
        self.assertEqual(existing.source, SOURCE_MANUAL)
        self.assertEqual(existing.display_name, "Dr. Jane Marie Doe PhD")

    def test_a_shared_email_matches_the_first_holder_by_its_current_name(self):
        shared = [{"value": "shared@example.com", "type": "home"}]
        alpha = create_person(
            owner=self.alice, display_name="Alpha", import_uid="a", emails=shared
        )
        bravo = create_person(owner=self.alice, display_name="Bravo", emails=shared)
        import_vcards(
            card("UID:a", "FN:Zulu", "EMAIL:shared@example.com")
            + card("UID:x", "FN:Xavier", "EMAIL:shared@example.com"),
            owner=self.alice,
        )
        alpha.refresh_from_db()
        bravo.refresh_from_db()
        self.assertEqual((alpha.display_name, alpha.import_uid), ("Zulu", "a"))
        self.assertEqual((bravo.display_name, bravo.import_uid), ("Xavier", "x"))

    def test_match_on_our_own_uuid_keeps_import_uid_empty(self):
        existing = create_person(owner=self.alice, display_name="Jane")
        report = import_vcards(
            card(f"UID:urn:uuid:{existing.uuid}", "FN:Jane Doe"), owner=self.alice
        )
        self.assertEqual(report.updated, 1)
        existing.refresh_from_db()
        self.assertEqual(existing.display_name, "Jane Doe")
        self.assertEqual(existing.import_uid, "")

    def test_unknown_urn_uuid_is_stored_as_import_uid(self):
        import_vcards(
            card("UID:urn:uuid:11111111-2222-4333-8444-555555555555", "FN:X"),
            owner=self.alice,
        )
        person = Person.objects.get(owner=self.alice)
        self.assertEqual(
            person.import_uid, "urn:uuid:11111111-2222-4333-8444-555555555555"
        )

    def test_scopes_do_not_share_matches(self):
        import_vcards(card("UID:u1", "FN:Shared"), owner=self.bob)
        report = import_vcards(card("UID:u1", "FN:Shared"), owner=self.alice)
        self.assertEqual(report.created, 1)
        self.assertEqual(Person.objects.filter(import_uid="u1").count(), 2)

    def test_group_scope(self):
        report = import_vcards(read_fixture("nextcloud.vcf"), group=self.team)
        self.assertEqual(report.as_dict(), {"created": 1, "updated": 0, "lists": 1})
        self.assertEqual(
            Person.objects.get(group=self.team).display_name, "Marie Curie"
        )
        physicists = PersonList.objects.get(group=self.team, name="Physicists")
        self.assertEqual(physicists.members.count(), 1)

    def test_one_scope_required(self):
        with self.assertRaises(ValueError):
            import_vcards(card("FN:X"))
        with self.assertRaises(ValueError):
            import_vcards(card("FN:X"), owner=self.alice, group=self.team)

    def test_long_group_name_is_cut_to_the_column(self):
        import_vcards(
            card("KIND:group", f"FN:{'g' * 300}") + card("FN:" + "p" * 300),
            owner=self.alice,
        )
        self.assertEqual(len(PersonList.objects.get(owner=self.alice).name), 255)
        self.assertEqual(len(Person.objects.get(owner=self.alice).display_name), 255)

    def test_garbage_raises_before_touching_the_database(self):
        with self.assertRaises(VCardError):
            import_vcards("nope", owner=self.alice)
        self.assertFalse(Person.objects.exists())

    def test_photo_becomes_the_avatar(self):
        import base64

        encoded = base64.b64encode(tiny_png()).decode()
        import_vcards(
            card("UID:p1", "FN:Pic", f"PHOTO:data:image/png;base64,{encoded}"),
            owner=self.alice,
        )
        person = Person.objects.get(owner=self.alice)
        self.assertTrue(person.has_avatar)
        self.assertTrue(default_storage.exists(avatar_path(person)))
        # A card without a photo leaves the avatar alone.
        import_vcards(card("UID:p1", "FN:Pic"), owner=self.alice)
        person.refresh_from_db()
        self.assertTrue(person.has_avatar)

    def test_broken_photo_is_ignored(self):
        import_vcards(
            card("UID:p1", "FN:Pic", "PHOTO;ENCODING=b:bm90IGFuIGltYWdl"),
            owner=self.alice,
        )
        person = Person.objects.get(owner=self.alice)
        self.assertFalse(person.has_avatar)

    def test_decompression_bomb_photo_is_ignored(self):
        import base64

        encoded = base64.b64encode(bomb_png()).decode()
        import_vcards(
            card("UID:p1", "FN:Pic", f"PHOTO:data:image/png;base64,{encoded}"),
            owner=self.alice,
        )
        person = Person.objects.get(owner=self.alice)
        self.assertFalse(person.has_avatar)

    def test_existing_list_gains_members_without_duplicates(self):
        friends = create_list(owner=self.alice, name="Friends")
        other = create_person(owner=self.alice, display_name="Other")
        add_members(friends, [other])
        import_vcards(read_fixture("ios.vcf"), owner=self.alice)
        import_vcards(read_fixture("ios.vcf"), owner=self.alice)
        self.assertEqual(PersonList.objects.filter(owner=self.alice).count(), 1)
        self.assertEqual(friends.members.count(), 2)

    def test_members_resolve_against_the_address_book(self):
        existing = create_person(owner=self.alice, display_name="Already here")
        import_vcards(
            card("KIND:group", "FN:Crew", f"MEMBER:urn:uuid:{existing.uuid}"),
            owner=self.alice,
        )
        crew = PersonList.objects.get(owner=self.alice, name="Crew")
        self.assertEqual(list(crew.members.all()), [existing])

    def test_members_resolve_however_their_uid_is_spelled(self):
        for stored, member in (
            ("AbC-1", "urn:uuid:AbC-1"),
            ("urn:uuid:AbC-1", "AbC-1"),
            ("AbC-1", "urn:uuid:ABC-1"),
            ("AbC-1", "abc-1"),
        ):
            with self.subTest(stored=stored, member=member):
                Person.objects.all().delete()
                PersonList.objects.all().delete()
                import_vcards(card(f"UID:{stored}", "FN:Bob"), owner=self.alice)
                import_vcards(
                    card("KIND:group", "FN:Crew", f"MEMBER:{member}"), owner=self.alice
                )
                crew = PersonList.objects.get(owner=self.alice)
                self.assertEqual([p.display_name for p in crew.members.all()], ["Bob"])

    def test_a_uid_goes_to_the_contact_that_spells_it_the_same(self):
        create_person(owner=self.alice, display_name="Lower", import_uid="abc")
        upper = create_person(owner=self.alice, display_name="Upper", import_uid="ABC")
        report = import_vcards(card("UID:ABC", "FN:Changed"), owner=self.alice)
        self.assertEqual(report.persons, [upper])

    def test_an_email_past_many_others_matches(self):
        emails = [{"value": f"address-{i}@example.com"} for i in range(200)]
        person = create_person(owner=self.alice, display_name="Bob", emails=emails)
        report = import_vcards(
            card("FN:Bob", "EMAIL:address-199@example.com"), owner=self.alice
        )
        self.assertEqual(report.persons, [person])
        self.assertEqual((report.created, report.updated), (0, 1))

    def test_report_names_the_row_each_person_card_became(self):
        text = (
            card("UID:ann", "FN:Ann")
            + card("KIND:group", "FN:Team", "MEMBER:ann")
            + card("UID:bob", "FN:Bob")
        )
        report = import_vcards(text, owner=self.alice)
        self.assertEqual([p.display_name for p in report.persons], ["Ann", "Bob"])
        self.assertEqual(report.as_dict(), {"created": 2, "updated": 0, "lists": 1})

        again = import_vcards(text, owner=self.alice)
        self.assertEqual([p.pk for p in again.persons], [p.pk for p in report.persons])

    def test_a_card_matches_what_an_earlier_card_of_the_file_left(self):
        jane = create_person(
            owner=self.alice,
            display_name="Jane",
            import_uid="jane-1",
            emails=[{"value": "shared@example.com", "type": "home"}],
        )
        report = import_vcards(
            card("UID:jane-1", "FN:Jane", "EMAIL:jane@example.com")
            + card("UID:joe-1", "FN:Joe", "EMAIL:shared@example.com")
            + card("UID:ann-1", "FN:Ann", "EMAIL:jane@example.com"),
            owner=self.alice,
        )
        # Jane's card dropped the shared email before Joe's card came, and
        # Ann's card finds Jane by the email Jane's card gave her.
        self.assertEqual(report.as_dict(), {"created": 1, "updated": 2, "lists": 0})
        joe = Person.objects.get(owner=self.alice, display_name="Joe")
        self.assertEqual([p.pk for p in report.persons], [jane.pk, joe.pk, jane.pk])
        jane.refresh_from_db()
        self.assertEqual(jane.import_uid, "jane-1")

    def test_many_emails_stay_under_the_expression_limit(self):
        for i in range(10):
            create_person(
                owner=self.alice,
                display_name=f"m {i}",
                emails=[{"value": f"m{i}@example.com", "type": "home"}],
            )
        # One OR of ten emails needs a deeper tree than this allows.
        with (
            patch("workspace.people.services.vcard_import._EMAILS_PER_QUERY", 4),
            sqlite_expression_depth(10),
        ):
            report = import_vcards(person_cards("m", 10), owner=self.alice)
        self.assertEqual(report.as_dict(), {"created": 0, "updated": 10, "lists": 0})

    def test_an_empty_member_adds_nobody(self):
        create_person(owner=self.alice, display_name="Manual")
        import_vcards(card("KIND:group", "FN:Crew", "MEMBER:"), owner=self.alice)
        crew = PersonList.objects.get(owner=self.alice, name="Crew")
        self.assertFalse(crew.members.exists())


class ImportQueryCountTests(TestCase):
    """A fixed number of queries per import, plus the writes each card makes."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        # The book's sync row exists before either measure.
        create_person(owner=self.alice, display_name="Already here")

    def queries(self, text):
        with CaptureQueriesContext(connection) as captured:
            import_vcards(text, owner=self.alice)
        return len(captured.captured_queries)

    def test_a_new_card_costs_its_insert(self):
        few = self.queries(person_cards("few", 3))
        many = self.queries(person_cards("many", 6))
        self.assertEqual(many - few, 3)

    def test_a_card_matched_by_email_costs_its_update(self):
        family = create_list(owner=self.alice, name="Family")
        for prefix, count in (("few", 3), ("many", 6)):
            persons = [
                create_person(
                    owner=self.alice,
                    display_name=f"{prefix} {i}",
                    emails=[{"value": f"{prefix}{i}@example.com", "type": "home"}],
                )
                for i in range(count)
            ]
            add_members(family, persons)
        # Each person adopts its card's UID, which its list renders.
        few = self.queries(person_cards("few", 3))
        many = self.queries(person_cards("many", 6))
        self.assertEqual(many - few, 3)
        self.assertEqual(
            Person.objects.get(owner=self.alice, display_name="many 5").import_uid,
            "many-5",
        )

    def test_a_card_with_a_photo_costs_its_insert_and_its_avatar(self):
        import base64

        photo = f"PHOTO:data:image/png;base64,{base64.b64encode(tiny_png()).decode()}"
        few = self.queries(person_cards("few", 3, photo))
        many = self.queries(person_cards("many", 6, photo))
        self.assertEqual(many - few, 6)

    def test_members_found_in_the_book_cost_nothing_each(self):
        known = [
            create_person(owner=self.alice, display_name=f"K{i}", import_uid=f"k-{i}")
            for i in range(6)
        ]

        def group(name, members):
            uids = [m.import_uid for m in members[::2]]
            urns = [f"urn:uuid:{m.uuid}" for m in members[1::2]]
            return card(
                "KIND:group", f"FN:{name}", *(f"MEMBER:{u}" for u in uids + urns)
            )

        few = self.queries(group("Few", known[:3]))
        many = self.queries(group("Many", known))
        self.assertEqual(few, many)
        self.assertEqual(
            PersonList.objects.get(owner=self.alice, name="Many").members.count(), 6
        )


class RoundTripTests(TestCase):
    """Export then import: nothing created, nothing changed."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.jane = create_person(
            owner=self.alice,
            display_name="Jane Doe",
            given_name="Jane",
            family_name="Doe",
            organization="ACME",
            title="CTO",
            birthday=datetime.date(1985, 4, 12),
            emails=[{"value": "jane@acme.example", "type": "work"}],
            phones=[{"value": "+33612345678", "type": "cell"}],
            addresses=[
                {
                    "street": "1 rue de la Paix",
                    "city": "Paris",
                    "region": "",
                    "postal_code": "75001",
                    "country": "France",
                    "type": "home",
                }
            ],
            notes="Cake; always, please.",
            extra_properties={"NICKNAME": [{"value": "JD"}]},
        )
        self.john = create_person(
            owner=self.alice, display_name="John", import_uid="google-42"
        )
        save_avatar(self.jane, BytesIO(tiny_png()), 0, 0, 4, 4)
        self.friends = create_list(owner=self.alice, name="Friends")
        add_members(self.friends, [self.jane, self.john])

    def snapshot(self):
        columns = (
            "uuid",
            "display_name",
            "given_name",
            "family_name",
            "organization",
            "title",
            "birthday",
            "emails",
            "phones",
            "addresses",
            "notes",
            "extra_properties",
            "import_uid",
            "source",
            "has_avatar",
        )
        return sorted(
            Person.objects.filter(owner=self.alice).values(*columns),
            key=lambda row: row["display_name"],
        )

    def test_export_import_is_a_no_op(self):
        before = self.snapshot()
        text = export_vcards(
            Person.objects.filter(owner=self.alice),
            PersonList.objects.filter(owner=self.alice),
        )
        self.assertIn("PHOTO:data:image/webp;base64,", text)
        report = import_vcards(text, owner=self.alice)
        self.assertEqual(report.as_dict(), {"created": 0, "updated": 2, "lists": 1})
        self.assertEqual(self.snapshot(), before)
        self.friends.refresh_from_db()
        self.assertEqual(self.friends.members.count(), 2)

    def test_export_into_another_book_creates_everything_once(self):
        text = export_vcards(
            Person.objects.filter(owner=self.alice),
            PersonList.objects.filter(owner=self.alice),
        )
        bob = User.objects.create_user(username="bob", password="x")
        import_vcards(text, owner=bob)
        report = import_vcards(text, owner=bob)
        self.assertEqual(report.as_dict(), {"created": 0, "updated": 2, "lists": 1})
        self.assertEqual(Person.objects.filter(owner=bob).count(), 2)
        self.assertEqual(
            Person.objects.get(owner=bob, display_name="John").import_uid,
            "google-42",
        )
        self.assertEqual(
            Person.objects.get(owner=bob, display_name="Jane Doe").import_uid,
            f"urn:uuid:{self.jane.uuid}",
        )
        self.assertTrue(
            Person.objects.get(owner=bob, display_name="Jane Doe").has_avatar
        )
        self.assertEqual(PersonList.objects.get(owner=bob).members.count(), 2)
