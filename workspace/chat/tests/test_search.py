import uuid
from datetime import UTC, datetime, timedelta

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import Message, MessageAttachment
from workspace.chat.search import search_conversations
from workspace.common.search import fts5_available
from workspace.users.services.settings import set_setting

from .test_chat import ChatTestMixin


class ConversationSearchAccentTests(ChatTestMixin, APITestCase):
    """search_conversations, the conversation section of the unified search."""

    def _matched_uuids(self, query):
        return {r.uuid for r in search_conversations(query, self.member, 10)}

    def test_group_title_matches_a_query_typed_without_accents(self):
        self.group.title = "Réunion d'équipe"
        self.group.save(update_fields=["title"])
        self.assertIn(str(self.group.uuid), self._matched_uuids("reunion"))
        self.assertIn(str(self.group.uuid), self._matched_uuids("EQUIPE"))

    def test_dm_member_full_name_matches_a_query_typed_without_accents(self):
        self.creator.first_name = "Jérôme"
        self.creator.last_name = "Lefèvre"
        self.creator.save(update_fields=["first_name", "last_name"])
        self.assertIn(str(self.dm.uuid), self._matched_uuids("jerome"))
        self.assertIn(str(self.dm.uuid), self._matched_uuids("jerome lefevre"))

    def test_dm_member_username_matches_a_query_typed_without_accents(self):
        self.creator.username = "hélène"
        self.creator.save(update_fields=["username"])
        self.assertIn(str(self.dm.uuid), self._matched_uuids("helene"))


