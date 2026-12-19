"""The messages partial drawing again what the list on screen shows.

``?since=`` brings in what arrived after the last item, ``?item=`` redraws
items after a change to one of their messages. Either answer must leave the
list as a full load would draw it.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from workspace.chat.models import Conversation, ConversationMember, Message

User = get_user_model()

T0 = datetime(2026, 3, 10, 9, 0, tzinfo=UTC)


def squash(html):
    return " ".join(html.split())


class InPlaceRenderTestCase(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="G", created_by=self.alice
        )
        for user in (self.alice, self.bob):
            ConversationMember.objects.create(conversation=self.conversation, user=user)
        self.url = reverse(
            "chat_ui:conversation_messages",
            kwargs={"conversation_uuid": self.conversation.uuid},
        )
        self.client.force_login(self.alice)

    def say(self, author, at, body="hi", **fields):
        message = Message.objects.create(
            conversation=self.conversation, author=author, body=body, **fields
        )
        Message.objects.filter(pk=message.pk).update(created_at=at)
        message.created_at = at
        return message

    def since(self, message, **params):
        return self.client.get(self.url, {"since": str(message.uuid), **params})

    def items(self, *items, **params):
        return self.client.get(
            self.url,
            {"item": [",".join(str(m.uuid) for m in item) for item in items], **params},
        )

    def stretch(self, response, key):
        """The inner HTML of the element answered for item *key*."""
        html = response.content.decode()
        opening = re.compile(r'<div\s+id="msg-item-([^"]+)"\s+data-conversation-uuid')
        wrappers = list(opening.finditer(html))
        [index] = [i for i, m in enumerate(wrappers) if m[1] == str(key.uuid)]
        start = html.index(">", wrappers[index].start()) + 1
        # The stretch's wrapper is the last element of an answer to since=,
        # and is followed by the next one in an answer to item=.
        end = wrappers[index + 1].start() if index + 1 < len(wrappers) else len(html)
        return html[start : html.rindex("</div>", start, end)]

    def group_tags(self, html):
        return re.findall(r"<chat-message-group[^>]*>", html)


class SinceTests(InPlaceRenderTestCase):
    def test_a_message_from_the_same_author_joins_the_last_group(self):
        self.say(self.alice, T0)
        first = self.say(self.bob, T0 + timedelta(minutes=1))
        second = self.say(self.bob, T0 + timedelta(minutes=2))

        response = self.since(first)

        self.assertEqual(response.status_code, 200)
        stretch = self.stretch(response, first)
        groups = self.group_tags(stretch)
        self.assertEqual(len(groups), 1)
        self.assertIn(f'id="msg-item-{first.uuid}"', groups[0])
        self.assertIn(f'id="msg-{second.uuid}"', stretch)
        # The day is already on screen above the item.
        self.assertNotIn("data-day=", stretch)

    def test_the_window_ends_past_the_new_messages(self):
        self.say(self.alice, T0)
        first = self.say(self.bob, T0 + timedelta(minutes=1))
        self.say(self.bob, T0 + timedelta(minutes=2))

        html = self.since(first).content.decode()

        self.assertIn('data-offset="1" data-end="3" data-has-newer="false"', html)

    def test_the_first_group_still_continues_the_author_above(self):
        self.say(self.alice, T0)
        later = self.say(self.alice, T0 + timedelta(minutes=10))

        groups = self.group_tags(self.stretch(self.since(later), later))

        self.assertEqual(len(groups), 1)
        self.assertIn(" continues ", groups[0])

    def test_the_group_opening_the_window_repeats_its_author(self):
        # A page cut in the middle of Alice's messages shows her name on its
        # first group: drawn again, it does not join the one out of the window.
        self.say(self.alice, T0)
        later = self.say(self.alice, T0 + timedelta(minutes=10))

        response = self.since(later, top=str(later.uuid))

        [group] = self.group_tags(self.stretch(response, later))
        self.assertNotIn(" continues ", group)

    def test_a_new_day_gets_its_separator(self):
        first = self.say(self.alice, T0)
        self.say(self.alice, T0 + timedelta(days=1))

        stretch = self.stretch(self.since(first), first)

        days = re.findall(r'data-day="([^"]+)"', stretch)
        self.assertEqual(days, ["2026-03-11"])

    def test_it_draws_what_a_full_load_draws(self):
        start = self.say(self.alice, T0)
        self.say(self.alice, T0 + timedelta(minutes=1))
        self.say(self.bob, T0 + timedelta(minutes=2))
        self.say(self.bob, T0 + timedelta(minutes=20))
        gone = self.say(self.bob, T0 + timedelta(minutes=21))
        gone.deleted_at = timezone.now()
        gone.save(update_fields=["deleted_at"])
        self.say(self.bob, T0 + timedelta(minutes=22))
        self.say(self.alice, T0 + timedelta(days=1))

        page = self.client.get(self.url).content.decode()
        listed = page[page.index('id="message-list-items"') :]
        listed = listed[listed.index(">") + 1 : listed.rindex("</div>")]
        listed = listed[: listed.rindex("</div>")]
        # The full page opens on the separator of the first day, which a
        # stretch leaves to the list above it.
        first_day = re.search(r'<div\s+class="divider.*?</div>', listed, re.S)
        listed = listed[: first_day.start()] + listed[first_day.end() :]
        self.assertEqual(len(self.group_tags(listed)), 6)

        self.assertEqual(squash(self.stretch(self.since(start), start)), squash(listed))

    def test_an_unknown_message_is_not_found(self):
        self.assertEqual(
            self.client.get(self.url, {"since": str(uuid.uuid4())}).status_code, 404
        )

    def test_a_reply_kept_out_of_the_flow_is_not_found(self):
        root = self.say(self.alice, T0)
        # Replies are kept out of the flow unless the reader asks otherwise.
        reply = self.say(self.bob, T0 + timedelta(minutes=1), thread_root=root)

        self.assertEqual(self.since(reply).status_code, 404)

    def test_a_message_of_another_conversation_is_not_found(self):
        other = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="H", created_by=self.bob
        )
        stranger = Message.objects.create(
            conversation=other, author=self.bob, body="elsewhere"
        )

        self.assertEqual(self.since(stranger).status_code, 404)


class ItemTests(InPlaceRenderTestCase):
    def test_each_item_is_drawn_in_the_element_with_its_id(self):
        first = self.say(self.alice, T0)
        second = self.say(self.alice, T0 + timedelta(minutes=1))
        other = self.say(self.bob, T0 + timedelta(minutes=2))

        response = self.items([first, second], [other])

        self.assertEqual(response.status_code, 200)
        mine = self.stretch(response, first)
        self.assertIn(f'id="msg-{first.uuid}"', mine)
        self.assertIn(f'id="msg-{second.uuid}"', mine)
        self.assertNotIn(f'id="msg-{other.uuid}"', mine)
        self.assertIn(f'id="msg-{other.uuid}"', self.stretch(response, other))

    def test_an_item_does_not_join_the_one_named_next_to_it(self):
        first = self.say(self.alice, T0)
        second = self.say(self.alice, T0 + timedelta(minutes=1))

        response = self.items([first], [second])

        self.assertEqual(len(self.group_tags(self.stretch(response, first))), 1)
        self.assertEqual(len(self.group_tags(self.stretch(response, second))), 1)

    def test_only_the_item_opening_the_window_repeats_its_author(self):
        self.say(self.alice, T0)
        top = self.say(self.alice, T0 + timedelta(minutes=10))
        below = self.say(self.alice, T0 + timedelta(minutes=20))

        response = self.items([top], [below], top=str(top.uuid))

        [opening] = self.group_tags(self.stretch(response, top))
        [continuing] = self.group_tags(self.stretch(response, below))
        self.assertNotIn(" continues ", opening)
        self.assertIn(" continues ", continuing)

    def test_a_deleted_message_splits_its_group(self):
        first = self.say(self.bob, T0)
        gone = self.say(self.bob, T0 + timedelta(minutes=1))
        last = self.say(self.bob, T0 + timedelta(minutes=2))
        gone.deleted_at = timezone.now()
        gone.save(update_fields=["deleted_at"])

        groups = self.group_tags(self.stretch(self.items([first, gone, last]), first))

        self.assertEqual(len(groups), 3)
        self.assertIn(f'id="msg-item-{last.uuid}"', groups[2])
        # Same author right above: no second name and avatar.
        self.assertIn(" continues ", groups[2])

    def test_a_receipt_reads_the_members_as_they_are_now(self):
        mine = self.say(self.alice, T0)
        self.assertIn("data-read-pending", self.stretch(self.items([mine]), mine))

        ConversationMember.objects.filter(user=self.bob).update(
            last_read_at=T0 + timedelta(minutes=1)
        )

        self.assertNotIn("data-read-pending", self.stretch(self.items([mine]), mine))

    def test_a_message_out_of_reach_draws_nothing(self):
        other = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="H", created_by=self.bob
        )
        stranger = Message.objects.create(
            conversation=other, author=self.bob, body="elsewhere"
        )

        stretch = self.stretch(self.items([stranger]), stranger)

        self.assertNotIn("elsewhere", stretch)
        self.assertEqual(self.group_tags(stretch), [])

    def test_too_many_items_are_refused(self):
        message = self.say(self.alice, T0)
        response = self.client.get(self.url, {"item": [str(message.uuid)] * 51})

        self.assertEqual(response.status_code, 400)

    def test_a_non_member_is_refused(self):
        message = self.say(self.alice, T0)
        stranger = User.objects.create_user(username="eve", password="pw")
        self.client.force_login(stranger)

        self.assertEqual(self.items([message]).status_code, 403)
