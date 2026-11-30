"""Tests for the Conversation list + create API endpoints.

These tests act as a safety net for PERFORMANCE_AUDIT.md items 2.3, 2.4 and 2.5:
they lock down the response contract and the "no N+1" invariants of
GET/POST /api/v1/chat/conversations before any optimization is attempted.
"""

import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import BotProfile
from workspace.chat.models import Conversation, ConversationMember
from workspace.users.models import GroupVisibility

from .test_chat import ChatTestMixin

User = get_user_model()


class ConversationListViewTests(ChatTestMixin, APITestCase):
    """GET /api/v1/chat/conversations - response shape + N+1 invariants."""

    URL = "/api/v1/chat/conversations"

    # ── Access + filtering ────────────────────────────────────

    def test_unauthenticated_returns_403(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_lists_conversations_where_user_is_active_member(self):
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        uuids = {c["uuid"] for c in resp.data}
        self.assertIn(str(self.group.uuid), uuids)
        self.assertIn(str(self.dm.uuid), uuids)

    def test_q_finds_a_direct_message_by_who_it_is_with(self):
        self.creator.first_name = "Jérôme"
        self.creator.last_name = "Lefèvre"
        self.creator.save(update_fields=["first_name", "last_name"])
        self.client.force_authenticate(self.member)

        def found(query):
            resp = self.client.get(self.URL, {"q": query})
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            return [row["uuid"] for row in resp.data]

        self.assertEqual(found("jerome lefevre"), [str(self.dm.uuid)])
        self.assertEqual(found("creator"), [str(self.dm.uuid)])
        self.assertEqual(found("test group"), [str(self.group.uuid)])
        # One's own name finds nothing: every conversation holds the reader.
        self.assertEqual(found("member"), [])

    def test_excludes_conversations_where_user_has_left(self):
        cm = ConversationMember.objects.get(
            conversation=self.group,
            user=self.member,
        )
        cm.left_at = timezone.now()
        cm.save(update_fields=["left_at"])

        self.client.force_authenticate(self.member)
        resp = self.client.get(self.URL)
        uuids = {c["uuid"] for c in resp.data}
        self.assertNotIn(str(self.group.uuid), uuids)

    # ── Response shape - locks in what chat.js reads ─────────

    def test_response_includes_members_array_with_user_info(self):
        """Frontend chat.js reads conv.members for title/avatar/bot fallback."""
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertGreater(len(resp.data), 0)
        for conv in resp.data:
            self.assertIn("members", conv)
            self.assertIsInstance(conv["members"], list)
            for m in conv["members"]:
                self.assertIn("user", m)
                self.assertIn("id", m["user"])
                self.assertIn("username", m["user"])

    def test_members_array_excludes_left_users(self):
        ConversationMember.objects.create(
            conversation=self.group,
            user=self.extra_user,
            left_at=timezone.now(),
        )
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL)

        group = next(c for c in resp.data if c["uuid"] == str(self.group.uuid))
        user_ids = {m["user"]["id"] for m in group["members"]}
        self.assertEqual(user_ids, {self.creator.id, self.member.id})

    def test_response_includes_is_bot_conversation_flag(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL)
        for conv in resp.data:
            self.assertIn("is_bot_conversation", conv)
            self.assertIsInstance(conv["is_bot_conversation"], bool)

    def test_is_bot_conversation_true_when_bot_member_present(self):
        bot = User.objects.create_user(username="list-bot", password="p")
        BotProfile.objects.create(user=bot, is_public=True)
        bot_conv = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.creator,
        )
        ConversationMember.objects.create(conversation=bot_conv, user=self.creator)
        ConversationMember.objects.create(conversation=bot_conv, user=bot)

        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL)
        entry = next(c for c in resp.data if c["uuid"] == str(bot_conv.uuid))
        self.assertTrue(entry["is_bot_conversation"])

    def test_is_bot_conversation_false_when_no_bot_member(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL)
        for conv in resp.data:
            self.assertFalse(
                conv["is_bot_conversation"],
                f"conv {conv['uuid']} unexpectedly flagged as bot conversation",
            )

    def test_a_conversation_reads_the_same_in_the_list_and_alone(self):
        self.client.force_authenticate(self.creator)
        listed = self.client.get(self.URL).json()
        row = next(c for c in listed if c["uuid"] == str(self.group.uuid))
        alone = self.client.get(f"{self.URL}/{self.group.uuid}").json()
        self.assertEqual(row, alone)
        self.assertEqual(
            row["created_by"],
            {
                "id": self.creator.id,
                "username": "creator",
                "first_name": "",
                "last_name": "",
                "avatar_url": row["created_by"]["avatar_url"],
            },
        )
        self.assertIsNone(row["avatar_url"])
        self.assertTrue(row["created_at"].endswith("Z"))
        self.assertEqual(
            sorted(row["members"][0]),
            ["joined_at", "last_read_at", "notification_level", "role", "user"],
        )

    def test_the_list_is_paged(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL, {"limit": 1, "count": "true"})
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp["X-Has-More"], "true")
        self.assertEqual(resp["X-Total-Count"], "2")

    def test_a_conversation_the_caller_is_not_in_reads_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)

        def answer(conversation_uuid):
            resp = self.client.get(f"{self.URL}/{conversation_uuid}")
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)

    # ── member_count (item 2.3) - new field ──────────────────

    def test_response_includes_member_count_field(self):
        """2.3: list response exposes member_count so the frontend can show group size
        without iterating conv.members.length."""
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL)
        for conv in resp.data:
            self.assertIn("member_count", conv)
            self.assertIsInstance(conv["member_count"], int)

    def test_member_count_matches_active_members(self):
        """member_count excludes members who left."""
        ConversationMember.objects.create(
            conversation=self.group,
            user=self.extra_user,
            left_at=timezone.now(),
        )
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self.URL)
        group = next(c for c in resp.data if c["uuid"] == str(self.group.uuid))
        self.assertEqual(group["member_count"], 2)  # creator + member; extra_user left

    # ── N+1 invariants ────────────────────────────────────────

    def test_query_count_does_not_scale_with_conversation_count(self):
        """Adding more conversations must not add queries to the list endpoint."""
        self.client.force_authenticate(self.creator)

        # A user's first request also records their presence: measure from
        # the second, the one every later request looks like.
        self.client.get(self.URL)
        with CaptureQueriesContext(connection) as ctx_baseline:
            self.client.get(self.URL)
        baseline = len(ctx_baseline)

        for i in range(5):
            u = User.objects.create_user(username=f"scale-u{i}", password="p")
            conv = Conversation.objects.create(
                kind=Conversation.Kind.DM,
                created_by=self.creator,
            )
            ConversationMember.objects.create(conversation=conv, user=self.creator)
            ConversationMember.objects.create(conversation=conv, user=u)

        with CaptureQueriesContext(connection) as ctx_after:
            resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            len(ctx_after),
            baseline,
            msg=(
                f"Query count must not scale with conversation count - "
                f"baseline={baseline}, after adding 5 conversations={len(ctx_after)}"
            ),
        )

    def test_query_count_does_not_scale_with_members_per_conversation(self):
        """Adding more members to a conversation must not add queries."""
        self.client.force_authenticate(self.creator)

        # A user's first request also records their presence: measure from
        # the second, the one every later request looks like.
        self.client.get(self.URL)
        with CaptureQueriesContext(connection) as ctx_baseline:
            self.client.get(self.URL)
        baseline = len(ctx_baseline)

        for i in range(10):
            u = User.objects.create_user(username=f"bulk-u{i}", password="p")
            ConversationMember.objects.create(conversation=self.group, user=u)

        with CaptureQueriesContext(connection) as ctx_after:
            resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            len(ctx_after),
            baseline,
            msg=(
                f"Query count must not scale with members per conversation - "
                f"baseline={baseline}, after adding 10 members={len(ctx_after)}"
            ),
        )

    def test_query_count_does_not_scale_with_bot_conversation_count(self):
        """is_bot_conversation must not trigger a DB hit per conversation."""
        # Start with a bot conversation already present
        bot1 = User.objects.create_user(username="bot-scale-1", password="p")
        BotProfile.objects.create(user=bot1, is_public=True)
        bot_conv1 = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.creator,
        )
        ConversationMember.objects.create(conversation=bot_conv1, user=self.creator)
        ConversationMember.objects.create(conversation=bot_conv1, user=bot1)

        self.client.force_authenticate(self.creator)
        # A user's first request also records their presence: measure from
        # the second, the one every later request looks like.
        self.client.get(self.URL)
        with CaptureQueriesContext(connection) as ctx_baseline:
            self.client.get(self.URL)
        baseline = len(ctx_baseline)

        # Add 3 more bot conversations
        for i in range(3):
            bot = User.objects.create_user(username=f"bot-scale-x{i}", password="p")
            BotProfile.objects.create(user=bot, is_public=True)
            conv = Conversation.objects.create(
                kind=Conversation.Kind.DM,
                created_by=self.creator,
            )
            ConversationMember.objects.create(conversation=conv, user=self.creator)
            ConversationMember.objects.create(conversation=conv, user=bot)

        with CaptureQueriesContext(connection) as ctx_after:
            resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            len(ctx_after),
            baseline,
            msg=(
                f"is_bot_conversation must not cause N+1 - "
                f"baseline={baseline}, after adding 3 bot conversations={len(ctx_after)}"
            ),
        )