class ConversationMessageSearchTests(ChatTestMixin, APITestCase):
    """The filters of GET /api/v1/chat/conversations/<uuid>/messages."""

    def url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}/messages"

    def test_unauthenticated_rejected(self):
        resp = self.client.get(self.url(self.group.uuid), {"q": "hello"})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_conversation_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conv_id):
            resp = self.client.get(self.url(conv_id), {"q": "hello"})
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)

    def test_an_empty_query_is_no_filter(self):
        Message.objects.create(
            conversation=self.group, author=self.creator, body="hello world"
        )
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"q": ""})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([m["body"] for m in resp.data], ["hello world"])

    def test_an_impossible_date_is_a_400_naming_its_parameter(self):
        self.client.force_authenticate(self.creator)
        for param in ("created_after", "created_before"):
            with self.subTest(param=param):
                resp = self.client.get(self.url(self.group.uuid), {param: "2026-02-30"})
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), [param])

    def test_an_unreadable_filter_value_is_a_400_naming_it(self):
        self.client.force_authenticate(self.creator)
        for param, value in (
            ("author", "someone"),
            ("has_attachments", "maybe"),
            ("attachment_type", "images"),
            ("pinned", "maybe"),
            ("thread_root", "not-a-uuid"),
            ("ordering", "body"),
        ):
            with self.subTest(param=param):
                resp = self.client.get(self.url(self.group.uuid), {param: value})
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.data), [param])

    def test_member_can_search(self):
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="hello world",
        )
        Message.objects.create(
            conversation=self.group,
            author=self.member,
            body="goodbye world",
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"q": "hello"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["body"], "hello world")

    def test_a_match_is_the_message_as_the_list_shows_it(self):
        message = Message.objects.create(
            conversation=self.group, author=self.creator, body="hello world"
        )
        self.client.force_authenticate(self.member)
        [found] = self.client.get(self.url(self.group.uuid), {"q": "hello"}).json()
        [listed] = self.client.get(self.url(self.group.uuid)).json()
        self.assertEqual(found, listed)
        self.assertEqual(found["uuid"], str(message.uuid))
        self.assertEqual(
            found["conversation"],
            {"uuid": str(self.group.uuid), "kind": "group", "title": "Test Group"},
        )
        self.assertEqual(
            found["author"],
            {
                "id": self.creator.id,
                "username": "creator",
                "first_name": "",
                "last_name": "",
                "avatar_url": found["author"]["avatar_url"],
            },
        )
        self.assertTrue(found["created_at"].endswith("Z"))

    def test_matches_are_paged(self):
        for index in range(3):
            Message.objects.create(
                conversation=self.group, author=self.creator, body=f"hello {index}"
            )
        self.client.force_authenticate(self.member)
        resp = self.client.get(
            self.url(self.group.uuid), {"q": "hello", "limit": 2, "count": "true"}
        )
        self.assertEqual(len(resp.data), 2)
        self.assertEqual(resp["X-Has-More"], "true")
        self.assertEqual(resp["X-Total-Count"], "3")
        resp = self.client.get(
            self.url(self.group.uuid), {"q": "hello", "limit": 2, "offset": 2}
        )
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp["X-Has-More"], "false")

    def test_case_insensitive_search(self):
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="Hello World",
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"q": "hello"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)

    def test_deleted_messages_excluded(self):
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="visible hello",
        )
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="deleted hello",
            deleted_at=timezone.now(),
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"q": "hello"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["body"], "visible hello")

    def test_no_results(self):
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="hello world",
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"q": "nonexistent"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 0)
        self.assertEqual(resp.data, [])

    def test_results_ordered_newest_first(self):
        # Identical bodies -> equal bm25 rank on the FTS path, so the
        # -created_at tiebreak is what actually orders these newest-first.
        msg1 = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="notice hello",
        )
        msg2 = Message.objects.create(
            conversation=self.group,
            author=self.member,
            body="notice hello",
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"q": "hello"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 2)
        # Newest first
        self.assertEqual(resp.data[0]["uuid"], str(msg2.uuid))
        self.assertEqual(resp.data[1]["uuid"], str(msg1.uuid))

    def test_query_results_ranked_by_relevance_then_date(self):
        # top is created first (older) but far more relevant; a plain
        # -created_at ordering would incorrectly rank it second.
        if connection.vendor == "sqlite" and not fts5_available():
            self.skipTest("relevance ranking needs FTS5 on SQLite")
        top = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="duckling duckling duckling",
        )
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="duckling",
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"q": "duckling"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        uuids = [r["uuid"] for r in resp.data]
        self.assertEqual(uuids[0], str(top.uuid))

    # -- Filter: author --------------------------------------

    def test_filter_by_author(self):
        Message.objects.create(
            conversation=self.group, author=self.creator, body="msg by creator"
        )
        Message.objects.create(
            conversation=self.group, author=self.member, body="msg by member"
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"author": self.creator.id})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["author"]["id"], self.creator.id)

    def test_filter_by_author_named_me_or_by_username(self):
        Message.objects.create(
            conversation=self.group, author=self.creator, body="msg by creator"
        )
        mine = Message.objects.create(
            conversation=self.group, author=self.member, body="msg by member"
        )
        self.client.force_authenticate(self.member)
        for params in ({"author": "me"}, {"author_username": "MEMBER"}):
            with self.subTest(params=params):
                resp = self.client.get(self.url(self.group.uuid), params)
                self.assertEqual([m["uuid"] for m in resp.data], [str(mine.uuid)])
        resp = self.client.get(self.url(self.group.uuid), {"author_username": "nobody"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data, [])

    def test_filter_by_author_combined_with_query(self):
        Message.objects.create(
            conversation=self.group, author=self.creator, body="hello from creator"
        )
        Message.objects.create(
            conversation=self.group, author=self.member, body="hello from member"
        )
        Message.objects.create(
            conversation=self.group, author=self.creator, body="goodbye from creator"
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(
            self.url(self.group.uuid),
            {
                "q": "hello",
                "author": self.creator.id,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["body"], "hello from creator")

    # -- Filter: created_after, as the page computes its shortcuts --

    def test_filter_since_today(self):
        msg_today = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="today msg",
        )
        msg_old = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="old msg",
        )
        # Push msg_old to 3 days ago
        Message.objects.filter(uuid=msg_old.uuid).update(
            created_at=timezone.now() - timedelta(days=3),
        )

        self.client.force_authenticate(self.member)
        today = timezone.localdate().isoformat()
        resp = self.client.get(self.url(self.group.uuid), {"created_after": today})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_today.uuid))

    def test_filter_since_seven_days_ago(self):
        msg_recent = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="recent msg",
        )
        msg_old = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="old msg",
        )
        Message.objects.filter(uuid=msg_old.uuid).update(
            created_at=timezone.now() - timedelta(days=10),
        )

        self.client.force_authenticate(self.member)
        since = (timezone.localdate() - timedelta(days=7)).isoformat()
        resp = self.client.get(self.url(self.group.uuid), {"created_after": since})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_recent.uuid))

    def test_filter_since_thirty_days_ago(self):
        msg_recent = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="recent msg",
        )
        msg_old = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="old msg",
        )
        Message.objects.filter(uuid=msg_old.uuid).update(
            created_at=timezone.now() - timedelta(days=60),
        )

        self.client.force_authenticate(self.member)
        since = (timezone.localdate() - timedelta(days=30)).isoformat()
        resp = self.client.get(self.url(self.group.uuid), {"created_after": since})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_recent.uuid))

    # -- Filter: custom date range ---------------------------

    def test_filter_custom_date_from(self):
        msg_recent = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="recent",
        )
        msg_old = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="old",
        )
        Message.objects.filter(uuid=msg_old.uuid).update(
            created_at=timezone.now() - timedelta(days=10),
        )

        date_from = (timezone.now() - timedelta(days=5)).strftime("%Y-%m-%d")
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"created_after": date_from})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_recent.uuid))

    def test_filter_custom_date_to(self):
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="recent",
        )
        msg_old = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="old",
        )
        Message.objects.filter(uuid=msg_old.uuid).update(
            created_at=timezone.now() - timedelta(days=10),
        )

        date_to = (timezone.now() - timedelta(days=5)).strftime("%Y-%m-%d")
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"created_before": date_to})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_old.uuid))

    def test_filter_custom_date_range_both(self):
        msg1 = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="msg1",
        )
        msg2 = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="msg2",
        )
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="msg3",
        )
        # msg1 = 20 days ago, msg2 = 5 days ago, msg3 = today
        Message.objects.filter(uuid=msg1.uuid).update(
            created_at=timezone.now() - timedelta(days=20),
        )
        Message.objects.filter(uuid=msg2.uuid).update(
            created_at=timezone.now() - timedelta(days=5),
        )

        date_from = (timezone.now() - timedelta(days=10)).strftime("%Y-%m-%d")
        date_to = (timezone.now() - timedelta(days=2)).strftime("%Y-%m-%d")
        self.client.force_authenticate(self.member)
        resp = self.client.get(
            self.url(self.group.uuid),
            {
                "created_after": date_from,
                "created_before": date_to,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg2.uuid))

    # -- Filter: has_attachments / attachment_type -----------

    def _attach(self, msg, mime_type="application/pdf", name="file.pdf"):
        return MessageAttachment.objects.create(
            message=msg,
            file=SimpleUploadedFile(name, b"fake-content", content_type=mime_type),
            original_name=name,
            mime_type=mime_type,
            size=12,
        )

    def test_filter_has_attachments(self):
        msg_with = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="has attachment",
        )
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="no attachment",
        )
        self._attach(msg_with)

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"has_attachments": "true"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_with.uuid))

    def test_filter_attachment_type_media(self):
        msg_img = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="has image",
        )
        msg_pdf = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="has pdf",
        )
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="no attachment",
        )
        self._attach(msg_img, mime_type="image/png", name="photo.png")
        self._attach(msg_pdf, mime_type="application/pdf", name="doc.pdf")

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"attachment_type": "media"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_img.uuid))

    def test_filter_attachment_type_image_leaves_videos_out(self):
        with_image = Message.objects.create(
            conversation=self.group, author=self.creator, body="has image"
        )
        with_video = Message.objects.create(
            conversation=self.group, author=self.creator, body="has video"
        )
        self._attach(with_image, mime_type="image/png", name="photo.png")
        self._attach(with_video, mime_type="video/mp4", name="clip.mp4")

        self.client.force_authenticate(self.member)

        def found(kind):
            resp = self.client.get(self.url(self.group.uuid), {"attachment_type": kind})
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            return {row["uuid"] for row in resp.data}

        self.assertEqual(found("image"), {str(with_image.uuid)})
        self.assertEqual(found("media"), {str(with_image.uuid), str(with_video.uuid)})
        self.assertEqual(
            found("image,file"), {str(with_image.uuid)}, "several kinds are OR"
        )

    def test_filter_has_attachments_no_duplicates(self):
        """A message with 2 attachments should appear once, not twice."""
        msg = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="multi attach",
        )
        self._attach(msg, name="a.pdf")
        self._attach(msg, name="b.pdf")

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"has_attachments": "true"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)

    # -- Combined filters ------------------------------------

    def test_combined_author_and_has_attachments(self):
        msg1 = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="creator with file",
        )
        msg2 = Message.objects.create(
            conversation=self.group,
            author=self.member,
            body="member with file",
        )
        self._attach(msg1)
        self._attach(msg2)

        self.client.force_authenticate(self.member)
        resp = self.client.get(
            self.url(self.group.uuid),
            {
                "author": self.creator.id,
                "has_attachments": "true",
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg1.uuid))

    def test_combined_query_and_date(self):
        msg_today = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="hello today",
        )
        msg_old = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="hello old",
        )
        Message.objects.filter(uuid=msg_old.uuid).update(
            created_at=timezone.now() - timedelta(days=3),
        )

        self.client.force_authenticate(self.member)
        resp = self.client.get(
            self.url(self.group.uuid),
            {
                "q": "hello",
                "created_after": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["uuid"], str(msg_today.uuid))

    def test_filter_only_no_query_is_ok(self):
        """Filters without q should succeed."""
        Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="some message",
        )
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid), {"author": self.creator.id})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)


