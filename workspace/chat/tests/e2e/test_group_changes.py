"""E2E: what changes about a group shows on an open page without a reload.

Someone brought into a group saw it only once a message was written in it,
someone taken out kept it in their list, and a new name waited for the next
message.

Drives the events the services really emit through the same window event the
SSE client dispatches, so everything from the Alpine binding down is the
production path.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import os

from playwright.sync_api import expect

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.conversations import (
    end_membership,
    set_member_role,
    update_conversation,
)
from workspace.chat.services.members import add_member
from workspace.chat.sse_provider import SLUG
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.core.sse_registry import read_user_events

SHOTS = os.environ.get("SHOTS")


class GroupChangesLiveTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.viewer = self.create_user(username="viewer", password="pass12345")
        self.alice = self.create_user(username="alice")
        self.bob = self.create_user(username="bob")
        self.group = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Trip planning", created_by=self.alice
        )
        ConversationMember.objects.create(
            conversation=self.group,
            user=self.alice,
            role=ConversationMember.Role.ADMIN,
        )
        self.bob_membership = ConversationMember.objects.create(
            conversation=self.group, user=self.bob
        )
        self._cursor = None

    def _deliver(self):
        """Hand the browser what the viewer's log holds, as the SSE client does."""
        entries, self._cursor = read_user_events(SLUG, self.viewer.id, self._cursor)
        for _position, event in entries:
            self.page.evaluate(
                "([type, data]) => window.dispatchEvent("
                "new CustomEvent('sse:' + type, { detail: data }))",
                [event["type"], event["data"]],
            )

    def _shoot(self, name):
        """Capture the page when SHOTS names a directory (PR screenshots)."""
        if SHOTS:
            self.page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))

    def test_a_group_shows_what_happens_to_it_as_it_happens(self):
        self.login_as(self.viewer)
        self.page.goto(f"{self.live_server_url}/chat")
        sidebar = self.page.locator("#conversation-list")
        expect(sidebar).to_be_attached()
        expect(sidebar.get_by_text("Trip planning")).to_have_count(0)

        # Brought in: the group appears before anyone writes in it.
        membership, _added = add_member(self.group, self.viewer, by=self.alice)
        self._deliver()
        expect(sidebar.get_by_text("Trip planning")).to_be_visible()

        sidebar.get_by_text("Trip planning").click()
        messages = self.page.locator("#messages-container")
        expect(messages.get_by_text("alice added viewer")).to_be_visible()

        # Each change leaves its line in the open conversation.
        update_conversation(self.group, {"title": "Road trip"}, by=self.alice)
        set_member_role(self.bob_membership, "admin", by=self.alice)
        end_membership(self.bob_membership, by=self.bob)
        self._deliver()
        for line in (
            "alice renamed the group to Road trip",
            "alice made bob an admin",
            "bob left the group",
        ):
            expect(messages.get_by_text(line)).to_be_visible()
        expect(sidebar.get_by_text("Road trip")).to_be_visible()
        expect(sidebar.get_by_text("Trip planning")).to_have_count(0)
        self._shoot("group-lines")

        # Taken out: the group goes, the one on screen included.
        end_membership(membership, by=self.alice)
        self._deliver()
        expect(sidebar.get_by_text("Road trip")).to_have_count(0)
        expect(
            self.page.get_by_text("You are no longer in this conversation.")
        ).to_be_visible()
        expect(self.page).to_have_url(f"{self.live_server_url}/chat")
