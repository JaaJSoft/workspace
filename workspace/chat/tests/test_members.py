import uuid

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import BotProfile
from workspace.chat.models import ConversationMember

from .test_chat import ChatTestMixin

User = get_user_model()


class AddMembersTests(ChatTestMixin, APITestCase):
    """Tests for POST /api/v1/chat/conversations/<uuid>/members"""

    def url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}/members"

    def _add(self, conv_id, user_id):
        return self.client.post(self.url(conv_id), {"user": user_id}, format="json")

    def test_unauthenticated_rejected(self):
        resp = self._add(self.group.uuid, self.extra_user.id)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_group_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conv_id):
            resp = self._add(conv_id, self.extra_user.id)
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.assertFalse(
            ConversationMember.objects.filter(
                conversation=self.group, user=self.extra_user
            ).exists()
        )

    def test_member_cannot_add_to_group(self):
        self.client.force_authenticate(self.member)
        resp = self._add(self.group.uuid, self.extra_user.id)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            ConversationMember.objects.filter(
                conversation=self.group, user=self.extra_user
            ).exists()
        )

    def test_member_cannot_bring_back_someone_an_admin_removed(self):
        ConversationMember.objects.create(
            conversation=self.group, user=self.extra_user, left_at=timezone.now()
        )
        self.client.force_authenticate(self.member)
        resp = self._add(self.group.uuid, self.extra_user.id)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIsNotNone(
            ConversationMember.objects.get(
                conversation=self.group, user=self.extra_user
            ).left_at
        )

    def test_creator_can_add_to_group(self):
        self.client.force_authenticate(self.creator)
        resp = self._add(self.group.uuid, self.extra_user.id)
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(
            ConversationMember.objects.filter(
                conversation=self.group,
                user=self.extra_user,
                left_at__isnull=True,
            ).exists()
        )

    def test_cannot_add_to_dm(self):
        self.client.force_authenticate(self.creator)
        resp = self._add(self.dm.uuid, self.extra_user.id)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertFalse(
            ConversationMember.objects.filter(
                conversation=self.dm, user=self.extra_user
            ).exists()
        )

    def test_an_unknown_user_is_refused_under_its_field(self):
        self.client.force_authenticate(self.creator)
        resp = self._add(self.group.uuid, 99999)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["user"])

    def test_a_body_naming_nobody_is_refused(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.post(self.url(self.group.uuid), {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["user"])

    def test_adding_existing_member_is_idempotent(self):
        self.client.force_authenticate(self.creator)
        resp = self._add(self.group.uuid, self.member.id)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["user"]["id"], self.member.id)
        # Still only one active membership
        self.assertEqual(
            ConversationMember.objects.filter(
                conversation=self.group,
                user=self.member,
                left_at__isnull=True,
            ).count(),
            1,
        )

    def test_reactivate_left_member(self):
        # Member leaves
        cm = ConversationMember.objects.get(conversation=self.group, user=self.member)
        cm.left_at = timezone.now()
        cm.save()
        # Re-add
        self.client.force_authenticate(self.creator)
        resp = self._add(self.group.uuid, self.member.id)
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        cm.refresh_from_db()
        self.assertIsNone(cm.left_at)

    def test_response_is_the_new_member(self):
        self.client.force_authenticate(self.creator)
        resp = self._add(self.group.uuid, self.extra_user.id)
        member = resp.json()
        self.assertEqual(
            member,
            {
                "user": {
                    "id": self.extra_user.id,
                    "username": "extra",
                    "first_name": "",
                    "last_name": "",
                    "avatar_url": member["user"]["avatar_url"],
                },
                "role": "member",
                "joined_at": member["joined_at"],
                "last_read_at": None,
                "notification_level": None,
            },
        )
        self.assertTrue(member["joined_at"].endswith("Z"))

    def test_left_member_answers_like_someone_who_was_never_in(self):
        cm = ConversationMember.objects.get(conversation=self.group, user=self.member)
        cm.left_at = timezone.now()
        cm.save()
        self.client.force_authenticate(self.member)

        def answer(conv_id):
            resp = self._add(conv_id, self.extra_user.id)
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)

    def _bot(self, username, **profile):
        bot_user = User.objects.create_user(username=username, password="pass123")
        BotProfile.objects.create(user=bot_user, **profile)
        return bot_user

    def test_a_bot_the_caller_has_no_access_to_answers_like_an_unknown_user(self):
        private_bot = self._bot("privbot", is_public=False, created_by=self.outsider)
        self.client.force_authenticate(self.creator)

        def answer(user_id):
            resp = self._add(self.group.uuid, user_id)
            return resp.status_code, resp.content.replace(str(user_id).encode(), b"?")

        self.assertEqual(answer(private_bot.id), answer(99999))
        self.assertEqual(answer(private_bot.id)[0], status.HTTP_400_BAD_REQUEST)
        self.assertFalse(
            ConversationMember.objects.filter(
                conversation=self.group, user=private_bot
            ).exists()
        )

    def test_cannot_add_a_bot_to_a_group_even_one_the_caller_may_use(self):
        """A bot in a group shows one member's tool results to all of them,
        so bots only live in a direct conversation - nobody may add one."""
        public_bot = self._bot("pubbot", is_public=True)
        self.client.force_authenticate(self.creator)
        resp = self._add(self.group.uuid, public_bot.id)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data, {"user": ["Bots can only be in a direct conversation."]}
        )
        self.assertFalse(
            ConversationMember.objects.filter(
                conversation=self.group, user=public_bot
            ).exists()
        )

    def test_a_bot_that_left_cannot_be_brought_back(self):
        public_bot = self._bot("pubbot", is_public=True)
        ConversationMember.objects.create(
            conversation=self.group, user=public_bot, left_at=timezone.now()
        )
        self.client.force_authenticate(self.creator)
        resp = self._add(self.group.uuid, public_bot.id)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIsNotNone(
            ConversationMember.objects.get(
                conversation=self.group, user=public_bot
            ).left_at
        )


