import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    PinnedMessage,
    ThreadParticipant,
)
from workspace.chat.services.rendering import render_message_body
from workspace.notifications.services.notifications import notify_stream

User = get_user_model()


class ThreadMessagesViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(username="alice", password="secret")
        self.mallory = User.objects.create_user(username="mallory", password="secret")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.alice
        )
        self.root = self._message("the root message")
        self.reply = self._message(
            "the threaded reply", reply_to=self.root, thread_root=self.root
        )
        self.url = reverse(
            "chat_ui:thread_messages", kwargs={"root_uuid": self.root.uuid}
        )

    def _message(self, body, **kwargs):
        # body_html too: the bubble renders the rendered HTML only, so a
        # message built with body alone is an empty bubble and every text
        # assertion would silently match the data-body attribute instead.
        return Message.objects.create(
            conversation=self.conversation,
            author=self.alice,
            body=body,
            body_html=render_message_body(body),
            **kwargs,
        )

    def tearDown(self):
        cache.clear()

    def test_the_thread_renders_the_root_and_its_replies(self):
        self.client.force_login(self.alice)
        html = self.client.get(self.url).content.decode()
        self.assertIn("the root message", html)
        self.assertIn("the threaded reply", html)

    def test_thread_message_ids_do_not_collide_with_the_main_flow(self):
        self.client.force_login(self.alice)
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'id="tmsg-{self.root.uuid}"', html)
        self.assertNotIn(f'id="msg-{self.root.uuid}"', html)

    def test_a_non_member_cannot_read_a_thread(self):
        self.client.force_login(self.mallory)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_a_thread_elsewhere_answers_like_one_that_does_not_exist(self):
        """No existence oracle: a root in a conversation the caller is not in
        and an unknown root get the same answer."""
        self.client.force_login(self.mallory)
        unknown = reverse("chat_ui:thread_messages", kwargs={"root_uuid": uuid.uuid4()})
        self.assertEqual(
            self.client.get(self.url).status_code,
            self.client.get(unknown).status_code,
        )

    def test_a_member_who_left_cannot_read_a_thread(self):
        ConversationMember.objects.filter(
            conversation=self.conversation, user=self.alice
        ).update(left_at=timezone.now())
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_the_panel_drops_the_quote_of_the_root_it_already_shows(self):
        self.client.force_login(self.alice)
        html = self.client.get(self.url).content.decode()
        # The reply answers the root, which the panel renders right above it.
        # Repeating it as a quote on every reply is noise. The quote is built
        # client-side by the <chat-message-group> shell from the data-reply-*
        # attributes; suppressing it means not emitting them. The root's own
        # bubble legitimately stays on the page, so assert on the attribute.
        self.assertNotIn(f'data-reply-uuid="{self.root.uuid}"', html)

    def test_the_panel_keeps_the_quote_when_a_reply_answers_another_reply(self):
        self._message(
            "answering the reply, not the root",
            reply_to=self.reply,
            thread_root=self.root,
        )
        self.client.force_login(self.alice)
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'data-reply-uuid="{self.reply.uuid}"', html)

    def test_the_main_flow_keeps_the_quote(self):
        self.client.force_login(self.alice)
        flow_url = reverse(
            "chat_ui:conversation_messages",
            kwargs={"conversation_uuid": self.conversation.uuid},
        )
        self._message("an old-style inline reply", reply_to=self.root)
        html = self.client.get(flow_url).content.decode()
        self.assertIn(f'data-reply-uuid="{self.root.uuid}"', html)

    def test_a_malformed_message_still_shows_the_root(self):
        # A ?message= that does not parse opens the latest page, which heads
        # with the root.
        self.client.force_login(self.alice)
        html = self.client.get(self.url, {"message": "not-a-uuid"}).content.decode()
        self.assertIn("the root message", html)

    def test_a_message_outside_the_thread_still_shows_the_root(self):
        self.client.force_login(self.alice)
        stranger = self._message("elsewhere")
        html = self.client.get(
            self.url, {"message": str(stranger.uuid)}
        ).content.decode()
        self.assertIn("the root message", html)

    def test_a_reply_is_not_a_thread_root(self):
        self.client.force_login(self.alice)
        url = reverse("chat_ui:thread_messages", kwargs={"root_uuid": self.reply.uuid})
        self.assertEqual(self.client.get(url).status_code, 404)


class ThreadReadViewTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="secret")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        self.membership = ConversationMember.objects.create(
            conversation=self.conversation, user=self.alice, unread_count=5
        )
        self.root = Message.objects.create(
            conversation=self.conversation, author=self.alice, body="root"
        )
        ThreadParticipant.objects.create(
            root_message=self.root, user=self.alice, unread_count=3
        )
        self.url = reverse("chat-thread-read", kwargs={"uuid": self.root.uuid})

    def tearDown(self):
        cache.clear()

    def test_reading_a_thread_clears_its_share_of_the_conversation_badge(self):
        self.client.force_login(self.alice)
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.unread_count, 2)
        participant = ThreadParticipant.objects.get(
            root_message=self.root, user=self.alice
        )
        self.assertEqual(participant.unread_count, 0)

    def test_reading_the_same_thread_twice_only_clears_it_once(self):
        # The second call finds the counter already at zero, so it must leave
        # the conversation badge where the first call put it.
        self.client.force_login(self.alice)
        first = self.client.post(self.url)
        second = self.client.post(self.url)

        self.assertEqual(first.status_code, 204)
        self.assertEqual(second.status_code, 204)
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.unread_count, 2)

    def _notify_alice(self):
        (notification,) = notify_stream(
            recipient_ids=[self.alice.pk],
            source=self.conversation,
            origin="chat",
            title="bob",
            body="a reply",
        )
        return notification

    def test_reading_the_last_unread_thread_reads_the_conversation_notification(self):
        # Someone reading a reply in the open thread panel has seen it: left
        # unread, the notification would still ring their phone a minute
        # later, once the push deferred while they were active is retried.
        ConversationMember.objects.filter(pk=self.membership.pk).update(unread_count=3)
        notification = self._notify_alice()
        self.client.force_login(self.alice)

        self.client.post(self.url)

        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

    def test_a_notification_still_standing_for_other_messages_stays_unread(self):
        notification = self._notify_alice()
        self.client.force_login(self.alice)

        self.client.post(self.url)

        self.membership.refresh_from_db()
        self.assertEqual(self.membership.unread_count, 2)
        notification.refresh_from_db()
        self.assertIsNone(notification.read_at)

    def test_the_conversation_badge_never_goes_negative(self):
        ConversationMember.objects.filter(pk=self.membership.pk).update(unread_count=1)
        self.client.force_login(self.alice)
        self.client.post(self.url)
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.unread_count, 0)

    def test_a_reply_does_not_name_a_thread(self):
        reply = Message.objects.create(
            conversation=self.conversation,
            author=self.alice,
            body="reply",
            reply_to=self.root,
            thread_root=self.root,
        )
        self.client.force_login(self.alice)
        resp = self.client.post(
            reverse("chat-thread-read", kwargs={"uuid": reply.uuid})
        )
        self.assertEqual(resp.status_code, 404)
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.unread_count, 5)

    def test_a_thread_out_of_reach_answers_like_an_unknown_one(self):
        outsider = User.objects.create_user(username="outsider", password="secret")
        self.client.force_login(outsider)

        def answer(root_uuid):
            resp = self.client.post(
                reverse("chat-thread-read", kwargs={"uuid": root_uuid})
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.root.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.root.uuid)[0], 404)


