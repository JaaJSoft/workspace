"""/api/v1/photos/media/{uuid}/similar and /api/v1/photos/media/matches: the
library ranked by likeness, through the API."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase, override_settings

from workspace.files.models import FileShare
from workspace.files.services import tree
from workspace.files.services.sharing import share_file
from workspace.photos.models import HiddenFile, PhotoEmbedding
from workspace.photos.services import similarity
from workspace.photos.services.embedding.fake import FakeEmbeddingBackend
from workspace.photos.services.photo_embeddings import QueryEmbeddingUnavailable

from .embeddings import (
    BLUE,
    DARK_RED,
    GREEN,
    RED,
    embeddings_on,
    library_photo,
    library_video,
)
from .test_media_api import MEDIA_KEYS

User = get_user_model()

MATCHES = "/api/v1/photos/media/matches"
RANKING_KEYS = MEDIA_KEYS | {
    "distance",
    "is_near_duplicate",
    "match_offset",
    "match_frame_url",
}


def similar_url(file_obj):
    return f"/api/v1/photos/media/{file_obj.pk}/similar"


def _query(text):
    """What the worker would answer for *text* (embed_query)."""
    return list(FakeEmbeddingBackend().embed_text(text))


def describing():
    return patch.object(similarity, "embed_query", side_effect=_query)


class RankingApiTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def ranked(self, url, **query):
        response = self.client.get(url, query)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def uuids(self, url, **query):
        return [row["uuid"] for row in self.ranked(url, **query)]


@embeddings_on
class SimilarMediaTests(RankingApiTestCase):
    def setUp(self):
        super().setUp()
        self.red = library_photo(self.user, "red.jpg", RED)

    def test_the_near_duplicates_first_then_the_similar_photos(self):
        dark = library_photo(self.user, "dark.jpg", DARK_RED)
        burst = library_photo(self.user, "burst.jpg", RED)
        library_photo(self.user, "blue.jpg", BLUE)

        rows = self.ranked(similar_url(self.red))

        self.assertEqual([r["uuid"] for r in rows], [str(burst.pk), str(dark.pk)])
        self.assertEqual([r["is_near_duplicate"] for r in rows], [True, False])
        self.assertLess(rows[0]["distance"], rows[1]["distance"])

    def test_a_match_carries_every_key_of_a_media_and_of_the_ranking(self):
        library_photo(self.user, "burst.jpg", RED)

        (row,) = self.ranked(similar_url(self.red))

        self.assertEqual(set(row), RANKING_KEYS)
        self.assertIsNone(row["match_offset"])
        self.assertIsNone(row["match_frame_url"])

    def test_a_video_comes_with_the_moment_that_matched(self):
        clip = library_video(
            self.user, "clip.webm", [(0.0, BLUE), (4.0, RED), (9.0, GREEN)]
        )

        (row,) = self.ranked(similar_url(self.red))

        self.assertEqual(row["uuid"], str(clip.pk))
        self.assertEqual(row["type"], "video")
        self.assertEqual(row["match_offset"], 4.0)
        frame = PhotoEmbedding.objects.get(file=clip, timestamp=4.0)
        self.assertEqual(row["match_frame_url"], f"/api/v1/photos/frames/{frame.pk}")
        self.assertEqual(self.client.get(row["match_frame_url"]).status_code, 200)

    def test_type_narrows_what_is_ranked(self):
        burst = library_photo(self.user, "burst.jpg", RED)
        clip = library_video(self.user, "clip.webm", [(2.0, RED)])

        self.assertEqual(
            self.uuids(similar_url(self.red), type="video"), [str(clip.pk)]
        )
        self.assertEqual(
            self.uuids(similar_url(self.red), type="photo"), [str(burst.pk)]
        )

    def test_scope_and_group(self):
        family = Group.objects.create(name="Family")
        family.user_set.add(self.user, self.bob)
        root = tree.create_folder(owner=self.bob, name="Family", group=family)
        in_family = library_photo(self.bob, "family.jpg", RED, parent=root)
        shared = library_photo(self.bob, "shared.jpg", RED)
        share_file(
            shared,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
        )
        mine = library_photo(self.user, "mine.jpg", RED)
        url = similar_url(self.red)

        self.assertEqual(self.uuids(url, scope="mine"), [str(mine.pk)])
        self.assertEqual(self.uuids(url, scope="shared"), [str(shared.pk)])
        self.assertEqual(self.uuids(url, group=family.pk), [str(in_family.pk)])
        self.assertEqual(self.uuids(url, group_name="family"), [str(in_family.pk)])
        self.assertEqual(
            set(self.uuids(url)), {str(mine.pk), str(shared.pk), str(in_family.pk)}
        )

    def test_never_someone_elses_photo_nor_a_hidden_one(self):
        library_photo(self.bob, "bobs.jpg", RED)
        hidden = library_photo(self.user, "hidden.jpg", RED)
        HiddenFile.objects.create(owner=self.user, file=hidden)

        self.assertEqual(self.ranked(similar_url(self.red)), [])

    def test_a_photo_the_caller_hid_can_still_be_compared(self):
        HiddenFile.objects.create(owner=self.user, file=self.red)
        burst = library_photo(self.user, "burst.jpg", RED)

        self.assertEqual(self.uuids(similar_url(self.red)), [str(burst.pk)])

    def test_a_photo_out_of_reach_answers_like_one_that_does_not_exist(self):
        bobs = library_photo(self.bob, "bobs.jpg", RED)

        hidden_answer = self.client.get(similar_url(bobs))
        absent = self.client.get(f"/api/v1/photos/media/{uuid.uuid4()}/similar")

        self.assertEqual(hidden_answer.status_code, 404)
        self.assertEqual(
            (hidden_answer.status_code, hidden_answer.content),
            (absent.status_code, absent.content),
        )

    def test_409_while_the_photo_has_not_been_analyzed(self):
        pending = library_photo(self.user, "new.jpg", RED, embed=False)

        response = self.client.get(similar_url(pending))

        self.assertEqual(response.status_code, 409)
        self.assertIn("detail", response.json())

    @override_settings(PHOTOS_EMBEDDINGS_ENABLED=False)
    def test_503_where_the_server_does_not_embed_its_photos(self):
        response = self.client.get(similar_url(self.red))

        self.assertEqual(response.status_code, 503)
        self.assertIn("detail", response.json())

    def test_an_unknown_type_is_refused(self):
        response = self.client.get(similar_url(self.red), {"type": "song"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["type"])

    def test_login_required(self):
        self.client.logout()

        self.assertIn(self.client.get(similar_url(self.red)).status_code, (401, 403))


@embeddings_on
class DescribedMediaTests(RankingApiTestCase):
    def setUp(self):
        super().setUp()
        self.red = library_photo(self.user, "red.jpg", RED)
        self.dark = library_photo(self.user, "dark.jpg", DARK_RED)
        self.blue = library_photo(self.user, "blue.jpg", BLUE)

    def test_ranks_the_photos_the_text_describes(self):
        with describing():
            rows = self.ranked(MATCHES, q="red")

        self.assertEqual(
            [r["uuid"] for r in rows], [str(self.red.pk), str(self.dark.pk)]
        )
        self.assertEqual(set(rows[0]), RANKING_KEYS)
        self.assertLess(rows[0]["distance"], rows[1]["distance"])
        self.assertEqual([r["is_near_duplicate"] for r in rows], [False, False])

    def test_a_text_describing_nothing_is_an_empty_list(self):
        with describing():
            self.assertEqual(self.ranked(MATCHES, q="birthday cake"), [])

    def test_a_video_comes_with_the_moment_the_text_describes(self):
        clip = library_video(self.user, "clip.webm", [(0.0, GREEN), (6.5, BLUE)])

        with describing():
            rows = self.ranked(MATCHES, q="blue", type="video")

        self.assertEqual([r["uuid"] for r in rows], [str(clip.pk)])
        self.assertEqual(rows[0]["match_offset"], 6.5)
        self.assertIsNotNone(rows[0]["match_frame_url"])

    def test_stays_in_the_callers_library(self):
        library_photo(self.bob, "bobs.jpg", RED)
        self.client.force_login(self.bob)

        with describing():
            self.assertEqual(self.uuids(MATCHES, q="blue"), [])

    def test_scope_narrows_what_is_ranked(self):
        shared = library_photo(self.bob, "shared.jpg", BLUE)
        share_file(
            shared,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
        )

        with describing():
            self.assertEqual(
                self.uuids(MATCHES, q="blue", scope="shared"), [str(shared.pk)]
            )
            self.assertEqual(
                self.uuids(MATCHES, q="blue", scope="mine"), [str(self.blue.pk)]
            )

    def test_q_is_required(self):
        for query in ({}, {"q": "   "}):
            with self.subTest(query=query):
                response = self.client.get(MATCHES, query)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["q"])

    def test_503_when_the_search_cannot_run_right_now(self):
        with patch.object(
            similarity, "embed_query", side_effect=QueryEmbeddingUnavailable("timeout")
        ):
            response = self.client.get(MATCHES, {"q": "red"})

        self.assertEqual(response.status_code, 503)
        self.assertIn("detail", response.json())

    @override_settings(PHOTOS_EMBEDDINGS_ENABLED=False)
    def test_503_where_the_server_does_not_embed_its_photos(self):
        response = self.client.get(MATCHES, {"q": "red"})

        self.assertEqual(response.status_code, 503)