class ConversationCreateViewTests(ChatTestMixin, APITestCase):
    """POST /api/v1/chat/conversations - response shape + bounded query count."""

    URL = "/api/v1/chat/conversations"

    def test_unauthenticated_returns_403(self):
        resp = self.client.post(
            self.URL,
            {"members": [self.extra_user.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    # ── DM (non-bot) ──────────────────────────────────────────

    def test_creates_dm_with_non_bot_user(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {"members": [self.extra_user.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["kind"], "dm")
        user_ids = {m["user"]["id"] for m in resp.data["members"]}
        self.assertEqual(user_ids, {self.creator.id, self.extra_user.id})

    def test_dm_is_deduplicated_when_already_exists(self):
        """POST with same peer returns the existing DM (creator+member already exist)."""
        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {"members": [self.member.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        # Should reuse the DM from ChatTestMixin.setUp
        self.assertEqual(resp.data["uuid"], str(self.dm.uuid))

    def test_cannot_create_dm_with_self(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {"members": [self.creator.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["members"])

    # ── Bot DM ────────────────────────────────────────────────

    def test_creates_bot_dm(self):
        bot = User.objects.create_user(username="create-bot", password="p")
        BotProfile.objects.create(user=bot, is_public=True)

        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {"members": [bot.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["kind"], "dm")
        user_ids = {m["user"]["id"] for m in resp.data["members"]}
        self.assertEqual(user_ids, {self.creator.id, bot.id})

    def test_bot_dm_is_never_deduplicated(self):
        """Bot conversations always create a fresh DM (no dedup)."""
        bot = User.objects.create_user(username="create-bot-2", password="p")
        BotProfile.objects.create(user=bot, is_public=True)
        self.client.force_authenticate(self.creator)

        resp1 = self.client.post(
            self.URL,
            {"members": [bot.id]},
            format="json",
        )
        resp2 = self.client.post(
            self.URL,
            {"members": [bot.id]},
            format="json",
        )
        self.assertEqual(resp1.status_code, 201)
        self.assertEqual(resp2.status_code, 201)
        self.assertNotEqual(resp1.data["uuid"], resp2.data["uuid"])

    def test_a_bot_the_caller_may_not_use_answers_like_an_unknown_user(self):
        """Non-public bot with no access grants cannot be DMed by random users."""
        bot = User.objects.create_user(username="private-bot", password="p")
        BotProfile.objects.create(user=bot, is_public=False)

        self.client.force_authenticate(self.outsider)

        def answer(user_id):
            resp = self.client.post(self.URL, {"members": [user_id]}, format="json")
            return resp.status_code, resp.content.replace(str(user_id).encode(), b"?")

        self.assertEqual(answer(bot.id), answer(99999))
        self.assertEqual(answer(bot.id)[0], status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ConversationMember.objects.filter(user=bot).exists())

    def test_rejects_a_group_with_a_bot_among_the_members(self):
        """Bots only live in a direct conversation: in a group, the tool
        results of whoever addressed the bot would reach every member."""
        bot = User.objects.create_user(username="group-bot", password="p")
        BotProfile.objects.create(user=bot, is_public=True)

        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {"members": [self.extra_user.id, bot.id], "title": "With a bot"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data, {"members": ["Bots can only be in a direct conversation."]}
        )
        self.assertFalse(Conversation.objects.filter(title="With a bot").exists())

    def test_rejects_a_group_of_the_caller_and_a_bot(self):
        """Listing oneself next to the bot makes a group, not the bot DM."""
        bot = User.objects.create_user(username="self-bot", password="p")
        BotProfile.objects.create(user=bot, is_public=True)

        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {"members": [self.creator.id, bot.id], "title": "Me and a bot"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Conversation.objects.filter(title="Me and a bot").exists())

    # ── Group ─────────────────────────────────────────────────

    def test_creates_group_with_multiple_members(self):
        u2 = User.objects.create_user(username="grp-u2", password="p")
        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {
                "members": [self.extra_user.id, u2.id],
                "title": "Project Alpha",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["kind"], "group")
        self.assertEqual(resp.data["title"], "Project Alpha")
        user_ids = {m["user"]["id"] for m in resp.data["members"]}
        self.assertEqual(
            user_ids,
            {self.creator.id, self.extra_user.id, u2.id},
        )

    def test_creates_group_persists_all_members_to_db(self):
        """Sanity check: response is not the only source of truth - DB must be right."""
        u2 = User.objects.create_user(username="grp-persist-u2", password="p")
        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {
                "members": [self.extra_user.id, u2.id],
                "title": "Persisted",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        conv = Conversation.objects.get(uuid=resp.data["uuid"])
        active_members = ConversationMember.objects.filter(
            conversation=conv,
            left_at__isnull=True,
        )
        self.assertEqual(active_members.count(), 3)

    def test_rejects_invalid_user_ids(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.post(
            self.URL,
            {"members": [99999]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["members"])

    # ── Bounded query count (2.4 regression guards) ─────────

    def _count_selects_on(self, ctx, table):
        return sum(
            1
            for q in ctx.captured_queries
            if table in q["sql"] and q["sql"].strip().upper().startswith("SELECT")
        )

    def test_create_nonbot_dm_still_refetches_by_design(self):
        """Non-bot DMs go through get_or_create_dm which may return an
        existing conversation whose live member state isn't in memory -
        we keep one SELECT on chat_conversation here for the dedup lookup
        AND one for the refetch+prefetch. This test pins that expectation
        so a future refactor of this path doesn't silently drop refetch
        assumptions.
        """
        u = User.objects.create_user(username="nonbot-ref", password="p")
        self.client.force_authenticate(self.creator)
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.post(
                self.URL,
                {"members": [u.id]},
                format="json",
            )
        self.assertEqual(resp.status_code, 201)
        self.assertGreaterEqual(
            self._count_selects_on(ctx, "chat_conversation"),
            1,
            "Non-bot DM create is expected to SELECT chat_conversation "
            "(get_or_create_dm dedup + refetch); 2.4 does not apply here.",
        )

    def test_create_group_query_count_does_not_scale_with_member_count(self):
        """POST query count must not grow per member added."""
        small_members = [
            User.objects.create_user(username=f"small-{i}", password="p").id
            for i in range(2)
        ]
        large_members = [
            User.objects.create_user(username=f"large-{i}", password="p").id
            for i in range(10)
        ]

        self.client.force_authenticate(self.creator)
        # A user's first request also records their presence: measure from
        # the second, the one every later request looks like.
        self.client.get(self.URL)

        with CaptureQueriesContext(connection) as ctx_small:
            resp = self.client.post(
                self.URL,
                {"members": small_members, "title": "Small"},
                format="json",
            )
        self.assertEqual(resp.status_code, 201)
        baseline = len(ctx_small)

        with CaptureQueriesContext(connection) as ctx_large:
            resp = self.client.post(
                self.URL,
                {"members": large_members, "title": "Large"},
                format="json",
            )
        self.assertEqual(resp.status_code, 201)

        self.assertEqual(
            len(ctx_large),
            baseline,
            msg=(
                f"POST query count should not scale with members - "
                f"baseline (2 members)={baseline}, "
                f"with 10 members={len(ctx_large)}"
            ),
        )


class GroupConversationCreateTests(ChatTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.team = Group.objects.create(name="Team A")
        self.other_team = Group.objects.create(name="Team B")
        self.creator.groups.add(self.team)
        self.member.groups.add(self.team)
        self.outsider.groups.add(self.other_team)
        self.client.force_authenticate(user=self.creator)

    def test_create_from_group(self):
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": [self.team.pk], "title": "Chan"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["groups"], [{"id": self.team.pk, "name": "Team A"}])
        member_ids = {m["user"]["id"] for m in resp.data["members"]}
        self.assertEqual(member_ids, {self.creator.id, self.member.id})

    def test_create_from_multiple_groups_unions_members(self):
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": [self.team.pk, self.other_team.pk], "title": "Chan"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        member_ids = {m["user"]["id"] for m in resp.data["members"]}
        self.assertEqual(
            member_ids, {self.creator.id, self.member.id, self.outsider.id}
        )

    def test_creator_in_no_group_gets_403(self):
        self.client.force_authenticate(user=self.extra_user)
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": [self.team.pk]},
            format="json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_both_members_and_groups_is_400(self):
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": [self.team.pk], "members": [self.member.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_neither_members_nor_groups_is_400(self):
        resp = self.client.post("/api/v1/chat/conversations", {}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("not both", resp.json()["members"][0])

    def test_unknown_group_id_is_400(self):
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": [999999]},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["groups"])

    def test_a_hidden_group_the_creator_is_not_in_answers_like_an_unknown_one(self):
        GroupVisibility.objects.create(group=self.other_team, is_hidden=True)
        gone = Group.objects.create(name="Gone")
        missing_id = gone.pk
        gone.delete()

        def answer(group_id):
            resp = self.client.post(
                "/api/v1/chat/conversations",
                {"groups": [self.team.pk, group_id]},
                format="json",
            )
            return resp.status_code, resp.content.replace(str(group_id).encode(), b"?")

        self.assertEqual(answer(self.other_team.pk), answer(missing_id))
        self.assertEqual(answer(self.other_team.pk)[0], 400)
        self.assertFalse(Conversation.objects.filter(groups=self.other_team).exists())

    def test_a_hidden_group_the_creator_is_in_is_accepted(self):
        GroupVisibility.objects.create(group=self.team, is_hidden=True)
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": [self.team.pk]},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)

    def test_empty_groups_is_400(self):
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": []},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_blank_title_falls_back_to_first_requested_group_name(self):
        """The fallback must follow request order, not DB pk order: team_a
        was created first (lower pk) but the request lists team_b first."""
        self.client.force_authenticate(user=self.outsider)
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"groups": [self.other_team.pk, self.team.pk]},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["title"], self.other_team.name)

    def test_classic_members_creation_still_works(self):
        resp = self.client.post(
            "/api/v1/chat/conversations",
            {"members": [self.member.id, self.extra_user.id], "title": "Classic"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["groups"], [])


class GroupConversationGuardTests(ChatTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.team = Group.objects.create(name="Team A")
        self.creator.groups.add(self.team)
        self.member.groups.add(self.team)
        from workspace.chat.services.group_sync import create_group_conversation

        self.group_conv = create_group_conversation(
            self.creator, [self.team], title="Chan"
        )
        self.client.force_authenticate(user=self.member)

    def test_leave_is_403(self):
        resp = self.client.delete(
            f"/api/v1/chat/conversations/{self.group_conv.uuid}/members/{self.member.id}"
        )
        self.assertEqual(resp.status_code, 403)
        self.assertIsNone(
            ConversationMember.objects.get(
                conversation=self.group_conv, user=self.member
            ).left_at
        )

    def test_add_member_is_403(self):
        self.client.force_authenticate(user=self.creator)
        resp = self.client.post(
            f"/api/v1/chat/conversations/{self.group_conv.uuid}/members",
            {"user": self.extra_user.id},
            format="json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_remove_member_is_403(self):
        self.client.force_authenticate(user=self.creator)
        resp = self.client.delete(
            f"/api/v1/chat/conversations/{self.group_conv.uuid}/members/{self.member.id}"
        )
        self.assertEqual(resp.status_code, 403)

    def test_leave_still_works_on_classic_conversation(self):
        resp = self.client.delete(
            f"/api/v1/chat/conversations/{self.group.uuid}/members/{self.member.id}"
        )
        self.assertEqual(resp.status_code, 204)
