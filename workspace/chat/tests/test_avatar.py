"""Tests for workspace.chat.services.avatar and the group avatar view."""

import uuid
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.avatar import (
    conversation_avatar_initial,
    delete_group_avatar,
    get_group_avatar_etag,
    get_group_avatar_path,
    process_and_save_group_avatar,
)
from workspace.chat.services.conversations import default_group_title

from .test_chat import ChatTestMixin

User = get_user_model()


class AvatarPathTests(TestCase):
    def test_get_group_avatar_path(self):
        self.assertEqual(
            get_group_avatar_path("abc-123"),
            "avatars/groups/abc-123.webp",
        )


class ConversationAvatarInitialTests(TestCase):
    """The initials the sidebar row and the conversation header both read."""

    @classmethod
    def setUpTestData(cls):
        cls.viewer = User.objects.create_user(username="viewer", password="pass")
        cls.sam = User.objects.create_user(
            username="sam", password="pass", first_name="Sam", last_name="Rivera"
        )
        cls.jordan = User.objects.create_user(username="jordan", password="pass")
        cls.robin = User.objects.create_user(username="robin", password="pass")

    def _conversation(self, kind, members, title=""):
        conversation = Conversation.objects.create(
            kind=kind, title=title, created_by=self.viewer
        )
        ConversationMember.objects.bulk_create(
            ConversationMember(conversation=conversation, user=user) for user in members
        )
        return conversation

    def test_dm_uses_the_other_participant(self):
        dm = self._conversation(Conversation.Kind.DM, [self.viewer, self.sam])

        self.assertEqual(conversation_avatar_initial(dm, self.viewer), "S")
        self.assertEqual(conversation_avatar_initial(dm, self.sam), "V")

    def test_dm_prefers_the_full_name_over_the_username(self):
        dm = self._conversation(Conversation.Kind.DM, [self.viewer, self.jordan])
        self.jordan.first_name = "Alex"
        self.jordan.save(update_fields=["first_name"])

        self.assertEqual(conversation_avatar_initial(dm, self.viewer), "A")

    def test_group_uses_the_first_two_words_of_its_name(self):
        group = self._conversation(
            Conversation.Kind.GROUP,
            [self.viewer, self.sam, self.jordan, self.robin],
            title="Product Launch",
        )

        self.assertEqual(conversation_avatar_initial(group, self.viewer), "PL")

    def test_a_one_word_group_name_gives_one_letter(self):
        group = self._conversation(
            Conversation.Kind.GROUP, [self.viewer, self.sam], title="Infrastructure"
        )

        self.assertEqual(conversation_avatar_initial(group, self.viewer), "I")

    def test_a_generated_name_reproduces_the_member_initials(self):
        """The default title is the members' names, so its initials match them.

        This is what keeps a group created without a name looking the way an
        unnamed group used to look.
        """
        group = self._conversation(
            Conversation.Kind.GROUP,
            [self.viewer, self.sam, self.jordan],
            title=default_group_title([self.sam, self.jordan]),
        )

        self.assertEqual(conversation_avatar_initial(group, self.viewer), "SJ")

    def test_the_initials_do_not_depend_on_who_is_looking(self):
        group = self._conversation(
            Conversation.Kind.GROUP,
            [self.viewer, self.sam, self.jordan],
            title="Product Launch",
        )

        self.assertEqual(
            conversation_avatar_initial(group, self.viewer),
            conversation_avatar_initial(group, self.sam),
        )

    def test_empty_conversations_fall_back_per_kind(self):
        dm = self._conversation(Conversation.Kind.DM, [self.viewer])
        group = self._conversation(Conversation.Kind.GROUP, [self.viewer])

        self.assertEqual(conversation_avatar_initial(dm, self.viewer), "?")
        self.assertEqual(conversation_avatar_initial(group, self.viewer), "G")


class DefaultGroupTitleTests(TestCase):
    """What a group is named when its creator supplies nothing."""

    @classmethod
    def setUpTestData(cls):
        cls.sam = User.objects.create_user(
            username="sam", password="pass", first_name="Sam", last_name="Rivera"
        )
        cls.jordan = User.objects.create_user(username="jordan", password="pass")
        cls.robin = User.objects.create_user(username="robin", password="pass")
        cls.ada = User.objects.create_user(username="ada", password="pass")

    def test_it_strings_the_first_three_members_together(self):
        self.assertEqual(
            default_group_title([self.sam, self.jordan, self.robin, self.ada]),
            "Sam Rivera, jordan, robin",
        )

    def test_it_falls_back_when_there_is_nobody_to_name(self):
        self.assertEqual(default_group_title([]), "Group")


class GroupAvatarServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="owner", password="pass")
        cls.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="Team",
            created_by=cls.owner,
        )

    def test_process_and_save_group_avatar(self):
        dummy_bytes = b"webp-bytes"

        with (
            mock.patch(
                "workspace.chat.services.avatar.process_image_to_webp",
                return_value=dummy_bytes,
            ) as process,
            mock.patch("workspace.chat.services.avatar.save_image") as save,
        ):
            process_and_save_group_avatar(
                self.conversation,
                image_file="<file-obj>",
                crop_x=10.0,
                crop_y=20.0,
                crop_w=100.0,
                crop_h=100.0,
            )

        process.assert_called_once_with(
            "<file-obj>",
            10.0,
            20.0,
            100.0,
            100.0,
        )
        save.assert_called_once_with(
            get_group_avatar_path(self.conversation.uuid),
            dummy_bytes,
        )
        self.conversation.refresh_from_db()
        self.assertTrue(self.conversation.has_avatar)

    def test_delete_group_avatar(self):
        self.conversation.has_avatar = True
        self.conversation.save(update_fields=["has_avatar"])

        with mock.patch("workspace.chat.services.avatar.delete_image") as delete:
            delete_group_avatar(self.conversation)

        delete.assert_called_once_with(
            get_group_avatar_path(self.conversation.uuid),
        )
        self.conversation.refresh_from_db()
        self.assertFalse(self.conversation.has_avatar)

    def test_get_group_avatar_etag_delegates_to_image_service(self):
        with mock.patch(
            "workspace.chat.services.avatar.get_image_etag",
            return_value='"abc"',
        ) as etag:
            result = get_group_avatar_etag(self.conversation.uuid)

        etag.assert_called_once_with(
            get_group_avatar_path(self.conversation.uuid),
        )
        self.assertEqual(result, '"abc"')

    def test_get_group_avatar_etag_returns_none_when_missing(self):
        with mock.patch(
            "workspace.chat.services.avatar.get_image_etag",
            return_value=None,
        ):
            self.assertIsNone(get_group_avatar_etag(self.conversation.uuid))


def _make_test_image():
    """Create a minimal in-memory PNG for upload tests."""
    buf = BytesIO()
    img = Image.new("RGB", (100, 100), color="red")
    img.save(buf, format="PNG")
    buf.seek(0)
    buf.name = "test.png"
    return buf


def _put_avatar(client, conversation_uuid, image=None):
    return client.put(
        f"/api/v1/chat/conversations/{conversation_uuid}/avatar",
        {
            "file": image or _make_test_image(),
            "crop_x": 0,
            "crop_y": 0,
            "crop_w": 100,
            "crop_h": 100,
        },
        format="multipart",
    )


