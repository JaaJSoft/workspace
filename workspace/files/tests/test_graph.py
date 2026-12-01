from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APIRequestFactory, APITestCase

from workspace.files.models import File, FileFavorite, FileLink, FileTag, Tag
from workspace.files.serializers import FileSerializer
from workspace.files.services.graph import build_file_graph

User = get_user_model()


def _note(owner, name, *, parent=None, group=None, type="markdown", deleted=False):
    f = File.objects.create(
        owner=owner,
        name=name,
        node_type=File.NodeType.FILE,
        parent=parent,
        group=group,
        type=type,
    )
    if deleted:
        f.deleted_at = f.created_at
        f.save(update_fields=["deleted_at"])
    return f


class BuildFileGraphTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="g", password="p")
        cls.other = User.objects.create_user(username="o", password="p")
        # Own notes: a -> b ; c is an orphan ; t is a non-markdown file
        cls.a = _note(cls.user, "a.md")
        cls.b = _note(cls.user, "b.md")
        cls.c = _note(cls.user, "c.md")
        cls.t = _note(cls.user, "n.txt", type="text")
        FileLink.objects.create(source=cls.a, target=cls.b)
        # A link to a note owned by someone else (out of "mine" scope)
        cls.x = _note(cls.other, "x.md")
        FileLink.objects.create(source=cls.a, target=cls.x)
        FileFavorite.objects.create(owner=cls.user, file=cls.b)

    def test_mine_scope_nodes_and_edges(self):
        g = build_file_graph(self.user, scope="mine", file_type="markdown")
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid), str(self.b.uuid), str(self.c.uuid)})
        # Orphan c is included; non-markdown n.txt excluded.
        self.assertEqual(g["edges"], [{"source": self.a.uuid, "target": self.b.uuid}])
        # The a->x edge is dropped: x is out of scope.

    def test_favorite_and_parent_flags(self):
        g = build_file_graph(self.user, scope="mine", file_type="markdown")
        by_id = {str(n.uuid): n for n in g["nodes"]}
        self.assertTrue(by_id[str(self.b.uuid)].is_favorite)
        self.assertFalse(by_id[str(self.a.uuid)].is_favorite)
        self.assertIsNone(by_id[str(self.a.uuid)].parent_id)

    def test_type_filter_optional(self):
        g = build_file_graph(self.user, scope="mine", file_type=None)
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertIn(str(self.t.uuid), ids)  # no type filter -> txt included

    def test_all_scope_includes_shared(self):
        # Share other's note x with user -> appears in "all", and the a->x edge resolves.
        from workspace.files.models import FileShare

        FileShare.objects.create(
            file=self.x,
            shared_by=self.other,
            shared_with=self.user,
            permission=FileShare.Permission.READ_ONLY,
        )
        g = build_file_graph(self.user, scope="all", file_type="markdown")
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertIn(str(self.x.uuid), ids)
        self.assertIn({"source": self.a.uuid, "target": self.x.uuid}, g["edges"])

    def test_all_scope_no_duplicate_nodes_when_owned_and_shared(self):
        # accessible_files_q ORs owner with a join to shares; an owned file with
        # multiple share rows would fan out to duplicate nodes without distinct().
        from workspace.files.models import FileShare

        u2 = User.objects.create_user(username="u2", password="p")
        u3 = User.objects.create_user(username="u3", password="p")
        FileShare.objects.create(
            file=self.a,
            shared_by=self.user,
            shared_with=u2,
            permission=FileShare.Permission.READ_ONLY,
        )
        FileShare.objects.create(
            file=self.a,
            shared_by=self.user,
            shared_with=u3,
            permission=FileShare.Permission.READ_ONLY,
        )
        g = build_file_graph(self.user, scope="all", file_type="markdown")
        ids = [str(n.uuid) for n in g["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids.count(str(self.a.uuid)), 1)

    def test_deleted_excluded(self):
        d = _note(self.user, "d.md", deleted=True)
        FileLink.objects.create(source=self.a, target=d)
        g = build_file_graph(self.user, scope="mine", file_type="markdown")
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertNotIn(str(d.uuid), ids)
        # No edge to the deleted node.
        self.assertNotIn({"source": self.a.uuid, "target": d.uuid}, g["edges"])

    def test_deleted_excluded_in_all_scope(self):
        # Covers the visibility branches of scope="all": a trashed owned note
        # and a trashed note shared with the user must both stay out.
        from workspace.files.models import FileShare

        d_owned = _note(self.user, "d-owned.md", deleted=True)
        d_shared = _note(self.other, "d-shared.md", deleted=True)
        FileShare.objects.create(
            file=d_shared,
            shared_by=self.other,
            shared_with=self.user,
            permission="ro",
        )
        g = build_file_graph(self.user, scope="all", file_type="markdown")
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertNotIn(str(d_owned.uuid), ids)
        self.assertNotIn(str(d_shared.uuid), ids)

    def test_under_scopes_to_folder_subtree(self):
        # "My notes" = the Notes folder subtree, not every owned note.
        folder = File.objects.create(
            owner=self.user, name="NotesRoot", node_type=File.NodeType.FOLDER
        )
        sub = File.objects.create(
            owner=self.user, name="Sub", node_type=File.NodeType.FOLDER, parent=folder
        )
        inside = _note(self.user, "inside.md", parent=folder)
        nested = _note(self.user, "nested.md", parent=sub)
        g = build_file_graph(
            self.user, scope="mine", file_type="markdown", under=folder.uuid
        )
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(inside.uuid), str(nested.uuid)})
        self.assertNotIn(str(self.a.uuid), ids)  # root-level note, outside the folder

    def test_under_unresolvable_returns_empty(self):
        import uuid as uuidlib

        g = build_file_graph(
            self.user, scope="mine", file_type="markdown", under=uuidlib.uuid4()
        )
        self.assertEqual(g["nodes"], [])

    def test_search_filters_nodes_by_name(self):
        # search keeps only name-matching nodes; edges drop to the surviving set.
        g = build_file_graph(self.user, scope="mine", file_type="markdown", search="b")
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.b.uuid)})  # only b.md matches "b"
        self.assertEqual(g["edges"], [])  # a->b dropped: a filtered out

    def test_search_ignores_accents_and_case(self):
        resume = _note(self.user, "Résumé.md")
        for search in ("resume", "RÉSUMÉ"):
            g = build_file_graph(
                self.user, scope="mine", file_type="markdown", search=search
            )
            self.assertEqual({str(n.uuid) for n in g["nodes"]}, {str(resume.uuid)})

    def test_favorites_true_keeps_only_favorites(self):
        g = build_file_graph(
            self.user, scope="mine", file_type="markdown", favorites=True
        )
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.b.uuid)})  # only b is favorited

    def test_favorites_false_excludes_favorites(self):
        g = build_file_graph(
            self.user, scope="mine", file_type="markdown", favorites=False
        )
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid), str(self.c.uuid)})  # b dropped

    def test_exclude_descendants_of_drops_subtree(self):
        folder = File.objects.create(
            owner=self.user, name="Excl", node_type=File.NodeType.FOLDER
        )
        inside = _note(self.user, "inside.md", parent=folder)
        g = build_file_graph(
            self.user,
            scope="mine",
            file_type="markdown",
            exclude_descendants_of=folder.uuid,
        )
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertNotIn(str(inside.uuid), ids)  # subtree dropped
        self.assertIn(str(self.a.uuid), ids)  # root-level note kept

    def test_tags_filter_keeps_only_tagged_nodes(self):
        # A single-tag filter keeps only nodes carrying that tag; edges drop to
        # the surviving set (a->b is gone because a is filtered out).
        tag = Tag.objects.create(owner=self.user, name="work")
        FileTag.objects.create(file=self.b, tag=tag)
        g = build_file_graph(
            self.user, scope="mine", file_type="markdown", tags=[tag.uuid]
        )
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.b.uuid)})
        self.assertEqual(g["edges"], [])

    def test_tags_filter_is_or_across_tags(self):
        # Multiple tags use OR semantics: a node matches if it carries any of them.
        t1 = Tag.objects.create(owner=self.user, name="t1")
        t2 = Tag.objects.create(owner=self.user, name="t2")
        FileTag.objects.create(file=self.a, tag=t1)
        FileTag.objects.create(file=self.c, tag=t2)
        g = build_file_graph(
            self.user, scope="mine", file_type="markdown", tags=[t1.uuid, t2.uuid]
        )
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid), str(self.c.uuid)})

    def test_tags_filter_no_duplicate_when_node_has_several_selected_tags(self):
        # A node carrying several of the selected tags fans out one row per tag;
        # distinct() must collapse it back to a single node.
        t1 = Tag.objects.create(owner=self.user, name="t1")
        t2 = Tag.objects.create(owner=self.user, name="t2")
        FileTag.objects.create(file=self.a, tag=t1)
        FileTag.objects.create(file=self.a, tag=t2)
        g = build_file_graph(
            self.user, scope="mine", file_type="markdown", tags=[t1.uuid, t2.uuid]
        )
        ids = [str(n.uuid) for n in g["nodes"]]
        self.assertEqual(ids.count(str(self.a.uuid)), 1)

    def test_tags_none_applies_no_filter(self):
        tag = Tag.objects.create(owner=self.user, name="work")
        FileTag.objects.create(file=self.b, tag=tag)
        g = build_file_graph(self.user, scope="mine", file_type="markdown", tags=None)
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid), str(self.b.uuid), str(self.c.uuid)})

    def test_nodes_are_rows_the_file_serializer_reads(self):
        # A node is the file every other answer of the API shows, not a
        # hand-rolled subset: the serializer refuses a row missing an annotation.
        g = build_file_graph(self.user, scope="mine", file_type="markdown")
        request = APIRequestFactory().get("/api/v1/files/graph")
        request.user = self.user
        nodes = FileSerializer(g["nodes"], many=True, context={"request": request}).data
        node = next(n for n in nodes if n["uuid"] == str(self.a.uuid))
        self.assertNotIn("id", node)
        self.assertEqual(node["owner"]["username"], "g")
        self.assertEqual(node["permission"], "manage")


