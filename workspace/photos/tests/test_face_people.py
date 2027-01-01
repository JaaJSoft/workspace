"""Naming face clusters after contacts from the People module."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.storage import default_storage
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from workspace.files.models import FileScan
from workspace.files.services import trash
from workspace.people.models import Person
from workspace.people.services.avatar import avatar_path
from workspace.people.services.persons import (
    create_person,
    move_to_scope,
    update_person,
)
from workspace.photos.models import Face, FaceCluster
from workspace.photos.queries import user_face_clusters
from workspace.photos.search import search_people
from workspace.photos.services.face_corrections import (
    confirm_face,
    hide_face,
    merge_clusters,
    reject_face,
    start_cluster,
    unhide_face,
)
from workspace.photos.services.face_grouping import assign_faces, cluster_owner
from workspace.photos.services.face_people import person_cards, person_clusters

from .images import ALICE, CAROL
from .test_face_api import CLUSTERS, FaceApiTestCase, library_photo

User = get_user_model()
PERSONS = "/api/v1/photos/persons"


def _patch(client, url, data):
    return client.patch(url, data, content_type="application/json")


class NamingTests(FaceApiTestCase):
    def setUp(self):
        super().setUp()
        self.alice_contact = create_person(owner=self.user, display_name="Alice")

    def test_a_cluster_is_named_after_an_existing_contact(self):
        response = _patch(
            self.client,
            f"{CLUSTERS}/{self.alice.pk}",
            {"person": str(self.alice_contact.pk)},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["person"],
            {"uuid": str(self.alice_contact.pk), "name": "Alice"},
        )
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.person, self.alice_contact)

    def test_a_group_contact_can_name_a_cluster(self):
        group = Group.objects.create(name="Family")
        self.user.groups.add(group)
        shared = create_person(group=group, display_name="Grandma")

        response = _patch(
            self.client, f"{CLUSTERS}/{self.alice.pk}", {"person": str(shared.pk)}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["person"]["name"], "Grandma")

    def test_clearing_the_name_keeps_the_contact(self):
        self.alice.person = self.alice_contact
        self.alice.save(update_fields=["person"])

        response = _patch(self.client, f"{CLUSTERS}/{self.alice.pk}", {"person": None})

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["person"])
        self.alice.refresh_from_db()
        self.assertIsNone(self.alice.person)
        self.assertTrue(Person.objects.filter(pk=self.alice_contact.pk).exists())

    def test_someone_elses_contact_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="eve", password="p")
        theirs = create_person(owner=other, display_name="Mallory")
        nothing = uuid.uuid4()
        url = f"{CLUSTERS}/{self.alice.pk}"

        hidden = _patch(self.client, url, {"person": str(theirs.pk)})
        absent = _patch(self.client, url, {"person": str(nothing)})

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.json(),
            {"person": ["This item does not exist or is out of your reach."]},
        )
        self.assertEqual(
            hidden.content.decode().replace(str(theirs.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        self.alice.refresh_from_db()
        self.assertIsNone(self.alice.person)

    def test_one_person_is_named_once_in_a_photo(self):
        # pair.png holds an Alice face and a Bob face: once both clusters are
        # the same contact, the Bob one there is folded into hers.
        self.alice.person = self.alice_contact
        self.alice.save(update_fields=["person"])
        bob_in_pair = self.face("pair.png", self.bob)

        response = _patch(
            self.client,
            f"{CLUSTERS}/{self.bob.pk}",
            {"person": str(self.alice_contact.pk)},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Face.objects.filter(
                file=self.photos["pair.png"], cluster__person=self.alice_contact
            ).count(),
            1,
        )
        bob_in_pair.refresh_from_db()
        self.assertEqual(bob_in_pair.assignment, Face.Assignment.DUPLICATE)

    def test_a_cluster_folded_away_whole_by_its_name_answers_the_one_it_joined(self):
        # Its only face is in pair.png, where Alice already is: naming it
        # after her folds that face and the emptied cluster goes.
        self.alice.person = self.alice_contact
        self.alice.save(update_fields=["person"])
        lone = start_cluster(self.face("pair.png", self.bob))

        response = _patch(
            self.client, f"{CLUSTERS}/{lone.pk}", {"person": str(self.alice_contact.pk)}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["uuid"], str(self.alice.pk))
        self.assertEqual(
            response.json()["person"],
            {"uuid": str(self.alice_contact.pk), "name": "Alice"},
        )
        self.assertFalse(FaceCluster.objects.filter(pk=lone.pk).exists())
        self.assertEqual(self.client.get(f"{CLUSTERS}/{lone.pk}").status_code, 404)

    def test_deleting_the_contact_leaves_the_cluster_unnamed(self):
        self.alice.person = self.alice_contact
        self.alice.save(update_fields=["person"])
        faces = self.alice.faces.count()

        self.alice_contact.delete()

        self.alice.refresh_from_db()
        self.assertIsNone(self.alice.person)
        self.assertEqual(self.alice.faces.count(), faces)


class FaceToPersonTests(FaceApiTestCase):
    def setUp(self):
        super().setUp()
        self.alice_contact = create_person(owner=self.user, display_name="Alice")
        self.alice.person = self.alice_contact
        self.alice.save(update_fields=["person"])

    def url(self, face):
        return f"/api/v1/photos/faces/{face.pk}"

    def test_a_face_joins_the_persons_closest_cluster(self):
        face = self.face("alice-2.png")
        reject_face(face)

        response = _patch(
            self.client, self.url(face), {"person": str(self.alice_contact.pk)}
        )

        self.assertEqual(response.status_code, 200)
        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.alice.pk)
        self.assertEqual(face.assignment, Face.Assignment.CONFIRMED)

    def test_a_new_look_starts_another_cluster_of_the_same_person(self):
        # A face nothing like Alice's (a Bob face, in the fake backend) that
        # the user says is Alice: a new look, in a cluster of its own.
        face = self.face("bob.png")

        response = _patch(
            self.client, self.url(face), {"person": str(self.alice_contact.pk)}
        )

        self.assertEqual(response.status_code, 200)
        face.refresh_from_db()
        self.assertNotEqual(face.cluster_id, self.alice.pk)
        self.assertEqual(face.cluster.person, self.alice_contact)
        self.assertEqual(person_clusters(self.user, self.alice_contact).count(), 2)

    def test_a_person_already_in_the_photo_folds_the_face(self):
        face = self.face("pair.png", self.bob)

        response = _patch(
            self.client, self.url(face), {"person": str(self.alice_contact.pk)}
        )

        self.assertEqual(response.status_code, 200)
        face.refresh_from_db()
        self.assertIsNone(face.cluster_id)
        self.assertEqual(face.assignment, Face.Assignment.DUPLICATE)


class PersonLevelGroupingTests(FaceApiTestCase):
    def test_a_photo_never_gets_one_person_twice_through_two_clusters(self):
        contact = create_person(owner=self.user, display_name="Alice")
        # Alice has two looks: the ALICE faces and the CAROL faces.
        library_photo(self.user, "carol-1.png", (CAROL, (40, 50, 100)))
        library_photo(self.user, "carol-2.png", (CAROL, (200, 80, 90)))
        cluster_owner(self.user.pk)
        carol = FaceCluster.objects.get(faces__file__name="carol-1.png")
        FaceCluster.objects.filter(pk__in=[self.alice.pk, carol.pk]).update(
            person=contact
        )

        both = library_photo(
            self.user, "both-looks.png", (ALICE, (20, 50, 100)), (CAROL, (250, 50, 100))
        )

        clusters = set(
            Face.objects.filter(file=both, cluster__isnull=False).values_list(
                "cluster_id", flat=True
            )
        )
        self.assertLessEqual(len(clusters & {self.alice.pk, carol.pk}), 1)


class MergeNamedTests(FaceApiTestCase):
    def setUp(self):
        super().setUp()
        self.ann = create_person(owner=self.user, display_name="Ann")
        self.bea = create_person(owner=self.user, display_name="Bea")
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=self.ann)
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=self.bea)

    def merge(self, **extra):
        return self.client.post(
            f"{CLUSTERS}/{self.alice.pk}/merge",
            {"clusters": [str(self.bob.pk)], **extra},
            content_type="application/json",
        )

    def test_merging_two_names_asks_which_one_to_keep(self):
        response = self.merge()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(set(response.json()), {"detail", "persons"})
        self.assertCountEqual(
            response.json()["persons"],
            [
                {"uuid": str(self.ann.pk), "name": "Ann"},
                {"uuid": str(self.bea.pk), "name": "Bea"},
            ],
        )
        self.assertTrue(FaceCluster.objects.filter(pk=self.bob.pk).exists())

    def test_a_name_that_is_none_of_theirs_is_refused_the_same_way(self):
        zoe = create_person(owner=self.user, display_name="Zoe")

        response = self.merge(person=str(zoe.pk))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            sorted(p["name"] for p in response.json()["persons"]), ["Ann", "Bea"]
        )
        self.assertTrue(FaceCluster.objects.filter(pk=self.bob.pk).exists())

    def test_the_chosen_name_is_kept(self):
        response = self.merge(person=str(self.bea.pk))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["person"], {"uuid": str(self.bea.pk), "name": "Bea"}
        )

    def test_a_single_name_carries_over(self):
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=None)

        response = self.merge()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["person"]["name"], "Bea")

    def _refused_person(self, person):
        response = self.merge(person=str(person))

        self.assertEqual(
            (response.status_code, response.json()),
            (400, {"person": ["None of these groups is named after this person."]}),
        )
        self.assertTrue(FaceCluster.objects.filter(pk=self.bob.pk).exists())

    def test_a_name_none_of_them_carries_is_refused_on_its_field(self):
        zoe = create_person(owner=self.user, display_name="Zoe")
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=None)

        self._refused_person(zoe.pk)

        FaceCluster.objects.filter(pk=self.alice.pk).update(person=None)

        self._refused_person(zoe.pk)


class MergeOutOfReachNamesTests(FaceApiTestCase):
    """Clusters named after contacts of a group the user has left read as
    unnamed: a merge never asks about a name it cannot show."""

    def setUp(self):
        super().setUp()
        self.group = Group.objects.create(name="Family")
        self.ann = create_person(group=self.group, display_name="Ann")
        self.bea = create_person(group=self.group, display_name="Bea")

    def name(self, alice, bob):
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=alice)
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=bob)

    def merge(self, **extra):
        return self.post(
            f"{CLUSTERS}/{self.alice.pk}/merge",
            {"clusters": [str(self.bob.pk)], **extra},
        )

    def assert_merged(self, response, person):
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(FaceCluster.objects.filter(pk=self.bob.pk).exists())
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.person_id, person.pk)

    def test_two_names_out_of_reach_merge_under_the_targets(self):
        self.name(self.ann, self.bea)

        response = self.merge()

        self.assert_merged(response, self.ann)
        self.assertIsNone(response.json()["person"])

    def test_a_source_name_out_of_reach_carries_over_to_an_unnamed_target(self):
        self.name(None, self.bea)

        self.assert_merged(self.merge(), self.bea)

    def test_the_name_the_user_sees_wins(self):
        zoe = create_person(owner=self.user, display_name="Zoe")
        self.name(self.ann, zoe)

        response = self.merge()

        self.assert_merged(response, zoe)
        self.assertEqual(response.json()["person"]["name"], "Zoe")

    def test_asking_for_a_name_out_of_reach_answers_like_an_unknown_one(self):
        self.name(self.ann, self.bea)

        hidden = self.merge(person=str(self.ann.pk))
        absent = self.merge(person=str(uuid.uuid4()))

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )


class MergeRejectionsTests(FaceApiTestCase):
    def test_a_face_taken_out_of_a_merged_cluster_never_joins_the_result(self):
        face = self.face("bob.png")
        hide_face(face)
        merge_clusters(self.alice, [self.bob])
        unhide_face(face)

        # Even against its own look-alikes, which the merged cluster now holds.
        assign_faces(self.user.pk, [face.pk])

        face.refresh_from_db()
        self.assertIsNone(face.cluster_id)
        self.assertEqual(face.rejected_cluster_id, self.alice.pk)

    def test_a_face_the_user_moved_into_the_target_is_not_rejected_from_it(self):
        face = self.face("bob.png")
        reject_face(face)
        confirm_face(face, self.alice)

        merge_clusters(self.alice, [self.bob])

        face.refresh_from_db()
        self.assertEqual(face.cluster_id, self.alice.pk)
        self.assertIsNone(face.rejected_cluster_id)


class MergeIntoPersonTests(FaceApiTestCase):
    def test_a_target_taking_a_name_never_puts_that_person_twice_in_a_photo(self):
        # Bea is the Bob cluster (it has a face in pair.png) and a Carol one.
        # Merging that Carol cluster into the unnamed Alice cluster names it
        # Bea too, and the Alice cluster also has a face in pair.png.
        bea = create_person(owner=self.user, display_name="Bea")
        library_photo(self.user, "carol.png", (CAROL, (40, 50, 100)))
        cluster_owner(self.user.pk)
        carol = FaceCluster.objects.get(faces__file__name="carol.png")
        FaceCluster.objects.filter(pk__in=[self.bob.pk, carol.pk]).update(person=bea)

        response = self.client.post(
            f"{CLUSTERS}/{self.alice.pk}/merge",
            {"clusters": [str(carol.pk)]},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        in_pair = Face.objects.filter(
            file=self.photos["pair.png"], cluster__person=bea
        ).count()
        self.assertEqual(in_pair, 1)


class MergeCoverTests(FaceApiTestCase):
    """Merging an unnamed cluster into a person keeps the person's face."""

    def setUp(self):
        super().setUp()
        self.bea = create_person(owner=self.user, display_name="Bea")
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=self.bea)

    def merge_bob_into_alice(self):
        return self.client.post(
            f"{CLUSTERS}/{self.alice.pk}/merge",
            {"clusters": [str(self.bob.pk)]},
            content_type="application/json",
        )

    def test_the_persons_automatic_cover_is_kept(self):
        cover = self.face("bob.png")
        FaceCluster.objects.filter(pk=self.bob.pk).update(cover=cover)

        response = self.merge_bob_into_alice()

        self.assertEqual(response.status_code, 200)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.cover_id, cover.pk)
        self.assertIsNone(self.alice.cover_chosen_at)

    def test_a_cover_the_user_picked_stays_picked(self):
        cover = self.face("bob.png")
        picked_at = timezone.now()
        FaceCluster.objects.filter(pk=self.bob.pk).update(
            cover=cover, cover_chosen_at=picked_at
        )

        self.merge_bob_into_alice()

        self.alice.refresh_from_db()
        self.assertEqual(self.alice.cover_id, cover.pk)
        self.assertEqual(self.alice.cover_chosen_at, picked_at)

    def test_the_persons_cover_wins_a_photo_both_clusters_are_in(self):
        cover = self.face("pair.png", self.bob)
        FaceCluster.objects.filter(pk=self.bob.pk).update(cover=cover)

        self.merge_bob_into_alice()

        self.alice.refresh_from_db()
        self.assertEqual(self.alice.cover_id, cover.pk)
        self.assertEqual(
            Face.objects.filter(file=self.photos["pair.png"], cluster=self.alice)
            .get()
            .pk,
            cover.pk,
        )

    def test_naming_a_larger_cluster_after_the_person_keeps_their_face(self):
        # The Alice cluster (3 photos) is larger than Bea's only one (2): the
        # card would show its cover once both are Bea.
        response = self.client.patch(
            f"{CLUSTERS}/{self.alice.pk}",
            {"person": str(self.bea.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        (card,) = person_cards(user_face_clusters(self.user))
        self.assertEqual(card.cover_cluster.pk, self.bob.pk)

    def test_naming_a_cluster_after_its_own_person_changes_no_cover(self):
        FaceCluster.objects.filter(pk=self.alice.pk).update(
            person=self.bea, cover_chosen_at=timezone.now()
        )

        response = self.client.patch(
            f"{CLUSTERS}/{self.alice.pk}",
            {"person": str(self.bea.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        (card,) = person_cards(user_face_clusters(self.user))
        self.assertEqual(card.cover_cluster.pk, self.alice.pk)
        self.bob.refresh_from_db()
        self.assertIsNone(self.bob.cover_chosen_at)

    def test_merging_into_a_person_keeps_their_cover(self):
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=None)
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=self.bea)
        self.alice.refresh_from_db()
        cover = self.alice.cover_id

        self.merge_bob_into_alice()

        self.alice.refresh_from_db()
        self.assertEqual(self.alice.cover_id, cover)


class PersonsEndpointTests(FaceApiTestCase):
    def test_lists_named_people_with_every_cluster_counted(self):
        contact = create_person(owner=self.user, display_name="Alice")
        library_photo(self.user, "carol.png", (CAROL, (40, 50, 100)))
        cluster_owner(self.user.pk)
        carol = FaceCluster.objects.get(faces__file__name="carol.png")
        FaceCluster.objects.filter(pk__in=[self.alice.pk, carol.pk]).update(
            person=contact
        )

        (alice,) = self.client.get(PERSONS).json()

        self.assertEqual(
            set(alice),
            {"uuid", "name", "photo_count", "cover_url", "clusters", "is_hidden"},
        )
        self.assertEqual((alice["uuid"], alice["name"]), (str(contact.pk), "Alice"))
        self.assertEqual(alice["photo_count"], 4)
        self.assertCountEqual(
            alice["clusters"], [{"uuid": str(self.alice.pk)}, {"uuid": str(carol.pk)}]
        )
        self.assertFalse(alice["is_hidden"])
        self.alice.refresh_from_db()
        self.assertEqual(
            alice["cover_url"], f"/api/v1/photos/faces/{self.alice.cover_id}/crop"
        )

    def test_a_person_is_hidden_once_every_cluster_of_theirs_is(self):
        contact = create_person(owner=self.user, display_name="Alice")
        FaceCluster.objects.filter(pk__in=[self.alice.pk, self.bob.pk]).update(
            person=contact, hidden=True
        )

        (alice,) = self.client.get(PERSONS).json()
        self.assertTrue(alice["is_hidden"])

        FaceCluster.objects.filter(pk=self.bob.pk).update(hidden=False)

        (alice,) = self.client.get(PERSONS).json()
        self.assertFalse(alice["is_hidden"])

    def test_a_search_offers_contacts_without_a_cluster_too(self):
        create_person(owner=self.user, display_name="Alicia")

        results = self.client.get(PERSONS, {"q": "ali"}).json()

        self.assertEqual([r["name"] for r in results], ["Alicia"])
        self.assertEqual(
            (results[0]["photo_count"], results[0]["cover_url"]), (0, None)
        )
        self.assertEqual((results[0]["clusters"], results[0]["is_hidden"]), ([], False))

    def test_a_search_ignores_accents_on_either_side(self):
        create_person(owner=self.user, display_name="Hélène")
        create_person(owner=self.user, display_name="Jose")

        def names(query):
            return [r["name"] for r in self.client.get(PERSONS, {"q": query}).json()]

        self.assertEqual(names("helene"), ["Hélène"])
        self.assertEqual(names("JOSÉ"), ["Jose"])

    def test_an_empty_picker_lists_named_people_then_every_other_contact(self):
        contact = create_person(owner=self.user, display_name="Zoé")
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=contact)
        create_person(owner=self.user, display_name="bruno")
        create_person(owner=self.user, display_name="Albert")

        results = self.client.get(PERSONS, {"include_contacts": "true"}).json()

        self.assertEqual([r["name"] for r in results], ["Zoé", "Albert", "bruno"])
        self.assertEqual([r["photo_count"] for r in results], [3, 0, 0])
        self.assertEqual([r["name"] for r in self.client.get(PERSONS).json()], ["Zoé"])
        without = self.client.get(PERSONS, {"include_contacts": "false"}).json()
        self.assertEqual([r["name"] for r in without], ["Zoé"])

    def test_an_unreadable_include_contacts_is_refused(self):
        response = self.client.get(PERSONS, {"include_contacts": "maybe"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["include_contacts"])

    def test_other_users_contacts_are_not_offered(self):
        other = User.objects.create_user(username="eve", password="p")
        create_person(owner=other, display_name="Alicia")

        self.assertEqual(self.client.get(PERSONS, {"q": "ali"}).json(), [])


class AvatarTests(FaceApiTestCase):
    def test_the_cover_becomes_the_contact_photo(self):
        contact = create_person(owner=self.user, display_name="Alice")
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=contact)

        response = self.client.post(f"{CLUSTERS}/{self.alice.pk}/use-cover-as-avatar")

        self.assertEqual((response.status_code, response.content), (204, b""))
        contact.refresh_from_db()
        self.assertTrue(contact.has_avatar)
        self.assertTrue(default_storage.exists(avatar_path(contact)))

    @patch(
        "workspace.photos.services.face_people.save_avatar",
        side_effect=OSError("broken crop"),
    )
    def test_the_explicit_action_does_not_swallow_a_failing_photo(self, _save):
        contact = create_person(owner=self.user, display_name="Alice")
        FaceCluster.objects.filter(pk=self.alice.pk).update(person=contact)

        with self.assertRaises(OSError):
            self.client.post(f"{CLUSTERS}/{self.alice.pk}/use-cover-as-avatar")

    def test_naming_after_an_existing_contact_leaves_their_photo_alone(self):
        contact = create_person(owner=self.user, display_name="Alice")

        _patch(self.client, f"{CLUSTERS}/{self.alice.pk}", {"person": str(contact.pk)})

        contact.refresh_from_db()
        self.assertFalse(contact.has_avatar)

    def test_an_unnamed_cluster_has_no_contact_to_give_it_to(self):
        response = self.client.post(f"{CLUSTERS}/{self.bob.pk}/use-cover-as-avatar")

        self.assertEqual(
            (response.status_code, response.json()),
            (409, {"detail": "Name this group after a contact first."}),
        )

    def test_a_cluster_without_a_cover_has_nothing_to_give(self):
        contact = create_person(owner=self.user, display_name="Bob")
        FaceCluster.objects.filter(pk=self.bob.pk).update(person=contact, cover=None)

        response = self.client.post(f"{CLUSTERS}/{self.bob.pk}/use-cover-as-avatar")

        self.assertEqual(
            (response.status_code, response.json()),
            (409, {"detail": "This person has no face picture to use yet."}),
        )
        contact.refresh_from_db()
        self.assertFalse(contact.has_avatar)


class ClusterListQueryTests(FaceApiTestCase):
    def _queries(self):
        # Warmed up first: the first request of a session records presence.
        self.client.get(CLUSTERS)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(CLUSTERS).status_code, 200)
        return len(queries)

    def test_naming_clusters_adds_no_query_per_cluster(self):
        FaceCluster.objects.filter(pk=self.alice.pk).update(
            person=create_person(owner=self.user, display_name="Ann")
        )
        one_named = self._queries()
        FaceCluster.objects.filter(pk=self.bob.pk).update(
            person=create_person(owner=self.user, display_name="Bea")
        )

        self.assertEqual(self._queries(), one_named)


class UnreachableContactTests(FaceApiTestCase):
    """A cluster named after a contact its owner can no longer see - moved to
    another address book, or kept in a group the owner left - reads as
    unnamed, and its avatar action writes nothing to that contact."""

    PRIVATE_NAME = "Victim private name"

    def setUp(self):
        super().setUp()
        self.team = Group.objects.create(name="Team")
        self.victim = User.objects.create_user(username="victim", password="p")
        self.user.groups.add(self.team)
        self.victim.groups.add(self.team)
        self.contact = create_person(group=self.team, display_name="Shared contact")
        response = _patch(
            self.client, f"{CLUSTERS}/{self.alice.pk}", {"person": str(self.contact.pk)}
        )
        self.assertEqual(response.status_code, 200)

    def _move_to_victim(self):
        move_to_scope(self.contact, owner=self.victim)
        update_person(self.contact, display_name=self.PRIVATE_NAME)

    def _cluster_json(self):
        (cluster,) = [
            c
            for c in self.client.get(CLUSTERS).json()
            if c["uuid"] == str(self.alice.pk)
        ]
        return cluster

    def test_the_cluster_list_reads_a_moved_contact_as_unnamed(self):
        self._move_to_victim()

        cluster = self._cluster_json()
        detail = self.client.get(f"{CLUSTERS}/{self.alice.pk}").json()

        self.assertIsNone(cluster["person"])
        self.assertIsNone(detail["person"])

    def test_the_cluster_list_reads_a_left_groups_contact_as_unnamed(self):
        self.user.groups.remove(self.team)

        cluster = self._cluster_json()

        self.assertIsNone(cluster["person"])

    def test_the_persons_endpoint_leaves_a_moved_contact_out(self):
        self._move_to_victim()

        for params in ({}, {"include_contacts": "true"}):
            body = self.client.get(PERSONS, params).content.decode()
            self.assertNotIn(self.PRIVATE_NAME, body)
            self.assertNotIn(str(self.contact.pk), body)

    def test_the_photo_pages_read_a_moved_contact_as_unnamed(self):
        self._move_to_victim()

        for url, params in (
            ("/photos/people", {}),
            ("/photos/people/review", {}),
            ("/photos", {"cluster": str(self.alice.pk)}),
            ("/photos/people/faces", {"cluster": str(self.alice.pk)}),
        ):
            response = self.client.get(url, params)
            self.assertEqual(response.status_code, 200, url)
            self.assertNotContains(response, self.PRIVATE_NAME)
            self.assertNotContains(response, str(self.contact.pk))

    def test_the_people_page_counts_the_cluster_as_unnamed(self):
        self._move_to_victim()

        response = self.client.get("/photos/people")

        self.assertEqual(response.context["named"], [])
        self.assertIn(
            str(self.alice.pk), [card["uuid"] for card in response.context["unnamed"]]
        )

    def test_search_does_not_find_a_moved_contact(self):
        self._move_to_victim()

        self.assertEqual(search_people("victim", self.user, 10), [])
        self.assertEqual(search_people("shared", self.user, 10), [])

    def test_the_avatar_action_refuses_a_moved_contact(self):
        self._move_to_victim()

        response = self.client.post(f"{CLUSTERS}/{self.alice.pk}/use-cover-as-avatar")

        self.assertEqual(response.status_code, 409)
        self.assertIn("detail", response.json())
        self.contact.refresh_from_db()
        self.assertFalse(self.contact.has_avatar)
        self.assertFalse(default_storage.exists(avatar_path(self.contact)))

    def test_the_avatar_action_refuses_a_left_groups_contact(self):
        self.user.groups.remove(self.team)

        response = self.client.post(f"{CLUSTERS}/{self.alice.pk}/use-cover-as-avatar")

        self.assertEqual(response.status_code, 409)
        self.assertIn("detail", response.json())
        self.contact.refresh_from_db()
        self.assertFalse(self.contact.has_avatar)

    def test_rejoining_the_group_brings_the_name_back(self):
        self.user.groups.remove(self.team)
        self.user.groups.add(self.team)

        self.assertEqual(
            self._cluster_json()["person"],
            {"uuid": str(self.contact.pk), "name": "Shared contact"},
        )

    def test_a_cluster_named_after_a_contact_out_of_reach_is_not_listed_under_it(self):
        self._move_to_victim()

        def uuids(person):
            return [
                c["uuid"] for c in self.client.get(CLUSTERS, {"person": person}).json()
            ]

        self.assertEqual(uuids(str(self.contact.pk)), [])
        self.assertIn(str(self.alice.pk), uuids("none"))


class CoverOutOfLibraryTests(FaceApiTestCase):
    """A cover the user picked stays the cover when its photo goes to the
    trash or into quarantine, but its crop no longer leaves the library:
    "Use as contact photo" would otherwise hand it to every member of the
    group holding the contact."""

    def setUp(self):
        super().setUp()
        self.team = Group.objects.create(name="Team")
        self.user.groups.add(self.team)
        self.contact = create_person(group=self.team, display_name="Shared contact")
        self.cover = self.face("alice-1.png")
        response = _patch(
            self.client,
            f"{CLUSTERS}/{self.alice.pk}",
            {"person": str(self.contact.pk), "cover": str(self.cover.pk)},
        )
        self.assertEqual(response.status_code, 200)

    def _assert_refused(self):
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.cover_id, self.cover.pk)

        response = self.client.post(f"{CLUSTERS}/{self.alice.pk}/use-cover-as-avatar")

        self.assertEqual(response.status_code, 409)
        self.assertIn("detail", response.json())
        self.contact.refresh_from_db()
        self.assertFalse(self.contact.has_avatar)
        self.assertFalse(default_storage.exists(avatar_path(self.contact)))

    def test_the_avatar_action_refuses_a_trashed_cover(self):
        trash.soft_delete(self.photos["alice-1.png"], acting_user=self.user)

        self._assert_refused()

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_the_avatar_action_refuses_a_quarantined_cover(self):
        photo = self.photos["alice-1.png"]
        FileScan.objects.create(
            file=photo,
            status=FileScan.Status.INFECTED,
            content_hash=photo.content_hash,
            scanned_at=timezone.now(),
        )

        self._assert_refused()
