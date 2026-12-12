"""Catching up in the sidebar: the Unread tab, the shortcut to the next
unread conversation and marking everything read.

Skipped unless ``E2E=1`` is set.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.chat.models import Conversation, ConversationMember
from workspace.common.tests.e2e.base import PlaywrightTestCase


class CatchingUpTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="viewer", password="pass12345")
        self.convs = {}
        for name, unread in (("anna", 2), ("bruno", 0), ("chloe", 1)):
            peer = self.create_user(username=name)
            conv = Conversation.objects.create(
                kind=Conversation.Kind.DM, created_by=self.user
            )
            ConversationMember.objects.create(
                conversation=conv, user=self.user, unread_count=unread
            )
            ConversationMember.objects.create(conversation=conv, user=peer)
            self.convs[name] = conv

    def _open_chat(self):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat")
        self.rows = self.page.locator("#conversation-list li[data-conversation-row]")
        expect(self.rows).to_have_count(3)

    def _row(self, name):
        return self.page.locator(f"#conv-item-{self.convs[name].pk}")

    def test_the_unread_tab_shows_the_conversations_left_to_read(self):
        self._open_chat()

        self.page.get_by_role("tab", name="Unread").click()

        expect(self._row("anna")).to_be_visible()
        expect(self._row("chloe")).to_be_visible()
        expect(self._row("bruno")).to_be_hidden()

        self.page.get_by_role("tab", name="All").click()
        expect(self._row("bruno")).to_be_visible()

    def test_the_shortcut_opens_each_unread_conversation_in_turn(self):
        self._open_chat()
        opened = []
        for _ in range(2):
            self.page.keyboard.press("Alt+Shift+ArrowDown")
            self.page.wait_for_url("**/chat/*")
            opened.append(self.page.url.rsplit("/", 1)[-1])
            # Opening reads it: the next press moves on.
            self.page.wait_for_function(
                "(uuid) => Alpine.$data(document.querySelector('#chat-drawer'))"
                ".conversations.find(c => c.uuid === uuid)?.unread_count === 0",
                arg=opened[-1],
            )

        self.assertEqual(
            sorted(opened),
            sorted([str(self.convs["anna"].pk), str(self.convs["chloe"].pk)]),
        )

    def test_marking_everything_read_clears_the_list_and_the_tab_title(self):
        self._open_chat()
        expect(self.page).to_have_title("(3) Chat - Workspace")
        self.page.get_by_role("tab", name="Unread").click()

        self.page.get_by_role("button", name="Mark all as read").click()

        expect(self.page.get_by_text("You are all caught up")).to_be_visible()
        expect(self.page).to_have_title("Chat - Workspace")
        self.assertEqual(
            ConversationMember.objects.filter(
                user=self.user, unread_count__gt=0
            ).count(),
            0,
        )

    def test_the_rail_marks_everything_read_on_a_phone(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self._open_chat()

        self.page.get_by_role("button", name="Mark all as read").click()

        expect(self.page).to_have_title("Chat - Workspace")
        self.assertEqual(
            ConversationMember.objects.filter(
                user=self.user, unread_count__gt=0
            ).count(),
            0,
        )