class ThreadSearchTests(TestCase):
    """A search hit inside a thread has to say so, or the UI cannot reach it."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="secret")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.alice
        )
        self.root = Message.objects.create(
            conversation=self.conversation, author=self.alice, body="needle in the root"
        )
        self.reply = Message.objects.create(
            conversation=self.conversation,
            author=self.alice,
            body="needle in a reply",
            reply_to=self.root,
            thread_root=self.root,
        )
        self.client.force_login(self.alice)

    def tearDown(self):
        cache.clear()

    def _search(self):
        url = reverse(
            "chat-messages",
            kwargs={"conversation_uuid": self.conversation.uuid},
        )
        return {r["body"]: r for r in self.client.get(url, {"q": "needle"}).json()}

    def test_a_threaded_hit_carries_its_thread_root(self):
        results = self._search()
        self.assertEqual(
            results["needle in a reply"]["thread_root"], str(self.root.uuid)
        )

    def test_a_main_flow_hit_carries_no_thread_root(self):
        results = self._search()
        self.assertIsNone(results["needle in the root"]["thread_root"])

    def test_the_list_narrows_to_one_thread_or_to_the_main_flow(self):
        url = reverse(
            "chat-messages", kwargs={"conversation_uuid": self.conversation.uuid}
        )

        def bodies(thread_root):
            listed = self.client.get(url, {"thread_root": thread_root}).json()
            return [message["body"] for message in listed]

        self.assertEqual(bodies(str(self.root.uuid)), ["needle in a reply"])
        self.assertEqual(bodies("none"), ["needle in the root"])


class ThreadPanelRenderingTests(TestCase):
    """Structure of the rendered panel: pagination, deletions, pins."""

    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(username="alice", password="secret")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.alice
        )
        self.root = Message.objects.create(
            conversation=self.conversation, author=self.alice, body="the root message"
        )
        self.reply = Message.objects.create(
            conversation=self.conversation,
            author=self.alice,
            body="the threaded reply",
            reply_to=self.root,
            thread_root=self.root,
        )
        self.url = reverse(
            "chat_ui:thread_messages", kwargs={"root_uuid": self.root.uuid}
        )
        self.client.force_login(self.alice)

    def tearDown(self):
        cache.clear()

    def test_the_root_renders_outside_the_paginated_list(self):
        # "Load older" prepends fetched content into #thread-message-list, so a
        # root inside it would sink below the older replies it prepends.
        html = self.client.get(self.url).content.decode()
        list_part = html.split('id="thread-message-list"', 1)[1]
        self.assertNotIn(f'id="tmsg-{self.root.uuid}"', list_part)
        self.assertIn(f'id="tmsg-{self.root.uuid}"', html)

    def test_an_offset_page_keeps_the_root_out_of_its_items(self):
        # An older or newer page merges its items into the panel and leaves
        # the root alone: a root among those items would be shown twice.
        html = self.client.get(self.url, {"limit": "1", "offset": "0"}).content.decode()
        items = html.split('id="thread-message-list-items"', 1)[1]
        self.assertNotIn(f'id="tmsg-{self.root.uuid}"', items)
        self.assertIn(f'id="tmsg-{self.reply.uuid}"', items)

    def test_a_deleted_reply_is_not_rendered(self):
        # The footer advertises recount_thread's number, which counts live
        # replies only - the panel must show that many, not placeholders.
        self.reply.deleted_at = timezone.now()
        self.reply.save(update_fields=["deleted_at"])
        html = self.client.get(self.url).content.decode()
        self.assertNotIn(f'id="tmsg-{self.reply.uuid}"', html)

    def test_the_list_carries_its_conversation_for_the_panel_to_verify(self):
        # The panel compares this against the conversation it sits in: a
        # crafted ?thread= deep link can point at any thread the user is a
        # member of, and without the stamp the panel cannot notice.
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'data-conversation-uuid="{self.conversation.uuid}"', html)

    def test_a_pinned_reply_keeps_its_marker(self):
        PinnedMessage.objects.create(
            conversation=self.conversation, message=self.reply, pinned_by=self.alice
        )
        resp = self.client.get(self.url)
        self.assertIn(self.reply.uuid, resp.context["pinned_message_ids"])


class MarkReadThreadInteractionTests(TestCase):
    """The conversation badge and the thread counters denormalise one number,
    so every path that zeroes one half must zero the other."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="secret")
        self.bob = User.objects.create_user(username="bob", password="secret")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        self.membership = ConversationMember.objects.create(
            conversation=self.conversation, user=self.alice
        )
        ConversationMember.objects.create(conversation=self.conversation, user=self.bob)
        self.root = Message.objects.create(
            conversation=self.conversation, author=self.alice, body="root"
        )
        self.client.force_login(self.alice)

    def tearDown(self):
        cache.clear()

    def _post_as_bob(self, body, reply_to=None):
        api = APIClient()
        api.force_authenticate(user=self.bob)
        payload = {"body": body}
        if reply_to is not None:
            payload["reply_to"] = str(reply_to.uuid)
        api.post(
            reverse(
                "chat-messages", kwargs={"conversation_uuid": self.conversation.uuid}
            ),
            payload,
            format="json",
        )

    def _mark_conversation_read(self):
        return self.client.post(
            reverse("chat-conversation-read", kwargs={"uuid": self.conversation.uuid})
        )

    def _badge(self):
        self.membership.refresh_from_db()
        return self.membership.unread_count

    def test_marking_the_conversation_read_settles_the_thread_counters(self):
        self._post_as_bob("a reply", reply_to=self.root)
        self._mark_conversation_read()
        participant = ThreadParticipant.objects.get(
            root_message=self.root, user=self.alice
        )
        self.assertEqual(participant.unread_count, 0)
        self.assertIsNotNone(participant.last_read_at)

    def test_an_old_thread_backlog_cannot_eat_later_unread(self):
        # Replies arrive, the user opens the conversation (mark read), five
        # main-flow messages follow, and only then the old thread is opened:
        # its stale backlog must not be subtracted from a badge that already
        # dropped it.
        for i in range(3):
            self._post_as_bob(f"reply {i}", reply_to=self.root)
        self._mark_conversation_read()
        for i in range(5):
            self._post_as_bob(f"main {i}")
        self.assertEqual(self._badge(), 5)

        resp = self.client.post(
            reverse("chat-thread-read", kwargs={"uuid": self.root.uuid})
        )

        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self._badge(), 5)

    def test_rejoining_a_conversation_restarts_the_thread_counters(self):
        # Rejoining resets the badge to zero; a stale thread backlog surviving
        # it would later be subtracted from unread the user never saw.
        self._post_as_bob("a reply", reply_to=self.root)
        ConversationMember.objects.filter(pk=self.membership.pk).update(
            left_at=timezone.now()
        )
        ConversationMember.objects.filter(
            conversation=self.conversation, user=self.bob
        ).update(role=ConversationMember.Role.ADMIN)

        api = APIClient()
        api.force_authenticate(user=self.bob)
        api.post(
            reverse(
                "chat-conversation-members",
                kwargs={"conversation_uuid": self.conversation.uuid},
            ),
            {"user": self.alice.id},
            format="json",
        )

        participant = ThreadParticipant.objects.get(
            root_message=self.root, user=self.alice
        )
        self.assertEqual(participant.unread_count, 0)
        self.assertEqual(self._badge(), 0)


