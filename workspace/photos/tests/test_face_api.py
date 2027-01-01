import uuid

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings

from workspace.files.services import trash
from workspace.people.services.persons import create_person
from workspace.photos.models import Face, FaceCluster
from workspace.photos.services import face_corrections
from workspace.photos.services.analysis import analyze_media
from workspace.photos.services.face_analysis import analyze_faces
from workspace.photos.services.face_grouping import cluster_owner
from workspace.photos.services.face_preferences import FACES_ENABLED, MODULE
from workspace.users.services.settings import set_setting

from .faces import FacesTestMixin, faces_on, opt_in
from .images import ALICE, BOB, faces_png, upload

User = get_user_model()

CLUSTERS = "/api/v1/photos/clusters"
FACES = "/api/v1/photos/faces"

CLUSTER_KEYS = {
    "uuid",
    "person",
    "is_hidden",
    "photo_count",
    "face_count",
    "cover",
    "cover_url",
    "created_at",
}
FACE_KEYS = {
    "uuid",
    "media",
    "box",
    "quality",
    "cluster",
    "person",
    "person_age_months",
    "assignment",
    "crop_url",
    "timestamp",
}


def library_photo(user, name, *faces):
    """An uploaded photo, in the library and analyzed for faces."""
    photo = upload(user, name, faces_png(*faces))
    analyze_media(photo)
    analyze_faces(photo)
    return photo


def _answer(response):
    return response.status_code, response.content