class ListMembersTests(ChatTestMixin, APITestCase):
    """Tests for GET /api/v1/chat/conversations/<uuid>/members"""

    def url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}/members"

    def test_lists_the_active_members(self):
        ConversationMember.objects.create(
            conversation=self.group, user=self.extra_user, left_at=timezone.now()
        )
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {m["user"]["username"]: m["role"] for m in resp.data},
            {"creator": "admin", "member": "member"},
        )

    def test_a_notification_level_is_shown_to_its_member_only(self):
        ConversationMember.objects.filter(conversation=self.group).update(
            notification_level=ConversationMember.NotificationLevel.MENTIONS
        )
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.group.uuid))
        self.assertEqual(
            {m["user"]["username"]: m["notification_level"] for m in resp.data},
            {"creator": None, "member": "mentions"},
        )

    def test_a_group_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conv_id):
            resp = self.client.get(self.url(conv_id))
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)


class RemoveMemberTests(ChatTestMixin, APITestCase):
    """Tests for DELETE /api/v1/chat/conversations/<uuid>/members/<user_id>"""

    def url(self, conv_id, user_id):
        return f"/api/v1/chat/conversations/{conv_id}/members/{user_id}"

    def test_unauthenticated_rejected(self):
        resp = self.client.delete(self.url(self.group.uuid, self.member.id))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_group_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conv_id):
            resp = self.client.delete(self.url(conv_id, self.member.id))
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.assertIsNone(
            ConversationMember.objects.get(
                conversation=self.group, user=self.member
            ).left_at
        )

    def test_non_admin_member_cannot_remove(self):
        self.client.force_authenticate(self.member)
        # Add extra_user first
        ConversationMember.objects.create(conversation=self.group, user=self.extra_user)
        resp = self.client.delete(self.url(self.group.uuid, self.extra_user.id))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_creator_can_remove_member(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.delete(self.url(self.group.uuid, self.member.id))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        cm = ConversationMember.objects.get(conversation=self.group, user=self.member)
        self.assertIsNotNone(cm.left_at)

    def test_cannot_remove_from_dm(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.delete(self.url(self.dm.uuid, self.member.id))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertIsNone(
            ConversationMember.objects.get(
                conversation=self.dm, user=self.member
            ).left_at
        )

    def test_remove_nonexistent_member(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.delete(self.url(self.group.uuid, self.outsider.id))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_remove_already_left_member(self):
        cm = ConversationMember.objects.get(conversation=self.group, user=self.member)
        cm.left_at = timezone.now()
        cm.save()
        self.client.force_authenticate(self.creator)
        resp = self.client.delete(self.url(self.group.uuid, self.member.id))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_left_creator_cannot_remove(self):
        # Creator leaves the group
        cm = ConversationMember.objects.get(conversation=self.group, user=self.creator)
        cm.left_at = timezone.now()
        cm.save()
        self.client.force_authenticate(self.creator)
        resp = self.client.delete(self.url(self.group.uuid, self.member.id))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertIsNone(
            ConversationMember.objects.get(
                conversation=self.group, user=self.member
            ).left_at
        )


class RenameConversationTests(ChatTestMixin, APITestCase):
    """Tests for PATCH /api/v1/chat/conversations/<id> (rename)"""

    def url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}"

    def test_unauthenticated_rejected(self):
        resp = self.client.patch(self.url(self.group.uuid), {"title": "New"})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_group_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conv_id):
            resp = self.client.patch(self.url(conv_id), {"title": "New"}, format="json")
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.group.refresh_from_db()
        self.assertEqual(self.group.title, "Test Group")

    def test_admin_can_rename_group(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.group.uuid), {"title": "Renamed"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.group.refresh_from_db()
        self.assertEqual(self.group.title, "Renamed")

    def test_the_answer_is_the_conversation_as_a_read_shows_it(self):
        self.client.force_authenticate(self.creator)
        patched = self.client.patch(
            self.url(self.group.uuid), {"title": "Renamed"}, format="json"
        ).json()
        read = self.client.get(self.url(self.group.uuid)).json()
        self.assertEqual(patched, read)
        self.assertEqual(patched["title"], "Renamed")
        self.assertEqual(len(patched["members"]), 2)

    def test_member_cannot_rename_group(self):
        self.client.force_authenticate(self.member)
        resp = self.client.patch(
            self.url(self.group.uuid), {"title": "Renamed"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.group.refresh_from_db()
        self.assertEqual(self.group.title, "Test Group")

    def test_cannot_rename_dm(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.dm.uuid), {"title": "New"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["title"])

    def test_a_conversation_with_a_bot_can_be_renamed(self):
        bot = User.objects.create_user(username="renamebot", password="pw")
        BotProfile.objects.create(user=bot, system_prompt="x", is_public=True)
        ConversationMember.objects.filter(conversation=self.dm).exclude(
            user=self.creator
        ).delete()
        ConversationMember.objects.create(conversation=self.dm, user=bot)
        self.client.force_authenticate(self.creator)

        resp = self.client.patch(
            self.url(self.dm.uuid), {"title": "Assistant"}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.dm.refresh_from_db()
        self.assertEqual(self.dm.title, "Assistant")

    def test_empty_title_rejected(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.group.uuid), {"title": "  "}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_a_title_or_a_description_that_is_not_text_is_refused(self):
        self.client.force_authenticate(self.creator)
        for body in (
            {"title": ["Renamed"]},
            {"title": {"text": "Renamed"}},
            {"title": True},
            {"description": ["About"]},
        ):
            with self.subTest(body=body):
                resp = self.client.patch(self.url(self.group.uuid), body, format="json")
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.group.refresh_from_db()
        self.assertEqual(self.group.title, "Test Group")

    def test_a_title_longer_than_the_column_is_refused(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.group.uuid), {"title": "x" * 256}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_a_body_naming_neither_field_changes_nothing(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(self.url(self.group.uuid), {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["title"], "Test Group")

    def test_a_null_description_is_refused_under_its_field(self):
        self.client.force_authenticate(self.creator)
        self.group.description = "About"
        self.group.save(update_fields=["description"])
        resp = self.client.patch(
            self.url(self.group.uuid), {"description": None}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["description"])
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, "About")


class ConversationDescriptionTests(ChatTestMixin, APITestCase):
    """Tests for PATCH /api/v1/chat/conversations/<id> (description)"""

    def url(self, conv_id):
        return f"/api/v1/chat/conversations/{conv_id}"

    def test_admin_can_set_description_on_group(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.group.uuid),
            {"description": "A test description"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, "A test description")

    def test_member_cannot_set_description_on_group(self):
        self.client.force_authenticate(self.member)
        resp = self.client.patch(
            self.url(self.group.uuid),
            {"description": "A test description"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, "")

    def test_member_can_set_description_on_dm(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.dm.uuid), {"description": "DM description"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.dm.refresh_from_db()
        self.assertEqual(self.dm.description, "DM description")

    def test_description_can_be_cleared(self):
        self.group.description = "Existing description"
        self.group.save(update_fields=["description"])
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.group.uuid), {"description": ""}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, "")

    def test_outsider_cannot_update_description(self):
        self.client.force_authenticate(self.outsider)
        resp = self.client.patch(
            self.url(self.group.uuid), {"description": "Nope"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, "")

    def test_title_and_description_together(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.group.uuid),
            {
                "title": "New Title",
                "description": "New Desc",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.group.refresh_from_db()
        self.assertEqual(self.group.title, "New Title")
        self.assertEqual(self.group.description, "New Desc")

    def test_title_on_dm_rejected(self):
        """Title changes are still group-only."""
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(
            self.url(self.dm.uuid), {"title": "New"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)


class LeaveConversationTests(ChatTestMixin, APITestCase):
    """Leaving is removing oneself:
    DELETE /api/v1/chat/conversations/<uuid>/members/<own user id>"""

    def url(self, conv_id, user):
        return f"/api/v1/chat/conversations/{conv_id}/members/{user.id}"

    def test_unauthenticated_rejected(self):
        resp = self.client.delete(self.url(self.group.uuid, self.member))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_group_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conv_id):
            resp = self.client.delete(self.url(conv_id, self.outsider))
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)

    def test_member_can_leave(self):
        self.client.force_authenticate(self.member)
        resp = self.client.delete(self.url(self.group.uuid, self.member))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        cm = ConversationMember.objects.get(conversation=self.group, user=self.member)
        self.assertIsNotNone(cm.left_at)

    def test_creator_can_leave(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.delete(self.url(self.group.uuid, self.creator))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        cm = ConversationMember.objects.get(conversation=self.group, user=self.creator)
        self.assertIsNotNone(cm.left_at)

    def test_either_person_can_leave_a_dm(self):
        self.client.force_authenticate(self.member)
        resp = self.client.delete(self.url(self.dm.uuid, self.member))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        cm = ConversationMember.objects.get(conversation=self.dm, user=self.member)
        self.assertIsNotNone(cm.left_at)

    def test_already_left_member_rejected(self):
        cm = ConversationMember.objects.get(conversation=self.group, user=self.member)
        cm.left_at = timezone.now()
        cm.save()
        self.client.force_authenticate(self.member)
        resp = self.client.delete(self.url(self.group.uuid, self.member))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
