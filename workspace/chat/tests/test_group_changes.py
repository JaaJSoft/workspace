"""What changes about a group reaches its people as it happens, and the
group keeps a line of it.

Nothing told the other members before: someone added only saw the group once
a message was written in it, someone removed kept it in their list, and a new
name waited for the next message.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import translation
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.activity import ChatActivityProvider
from workspace.chat.models import Conversation, ConversationMember, Message, Reaction
from workspace.chat.services.conversations import update_conversation
from workspace.chat.services.group_sync import create_group_conversation
from workspace.chat.services.system_messages import system_message_label
from workspace.chat.ui.views import _last_message_preview

from .stream import told
from .test_chat import ChatTestMixin

User = get_user_model()

_ABOUT_THE_GROUP = (
    "chat.member.",
    "chat.conversation.created",
    "chat.conversation.updated",
)


def _told_of_the_group(user):
    """The events about a group and its members *user* was told."""
    return [
        (event_type, data)
        for event_type, data in told(user.id)
        if event_type.startswith(_ABOUT_THE_GROUP)
    ]


def _lines(conversation):
    """The facts of each line *conversation* keeps, oldest first."""
    return [
        message.tool_data
        for message in Message.objects.filter(
            conversation=conversation, kind=Message.Kind.SYSTEM
        ).order_by("created_at", "uuid")
    ]


class GroupChangeTestCase(ChatTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.members_url = f"/api/v1/chat/conversations/{self.group.uuid}/members"

    def _as(self, user, method, url, body=None):
        """A request of *user*, with what it announces sent as on a commit."""
        self.client.force_authenticate(user)
        with self.captureOnCommitCallbacks(execute=True):
            return getattr(self.client, method)(url, body, format="json")

    def _member_url(self, user):
        return f"{self.members_url}/{user.id}"

    def _about(self, user):
        return {"conversation": str(self.group.uuid), "user": user.id}

    def _member_events(self, reader):
        """``(type, {conversation, user id, role})`` of what *reader* was told
        about the members."""
        return [
            (
                event_type,
                {**data, "user": data["user"]["id"]},
            )
            for event_type, data in _told_of_the_group(reader)
            if event_type.startswith("chat.member.")
        ]


class MembersComingAndGoingTests(GroupChangeTestCase):
    def test_someone_added_is_told_like_the_members(self):
        response = self._as(
            self.creator, "post", self.members_url, {"user": self.extra_user.id}
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        added = ("chat.member.added", self._about(self.extra_user))
        for reader in (self.extra_user, self.member, self.creator):
            self.assertEqual(self._member_events(reader), [added])
        self.assertEqual(_told_of_the_group(self.outsider), [])

    def test_someone_already_in_is_not_added_again(self):
        self._as(self.creator, "post", self.members_url, {"user": self.member.id})

        self.assertEqual(self._member_events(self.member), [])
        self.assertEqual(_lines(self.group), [])

    def test_someone_removed_is_told_they_went(self):
        response = self._as(self.creator, "delete", self._member_url(self.member))

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        removed = ("chat.member.removed", self._about(self.member))
        self.assertEqual(self._member_events(self.member), [removed])
        self.assertEqual(self._member_events(self.creator), [removed])

    def test_leaving_is_told_as_leaving(self):
        self._as(self.member, "delete", self._member_url(self.member))

        left = ("chat.member.left", self._about(self.member))
        self.assertEqual(self._member_events(self.member), [left])
        self.assertEqual(self._member_events(self.creator), [left])

    def test_a_role_is_told_once_it_changes(self):
        url = self._member_url(self.member)
        self._as(self.creator, "patch", url, {"role": "admin"})
        self._as(self.creator, "patch", url, {"role": "admin"})

        promoted = (
            "chat.member.updated",
            {**self._about(self.member), "role": "admin"},
        )
        self.assertEqual(self._member_events(self.member), [promoted])
        self.assertEqual(self._member_events(self.creator), [promoted])

    def test_the_last_admin_leaving_says_who_the_group_goes_to(self):
        self._as(self.creator, "delete", self._member_url(self.creator))

        self.assertEqual(
            self._member_events(self.member),
            [
                ("chat.member.left", self._about(self.creator)),
                ("chat.member.updated", {**self._about(self.member), "role": "admin"}),
            ],
        )

    def test_a_new_group_reaches_its_people_before_any_message(self):
        response = self._as(
            self.creator,
            "post",
            "/api/v1/chat/conversations",
            {"members": [self.member.id, self.extra_user.id], "title": "Trip"},
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        made = [("chat.conversation.created", {"uuid": response.data["uuid"]})]
        for reader in (self.creator, self.member, self.extra_user):
            self.assertEqual(_told_of_the_group(reader), made)
        self.assertEqual(_lines(Conversation.objects.get(pk=response.data["uuid"])), [])


class RenamingTests(GroupChangeTestCase):
    def setUp(self):
        super().setUp()
        self.url = f"/api/v1/chat/conversations/{self.group.uuid}"

    def test_a_new_name_reaches_every_member(self):
        self._as(self.creator, "patch", self.url, {"title": "Trip"})

        renamed = (
            "chat.conversation.updated",
            {"uuid": str(self.group.uuid), "title": "Trip", "description": ""},
        )
        self.assertEqual(_told_of_the_group(self.member), [renamed])
        self.assertEqual(_told_of_the_group(self.creator), [renamed])

    def test_a_name_given_again_changes_nothing(self):
        self._as(self.creator, "patch", self.url, {"title": "Test Group"})

        self.assertEqual(_told_of_the_group(self.member), [])
        self.assertEqual(_lines(self.group), [])

    def test_a_name_is_judged_against_what_is_stored_now(self):
        # Loaded before someone else renamed the group, as a request does.
        stale = Conversation.objects.get(pk=self.group.pk)
        Conversation.objects.filter(pk=self.group.pk).update(title="Trip")

        with self.captureOnCommitCallbacks(execute=True):
            update_conversation(stale, {"title": "Test Group"}, by=self.creator)

        self.assertEqual(Conversation.objects.get(pk=self.group.pk).title, "Test Group")
        [(_event_type, data)] = _told_of_the_group(self.member)
        self.assertEqual(data["title"], "Test Group")

    def test_a_new_description_is_told_and_keeps_no_line(self):
        self._as(self.creator, "patch", self.url, {"description": "Where we plan"})

        [(event_type, data)] = _told_of_the_group(self.member)
        self.assertEqual(event_type, "chat.conversation.updated")
        self.assertEqual(data["description"], "Where we plan")
        self.assertEqual(_lines(self.group), [])


class LinesTests(GroupChangeTestCase):
    """The line a group keeps of each change."""

    def _name(self, user):
        return {"id": user.id, "name": user.username}

    def test_each_change_keeps_its_line(self):
        self._as(self.creator, "post", self.members_url, {"user": self.extra_user.id})
        self._as(
            self.creator, "patch", self._member_url(self.member), {"role": "admin"}
        )
        self._as(
            self.creator,
            "patch",
            f"/api/v1/chat/conversations/{self.group.uuid}",
            {"title": "Trip"},
        )
        self._as(self.creator, "delete", self._member_url(self.extra_user))
        self._as(self.member, "delete", self._member_url(self.member))

        by = self._name(self.creator)
        self.assertEqual(
            _lines(self.group),
            [
                {
                    "type": "member_added",
                    "users": [self._name(self.extra_user)],
                    "by": by,
                },
                {
                    "type": "member_role_changed",
                    "user": self._name(self.member),
                    "role": "admin",
                    "by": by,
                },
                {"type": "renamed", "title": "Trip", "by": by},
                {
                    "type": "member_removed",
                    "users": [self._name(self.extra_user)],
                    "by": by,
                },
                {"type": "member_left", "user": self._name(self.member)},
            ],
        )

    def test_a_line_reaches_the_open_pages_as_a_message(self):
        self._as(self.creator, "post", self.members_url, {"user": self.extra_user.id})

        [line] = [
            data
            for event_type, data in told(self.member.id)
            if event_type == "chat.message.created"
        ]
        self.assertEqual(line["kind"], "system")
        stored = Message.objects.get(pk=line["uuid"])
        self.assertEqual(stored.tool_data["type"], "member_added")

    def test_a_line_is_nobodys_unread_message(self):
        before = Conversation.objects.get(pk=self.group.pk).updated_at
        with patch("workspace.chat.services.posting.notify_new_message") as notify:
            self._as(
                self.creator, "post", self.members_url, {"user": self.extra_user.id}
            )

        self.assertEqual(
            set(
                ConversationMember.objects.filter(conversation=self.group).values_list(
                    "unread_count", flat=True
                )
            ),
            {0},
        )
        notify.assert_not_called()
        self.assertEqual(Conversation.objects.get(pk=self.group.pk).updated_at, before)

    def test_a_line_is_stored_in_the_language_of_the_instance(self):
        with translation.override("fr"):
            self._as(
                self.creator, "post", self.members_url, {"user": self.extra_user.id}
            )

        line = Message.objects.get(conversation=self.group, kind=Message.Kind.SYSTEM)
        self.assertEqual(line.body, "creator added extra")

    def test_a_direct_message_someone_leaves_keeps_no_line(self):
        self.client.force_authenticate(self.member)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.delete(
                f"/api/v1/chat/conversations/{self.dm.uuid}/members/{self.member.id}"
            )

        self.assertEqual(_lines(self.dm), [])
        self.assertIn(
            "chat.member.left",
            [event_type for event_type, _data in told(self.creator.id)],
        )

    def test_nobody_edits_or_deletes_a_line(self):
        self._as(self.creator, "post", self.members_url, {"user": self.extra_user.id})
        line = Message.objects.get(conversation=self.group, kind=Message.Kind.SYSTEM)
        url = f"/api/v1/chat/messages/{line.uuid}"

        edited = self._as(self.creator, "patch", url, {"body": "Nothing happened"})
        deleted = self._as(self.creator, "delete", url)

        self.assertEqual(edited.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(deleted.status_code, status.HTTP_400_BAD_REQUEST)
        line.refresh_from_db()
        self.assertEqual(line.body, "creator added extra")
        self.assertIsNone(line.deleted_at)

    def test_the_conversation_shows_the_line_in_words(self):
        self._as(self.creator, "post", self.members_url, {"user": self.extra_user.id})
        self.client.force_login(self.member)

        response = self.client.get(f"/chat/{self.group.uuid}/messages")

        self.assertContains(response, "creator added extra")

    def test_the_sidebar_previews_the_line_without_an_author(self):
        self._as(self.creator, "post", self.members_url, {"user": self.extra_user.id})
        line = Message.objects.select_related("author").get(
            conversation=self.group, kind=Message.Kind.SYSTEM
        )

        self.assertEqual(_last_message_preview(line), "creator added extra")


class LinesAreNobodysMessagesTests(GroupChangeTestCase):
    """A line is filed under the member who made the change, or the one it
    is about, and counts as a message of neither."""

    def setUp(self):
        super().setUp()
        self._as(self.creator, "post", self.members_url, {"user": self.extra_user.id})
        self.client.force_authenticate(self.member)

    def test_the_statistics_of_a_group_leave_its_lines_out(self):
        stats = self.client.get(
            f"/api/v1/chat/conversations/{self.group.uuid}/stats"
        ).data

        self.assertEqual(stats["message_count"], 0)
        self.assertEqual(stats["messages_per_member"], [])

    def test_a_reaction_to_a_line_counts_in_no_statistic(self):
        line = Message.objects.get(conversation=self.group, kind=Message.Kind.SYSTEM)
        Reaction.objects.create(message=line, user=self.member, emoji="👍")

        stats = self.client.get(
            f"/api/v1/chat/conversations/{self.group.uuid}/stats"
        ).data

        self.assertEqual(stats["reaction_count"], 0)

    def test_a_search_finds_no_line(self):
        found = self.client.get(
            f"/api/v1/chat/conversations/{self.group.uuid}/messages", {"q": "added"}
        )

        self.assertEqual(found.status_code, status.HTTP_200_OK)
        self.assertEqual(found.data, [])

    def test_the_activity_of_a_member_counts_no_line(self):
        stats = ChatActivityProvider().get_stats(self.creator.id)

        self.assertEqual(stats["total_messages"], 0)


class LineWordingTests(TestCase):
    """What each line says, from its facts alone."""

    ALICE = {"id": 1, "name": "Alice"}
    BOB = {"id": 2, "name": "Bob"}

    def _says(self, **facts):
        return system_message_label(facts)

    def test_arrivals(self):
        self.assertEqual(
            self._says(type="member_added", users=[self.BOB], by=self.ALICE),
            "Alice added Bob",
        )
        self.assertEqual(
            self._says(type="member_added", users=[self.BOB], by=None),
            "Bob joined the group",
        )
        self.assertEqual(
            self._says(type="member_added", users=[self.ALICE, self.BOB], by=None),
            "2 people joined the group",
        )

    def test_departures(self):
        self.assertEqual(
            self._says(type="member_removed", users=[self.BOB], by=self.ALICE),
            "Alice removed Bob",
        )
        self.assertEqual(
            self._says(type="member_removed", users=[self.BOB], by=None),
            "Bob is no longer in the group",
        )
        self.assertEqual(
            self._says(type="member_removed", users=[self.ALICE, self.BOB], by=None),
            "2 people are no longer in the group",
        )
        self.assertEqual(
            self._says(type="member_left", user=self.BOB), "Bob left the group"
        )

    def test_roles(self):
        def role(role, by):
            return self._says(
                type="member_role_changed", user=self.BOB, role=role, by=by
            )

        self.assertEqual(role("admin", self.ALICE), "Alice made Bob an admin")
        self.assertEqual(role("admin", None), "Bob is now an admin")
        self.assertEqual(
            role("member", self.ALICE), "Alice removed the admin role from Bob"
        )
        self.assertEqual(role("member", self.BOB), "Bob is no longer an admin")

    def test_a_new_name(self):
        self.assertEqual(
            self._says(type="renamed", title="Trip", by=self.ALICE),
            "Alice renamed the group to Trip",
        )

    def test_facts_of_an_unknown_kind_say_nothing(self):
        self.assertEqual(self._says(type="something_new"), "")
        self.assertEqual(system_message_label(None), "")

    def test_a_reader_gets_the_line_in_their_language(self):
        with translation.override("fr"):
            self.assertEqual(
                self._says(type="member_added", users=[self.BOB], by=self.ALICE),
                "Alice a ajouté Bob",
            )


class FollowedGroupsTests(TestCase):
    """A conversation that follows groups says who they bring in and take out."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.eve = User.objects.create_user(username="eve", password="pass")
        self.team = Group.objects.create(name="Team")
        self.alice.groups.add(self.team)
        with self.captureOnCommitCallbacks(execute=True):
            self.channel = create_group_conversation(self.alice, [self.team])

    def _member_events(self, reader):
        return [
            (event_type, data["user"]["id"])
            for event_type, data in _told_of_the_group(reader)
            if event_type.startswith("chat.member.")
        ]

    def test_making_one_tells_its_people_and_keeps_no_line(self):
        self.assertEqual(
            _told_of_the_group(self.alice),
            [("chat.conversation.created", {"uuid": str(self.channel.uuid)})],
        )
        self.assertEqual(_lines(self.channel), [])

    def test_someone_joining_a_group_is_told_and_gets_a_line(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.bob.groups.add(self.team)

        added = [("chat.member.added", self.bob.id)]
        self.assertEqual(self._member_events(self.bob), added)
        self.assertEqual(self._member_events(self.alice), added)
        self.assertEqual(
            _lines(self.channel),
            [
                {
                    "type": "member_added",
                    "users": [{"id": self.bob.id, "name": "bob"}],
                    "by": None,
                }
            ],
        )

    def test_several_people_joining_at_once_share_one_line(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.team.user_set.add(self.bob, self.eve)

        self.assertEqual(
            self._member_events(self.alice),
            [("chat.member.added", self.bob.id), ("chat.member.added", self.eve.id)],
        )
        [line] = _lines(self.channel)
        self.assertEqual(system_message_label(line), "2 people joined the group")

    def test_someone_taken_out_of_a_group_is_told_they_went(self):
        self.bob.groups.add(self.team)
        with self.captureOnCommitCallbacks(execute=True):
            self.bob.groups.remove(self.team)

        removed = ("chat.member.removed", self.bob.id)
        self.assertIn(removed, self._member_events(self.bob))
        self.assertIn(removed, self._member_events(self.alice))
        self.assertEqual(
            system_message_label(_lines(self.channel)[-1]),
            "bob is no longer in the group",
        )
