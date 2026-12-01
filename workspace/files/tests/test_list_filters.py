"""The filters of ``GET /api/v1/files``, each alone and a few together.

One tree serves every test: alice's personal files, a group she shares with
bob, a file of bob's shared with her, and nodes she must never see.
"""

import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.files.models import File, FileFavorite, FileShare, FileTag, Tag

User = get_user_model()

FOLDER = File.NodeType.FOLDER
FILE = File.NodeType.FILE

MINE = {"Docs", "Sub", "report.pdf", "deep.md", "notes.md", "photo.png"}
TEAM = {"Team", "plan.md"}
SHARED = {"shared.txt"}
EVERYTHING = MINE | TEAM | SHARED


class ListFilterFixture(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="alice", password="pw")
        cls.bob = User.objects.create_user(username="bob", password="pw")
        cls.carol = User.objects.create_user(username="carol", password="pw")
        cls.team = Group.objects.create(name="Team")
        cls.elsewhere = Group.objects.create(name="Elsewhere")
        cls.alice.groups.add(cls.team)
        cls.bob.groups.add(cls.team)
        cls.carol.groups.add(cls.elsewhere)

        def node(owner, name, node_type=FILE, **fields):
            return File.objects.create(
                owner=owner, name=name, node_type=node_type, **fields
            )

        cls.docs = node(cls.alice, "Docs", FOLDER)
        cls.sub = node(cls.alice, "Sub", FOLDER, parent=cls.docs)
        cls.report = node(cls.alice, "report.pdf", parent=cls.docs, type="pdf", size=30)
        cls.deep = node(cls.alice, "deep.md", parent=cls.sub, type="markdown", size=10)
        cls.notes = node(cls.alice, "notes.md", type="markdown", size=20)
        cls.photo = node(cls.alice, "photo.png", type="png", size=40)

        cls.team_root = node(cls.bob, "Team", FOLDER, group=cls.team)
        cls.plan = node(
            cls.bob,
            "plan.md",
            parent=cls.team_root,
            group=cls.team,
            type="markdown",
            size=5,
        )

        cls.private = node(cls.bob, "Private", FOLDER)
        cls.shared = node(cls.bob, "shared.txt", parent=cls.private, type="text")
        node(cls.bob, "hidden.txt", parent=cls.private, type="text")
        FileShare.objects.create(
            file=cls.shared,
            shared_by=cls.bob,
            shared_with=cls.alice,
            permission=FileShare.Permission.READ_ONLY,
        )
        cls.elsewhere_root = node(cls.carol, "Elsewhere", FOLDER, group=cls.elsewhere)

    def setUp(self):
        self.client.force_authenticate(self.alice)

    def rows(self, **params):
        response = self.client.get("/api/v1/files", params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def names(self, **params):
        return [row["name"] for row in self.rows(**params)]

    def assertListed(self, expected, **params):
        names = self.names(**params)
        self.assertEqual(len(names), len(set(names)), f"a row came back twice: {names}")
        self.assertEqual(set(names), set(expected))

    def assertRefused(self, parameter, value, **others):
        response = self.client.get("/api/v1/files", {parameter: value, **others})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(list(response.json()), [parameter])


class ScopeFilterTests(ListFilterFixture):
    def test_without_a_filter_everything_the_caller_can_open_is_listed(self):
        self.assertListed(EVERYTHING)

    def test_each_scope_keeps_its_own_rows(self):
        for scope, expected in (
            ("mine", MINE),
            ("groups", TEAM),
            ("shared", SHARED),
            ("all", EVERYTHING),
        ):
            with self.subTest(scope=scope):
                self.assertListed(expected, scope=scope)

    def test_an_unknown_scope_is_refused(self):
        self.assertRefused("scope", "theirs")

    def test_the_default_order_is_by_kind_then_by_name_ignoring_case(self):
        self.assertEqual(
            self.names(scope="mine"),
            ["deep.md", "notes.md", "photo.png", "report.pdf", "Docs", "Sub"],
        )


class ParentFilterTests(ListFilterFixture):
    def test_a_folder_lists_what_sits_right_in_it(self):
        self.assertListed({"Sub", "report.pdf"}, parent=str(self.docs.uuid))

    def test_none_lists_the_roots_as_the_caller_sees_them(self):
        self.assertListed(
            {"Docs", "Team", "notes.md", "photo.png", "shared.txt"}, parent="none"
        )

    def test_the_roots_narrow_with_a_scope(self):
        self.assertListed(
            {"Docs", "notes.md", "photo.png"}, parent="none", scope="mine"
        )
        self.assertListed({"Team"}, parent="none", scope="groups")
        self.assertListed({"shared.txt"}, parent="none", scope="shared")

    def test_several_parents_are_one_filter(self):
        expected = {"Sub", "report.pdf", "deep.md"}
        both = f"{self.docs.uuid},{self.sub.uuid}"
        self.assertListed(expected, parent=both)
        self.assertListed(expected, parent=[str(self.docs.uuid), str(self.sub.uuid)])
        self.assertListed(
            {
                "Sub",
                "report.pdf",
                "Docs",
                "Team",
                "notes.md",
                "photo.png",
                "shared.txt",
            },
            parent=f"{self.docs.uuid},none",
        )

    def test_a_node_reached_through_a_share_reads_as_a_root(self):
        (row,) = self.rows(scope="shared")

        self.assertIsNone(row["parent"])
        self.assertEqual(row["path"], "shared.txt")
        self.assertEqual(row["permission"], "view")

    def test_a_shared_node_is_never_listed_under_its_owners_folder(self):
        # Its folder is bob's: naming it must not confirm what it holds.
        self.assertListed(set(), parent=str(self.private.uuid))
        self.assertEqual(
            self.rows(parent=str(self.private.uuid)),
            self.rows(parent=str(uuid.uuid4())),
        )

    def test_the_owner_lists_the_same_node_under_its_folder(self):
        self.client.force_authenticate(self.bob)

        self.assertListed({"shared.txt", "hidden.txt"}, parent=str(self.private.uuid))


class SubtreeFilterTests(ListFilterFixture):
    def test_ancestor_lists_everything_below_at_any_depth(self):
        self.assertListed(
            {"Sub", "report.pdf", "deep.md"}, ancestor=str(self.docs.uuid)
        )
        self.assertListed({"deep.md"}, ancestor=str(self.sub.uuid))

    def test_an_ancestor_out_of_reach_lists_nothing_of_what_it_holds(self):
        # shared.txt sits below bob's Private, which alice cannot name.
        self.assertListed(set(), ancestor=str(self.private.uuid))
        self.assertListed(set(), ancestor=str(uuid.uuid4()))

    def test_exclude_ancestor_leaves_out_the_folder_and_what_it_holds(self):
        self.assertListed(
            {"notes.md", "photo.png"},
            exclude_ancestor=str(self.docs.uuid),
            scope="mine",
        )

    def test_exclude_ancestor_out_of_reach_excludes_nothing(self):
        self.assertListed(EVERYTHING, exclude_ancestor=str(self.private.uuid))

    def test_a_malformed_ancestor_is_refused(self):
        self.assertRefused("ancestor", "not-a-uuid")


class GroupFilterTests(ListFilterFixture):
    def test_a_group_lists_its_folder(self):
        self.assertListed(TEAM, group=self.team.pk)

    def test_none_lists_what_belongs_to_no_group(self):
        self.assertListed(MINE | SHARED, group="none")

    def test_a_group_and_none_together(self):
        self.assertListed(EVERYTHING, group=f"{self.team.pk},none")

    def test_a_group_the_caller_is_not_in_matches_nothing(self):
        self.assertListed(set(), group=self.elsewhere.pk)
        self.assertListed(set(), group=999999)

    def test_group_name_matches_the_whole_name_ignoring_case(self):
        self.assertListed(TEAM, group_name="team")
        self.assertListed(set(), group_name="Tea")
        self.assertListed(set(), group_name="Elsewhere")


class OwnerFilterTests(ListFilterFixture):
    def test_an_owner_by_id(self):
        self.assertListed(TEAM | SHARED, owner=self.bob.pk)

    def test_me_is_the_caller(self):
        self.assertListed(MINE, owner="me")

    def test_several_owners(self):
        self.assertListed(EVERYTHING, owner=f"me,{self.bob.pk}")

    def test_an_owner_by_username(self):
        self.assertListed(TEAM | SHARED, owner_username="BOB")
        self.assertListed(set(), owner_username="nobody")

    def test_an_owner_whose_files_are_out_of_reach_matches_nothing(self):
        self.assertListed(set(), owner=self.carol.pk)
        self.assertListed(set(), owner_username="carol")

    def test_an_owner_that_is_not_an_id_is_refused(self):
        self.assertRefused("owner", "bob")


class KindFilterTests(ListFilterFixture):
    def test_node_type(self):
        self.assertListed({"Docs", "Sub", "Team"}, node_type="folder")
        self.assertListed(EVERYTHING, node_type="file,folder")

    def test_an_unknown_node_type_is_refused(self):
        self.assertRefused("node_type", "directory")

    def test_type_takes_several_values(self):
        markdown = {"deep.md", "notes.md", "plan.md"}
        self.assertListed(markdown, type="markdown")
        self.assertListed(markdown | {"report.pdf"}, type="markdown,pdf")
        self.assertListed(markdown | {"report.pdf"}, type=["markdown", "pdf"])
        self.assertListed(set(), type="spreadsheet")

    def test_name_is_the_exact_name_wherever_it_sits(self):
        self.assertListed({"deep.md"}, name="deep.md")
        self.assertListed(set(), name="deep")


class TagFilterTests(ListFilterFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.work = Tag.objects.create(owner=cls.alice, name="Work")
        cls.idea = Tag.objects.create(owner=cls.alice, name="Idea")
        cls.bobs_work = Tag.objects.create(owner=cls.bob, name="Work")
        for file_obj, tag in (
            (cls.report, cls.work),
            (cls.notes, cls.work),
            (cls.notes, cls.idea),
            (cls.deep, cls.idea),
            (cls.plan, cls.bobs_work),
        ):
            FileTag.objects.create(file=file_obj, tag=tag)

    def test_a_tag_lists_the_files_carrying_it(self):
        self.assertListed({"report.pdf", "notes.md"}, tag=str(self.work.uuid))

    def test_several_tags_list_a_file_carrying_two_of_them_once(self):
        expected = {"report.pdf", "notes.md", "deep.md"}
        self.assertListed(expected, tag=f"{self.work.uuid},{self.idea.uuid}")
        self.assertListed(expected, tag=[str(self.work.uuid), str(self.idea.uuid)])

    def test_someone_elses_tag_matches_nothing(self):
        self.assertListed(set(), tag=str(self.bobs_work.uuid))
        self.assertListed(set(), tag=str(uuid.uuid4()))

    def test_tag_name_matches_the_callers_own_tag_by_its_whole_name(self):
        # plan.md carries bob's "Work": a tag of the same name, not alice's.
        self.assertListed({"report.pdf", "notes.md"}, tag_name="work")
        self.assertListed(set(), tag_name="wor")
        self.assertListed({"report.pdf", "notes.md", "deep.md"}, tag_name="work,idea")

    def test_the_rows_show_the_callers_tags_alone(self):
        self.client.force_authenticate(self.bob)

        (plan,) = [row for row in self.rows(scope="groups") if row["name"] == "plan.md"]

        self.assertEqual([tag["name"] for tag in plan["tags"]], ["Work"])
        self.assertEqual(plan["tags"][0]["uuid"], str(self.bobs_work.uuid))


class FavoriteFilterTests(ListFilterFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for node in (cls.notes, cls.docs, cls.shared):
            FileFavorite.objects.create(owner=cls.alice, file=node)
        FileFavorite.objects.create(owner=cls.bob, file=cls.plan)

    def test_true_keeps_the_callers_favorites(self):
        self.assertListed({"notes.md", "Docs", "shared.txt"}, favorite="true")

    def test_false_keeps_the_others(self):
        self.assertListed(
            EVERYTHING - {"notes.md", "Docs", "shared.txt"}, favorite="false"
        )

    def test_any_other_value_is_refused(self):
        self.assertRefused("favorite", "maybe")


class OrderingTests(ListFilterFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        start = timezone.now() - timedelta(days=1)
        # Created in one order, updated in the other.
        for position, node in enumerate((cls.photo, cls.notes, cls.report, cls.deep)):
            File.objects.filter(pk=node.pk).update(
                created_at=start + timedelta(hours=position),
                updated_at=start - timedelta(hours=position),
            )

    def files(self, ordering):
        return self.names(ordering=ordering, scope="mine", node_type="file")

    def test_each_field_sorts_both_ways(self):
        by_creation = ["photo.png", "notes.md", "report.pdf", "deep.md"]
        by_size = ["deep.md", "notes.md", "report.pdf", "photo.png"]
        by_name = ["deep.md", "notes.md", "photo.png", "report.pdf"]
        for field, ascending in (
            ("created_at", by_creation),
            ("updated_at", by_creation[::-1]),
            ("size", by_size),
            ("name", by_name),
        ):
            with self.subTest(field=field):
                self.assertEqual(self.files(field), ascending)
                self.assertEqual(self.files(f"-{field}"), ascending[::-1])

    def test_rows_without_a_value_sort_last_either_way(self):
        # A folder has no size.
        for ordering in ("size", "-size"):
            with self.subTest(ordering=ordering):
                names = self.names(ordering=ordering, scope="mine")
                self.assertEqual(set(names[-2:]), {"Docs", "Sub"})

    def test_an_unknown_field_is_refused(self):
        self.assertRefused("ordering", "path")
        self.assertRefused("ordering", "deleted_at")

    def test_only_one_field_is_taken(self):
        self.assertRefused("ordering", "name,size")


class CombinedFilterTests(ListFilterFixture):
    def test_distinct_filters_narrow_each_other(self):
        self.assertListed(
            {"deep.md"},
            scope="mine",
            node_type="file",
            type="markdown",
            ancestor=str(self.docs.uuid),
        )
        self.assertListed(
            {"notes.md"},
            owner="me",
            group="none",
            type="markdown",
            exclude_ancestor=str(self.docs.uuid),
        )
        self.assertListed(
            {"plan.md"}, owner_username="bob", group_name="team", type="markdown"
        )

    def test_a_filter_that_matches_nothing_empties_the_rest(self):
        self.assertListed(set(), scope="shared", group=self.team.pk)

    def test_an_unknown_parameter_is_ignored(self):
        self.assertListed(EVERYTHING, colour="blue")

    def test_a_malformed_value_is_refused_naming_its_parameter(self):
        for parameter, value in (
            ("parent", "abc"),
            ("exclude_ancestor", "abc"),
            ("tag", "abc"),
            ("group", "team"),
            ("limit", "lots"),
        ):
            with self.subTest(parameter=parameter):
                self.assertRefused(parameter, value)


class TrashFilterTests(ListFilterFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        now = timezone.now()
        File.objects.filter(pk=cls.notes.pk).update(deleted_at=now - timedelta(hours=2))
        File.objects.filter(pk__in=[cls.plan.pk, cls.shared.pk]).update(deleted_at=now)

    def trashed(self, **params):
        response = self.client.get("/api/v1/files/trash", params)
        self.assertEqual(response.status_code, 200, response.content)
        return [row["name"] for row in response.json()]

    def test_the_trash_lists_what_the_caller_may_restore(self):
        # Not shared.txt: a share gives no say over the owner's trash.
        self.assertEqual(set(self.trashed()), {"notes.md", "plan.md"})

    def test_the_live_list_leaves_the_trash_out(self):
        self.assertListed(EVERYTHING - {"notes.md", "plan.md", "shared.txt"})

    def test_the_trash_takes_the_filters_of_a_list(self):
        self.assertEqual(self.trashed(owner="me"), ["notes.md"])
        self.assertEqual(self.trashed(group=self.team.pk), ["plan.md"])
        self.assertEqual(self.trashed(group_name="team"), ["plan.md"])
        self.assertEqual(self.trashed(parent="none"), ["notes.md"])
        self.assertEqual(self.trashed(parent=str(self.team_root.uuid)), ["plan.md"])
        self.assertEqual(self.trashed(node_type="folder"), [])

    def test_the_trash_sorts_by_the_day_a_node_was_trashed(self):
        self.assertEqual(self.trashed(ordering="deleted_at"), ["notes.md", "plan.md"])
        self.assertEqual(self.trashed(ordering="-deleted_at"), ["plan.md", "notes.md"])

    def test_the_trash_is_paged(self):
        response = self.client.get(
            "/api/v1/files/trash", {"limit": 1, "count": "true", "ordering": "name"}
        )

        self.assertEqual([row["name"] for row in response.json()], ["notes.md"])
        self.assertEqual(response["X-Has-More"], "true")
        self.assertEqual(response["X-Total-Count"], "2")