class GroupAvatarUploadTests(ChatTestMixin, APITestCase):
    """Tests for PUT /api/v1/chat/conversations/<uuid>/avatar"""

    def test_unauthenticated_rejected(self):
        resp = _put_avatar(self.client, self.group.uuid)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_group_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conversation_uuid):
            resp = _put_avatar(self.client, conversation_uuid)
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.group.refresh_from_db()
        self.assertFalse(self.group.has_avatar)

    def test_admin_can_upload(self):
        self.client.force_authenticate(self.creator)
        resp = _put_avatar(self.client, self.group.uuid)
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        self.group.refresh_from_db()
        self.assertTrue(self.group.has_avatar)

    def test_the_conversation_then_names_where_its_avatar_is(self):
        self.client.force_authenticate(self.creator)
        url = f"/api/v1/chat/conversations/{self.group.uuid}"
        self.assertIsNone(self.client.get(url).data["avatar_url"])
        _put_avatar(self.client, self.group.uuid)
        self.assertEqual(self.client.get(url).data["avatar_url"], f"{url}/avatar")

    def test_member_cannot_upload(self):
        self.client.force_authenticate(self.member)
        resp = _put_avatar(self.client, self.group.uuid)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.group.refresh_from_db()
        self.assertFalse(self.group.has_avatar)

    def test_a_dm_has_no_avatar(self):
        self.client.force_authenticate(self.creator)
        resp = _put_avatar(self.client, self.dm.uuid)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["detail"])
        self.dm.refresh_from_db()
        self.assertFalse(self.dm.has_avatar)

    def test_malformed_image_returns_400(self):
        # Bytes pass the content-type/size guards but PIL can't decode them
        # (raises UnidentifiedImageError, an OSError subclass). Without
        # the try/except in the view this propagates as a 500.
        self.client.force_authenticate(self.creator)
        bad = SimpleUploadedFile(
            "avatar.png",
            b"not-actually-a-png",
            content_type="image/png",
        )
        resp = _put_avatar(self.client, self.group.uuid, bad)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["file"])

    def test_a_request_without_an_image_or_with_an_empty_crop_names_the_field(self):
        self.client.force_authenticate(self.creator)
        url = f"/api/v1/chat/conversations/{self.group.uuid}/avatar"
        crop = {"crop_x": 0, "crop_y": 0, "crop_w": 100, "crop_h": 100}
        resp = self.client.put(url, crop, format="multipart")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["file"])
        resp = self.client.put(
            url, {**crop, "file": _make_test_image(), "crop_w": 0}, format="multipart"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["crop_w"])
        self.group.refresh_from_db()
        self.assertFalse(self.group.has_avatar)


class GroupAvatarDeleteTests(ChatTestMixin, APITestCase):
    """Tests for DELETE /api/v1/chat/conversations/<uuid>/avatar"""

    def url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}/avatar"

    def _upload_avatar(self):
        """Helper to upload an avatar as creator first."""
        self.client.force_authenticate(self.creator)
        _put_avatar(self.client, self.group.uuid)

    def test_admin_can_delete(self):
        self._upload_avatar()
        resp = self.client.delete(self.url(self.group.uuid))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        self.group.refresh_from_db()
        self.assertFalse(self.group.has_avatar)

    def test_member_cannot_delete(self):
        self._upload_avatar()
        self.client.force_authenticate(self.member)
        resp = self.client.delete(self.url(self.group.uuid))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.group.refresh_from_db()
        self.assertTrue(self.group.has_avatar)

    def test_a_group_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self._upload_avatar()
        self.client.force_authenticate(self.outsider)

        def answer(conversation_uuid):
            resp = self.client.delete(self.url(conversation_uuid))
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.group.refresh_from_db()
        self.assertTrue(self.group.has_avatar)


class GroupAvatarRetrieveTests(ChatTestMixin, APITestCase):
    """Tests for GET /api/v1/chat/conversations/<uuid>/avatar"""

    def retrieve_url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}/avatar"

    def test_404_when_no_avatar(self):
        resp = self.client.get(self.retrieve_url(self.group.uuid))
        self.assertEqual(resp.status_code, 404)

    def test_retrieve_after_upload(self):
        self.client.force_authenticate(self.creator)
        _put_avatar(self.client, self.group.uuid)
        self.client.logout()
        resp = self.client.get(self.retrieve_url(self.group.uuid))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "image/webp")

    def test_cache_control_uses_swr(self):
        """Avatar response opts into stale-while-revalidate with a private cache."""
        self.client.force_authenticate(self.creator)
        _put_avatar(self.client, self.group.uuid)
        self.client.logout()
        resp = self.client.get(self.retrieve_url(self.group.uuid))
        self.assertEqual(resp.status_code, 200)
        cc = resp["Cache-Control"]
        self.assertIn("private", cc)
        self.assertIn("max-age=300", cc)
        self.assertIn("stale-while-revalidate=86400", cc)
        self.assertIn("ETag", resp)

    def test_an_unchanged_avatar_answers_304(self):
        self.client.force_authenticate(self.creator)
        _put_avatar(self.client, self.group.uuid)
        first = self.client.get(self.retrieve_url(self.group.uuid))
        b"".join(first.streaming_content)
        resp = self.client.get(
            self.retrieve_url(self.group.uuid), HTTP_IF_NONE_MATCH=first["ETag"]
        )
        self.assertEqual(resp.status_code, 304)
