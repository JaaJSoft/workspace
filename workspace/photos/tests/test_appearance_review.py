import json
import uuid

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from workspace.people.models import Person
from workspace.photos.models import Appearance
from workspace.photos.queries import person_photos
from workspace.photos.services import appearance_review
from workspace.photos.services.appearance_review import (
    ALREADY_IN_PHOTO,
    NO_FACE,
    NO_SUGGESTION,
    outfit_suggestions,
)
from workspace.photos.services.undo_tokens import UndoExpired

from .appearances import RED, appearances_on, contact, named_face, photo_at, seen
from .faces import FacesTestMixin, opt_in

User = get_user_model()

BATCH = "/api/v1/photos/appearances/batch"
UNDO = "/api/v1/photos/appearances/undo"
APPEARANCE_KEYS = {
    "uuid",
    "media",
    "box",
    "person",
    "suggested_person",
    "is_hidden",
    "crop_url",
}


@appearances_on
class OutfitReviewTests(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        opt_in(self.user)
        self.lea = contact(self.user, "Léa")
        self.noah = contact(self.user, "Noah")
        lea_photo = photo_at(self.user, "lea.jpg")
        named_face(self.user, lea_photo, self.lea)
        self.back = photo_at(self.user, "back.jpg", 1)
        self.row = seen(
            self.user,
            self.back,
            RED,
            suggested_person=self.lea,
            suggestion_distance=0.01,
        )

    def test_a_card_per_person_the_clothes_suggest_nearest_first(self):
        further = seen(
            self.user,
            photo_at(self.user, "back-2.jpg", 2),
            RED,
            suggested_person=self.lea,
            suggestion_distance=0.04,
        )

        (outfits,) = outfit_suggestions(self.user)

        self.assertEqual(outfits.card.person, self.lea)
        self.assertEqual(outfits.appearance_ids, (self.row.pk, further.pk))
        self.assertEqual(outfits.total, 2)

    def test_answered_people_leave_the_review(self):
        seen(self.user, photo_at(self.user, "said.jpg", 2), RED, person=self.lea)
        seen(
            self.user,
            photo_at(self.user, "hidden.jpg", 3),
            RED,
            suggested_person=self.lea,
            hidden=True,
        )

        (outfits,) = outfit_suggestions(self.user)

        self.assertEqual(outfits.appearance_ids, (self.row.pk,))

    def test_saying_yes_makes_the_photo_the_persons(self):
        result = appearance_review.apply(
            self.user, "confirm", [self.row], person=self.lea
        )

        self.assertEqual(result.done, [self.row.pk])
        self.row.refresh_from_db()
        self.assertEqual(self.row.person_id, self.lea.pk)
        self.assertIsNone(self.row.suggested_person_id)
        self.assertIn(self.back, person_photos(self.user, self.lea))

    def test_saying_no_never_suggests_them_again(self):
        appearance_review.apply(self.user, "reject", [self.row], person=self.lea)

        self.row.refresh_from_db()
        self.assertEqual(self.row.rejected_person_id, self.lea.pk)
        self.assertIsNone(self.row.suggested_person_id)
        self.assertNotIn(self.back, person_photos(self.user, self.lea))

    def test_hiding_leaves_nobody_to_name(self):
        appearance_review.apply(self.user, "hide", [self.row])

        self.row.refresh_from_db()
        self.assertTrue(self.row.hidden)
        self.assertEqual(outfit_suggestions(self.user), [])

    def test_someone_else_with_faces_in_the_library_can_be_picked(self):
        named_face(self.user, photo_at(self.user, "noah.jpg", 2), self.noah)

        appearance_review.apply(self.user, "assign", [self.row], person=self.noah)

        self.row.refresh_from_db()
        self.assertEqual(self.row.person_id, self.noah.pk)

    def test_a_contact_with_no_face_in_the_library_cannot_be_picked(self):
        result = appearance_review.apply(
            self.user, "assign", [self.row], person=self.noah
        )

        self.assertEqual(result.skipped, [(self.row.pk, NO_FACE)])
        self.assertIsNone(result.undo)
        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)

    def test_an_answer_about_someone_no_longer_suggested_is_left_unsaid(self):
        # Suggested Noah since the card showing Lea was loaded.
        Appearance.objects.filter(pk=self.row.pk).update(suggested_person=self.noah)
        self.row.refresh_from_db()

        confirmed = appearance_review.apply(
            self.user, "confirm", [self.row], person=self.lea
        )
        rejected = appearance_review.apply(
            self.user, "reject", [self.row], person=self.lea
        )

        self.assertEqual(confirmed.skipped, [(self.row.pk, NO_SUGGESTION)])
        self.assertEqual(rejected.skipped, [(self.row.pk, NO_SUGGESTION)])
        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)
        self.assertIsNone(self.row.rejected_person_id)
        self.assertEqual(self.row.suggested_person_id, self.noah.pk)

    def someone_else_wears(self, person):
        """*person*'s face in the back photo, on another person's head."""
        named_face(self.user, self.back, person, box=(0.65, 0.1, 0.1, 0.1))
        seen(self.user, self.back, RED, box=(0.6, 0.08, 0.3, 0.8))

    def test_a_person_already_in_the_photo_is_left_as_they_were(self):
        self.someone_else_wears(self.lea)

        result = appearance_review.apply(
            self.user, "confirm", [self.row], person=self.lea
        )

        self.assertEqual(result.skipped, [(self.row.pk, ALREADY_IN_PHOTO)])
        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)

    def test_a_person_confirmed_as_someone_already_there_is_not_asked_again(self):
        self.someone_else_wears(self.lea)

        result = appearance_review.apply(
            self.user, "confirm", [self.row], person=self.lea
        )

        self.row.refresh_from_db()
        self.assertEqual(self.row.rejected_person_id, self.lea.pk)
        self.assertIsNone(self.row.suggested_person_id)
        self.assertTrue(self.row.hidden)
        self.assertEqual(outfit_suggestions(self.user), [])
        self.assertEqual(appearance_review.undo(self.user, result.undo), [self.row.pk])
        self.row.refresh_from_db()
        self.assertEqual(self.row.suggested_person_id, self.lea.pk)
        self.assertIsNone(self.row.rejected_person_id)
        self.assertFalse(self.row.hidden)

    def test_a_person_assigned_to_someone_already_there_is_not_asked_again(self):
        noah_photo = photo_at(self.user, "noah.jpg", 2)
        named_face(self.user, noah_photo, self.noah)
        self.someone_else_wears(self.noah)

        result = appearance_review.apply(
            self.user, "assign", [self.row], person=self.noah
        )

        self.assertEqual(result.skipped, [(self.row.pk, ALREADY_IN_PHOTO)])
        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)
        self.assertEqual(self.row.rejected_person_id, self.lea.pk)
        self.assertEqual(outfit_suggestions(self.user), [])
        self.assertEqual(appearance_review.undo(self.user, result.undo), [self.row.pk])
        self.row.refresh_from_db()
        self.assertEqual(self.row.suggested_person_id, self.lea.pk)

    def test_a_person_with_no_suggestion_assigned_to_someone_already_there(self):
        named_face(self.user, photo_at(self.user, "noah.jpg", 2), self.noah)
        self.someone_else_wears(self.noah)
        Appearance.objects.filter(pk=self.row.pk).update(suggested_person=None)
        self.row.refresh_from_db()

        result = appearance_review.apply(
            self.user, "assign", [self.row], person=self.noah
        )

        self.assertEqual(result.skipped, [(self.row.pk, ALREADY_IN_PHOTO)])
        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)
        # Set apart from Noah, and never asked about again.
        self.assertEqual(self.row.rejected_person_id, self.noah.pk)
        self.assertTrue(self.row.hidden)
        self.assertEqual(appearance_review.undo(self.user, result.undo), [self.row.pk])
        self.row.refresh_from_db()
        self.assertIsNone(self.row.rejected_person_id)
        self.assertFalse(self.row.hidden)

    def test_moving_someone_to_a_person_already_there_unnames_them(self):
        named_face(self.user, photo_at(self.user, "noah.jpg", 2), self.noah)
        self.someone_else_wears(self.noah)
        # Said to be Léa, then moved to Noah from her page.
        Appearance.objects.filter(pk=self.row.pk).update(
            person=self.lea, suggested_person=None
        )
        self.row.refresh_from_db()

        result = appearance_review.apply(
            self.user, "assign", [self.row], person=self.noah
        )

        self.assertEqual(result.skipped, [(self.row.pk, ALREADY_IN_PHOTO)])
        self.row.refresh_from_db()
        # Hidden, and no longer teaching anybody Léa's clothes.
        self.assertTrue(self.row.hidden)
        self.assertIsNone(self.row.person_id)
        self.assertEqual(appearance_review.undo(self.user, result.undo), [self.row.pk])
        self.row.refresh_from_db()
        self.assertEqual(self.row.person_id, self.lea.pk)
        self.assertFalse(self.row.hidden)

    def test_a_face_on_nobodys_head_may_be_theirs(self):
        # Léa crouching beside someone: her face is on no head.
        named_face(self.user, self.back, self.lea, box=(0.15, 0.6, 0.1, 0.12))
        seen(self.user, self.back, RED, box=(0.6, 0.08, 0.3, 0.8))

        result = appearance_review.apply(
            self.user, "confirm", [self.row], person=self.lea
        )

        self.assertEqual(result.done, [self.row.pk])
        self.row.refresh_from_db()
        self.assertEqual(self.row.person_id, self.lea.pk)

    def test_two_people_of_one_photo_are_not_both_the_same_person(self):
        named_face(self.user, self.back, self.noah, box=(0.15, 0.6, 0.1, 0.12))
        other = seen(self.user, self.back, RED, box=(0.6, 0.08, 0.3, 0.8))
        Appearance.objects.filter(pk=self.row.pk).update(suggested_person=None)
        self.row.refresh_from_db()

        result = appearance_review.apply(
            self.user, "assign", [self.row, other], person=self.noah
        )

        self.assertEqual(result.done, [self.row.pk])
        self.assertEqual(result.skipped, [(other.pk, ALREADY_IN_PHOTO)])

    def test_undo_puts_the_answers_back(self):
        result = appearance_review.apply(
            self.user, "confirm", [self.row], person=self.lea
        )

        self.assertEqual(appearance_review.undo(self.user, result.undo), [self.row.pk])

        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)
        self.assertEqual(self.row.suggested_person_id, self.lea.pk)
        self.assertAlmostEqual(self.row.suggestion_distance, 0.01)
        with self.assertRaises(UndoExpired):
            appearance_review.undo(self.user, result.undo)

    def test_an_undo_is_the_users_own(self):
        result = appearance_review.apply(
            self.user, "confirm", [self.row], person=self.lea
        )
        bob = User.objects.create_user(username="bob", password="p")

        with self.assertRaises(UndoExpired):
            appearance_review.undo(bob, result.undo)