class GraphAttachmentsTests(TestCase):
    """The files a note embeds appear next to it in the notes graph."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="ga", password="p")
        cls.other = User.objects.create_user(username="go", password="p")
        cls.notes = File.objects.create(
            owner=cls.user, name="Notes", node_type=File.NodeType.FOLDER
        )
        cls.note = _note(cls.user, "a.md", parent=cls.notes)
        cls.lonely = _note(cls.user, "b.md", parent=cls.notes)
        # Embedded files live outside the Notes folder.
        cls.photo = _note(cls.user, "photo.png", type="png")
        cls.pdf = _note(cls.user, "report.pdf", type="pdf")
        cls.unrelated = _note(cls.user, "other.png", type="png")
        cls.foreign = _note(cls.other, "secret.png", type="png")
        cls.trashed = _note(cls.user, "gone.png", type="png", deleted=True)
        # A note outside the Notes folder stays out, even when linked.
        cls.outside = _note(cls.user, "outside.md")
        for target in (cls.photo, cls.pdf, cls.foreign, cls.trashed, cls.outside):
            FileLink.objects.create(source=cls.note, target=target)
        FileLink.objects.create(source=cls.lonely, target=cls.pdf)

    def _graph(self, **kwargs):
        return build_file_graph(
            self.user,
            scope="mine",
            file_type="markdown",
            under=self.notes.uuid,
            **kwargs,
        )

    def test_off_by_default(self):
        ids = {str(n.uuid) for n in self._graph()["nodes"]}
        self.assertEqual(ids, {str(self.note.uuid), str(self.lonely.uuid)})

    def test_adds_the_files_the_notes_embed_that_the_user_can_open(self):
        g = self._graph(attachments=True)
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(
            ids,
            {
                str(self.note.uuid),
                str(self.lonely.uuid),
                str(self.photo.uuid),
                str(self.pdf.uuid),
            },
        )
        # Embedded by two notes, listed once.
        self.assertEqual(len(g["nodes"]), len(ids))
        edges = {(e["source"], e["target"]) for e in g["edges"]}
        self.assertEqual(
            edges,
            {
                (self.note.uuid, self.photo.uuid),
                (self.note.uuid, self.pdf.uuid),
                (self.lonely.uuid, self.pdf.uuid),
            },
        )

    def test_attachment_nodes_carry_their_type(self):
        g = self._graph(attachments=True)
        by_id = {str(n.uuid): n for n in g["nodes"]}
        self.assertEqual(by_id[str(self.photo.uuid)].type, "png")

    def test_only_attachments_of_the_nodes_left_by_the_filters(self):
        g = self._graph(attachments=True, search="b")
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.lonely.uuid), str(self.pdf.uuid)})

    def test_needs_a_type_filter(self):
        # Without a type every file is already a node, subject to the filters.
        g = build_file_graph(
            self.user, scope="mine", under=self.notes.uuid, attachments=True
        )
        ids = {str(n.uuid) for n in g["nodes"]}
        self.assertEqual(ids, {str(self.note.uuid), str(self.lonely.uuid)})


class GraphEdgeQueryTests(TestCase):
    """The edge query names the node set as a subquery: as a list of uuids it
    would bind two parameters per node, past SQLite's limit on a large
    library."""

    def test_edge_query_does_not_grow_with_the_nodes(self):
        user = User.objects.create_user(username="ge-params", password="p")
        _note(user, "a.md")
        with CaptureQueriesContext(connection) as small:
            build_file_graph(user, scope="mine", file_type="markdown", attachments=True)
        for i in range(20):
            _note(user, f"n{i}.md")
        with CaptureQueriesContext(connection) as large:
            build_file_graph(user, scope="mine", file_type="markdown", attachments=True)

        def edge_sql(captured):
            return [
                q["sql"]
                for q in captured.captured_queries
                if q["sql"].startswith('SELECT "files_filelink"."source_id"')
            ][-1]

        self.assertEqual(len(edge_sql(small)), len(edge_sql(large)))


class FileGraphEndpointTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="ge", password="p")
        self.client.force_authenticate(user=self.user)
        self.a = _note(self.user, "a.md")
        self.b = _note(self.user, "b.md")
        FileLink.objects.create(source=self.a, target=self.b)

    def test_graph_returns_nodes_and_edges(self):
        resp = self.client.get("/api/v1/files/graph?scope=mine&type=markdown")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = {n["uuid"] for n in resp.data["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid), str(self.b.uuid)})
        self.assertEqual(
            resp.json()["edges"],
            [{"source": str(self.a.uuid), "target": str(self.b.uuid)}],
        )

    def test_nodes_are_files_as_the_api_shows_them(self):
        node = self.client.get("/api/v1/files/graph?type=markdown").json()["nodes"][0]
        listed = self.client.get(f"/api/v1/files/{node['uuid']}").json()
        self.assertEqual(node, listed)

    def test_default_scope_is_mine(self):
        resp = self.client.get("/api/v1/files/graph?type=markdown")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_invalid_scope_400(self):
        resp = self.client.get("/api/v1/files/graph?scope=bogus")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_requires_auth(self):
        self.client.force_authenticate(user=None)
        resp = self.client.get("/api/v1/files/graph")
        self.assertIn(resp.status_code, (401, 403))

    def test_ancestor_param_scopes_subtree(self):
        folder = File.objects.create(
            owner=self.user, name="F", node_type=File.NodeType.FOLDER
        )
        inside = _note(self.user, "inside.md", parent=folder)
        resp = self.client.get(
            f"/api/v1/files/graph?type=markdown&ancestor={folder.uuid}"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = {n["uuid"] for n in resp.data["nodes"]}
        self.assertEqual(ids, {str(inside.uuid)})

    def test_invalid_ancestor_400(self):
        resp = self.client.get("/api/v1/files/graph?ancestor=bogus")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("ancestor", resp.json())

    def test_q_param_filters(self):
        resp = self.client.get("/api/v1/files/graph?type=markdown&q=b")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = {n["uuid"] for n in resp.data["nodes"]}
        self.assertEqual(ids, {str(self.b.uuid)})

    def test_favorite_param(self):
        FileFavorite.objects.create(owner=self.user, file=self.a)
        for raw, kept in (("true", self.a), ("false", self.b)):
            with self.subTest(favorite=raw):
                resp = self.client.get(
                    f"/api/v1/files/graph?type=markdown&favorite={raw}"
                )
                self.assertEqual(resp.status_code, status.HTTP_200_OK)
                ids = {n["uuid"] for n in resp.data["nodes"]}
                self.assertEqual(ids, {str(kept.uuid)})

    def test_empty_favorite_is_unset_not_false(self):
        # `?favorite=` (empty) must mean "no filter", not "non-favorites only":
        # the favorited node must still be returned alongside the rest.
        FileFavorite.objects.create(owner=self.user, file=self.a)
        resp = self.client.get("/api/v1/files/graph?type=markdown&favorite=")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = {n["uuid"] for n in resp.data["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid), str(self.b.uuid)})

    def test_invalid_exclude_ancestor_400(self):
        resp = self.client.get("/api/v1/files/graph?exclude_ancestor=bogus")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("exclude_ancestor", resp.json())

    def test_tag_param_filters(self):
        tag = Tag.objects.create(owner=self.user, name="work")
        FileTag.objects.create(file=self.a, tag=tag)
        resp = self.client.get(f"/api/v1/files/graph?type=markdown&tag={tag.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = {n["uuid"] for n in resp.data["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid)})

    def test_tag_param_takes_several_values(self):
        t1 = Tag.objects.create(owner=self.user, name="t1")
        t2 = Tag.objects.create(owner=self.user, name="t2")
        FileTag.objects.create(file=self.a, tag=t1)
        FileTag.objects.create(file=self.b, tag=t2)
        for query in (f"tag={t1.uuid},{t2.uuid}", f"tag={t1.uuid}&tag={t2.uuid}"):
            with self.subTest(query=query):
                resp = self.client.get(f"/api/v1/files/graph?type=markdown&{query}")
                self.assertEqual(resp.status_code, status.HTTP_200_OK)
                ids = {n["uuid"] for n in resp.data["nodes"]}
                self.assertEqual(ids, {str(self.a.uuid), str(self.b.uuid)})

    def test_include_attachments_param(self):
        photo = _note(self.user, "photo.png", type="png")
        FileLink.objects.create(source=self.a, target=photo)
        url = "/api/v1/files/graph?type=markdown"
        without = {n["uuid"] for n in self.client.get(url).json()["nodes"]}
        self.assertNotIn(str(photo.uuid), without)
        for raw in ("false", "0"):
            with self.subTest(include_attachments=raw):
                nodes = self.client.get(f"{url}&include_attachments={raw}").json()[
                    "nodes"
                ]
                self.assertNotIn(str(photo.uuid), {n["uuid"] for n in nodes})
        with_attachments = self.client.get(url + "&include_attachments=true").json()
        self.assertIn(str(photo.uuid), {n["uuid"] for n in with_attachments["nodes"]})
        self.assertIn(
            {"source": str(self.a.uuid), "target": str(photo.uuid)},
            with_attachments["edges"],
        )

    def test_invalid_tag_400(self):
        resp = self.client.get("/api/v1/files/graph?tag=bogus")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("tag", resp.json())

    def test_empty_tag_is_unset(self):
        # `?tag=` (empty) means "no filter": all nodes returned.
        resp = self.client.get("/api/v1/files/graph?type=markdown&tag=")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = {n["uuid"] for n in resp.data["nodes"]}
        self.assertEqual(ids, {str(self.a.uuid), str(self.b.uuid)})