@faces_on
class FaceApiTestCase(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        opt_in(self.user)
        self.client.force_login(self.user)
        self.photos = {
            name: library_photo(self.user, name, *faces)
            for name, faces in (
                ("alice-1.png", [(ALICE, (40, 50, 100))]),
                ("alice-2.png", [(ALICE, (200, 80, 90))]),
                ("pair.png", [(ALICE, (20, 50, 100)), (BOB, (250, 50, 100))]),
                ("bob.png", [(BOB, (100, 100, 100))]),
            )
        }
        cluster_owner(self.user.pk)
        self.alice = FaceCluster.objects.get(faces__file__name="alice-1.png")
        self.bob = FaceCluster.objects.get(faces__file__name="bob.png")

    def face(self, name, cluster=None):
        faces = Face.objects.filter(file=self.photos[name])
        if cluster is not None:
            faces = faces.filter(cluster=cluster)
        return faces.get()

    def post(self, url, data=None):
        return self.client.post(url, data or {}, content_type="application/json")

    def patch(self, url, data):
        return self.client.patch(url, data, content_type="application/json")

    def someone_else(self):
        """Another user with face grouping on, who becomes the caller."""
        other = User.objects.create_user(username="bob", password="p")
        opt_in(other)
        self.client.force_login(other)
        return other


class ClusterListTests(FaceApiTestCase):
    def test_lists_the_users_clusters_largest_first(self):
        response = self.client.get(CLUSTERS)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(c["uuid"], c["photo_count"]) for c in response.json()],
            [(str(self.alice.pk), 3), (str(self.bob.pk), 2)],
        )
        self.assertEqual(response["X-Has-More"], "false")

    def test_a_cluster_carries_every_key(self):
        contact = create_person(owner=self.user, display_name="Alice")
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=contact)
        self.alice.refresh_from_db()

        named, unnamed = self.client.get(CLUSTERS).json()

        self.assertEqual(set(named), CLUSTER_KEYS)
        self.assertEqual(set(unnamed), CLUSTER_KEYS)
        self.assertEqual(named["person"], {"uuid": str(contact.pk), "name": "Alice"})
        self.assertIsNone(unnamed["person"])
        self.assertEqual(named["cover"], {"uuid": str(self.alice.cover_id)})
        self.assertEqual(named["cover_url"], f"{FACES}/{self.alice.cover_id}/crop")
        self.assertEqual((named["is_hidden"], named["face_count"]), (False, 3))
        self.assertTrue(named["created_at"].endswith("Z"))

    def test_hidden_narrows_to_one_side_and_lists_both_without_it(self):
        FaceCluster.objects.filter(pk=self.bob.pk).update(hidden=True)

        def uuids(**query):
            response = self.client.get(CLUSTERS, query)
            self.assertEqual(response.status_code, 200, response.content)
            return [c["uuid"] for c in response.json()]

        self.assertEqual(uuids(hidden="false"), [str(self.alice.pk)])
        self.assertEqual(uuids(hidden="true"), [str(self.bob.pk)])
        self.assertEqual(uuids(), [str(self.alice.pk), str(self.bob.pk)])

    def test_person_narrows_to_a_contact_or_to_the_unnamed(self):
        contact = create_person(owner=self.user, display_name="Alice")
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=contact)

        def uuids(person):
            response = self.client.get(CLUSTERS, {"person": person})
            self.assertEqual(response.status_code, 200, response.content)
            return [c["uuid"] for c in response.json()]

        self.assertEqual(uuids(str(contact.pk)), [str(self.alice.pk)])
        self.assertEqual(uuids("none"), [str(self.bob.pk)])
        self.assertEqual(
            uuids(f"none,{contact.pk}"), [str(self.alice.pk), str(self.bob.pk)]
        )
        self.assertEqual(uuids(str(uuid.uuid4())), [])

    def test_an_unreadable_filter_is_refused(self):
        for query in ({"hidden": "maybe"}, {"person": "nope"}):
            response = self.client.get(CLUSTERS, query)

            self.assertEqual(response.status_code, 400, query)
            self.assertEqual(list(response.json()), list(query))

    def test_pages_with_limit_and_offset(self):
        first = self.client.get(CLUSTERS, {"limit": 1, "count": "true"})
        last = self.client.get(CLUSTERS, {"limit": 1, "offset": 1})

        self.assertEqual([c["uuid"] for c in first.json()], [str(self.alice.pk)])
        self.assertEqual((first["X-Has-More"], first["X-Total-Count"]), ("true", "2"))
        self.assertEqual([c["uuid"] for c in last.json()], [str(self.bob.pk)])
        self.assertEqual(last["X-Has-More"], "false")

    def test_a_trashed_photo_no_longer_counts(self):
        trash.soft_delete(self.photos["bob.png"], acting_user=self.user)

        (_alice, bob) = self.client.get(CLUSTERS).json()

        self.assertEqual(bob["photo_count"], 1)

    def test_other_users_clusters_are_not_listed(self):
        self.someone_else()

        self.assertEqual(self.client.get(CLUSTERS).json(), [])
        hidden = self.client.get(f"{CLUSTERS}/{self.alice.pk}")
        absent = self.client.get(f"{CLUSTERS}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(_answer(hidden), _answer(absent))

    def test_nothing_is_listed_once_the_user_turned_faces_off(self):
        set_setting(self.user, MODULE, FACES_ENABLED, False)

        self.assertEqual(self.client.get(CLUSTERS).json(), [])
        self.assertEqual(self.client.get(FACES).json(), [])
        self.assertEqual(
            self.client.get(f"{CLUSTERS}/{self.alice.pk}").status_code, 404
        )

    @override_settings(PHOTOS_FACES_ENABLED=False)
    def test_every_endpoint_is_unavailable_on_an_instance_without_faces(self):
        face = self.face("bob.png")
        reads = (
            CLUSTERS,
            f"{CLUSTERS}/{self.alice.pk}",
            FACES,
            f"{FACES}/{face.pk}",
            f"{FACES}/status",
            f"{FACES}/{face.pk}/crop",
            "/api/v1/photos/persons",
            f"/api/v1/photos/appearances/{uuid.uuid4()}/crop",
        )
        writes = (
            CLUSTERS,
            f"{CLUSTERS}/{self.alice.pk}/merge",
            f"{CLUSTERS}/{self.alice.pk}/review",
            f"{CLUSTERS}/{self.alice.pk}/use-cover-as-avatar",
            f"{FACES}/{face.pk}/reject",
            f"{FACES}/{face.pk}/confirm",
            f"{FACES}/available-actions",
            f"{FACES}/batch",
            f"{FACES}/undo",
            "/api/v1/photos/appearances/batch",
            "/api/v1/photos/appearances/undo",
        )
        for call, urls in ((self.client.get, reads), (self.post, writes)):
            for url in urls:
                response = call(url)

                self.assertEqual(response.status_code, 503, url)
                self.assertEqual(
                    response.json(),
                    {"detail": "Face grouping is not available on this server."},
                )

    def test_a_malformed_uuid_is_a_404(self):
        self.assertEqual(self.client.get(f"{CLUSTERS}/not-a-uuid").status_code, 404)


class ClusterCorrectionTests(FaceApiTestCase):
    def test_hide_a_cluster(self):
        response = self.patch(f"{CLUSTERS}/{self.bob.pk}", {"is_hidden": True})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), CLUSTER_KEYS)
        self.assertTrue(response.json()["is_hidden"])
        self.bob.refresh_from_db()
        self.assertTrue(self.bob.hidden)

    def test_set_the_cover(self):
        face = self.face("pair.png", self.alice)

        response = self.patch(f"{CLUSTERS}/{self.alice.pk}", {"cover": str(face.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["cover"], {"uuid": str(face.pk)})
        self.assertEqual(response.json()["cover_url"], f"{FACES}/{face.pk}/crop")
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.cover_id, face.pk)

    def test_the_cover_must_be_one_of_the_clusters_faces(self):
        before = FaceCluster.objects.get(pk=self.alice.pk).cover_id

        response = self.patch(
            f"{CLUSTERS}/{self.alice.pk}", {"cover": str(self.face("bob.png").pk)}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"cover": ["The cover must be one of the group's faces."]}
        )
        self.assertEqual(FaceCluster.objects.get(pk=self.alice.pk).cover_id, before)

    def test_a_patch_refused_for_its_cover_changes_nothing(self):
        cover = str(self.face("bob.png").pk)

        for is_hidden in (True, False):
            FaceCluster.objects.filter(pk=self.alice.pk).update(hidden=not is_hidden)

            response = self.patch(
                f"{CLUSTERS}/{self.alice.pk}", {"is_hidden": is_hidden, "cover": cover}
            )

            self.assertEqual(response.status_code, 400)
            self.alice.refresh_from_db()
            self.assertEqual(self.alice.hidden, not is_hidden)

    def test_someone_elses_face_as_cover_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="eve", password="p")
        opt_in(other)
        theirs = Face.objects.get(
            file=library_photo(other, "eve.png", (ALICE, (40, 40, 90)))
        )
        nothing = uuid.uuid4()

        hidden = self.patch(f"{CLUSTERS}/{self.alice.pk}", {"cover": str(theirs.pk)})
        absent = self.patch(f"{CLUSTERS}/{self.alice.pk}", {"cover": str(nothing)})

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(list(hidden.json()), ["cover"])
        self.assertEqual(
            hidden.content.decode().replace(str(theirs.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )

    def test_put_is_not_offered(self):
        response = self.client.put(
            f"{CLUSTERS}/{self.bob.pk}",
            {"is_hidden": True},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 405)

    def test_merge_keeps_one_face_per_photo(self):
        response = self.post(
            f"{CLUSTERS}/{self.alice.pk}/merge", {"clusters": [str(self.bob.pk)]}
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(FaceCluster.objects.filter(pk=self.bob.pk).exists())
        # pair.png already had its Alice face in the target: its Bob face
        # cannot join, and goes back to ungrouped.
        self.assertEqual(
            sorted(self.alice.faces.values_list("file__name", flat=True)),
            ["alice-1.png", "alice-2.png", "bob.png", "pair.png"],
        )
        self.assertEqual(set(response.json()), CLUSTER_KEYS)
        self.assertEqual(response.json()["uuid"], str(self.alice.pk))
        self.assertEqual(response.json()["photo_count"], 4)

    def test_merge_refuses_a_cluster_of_someone_else_like_an_unknown_one(self):
        other = User.objects.create_user(username="bob", password="p")
        theirs = FaceCluster.objects.create(owner=other)
        nothing = uuid.uuid4()
        url = f"{CLUSTERS}/{self.alice.pk}/merge"

        hidden = self.post(url, {"clusters": [str(self.bob.pk), str(theirs.pk)]})
        absent = self.post(url, {"clusters": [str(self.bob.pk), str(nothing)]})

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.json(),
            {"clusters": [f"Item {theirs.pk} does not exist or is out of your reach."]},
        )
        self.assertEqual(
            hidden.content.decode().replace(str(theirs.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        self.assertTrue(FaceCluster.objects.filter(pk=theirs.pk).exists())
        self.assertTrue(FaceCluster.objects.filter(pk=self.bob.pk).exists())

    def test_a_malformed_merge_is_refused(self):
        url = f"{CLUSTERS}/{self.alice.pk}/merge"

        for body in ({}, {"clusters": []}, {"clusters": ["nope"]}):
            response = self.post(url, body)

            self.assertEqual(response.status_code, 400, body)
            self.assertIn("clusters", response.json())

    def test_merging_into_someone_elses_cluster_is_not_found(self):
        mine = str(self.bob.pk)
        self.someone_else()

        response = self.post(f"{CLUSTERS}/{self.alice.pk}/merge", {"clusters": [mine]})

        self.assertEqual(response.status_code, 404)
        self.assertTrue(FaceCluster.objects.filter(pk=self.bob.pk).exists())

    def test_review_confirms_and_rejects_faces_of_the_cluster(self):
        kept = self.face("alice-1.png")
        out = self.face("alice-2.png")

        response = self.post(
            f"{CLUSTERS}/{self.alice.pk}/review",
            {"confirmed": [str(kept.pk)], "rejected": [str(out.pk)]},
        )

        self.assertEqual(_answer(response), (204, b""))
        kept.refresh_from_db()
        out.refresh_from_db()
        self.assertEqual(kept.assignment, Face.Assignment.CONFIRMED)
        self.assertEqual(
            (out.cluster_id, out.assignment), (None, Face.Assignment.REJECTED)
        )

    def test_a_face_cannot_be_both_confirmed_and_rejected(self):
        face = str(self.face("alice-1.png").pk)

        response = self.post(
            f"{CLUSTERS}/{self.alice.pk}/review",
            {"confirmed": [face], "rejected": [face]},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("non_field_errors", response.json())

    def test_ungroup_deletes_the_cluster_and_keeps_its_faces_out(self):
        response = self.client.delete(f"{CLUSTERS}/{self.bob.pk}")

        self.assertEqual(_answer(response), (204, b""))
        self.assertFalse(FaceCluster.objects.filter(pk=self.bob.pk).exists())
        bob_face = self.face("bob.png")
        self.assertEqual(bob_face.assignment, Face.Assignment.REJECTED)

        cluster_owner(self.user.pk)

        bob_face.refresh_from_db()
        self.assertIsNone(bob_face.cluster_id)

    def test_someone_elses_cluster_is_not_found_for_any_write(self):
        self.someone_else()
        url = f"{CLUSTERS}/{self.bob.pk}"

        for response in (
            self.patch(url, {"is_hidden": True}),
            self.client.delete(url),
            self.post(f"{url}/review"),
            self.post(f"{url}/use-cover-as-avatar"),
        ):
            self.assertEqual(response.status_code, 404)
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.hidden)


class NewClusterTests(FaceApiTestCase):
    def test_a_face_starts_a_person_of_its_own(self):
        face = self.face("alice-2.png")

        response = self.post(CLUSTERS, {"face": str(face.pk)})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(set(response.json()), CLUSTER_KEYS)
        self.assertEqual(response.json()["photo_count"], 1)
        self.assertEqual(response.json()["cover"], {"uuid": str(face.pk)})
        face.refresh_from_db()
        self.assertEqual(str(face.cluster_id), response.json()["uuid"])
        self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)
        self.assertEqual(self.alice.faces.count(), 2)

    def test_the_new_person_survives_a_clustering_run(self):
        face = self.face("alice-2.png")
        self.post(CLUSTERS, {"face": str(face.pk)})
        new_cluster = Face.objects.get(pk=face.pk).cluster_id

        cluster_owner(self.user.pk)

        self.assertEqual(Face.objects.get(pk=face.pk).cluster_id, new_cluster)

    def test_the_last_face_leaving_a_cluster_takes_it_away(self):
        face = self.face("bob.png")
        self.face("pair.png", self.bob).delete()

        self.post(CLUSTERS, {"face": str(face.pk)})

        self.assertFalse(FaceCluster.objects.filter(pk=self.bob.pk).exists())

    def test_someone_elses_face_answers_like_an_unknown_one(self):
        other = self.someone_else()
        theirs = self.face("bob.png")
        nothing = uuid.uuid4()

        hidden = self.post(CLUSTERS, {"face": str(theirs.pk)})
        absent = self.post(CLUSTERS, {"face": str(nothing)})

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.json(),
            {"face": ["This item does not exist or is out of your reach."]},
        )
        self.assertEqual(
            hidden.content.decode().replace(str(theirs.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        self.assertEqual(FaceCluster.objects.filter(owner=other).count(), 0)

    def test_a_face_is_required(self):
        for body in ({}, {"face": "nope"}):
            response = self.post(CLUSTERS, body)

            self.assertEqual(response.status_code, 400, body)
            self.assertIn("face", response.json())


class FaceListTests(FaceApiTestCase):
    def uuids(self, **query):
        response = self.client.get(FACES, query)
        self.assertEqual(response.status_code, 200, response.content)
        return [face["uuid"] for face in response.json()]

    def test_faces_of_a_photo_from_left_to_right(self):
        response = self.client.get(FACES, {"media": str(self.photos["pair.png"].pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [f["cluster"] for f in response.json()],
            [{"uuid": str(self.alice.pk)}, {"uuid": str(self.bob.pk)}],
        )
        self.assertEqual(set(response.json()[0]["box"]), {"x", "y", "width", "height"})
        self.assertIsNone(response.json()[0]["timestamp"])

    def test_a_face_carries_every_key(self):
        contact = create_person(owner=self.user, display_name="Bob")
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=contact)
        face = self.face("bob.png")
        loose = self.face("alice-2.png")
        face_corrections.reject_face(loose)

        named = self.client.get(f"{FACES}/{face.pk}").json()
        ungrouped = self.client.get(f"{FACES}/{loose.pk}").json()

        self.assertEqual(set(named), FACE_KEYS)
        self.assertEqual(set(ungrouped), FACE_KEYS)
        self.assertEqual(named["uuid"], str(face.pk))
        self.assertEqual(named["media"], {"uuid": str(self.photos["bob.png"].pk)})
        self.assertEqual(named["cluster"], {"uuid": str(self.bob.pk)})
        self.assertEqual(named["person"], {"uuid": str(contact.pk), "name": "Bob"})
        self.assertEqual(named["assignment"], "auto")
        self.assertEqual(named["crop_url"], f"{FACES}/{face.pk}/crop")
        self.assertEqual(
            (ungrouped["cluster"], ungrouped["person"], ungrouped["assignment"]),
            (None, None, "rejected"),
        )

    def test_a_face_of_a_video_says_when_it_is_seen(self):
        Face.objects.filter(pk=self.face("bob.png").pk).update(timestamp=42.5)

        response = self.client.get(FACES, {"media": str(self.photos["bob.png"].pk)})

        self.assertEqual(response.json()[0]["timestamp"], 42.5)

    def test_cluster_narrows_to_a_cluster_or_to_the_ungrouped(self):
        loose = self.face("alice-2.png")
        face_corrections.reject_face(loose)

        self.assertCountEqual(
            self.uuids(cluster=str(self.bob.pk)),
            [str(self.face("bob.png").pk), str(self.face("pair.png", self.bob).pk)],
        )
        self.assertEqual(self.uuids(cluster="none"), [str(loose.pk)])
        self.assertEqual(self.uuids(cluster=str(uuid.uuid4())), [])

    def test_several_photos_at_once(self):
        both = f"{self.photos['bob.png'].pk},{self.photos['alice-1.png'].pk}"

        self.assertCountEqual(
            self.uuids(media=both),
            [str(self.face("bob.png").pk), str(self.face("alice-1.png").pk)],
        )

    def test_an_unreadable_filter_is_refused(self):
        for name in ("media", "cluster"):
            response = self.client.get(FACES, {name: "nope"})

            self.assertEqual(response.status_code, 400, name)
            self.assertEqual(list(response.json()), [name])

    def test_pages_with_limit_and_offset(self):
        first = self.client.get(FACES, {"limit": 2, "count": "true"})
        rest = self.client.get(FACES, {"limit": 1000, "offset": 2})

        self.assertEqual(len(first.json()), 2)
        self.assertEqual((first["X-Has-More"], first["X-Total-Count"]), ("true", "5"))
        self.assertEqual(len(rest.json()), 3)
        self.assertEqual(rest["X-Has-More"], "false")
        listed = [f["uuid"] for f in first.json() + rest.json()]
        self.assertEqual(len(set(listed)), 5)

    def test_someone_elses_faces_are_not_listed(self):
        photo = str(self.photos["pair.png"].pk)
        face = self.face("bob.png")
        self.someone_else()

        self.assertEqual(self.uuids(), [])
        self.assertEqual(self.uuids(media=photo), [])
        hidden = self.client.get(f"{FACES}/{face.pk}")
        absent = self.client.get(f"{FACES}/{uuid.uuid4()}")
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(_answer(hidden), _answer(absent))

    def test_the_faces_of_a_trashed_photo_are_left_out(self):
        trash.soft_delete(self.photos["pair.png"], acting_user=self.user)

        self.assertEqual(self.uuids(media=str(self.photos["pair.png"].pk)), [])


class FaceCorrectionTests(FaceApiTestCase):
    def url(self, face):
        return f"{FACES}/{face.pk}"

    def test_not_this_person(self):
        face = self.face("alice-2.png")

        response = self.post(f"{self.url(face)}/reject")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), FACE_KEYS)
        self.assertEqual(
            (response.json()["cluster"], response.json()["assignment"]),
            (None, "rejected"),
        )
        face.refresh_from_db()
        self.assertIsNone(face.cluster_id)
        self.assertEqual(face.assignment, Face.Assignment.REJECTED)
        self.assertEqual(face.rejected_cluster_id, self.alice.pk)

    def test_this_is_someone_else(self):
        face = self.face("alice-2.png")

        response = self.patch(self.url(face), {"cluster": str(self.bob.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), FACE_KEYS)
        self.assertEqual(response.json()["cluster"], {"uuid": str(self.bob.pk)})
        self.assertEqual(response.json()["assignment"], "confirmed")
        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.bob.pk)
        self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)

    def test_this_is_that_contact(self):
        contact = create_person(owner=self.user, display_name="Bob")
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=contact)
        face = self.face("alice-2.png")

        response = self.patch(self.url(face), {"person": str(contact.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["person"], {"uuid": str(contact.pk), "name": "Bob"}
        )
        face.refresh_from_db()
        self.assertEqual(face.cluster.person, contact)
        self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)

    def test_confirm_in_place(self):
        face = self.face("alice-2.png")

        response = self.post(f"{self.url(face)}/confirm")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["assignment"], "confirmed")
        self.assertEqual(response.json()["cluster"], {"uuid": str(self.alice.pk)})
        face.refresh_from_db()
        self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)
        self.assertEqual(face.cluster_id, self.alice.pk)

    def test_a_cluster_already_holding_a_face_of_the_photo_folds_it(self):
        face = self.face("pair.png", self.bob)

        response = self.patch(self.url(face), {"cluster": str(self.alice.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            (response.json()["cluster"], response.json()["assignment"]),
            (None, "duplicate"),
        )
        face.refresh_from_db()
        self.assertIsNone(face.cluster_id)
        self.assertEqual(face.assignment, Face.Assignment.DUPLICATE)

    def test_a_null_target_is_refused_and_points_at_reject(self):
        face = self.face("alice-2.png")

        for field in ("cluster", "person"):
            response = self.patch(self.url(face), {field: None})

            self.assertEqual(response.status_code, 400, field)
            self.assertEqual(
                response.json(),
                {field: ["To say a face is not this person, reject it."]},
            )
        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.alice.pk)

    def test_a_cluster_and_a_person_at_once_are_refused(self):
        contact = create_person(owner=self.user, display_name="Bob")
        face = self.face("alice-2.png")

        response = self.patch(
            self.url(face), {"cluster": str(self.bob.pk), "person": str(contact.pk)}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["person"])

    def test_someone_elses_cluster_or_contact_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="eve", password="p")
        theirs = {
            "cluster": FaceCluster.objects.create(owner=other),
            "person": create_person(owner=other, display_name="Mallory"),
        }
        face = self.face("alice-2.png")

        for field, row in theirs.items():
            nothing = uuid.uuid4()
            hidden = self.patch(self.url(face), {field: str(row.pk)})
            absent = self.patch(self.url(face), {field: str(nothing)})

            self.assertEqual(hidden.status_code, 400, field)
            self.assertEqual(list(hidden.json()), [field])
            self.assertEqual(
                hidden.content.decode().replace(str(row.pk), "X"),
                absent.content.decode().replace(str(nothing), "X"),
            )
        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.alice.pk)

    def test_the_assignment_cannot_be_written(self):
        face = self.face("alice-2.png")

        response = self.patch(self.url(face), {"assignment": "confirmed"})

        self.assertEqual(response.status_code, 200)
        face.refresh_from_db()
        self.assertEqual(face.assignment, Face.Assignment.AUTO)

    def test_rejecting_a_face_in_no_cluster_is_refused(self):
        face = self.face("alice-2.png")
        Face.objects.filter(pk=face.pk).update(
            cluster=None, assignment=Face.Assignment.REJECTED
        )

        for action in ("reject", "confirm"):
            response = self.post(f"{self.url(face)}/{action}")

            self.assertEqual(
                (response.status_code, response.json()),
                (409, {"detail": "The face is in no group."}),
            )

    def test_someone_elses_face_is_not_found_for_any_write(self):
        face = self.face("alice-2.png")
        self.someone_else()

        for response in (
            self.patch(self.url(face), {"cluster": str(self.bob.pk)}),
            self.post(f"{self.url(face)}/reject"),
            self.post(f"{self.url(face)}/confirm"),
        ):
            self.assertEqual(response.status_code, 404)
        face.refresh_from_db()
        self.assertEqual(
            (face.cluster_id, face.assignment), (self.alice.pk, Face.Assignment.AUTO)
        )

    def test_crop_is_a_privately_cached_webp(self):
        response = self.client.get(f"{self.url(self.face('bob.png'))}/crop")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/webp")
        self.assertIn("private", response["Cache-Control"])
        self.assertTrue(b"".join(response.streaming_content).startswith(b"RIFF"))

    def test_a_crop_whose_blob_vanished_is_missing(self):
        face = self.face("bob.png")
        default_storage.delete(face.crop)

        response = self.client.get(f"{self.url(face)}/crop")

        self.assertEqual(response.status_code, 404)

    def test_someone_elses_crop_is_missing(self):
        self.someone_else()

        response = self.client.get(f"{self.url(self.face('bob.png'))}/crop")

        self.assertEqual(response.status_code, 404)


class FaceStatusTests(FaceApiTestCase):
    def test_reports_the_analysis_progress(self):
        upload(self.user, "new.png", faces_png((ALICE, (40, 50, 100))))

        response = self.client.get(f"{FACES}/status")

        self.assertEqual(
            response.json(), {"is_enabled": True, "total": 5, "analyzed": 4}
        )

    def test_says_when_the_user_has_it_off(self):
        set_setting(self.user, MODULE, FACES_ENABLED, False)

        response = self.client.get(f"{FACES}/status")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_enabled"])