@appearances_on
class AppearanceApiTests(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        opt_in(self.user)
        self.lea = contact(self.user, "Léa")
        named_face(self.user, photo_at(self.user, "lea.jpg"), self.lea)
        self.row = seen(
            self.user,
            photo_at(self.user, "back.jpg", 1),
            RED,
            suggested_person=self.lea,
            suggestion_distance=0.01,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def batch(self, action, rows, client=None, **data):
        body = {"action": action, "uuids": [str(row.pk) for row in rows]}
        if data:
            body["data"] = data
        return (client or self.client).post(BATCH, body, format="json")

    def undo(self, token):
        return self.client.post(UNDO, {"token": token}, format="json")

    def test_a_batch_answers_for_the_users_people(self):
        response = self.batch("confirm", [self.row], person=str(self.lea.pk))

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(set(result), {"changed", "skipped", "undo_token"})
        (changed,) = result["changed"]
        self.assertEqual(set(changed), APPEARANCE_KEYS)
        self.assertEqual(changed["uuid"], str(self.row.pk))
        self.assertEqual(changed["media"], {"uuid": str(self.row.file_id)})
        self.assertEqual(changed["person"], {"uuid": str(self.lea.pk), "name": "Léa"})
        self.assertEqual(set(changed["box"]), {"x", "y", "width", "height"})
        self.assertFalse(changed["is_hidden"])
        self.assertEqual(
            changed["crop_url"], f"/api/v1/photos/appearances/{self.row.pk}/crop"
        )
        self.assertEqual(result["skipped"], [])
        self.assertIsInstance(result["undo_token"], str)
        self.row.refresh_from_db()
        self.assertEqual(self.row.person_id, self.lea.pk)

    def test_an_answer_that_cannot_be_taken_is_skipped_with_its_reason(self):
        Appearance.objects.filter(pk=self.row.pk).update(suggested_person=None)

        response = self.batch("confirm", [self.row], person=str(self.lea.pk))

        self.assertEqual(
            response.json(),
            {
                "changed": [],
                "skipped": [{"uuid": str(self.row.pk), "reason": "unavailable"}],
                "undo_token": None,
            },
        )

    def test_another_users_people_refuse_the_batch_like_unknown_ones(self):
        bob = User.objects.create_user(username="bob", password="p")
        opt_in(bob)
        client = APIClient()
        client.force_authenticate(bob)
        their_lea = contact(bob, "Léa")
        nothing = uuid.uuid4()

        hidden = self.batch("confirm", [self.row], client, person=str(their_lea.pk))
        absent = client.post(
            BATCH,
            {
                "action": "confirm",
                "uuids": [str(nothing)],
                "data": {"person": str(their_lea.pk)},
            },
            format="json",
        )

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.json(),
            {"uuids": [f"Item {self.row.pk} does not exist or is out of your reach."]},
        )
        self.assertEqual(
            hidden.content.decode().replace(str(self.row.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)

    def test_assign_needs_a_contact_the_user_can_see(self):
        stranger = contact(User.objects.create_user(username="bob", password="p"), "X")
        nothing = uuid.uuid4()

        hidden = self.batch("assign", [self.row], person=str(stranger.pk))
        absent = self.batch("assign", [self.row], person=str(nothing))

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            hidden.content.decode().replace(str(stranger.pk), "X"),
            absent.content.decode().replace(str(nothing), "X"),
        )
        self.row.refresh_from_db()
        self.assertIsNone(self.row.person_id)

    def test_confirm_names_the_person_it_confirms(self):
        for action in ("confirm", "reject", "assign"):
            response = self.batch(action, [self.row])

            self.assertEqual(response.status_code, 400, action)
            self.assertEqual(list(response.json()), ["data"])

    def test_an_answer_names_no_contact_the_user_can_no_longer_see(self):
        noah = contact(self.user, "Noah")
        Appearance.objects.filter(pk=self.row.pk).update(person=noah)
        token = self.batch("hide", [self.row]).json()["undo_token"]
        bob = User.objects.create_user(username="bob", password="p")
        Person.objects.filter(pk__in=[self.lea.pk, noah.pk]).update(owner=bob)

        response = self.undo(token)

        self.assertEqual(response.status_code, 200)
        (restored,) = response.json()
        self.assertIsNone(restored["person"])
        self.assertIsNone(restored["suggested_person"])
        self.row.refresh_from_db()
        self.assertEqual(
            (self.row.person_id, self.row.suggested_person_id), (noah.pk, self.lea.pk)
        )

    def test_hide_names_nobody(self):
        response = self.batch("hide", [self.row])

        self.assertEqual(response.status_code, 200)
        (changed,) = response.json()["changed"]
        self.assertTrue(changed["is_hidden"])
        self.assertIsNone(changed["person"])
        self.assertIsNone(changed["suggested_person"])

    def test_malformed_batches(self):
        row = str(self.row.pk)
        for body, field in (
            ({"uuids": [row]}, "action"),
            ({"action": "unhide", "uuids": [row]}, "action"),
            ({"action": "hide"}, "uuids"),
            ({"action": "hide", "uuids": []}, "uuids"),
            ({"action": "hide", "uuids": ["nope"]}, "uuids"),
            ({"action": "hide", "uuids": [row, row]}, "uuids"),
            ({"action": "assign", "uuids": [row], "data": {"person": "x"}}, "data"),
        ):
            response = self.client.post(BATCH, body, format="json")

            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(list(response.json()), [field], body)

    def test_the_undo_endpoint_puts_them_back(self):
        token = self.batch("hide", [self.row]).json()["undo_token"]

        response = self.undo(token)

        self.assertEqual(response.status_code, 200)
        (restored,) = response.json()
        self.assertEqual(set(restored), APPEARANCE_KEYS)
        self.assertEqual(
            (restored["uuid"], restored["is_hidden"]), (str(self.row.pk), False)
        )
        again = self.undo(token)
        self.assertEqual(
            (again.status_code, again.json()), (410, {"detail": "Too late to undo."})
        )

    def test_an_undo_needs_its_token(self):
        response = self.client.post(UNDO, {}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("token", response.json())

    def test_the_crop_is_served_to_its_owner_only(self):
        self.row.crop = default_storage.save(
            f"faces/{self.user.pk}/{self.row.pk}.webp", ContentFile(b"webp")
        )
        self.row.save(update_fields=["crop"])
        url = f"/api/v1/photos/appearances/{self.row.pk}/crop"

        self.assertEqual(self.client.get(url).status_code, 200)
        bob = User.objects.create_user(username="bob", password="p")
        opt_in(bob)
        client = APIClient()
        client.force_authenticate(bob)
        self.assertEqual(client.get(url).status_code, 404)

    def test_the_review_page_asks_about_the_suggested_person(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("photos_ui:people_review"))

        self.assertEqual(response.status_code, 200)
        review = response.context["review"]
        (card,) = [card for card in review["cards"] if card["kind"] == "outfit"]
        self.assertEqual(card["guess"]["uuid"], str(self.lea.pk))
        self.assertEqual([tile["uuid"] for tile in card["faces"]], [str(self.row.pk)])
        self.assertIn(
            f"/api/v1/photos/appearances/{self.row.pk}/crop",
            card["faces"][0]["crop_url"],
        )
        json.dumps(review)