class SearchDateBoundsTimezoneTests(ChatTestMixin, APITestCase):
    def url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}/messages"

    def tearDown(self):
        cache.clear()

    def test_a_day_starts_at_the_user_s_midnight(self):
        # 23:30 UTC on Jan 31 is 00:30 on Feb 1 in Paris: the message is of
        # the user's Feb 1, which a day cut in UTC would leave out.
        msg = Message.objects.create(
            conversation=self.group, author=self.member, body="boundary hello"
        )
        Message.objects.filter(pk=msg.pk).update(
            created_at=datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
        )
        set_setting(self.member, "core", "timezone", "Europe/Paris")
        self.client.force_login(self.member)
        resp = self.client.get(
            self.url(self.group.uuid), {"created_after": "2026-02-01"}
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([m["uuid"] for m in resp.data], [str(msg.uuid)])
        resp = self.client.get(
            self.url(self.group.uuid), {"created_before": "2026-01-31"}
        )
        self.assertEqual(resp.data, [])

    def test_a_request_without_a_session_cuts_days_in_the_user_s_zone_too(self):
        # A token request, like force_authenticate here, never goes through
        # the middleware that activates the user's zone: it runs in UTC.
        msg = Message.objects.create(
            conversation=self.group, author=self.member, body="boundary hello"
        )
        Message.objects.filter(pk=msg.pk).update(
            created_at=datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
        )
        set_setting(self.member, "core", "timezone", "Europe/Paris")
        self.client.force_authenticate(self.member)
        resp = self.client.get(
            self.url(self.group.uuid), {"created_after": "2026-02-01"}
        )
        self.assertEqual([m["uuid"] for m in resp.data], [str(msg.uuid)])
        resp = self.client.get(
            self.url(self.group.uuid), {"created_before": "2026-01-31"}
        )
        self.assertEqual(resp.data, [])

    def test_custom_date_bounds_use_user_timezone(self):
        # In July Paris is UTC+2: 21:30 UTC on July 5 is still July 5 there,
        # 22:30 UTC is already July 6, so a July 5 window keeps only the first.
        kept = Message.objects.create(
            conversation=self.group, author=self.member, body="kept"
        )
        dropped = Message.objects.create(
            conversation=self.group, author=self.member, body="dropped"
        )
        Message.objects.filter(pk=kept.pk).update(
            created_at=datetime(2026, 7, 5, 21, 30, tzinfo=UTC)
        )
        Message.objects.filter(pk=dropped.pk).update(
            created_at=datetime(2026, 7, 5, 22, 30, tzinfo=UTC)
        )
        set_setting(self.member, "core", "timezone", "Europe/Paris")
        self.client.force_login(self.member)
        resp = self.client.get(
            self.url(self.group.uuid),
            {"created_after": "2026-07-05", "created_before": "2026-07-05"},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([r["uuid"] for r in resp.data], [str(kept.uuid)])
