"""Correcting a selection of faces at once, and undoing it."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model

from workspace.people.services.persons import create_person
from workspace.photos.actions import FaceActionRegistry
from workspace.photos.models import Face, FaceCluster
from workspace.photos.services import face_corrections
from workspace.photos.services.face_grouping import cluster_owner

from .faces import opt_in
from .images import ALICE, BOB, CAROL
from .test_face_api import CLUSTER_KEYS, FACE_KEYS, FaceApiTestCase, library_photo

User = get_user_model()

BATCH = "/api/v1/photos/faces/batch"
UNDO = "/api/v1/photos/faces/undo"
ACTIONS = "/api/v1/photos/faces/available-actions"

RESULT_KEYS = {"changed", "skipped", "undo_token", "cluster"}


class FaceBatchTestCase(FaceApiTestCase):
    def batch(self, action, faces, **data):
        body = {"action": action, "uuids": [str(f.pk) for f in faces]}
        if data:
            body["data"] = data
        return self.post(BATCH, body)

    def changed(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        return [face["uuid"] for face in response.json()["changed"]]

    def undo(self, token):
        return self.post(UNDO, {"token": token})

    def someone_elses_face(self):
        other = User.objects.create_user(username="eve", password="p")
        opt_in(other)
        photo = library_photo(other, "eve.png", (ALICE, (40, 40, 90)))
        return Face.objects.get(file=photo)


class HideTests(FaceBatchTestCase):
    def test_a_hidden_face_leaves_its_cluster_and_grouping(self):
        face = self.face("alice-2.png")

        response = self.batch("hide", [face])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.changed(response), [str(face.pk)])
        face.refresh_from_db()
        self.assertIsNone(face.cluster_id)
        self.assertEqual(face.assignment, Face.Assignment.HIDDEN)
        self.assertEqual(face.rejected_cluster_id, self.alice.pk)
        cluster_owner(self.user.pk)
        face.refresh_from_db()
        self.assertIsNone(face.cluster_id)

    def test_the_answer_reads_the_faces_as_they_are_now(self):
        face = self.face("alice-2.png")

        result = self.batch("hide", [face]).json()

        self.assertEqual(set(result), RESULT_KEYS)
        (changed,) = result["changed"]
        self.assertEqual(set(changed), FACE_KEYS)
        self.assertEqual((changed["cluster"], changed["assignment"]), (None, "hidden"))
        self.assertEqual(result["skipped"], [])
        self.assertIsInstance(result["undo_token"], str)
        self.assertIsNone(result["cluster"])

    def test_unhiding_hands_the_face_back_to_grouping(self):
        face = self.face("alice-2.png")
        self.batch("hide", [face])

        response = self.batch("unhide", [face])

        self.assertEqual(self.changed(response), [str(face.pk)])
        face.refresh_from_db()
        self.assertEqual(face.assignment, Face.Assignment.AUTO)
        # Never straight back into the cluster the user took it out of.
        self.assertEqual(face.rejected_cluster_id, self.alice.pk)

    def test_a_visible_face_cannot_be_unhidden(self):
        face = self.face("alice-2.png")

        response = self.batch("unhide", [face])

        self.assertEqual(
            response.json(),
            {
                "changed": [],
                "skipped": [{"uuid": str(face.pk), "reason": "unavailable"}],
                "undo_token": None,
                "cluster": None,
            },
        )


class CorrectionsOfAStaleFaceTests(FaceBatchTestCase):
    """The face a correction is handed was read when the request began; a
    clustering run or another correction may have moved it since. The user
    judged the face where they saw it, and said nothing about where it is now."""

    def test_rejecting_leaves_a_face_another_cluster_took_meanwhile(self):
        seen = self.face("alice-2.png")
        Face.objects.filter(pk=seen.pk).update(cluster=self.bob)

        self.assertFalse(face_corrections.reject_face(seen))

        seen.refresh_from_db()
        self.assertEqual(seen.cluster_id, self.bob.pk)
        self.assertEqual(seen.assignment, Face.Assignment.AUTO)
        self.assertIsNone(seen.rejected_cluster_id)

    def test_hiding_leaves_a_face_another_cluster_took_meanwhile(self):
        seen = self.face("alice-2.png")
        Face.objects.filter(pk=seen.pk).update(cluster=self.bob)

        self.assertFalse(face_corrections.hide_face(seen))

        seen.refresh_from_db()
        self.assertEqual(seen.cluster_id, self.bob.pk)
        self.assertEqual(seen.assignment, Face.Assignment.AUTO)

    def test_unhiding_leaves_a_face_confirmed_meanwhile(self):
        face = self.face("alice-2.png")
        self.batch("hide", [face])
        seen = Face.objects.get(pk=face.pk)
        Face.objects.filter(pk=face.pk).update(
            cluster=self.alice, assignment=Face.Assignment.CONFIRMED
        )

        self.assertFalse(face_corrections.unhide_face(seen))

        face.refresh_from_db()
        self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)

    def test_a_batch_skips_a_face_moved_while_it_ran(self):
        face = self.face("alice-2.png")
        available = FaceActionRegistry.is_action_available

        def available_then_moved(action, user, obj):
            answer = available(action, user, obj)
            Face.objects.filter(pk=obj.pk).update(cluster=self.bob)
            return answer

        with patch.object(
            FaceActionRegistry, "is_action_available", available_then_moved
        ):
            response = self.batch("reject", [face])

        self.assertEqual(response.json()["changed"], [])
        self.assertEqual(
            response.json()["skipped"],
            [{"uuid": str(face.pk), "reason": "unavailable"}],
        )
        self.assertIsNone(response.json()["undo_token"])
        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.bob.pk)

    def test_rejecting_one_face_moved_while_the_request_ran_is_refused(self):
        face = self.face("alice-2.png")
        reject = face_corrections.reject_face

        def moved_then_rejected(seen, **kwargs):
            Face.objects.filter(pk=seen.pk).update(cluster=self.bob)
            return reject(seen, **kwargs)

        with patch.object(face_corrections, "reject_face", moved_then_rejected):
            response = self.post(f"/api/v1/photos/faces/{face.pk}/reject")

        self.assertEqual(
            (response.status_code, response.json()),
            (409, {"detail": "The face has left that group since."}),
        )
        face.refresh_from_db()
        self.assertEqual(
            (face.cluster_id, face.assignment), (self.bob.pk, Face.Assignment.AUTO)
        )

    def test_a_cover_that_left_the_cluster_meanwhile_is_refused(self):
        seen = self.face("alice-2.png")
        cover_before = FaceCluster.objects.get(pk=self.alice.pk).cover_id
        Face.objects.filter(pk=seen.pk).update(cluster=self.bob)

        with self.assertRaises(face_corrections.CoverNotInCluster):
            face_corrections.set_cover(self.alice, seen)

        self.assertEqual(
            FaceCluster.objects.get(pk=self.alice.pk).cover_id, cover_before
        )


class AssignTests(FaceBatchTestCase):
    def setUp(self):
        super().setUp()
        self.carol_photo = library_photo(self.user, "carol.png", (CAROL, (40, 40, 90)))
        self.carol = Face.objects.get(file=self.carol_photo)

    def test_faces_join_a_cluster_confirmed(self):
        faces = [self.face("bob.png"), self.carol]

        response = self.batch("assign", faces, cluster=str(self.alice.pk))

        self.assertEqual(self.changed(response), [str(f.pk) for f in faces])
        for changed in response.json()["changed"]:
            self.assertEqual(changed["cluster"], {"uuid": str(self.alice.pk)})
            self.assertEqual(changed["assignment"], "confirmed")
        self.assertIsNone(response.json()["cluster"])
        for face in faces:
            face.refresh_from_db()
            self.assertEqual(face.cluster_id, self.alice.pk)
            self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)

    def test_a_face_whose_photo_already_holds_the_person_is_folded(self):
        bob_in_pair = self.face("pair.png", self.bob)

        response = self.batch(
            "assign", [bob_in_pair, self.carol], cluster=str(self.alice.pk)
        )

        self.assertCountEqual(
            self.changed(response), [str(bob_in_pair.pk), str(self.carol.pk)]
        )
        self.assertEqual(response.json()["skipped"], [])
        bob_in_pair.refresh_from_db()
        self.assertIsNone(bob_in_pair.cluster_id)
        self.assertEqual(bob_in_pair.assignment, Face.Assignment.DUPLICATE)

    def test_a_face_whose_photo_got_into_the_cluster_meanwhile_is_skipped(self):
        bob_in_pair = self.face("pair.png", self.bob)

        with patch(
            "workspace.photos.services.face_corrections.same_person_faces",
            return_value=Face.objects.none(),
        ):
            response = self.batch("assign", [bob_in_pair], cluster=str(self.alice.pk))

        self.assertEqual(
            response.json()["skipped"],
            [{"uuid": str(bob_in_pair.pk), "reason": "already_in_photo"}],
        )
        bob_in_pair.refresh_from_db()
        self.assertEqual(bob_in_pair.cluster_id, self.bob.pk)

    def test_faces_of_a_contact_with_no_cluster_yet_share_one_new_cluster(self):
        # Two identities the embeddings tell apart: without the shared new
        # cluster, each would start one of its own.
        dana = create_person(owner=self.user, display_name="Dana")
        faces = [self.face("bob.png"), self.carol]

        response = self.batch("assign", faces, person=str(dana.pk))

        clusters = FaceCluster.objects.filter(person=dana)
        self.assertEqual(clusters.count(), 1)
        self.assertEqual(clusters.get().face_count, 2)
        self.assertEqual(len(self.changed(response)), 2)
        for changed in response.json()["changed"]:
            self.assertEqual(changed["person"], {"uuid": str(dana.pk), "name": "Dana"})

    def test_faces_join_the_closest_cluster_of_a_contact(self):
        contact = create_person(owner=self.user, display_name="Alice")
        self.alice.person = contact
        self.alice.save(update_fields=["person"])
        face = self.face("alice-2.png")
        self.batch("reject", [face])

        self.batch("assign", [face], person=str(contact.pk))

        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.alice.pk)
        self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)

    def test_assign_takes_exactly_one_target(self):
        contact = create_person(owner=self.user, display_name="Alice")
        cluster = str(self.alice.pk)

        for data in ({"cluster": cluster, "person": str(contact.pk)}, None):
            body = {"action": "assign", "uuids": [str(self.carol.pk)]}
            if data is not None:
                body["data"] = data
            response = self.post(BATCH, body)

            self.assertEqual(response.status_code, 400, data)
            self.assertEqual(list(response.json()), ["data"])
        self.carol.refresh_from_db()
        self.assertNotEqual(self.carol.cluster_id, self.alice.pk)

    def test_someone_elses_cluster_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="eve", password="p")
        opt_in(other)
        theirs = FaceCluster.objects.create(owner=other)
        nothing = uuid.uuid4()

        hidden = self.batch("assign", [self.carol], cluster=str(theirs.pk))
        absent = self.batch("assign", [self.carol], cluster=str(nothing))

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.content.decode().replace(str(theirs.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        # Under the object that held it, where a malformed one is refused too.
        self.assertEqual(list(absent.json()), ["data"])
        self.assertEqual(list(absent.json()["data"]), ["cluster"])
        self.assertEqual(theirs.faces.count(), 0)

    def test_someone_elses_contact_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="eve", password="p")
        theirs = create_person(owner=other, display_name="Mallory")
        nothing = uuid.uuid4()

        hidden = self.batch("assign", [self.carol], person=str(theirs.pk))
        absent = self.batch("assign", [self.carol], person=str(nothing))

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.content.decode().replace(str(theirs.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        self.assertEqual(list(absent.json()["data"]), ["person"])
        self.assertFalse(FaceCluster.objects.filter(person=theirs).exists())


class SplitTests(FaceBatchTestCase):
    def setUp(self):
        super().setUp()
        self.carol = Face.objects.get(
            file=library_photo(self.user, "carol.png", (CAROL, (40, 40, 90)))
        )

    def test_someone_new_and_unnamed_gets_one_cluster(self):
        faces = [self.face("bob.png"), self.carol]

        response = self.batch("split", faces)

        result = response.json()
        self.assertEqual(self.changed(response), [str(f.pk) for f in faces])
        self.assertEqual(set(result["cluster"]), CLUSTER_KEYS)
        cluster = FaceCluster.objects.get(pk=result["cluster"]["uuid"])
        self.assertIsNone(cluster.person)
        self.assertEqual(cluster.face_count, 2)
        self.assertEqual(
            (result["cluster"]["person"], result["cluster"]["face_count"]), (None, 2)
        )
        self.assertEqual(result["cluster"]["photo_count"], 2)
        for changed in result["changed"]:
            self.assertEqual(changed["cluster"], {"uuid": str(cluster.pk)})

    def test_a_cluster_started_by_the_batch_goes_away_on_undo(self):
        face = self.face("bob.png")
        result = self.batch("split", [face]).json()

        self.undo(result["undo_token"])

        self.assertFalse(
            FaceCluster.objects.filter(pk=result["cluster"]["uuid"]).exists()
        )
        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.bob.pk)


class BatchScopeTests(FaceBatchTestCase):
    def test_someone_elses_face_refuses_the_batch_like_an_unknown_one(self):
        theirs = self.someone_elses_face()
        mine = self.face("alice-2.png")
        nothing = uuid.uuid4()

        hidden = self.batch("hide", [mine, theirs])
        absent = self.post(
            BATCH, {"action": "hide", "uuids": [str(mine.pk), str(nothing)]}
        )

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.json(),
            {"uuids": [f"Item {theirs.pk} does not exist or is out of your reach."]},
        )
        self.assertEqual(
            hidden.content.decode().replace(str(theirs.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        for face in (mine, theirs):
            face.refresh_from_db()
            self.assertEqual(face.assignment, Face.Assignment.AUTO)

    def test_confirming_a_face_in_no_cluster_is_unavailable(self):
        face = self.face("alice-2.png")
        self.batch("reject", [face])

        response = self.batch("confirm", [face])

        self.assertEqual(response.json()["skipped"][0]["reason"], "unavailable")

    def test_one_face_skipped_does_not_cost_the_others_the_correction(self):
        grouped = self.face("alice-1.png")
        loose = self.face("alice-2.png")
        self.batch("reject", [loose])

        response = self.batch("confirm", [loose, grouped])

        self.assertEqual(self.changed(response), [str(grouped.pk)])
        self.assertEqual(
            response.json()["skipped"],
            [{"uuid": str(loose.pk), "reason": "unavailable"}],
        )
        grouped.refresh_from_db()
        self.assertEqual(grouped.assignment, Face.Assignment.CONFIRMED)

    def test_malformed_batches(self):
        face = str(self.face("alice-2.png").pk)
        for body, field in (
            ({"uuids": [face]}, "action"),
            ({"action": "delete", "uuids": [face]}, "action"),
            ({"action": "hide"}, "uuids"),
            ({"action": "hide", "uuids": []}, "uuids"),
            ({"action": "hide", "uuids": ["nope"]}, "uuids"),
            ({"action": "hide", "uuids": [face, face]}, "uuids"),
            ({"action": "assign", "uuids": [face], "data": {"cluster": "x"}}, "data"),
        ):
            response = self.post(BATCH, body)

            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(list(response.json()), [field], body)


class UndoTests(FaceBatchTestCase):
    def test_undo_puts_the_faces_back(self):
        faces = [self.face("alice-1.png"), self.face("alice-2.png")]
        token = self.batch("reject", faces).json()["undo_token"]

        response = self.undo(token)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(
            [face["uuid"] for face in response.json()], [str(f.pk) for f in faces]
        )
        for restored in response.json():
            self.assertEqual(set(restored), FACE_KEYS)
            self.assertEqual(restored["cluster"], {"uuid": str(self.alice.pk)})
            self.assertEqual(restored["assignment"], "auto")
        for face in faces:
            face.refresh_from_db()
            self.assertEqual(face.cluster_id, self.alice.pk)
            self.assertEqual(face.assignment, Face.Assignment.AUTO)
            self.assertIsNone(face.rejected_cluster_id)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.face_count, 3)

    def test_undo_brings_back_a_cluster_the_batch_emptied(self):
        contact = create_person(owner=self.user, display_name="Bob")
        self.bob.person = contact
        self.bob.hidden = True
        self.bob.save(update_fields=["person", "hidden"])
        faces = list(Face.objects.filter(cluster=self.bob))
        token = self.batch("hide", faces).json()["undo_token"]
        self.assertFalse(FaceCluster.objects.filter(pk=self.bob.pk).exists())

        self.undo(token)

        cluster = FaceCluster.objects.get(pk=self.bob.pk)
        self.assertEqual(cluster.person, contact)
        self.assertTrue(cluster.hidden)
        self.assertEqual(cluster.face_count, 2)

    def test_undo_keeps_the_cover_the_user_picked(self):
        cover = self.face("alice-2.png")
        self.patch(f"/api/v1/photos/clusters/{self.alice.pk}", {"cover": str(cover.pk)})
        token = self.batch("reject", [cover]).json()["undo_token"]

        self.undo(token)

        self.alice.refresh_from_db()
        self.assertEqual(self.alice.cover_id, cover.pk)
        self.assertIsNotNone(self.alice.cover_chosen_at)

    def _assign(self, face, cluster):
        response = self.batch("assign", [face], cluster=str(cluster.pk))
        self.assertEqual(self.changed(response), [str(face.pk)])
        return response.json()["undo_token"]

    def test_a_face_that_cannot_go_back_stays_where_it_is(self):
        # Its photo gained another face of Alice since.
        carol = FaceCluster.objects.create(owner=self.user)
        moved = self.face("pair.png", self.alice)
        other = self.face("pair.png", self.bob)
        token = self._assign(moved, carol)
        self._assign(other, self.alice)

        response = self.undo(token)

        self.assertEqual((response.status_code, response.json()), (200, []))
        moved.refresh_from_db()
        self.assertEqual(moved.cluster_id, carol.pk)
        self.assertEqual(moved.assignment, Face.Assignment.CONFIRMED)
        carol.refresh_from_db()
        self.assertEqual(carol.face_count, 1)
        other.refresh_from_db()
        self.assertEqual(other.cluster_id, self.alice.pk)

    def test_a_face_that_cannot_go_back_nor_stay_is_folded(self):
        # The other face of its photo went back to the cluster it is in.
        photo = library_photo(
            self.user,
            "trio.png",
            (ALICE, (10, 50, 100)),
            (BOB, (140, 50, 100)),
            (CAROL, (270, 50, 100)),
        )
        first, second, third = Face.objects.filter(file=photo).order_by("box_x")
        Face.objects.filter(file=photo).update(cluster=None)
        Face.objects.filter(pk=first.pk).update(cluster=self.alice)
        Face.objects.filter(pk=second.pk).update(cluster=self.bob)
        token = self.batch("reject", [first, second]).json()["undo_token"]
        self._assign(first, self.bob)
        self._assign(third, self.alice)

        response = self.undo(token)

        self.assertEqual([f["uuid"] for f in response.json()], [str(second.pk)])
        first.refresh_from_db()
        self.assertEqual(
            (first.cluster_id, first.assignment), (None, Face.Assignment.DUPLICATE)
        )

    def test_a_token_works_once(self):
        token = self.batch("reject", [self.face("alice-2.png")]).json()["undo_token"]
        self.undo(token)

        response = self.undo(token)

        self.assertEqual(
            (response.status_code, response.json()),
            (410, {"detail": "Too late to undo."}),
        )

    def test_someone_elses_token_is_gone(self):
        token = self.batch("reject", [self.face("alice-2.png")]).json()["undo_token"]
        self.someone_else()

        mine = self.undo(token)
        unknown = self.undo("0" * 32)

        self.assertEqual(mine.status_code, 410)
        self.assertEqual(
            (mine.status_code, mine.content), (unknown.status_code, unknown.content)
        )

    def test_a_token_is_required(self):
        response = self.post(UNDO, {})

        self.assertEqual(response.status_code, 400)
        self.assertIn("token", response.json())


class FaceActionsTests(FaceBatchTestCase):
    def ids(self, face):
        response = self.post(ACTIONS, {"uuids": [str(face.pk)]})
        self.assertEqual(response.status_code, 200, response.content)
        return [a["id"] for a in response.json()[str(face.pk)]]

    def test_a_grouped_face(self):
        self.assertEqual(
            self.ids(self.face("alice-2.png")), ["confirm", "assign", "reject", "hide"]
        )

    def test_a_confirmed_face_is_not_confirmed_again(self):
        face = self.face("alice-2.png")
        self.batch("confirm", [face])

        self.assertEqual(self.ids(face), ["assign", "reject", "hide"])

    def test_a_hidden_face(self):
        face = self.face("alice-2.png")
        self.batch("hide", [face])

        self.assertEqual(self.ids(face), ["assign", "unhide"])

    def test_someone_elses_face_gets_nothing_like_an_unknown_one(self):
        other = User.objects.create_user(username="eve", password="p")
        opt_in(other)
        theirs = Face.objects.get(
            file=library_photo(other, "eve.png", (BOB, (40, 40, 90)))
        )
        nothing = str(uuid.uuid4())

        response = self.post(ACTIONS, {"uuids": [str(theirs.pk), nothing]})

        self.assertEqual(response.json(), {str(theirs.pk): [], nothing: []})

    def test_a_malformed_list_is_refused(self):
        for body in ({}, {"uuids": []}, {"uuids": ["nope"]}):
            response = self.post(ACTIONS, body)

            self.assertEqual(response.status_code, 400, body)
            self.assertIn("uuids", response.json())