class QuoteIntoThreadTests(TestCase):
    """A main-flow quote pointing at a threaded reply must carry the thread
    root, or the click pages the flow back forever hunting a message that is
    not there."""

    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(username="alice", password="secret")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.alice
        )
        self.root = Message.objects.create(
            conversation=self.conversation, author=self.alice, body="the root"
        )
        self.reply = Message.objects.create(
            conversation=self.conversation,
            author=self.alice,
            body="a threaded reply",
            reply_to=self.root,
            thread_root=self.root,
        )
        self.client.force_login(self.alice)

    def tearDown(self):
        cache.clear()

    def _flow_html(self):
        return self.client.get(
            reverse(
                "chat_ui:conversation_messages",
                kwargs={"conversation_uuid": self.conversation.uuid},
            )
        ).content.decode()

    def test_a_quote_of_a_threaded_reply_carries_the_thread_root(self):
        # The <chat-message-group> shell builds the quote's scrollToMessage
        # call from these attributes; the root riding along is what makes the
        # click open the thread panel.
        Message.objects.create(
            conversation=self.conversation,
            author=self.alice,
            body="quoting the threaded reply from the flow",
            reply_to=self.reply,
        )
        html = self._flow_html()
        self.assertIn(f'data-reply-uuid="{self.reply.uuid}"', html)
        self.assertIn(f'data-reply-thread-root="{self.root.uuid}"', html)

    def test_a_quote_of_a_main_flow_message_carries_none(self):
        Message.objects.create(
            conversation=self.conversation,
            author=self.alice,
            body="quoting the root from the flow",
            reply_to=self.root,
        )
        html = self._flow_html()
        self.assertIn(f'data-reply-uuid="{self.root.uuid}"', html)
        self.assertNotIn("data-reply-thread-root", html)
