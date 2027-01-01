"""E2E: how long the assistant thinks, and asking it for another answer.

The slider lives in a focus-driven dropdown and the button on the last reply
is shown by a style rule alone, so only a rendered page tells whether either
is there, and what a click on it sends.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import re
import time
from unittest.mock import patch

from playwright.sync_api import expect

from workspace.ai.models import AITask, BotProfile
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.users.services.settings import get_setting, set_setting


class _BotConversationCase(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="thinker")
        self.bot = self.create_user(username="helper")
        BotProfile.objects.create(user=self.bot, is_public=True)
        self.conversation = self._conversation_with(self.bot)
        # No worker runs here: a reply asked for stays queued.
        queue = patch("workspace.ai.tasks.chat.generate_chat_response.delay")
        queue.start()
        self.addCleanup(queue.stop)

    def _conversation_with(self, other):
        conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        for member in (self.user, other):
            ConversationMember.objects.create(conversation=conversation, user=member)
        return conversation

    def _message(self, author, body, tool_data=None):
        return Message.objects.create(
            conversation=self.conversation,
            author=author,
            body=body,
            body_html=render_message_body(body),
            tool_data=tool_data,
        )

    def _reply(self, body, tool_data=None, **input_data):
        message = self._message(self.bot, body, tool_data)
        AITask.objects.create(
            owner=self.bot,
            task_type=AITask.TaskType.CHAT,
            status=AITask.Status.COMPLETED,
            chat_message=message,
            input_data=input_data or {"message_id": "asked"},
        )
        return message

    def _open(self, conversation=None):
        self.login_as(self.user)
        uuid = (conversation or self.conversation).pk
        self.page.goto(f"{self.live_server_url}/chat/{uuid}")
        expect(self.page.locator("#message-list-items")).to_be_attached()


class ReasoningSliderTests(_BotConversationCase):
    def _menu(self):
        return self.page.get_by_test_id("reasoning-menu").locator("visible=true")

    def _slider(self):
        return self.page.get_by_role("slider", name="Reasoning effort")

    def test_a_level_picked_goes_with_the_next_message_and_is_remembered(self):
        self._open()

        self._menu().click()
        self._slider().press("End")

        expect(self._menu()).to_contain_text("Very high")
        editor = self.page.locator(".ProseMirror")
        editor.click()
        editor.type("Plan my trip")
        with self.page.expect_request(
            lambda r: r.method == "POST" and r.url.endswith("/messages")
        ) as sent:
            editor.press("Enter")
        self.assertEqual(
            sent.value.post_data_json,
            {"body": "Plan my trip", "reasoning_effort": "xhigh"},
        )

        self.page.reload()
        expect(self._menu()).to_contain_text("Very high")

    def test_it_starts_on_the_default_level(self):
        self._open()
        self._menu().click()

        expect(self._slider()).to_have_attribute("aria-valuetext", "Medium")

    def test_the_thumb_picks_the_level_it_rests_on_and_auto_drops_it(self):
        set_setting(self.user, "chat", "preferences", {"reasoningEffort": "auto"})
        self._open()
        self._menu().click()
        slider = self._slider()
        expect(slider).to_have_attribute("aria-valuetext", "Auto")

        # Its middle is where the thumb rests while the model decides.
        with self.page.expect_response("**/settings/chat/preferences"):
            slider.click()
        expect(slider).to_have_attribute("aria-valuetext", "Medium")

        with self.page.expect_response("**/settings/chat/preferences"):
            self.page.get_by_role("button", name="Let the model decide").locator(
                "visible=true"
            ).click()
        expect(slider).to_have_attribute("aria-valuetext", "Auto")
        self.assertEqual(
            get_setting(self.user, "chat", "preferences")["reasoningEffort"], "auto"
        )

    def test_the_menu_stays_open_when_the_conversation_finishes_loading(self):
        def late(route):
            time.sleep(0.4)
            route.continue_()

        # The last thing an opening waits for.
        pins = re.compile("pinned=true")
        self.page.route(pins, late)
        with self.page.expect_response(pins):
            self._open()
            self._menu().click()
        # The composer takes the focus a couple of ticks after the answer.
        self.page.wait_for_timeout(300)

        expect(self._slider()).to_be_visible()
        expect(self.page.locator(".ProseMirror")).not_to_be_focused()

    def test_the_top_level_bursts_once_and_leaves_nothing_behind(self):
        self._open()
        self.page.evaluate(
            """() => {
                window.bursts = 0;
                document.addEventListener('animationstart', (event) => {
                    if (event.animationName === 'reasoning-ring') window.bursts += 1;
                });
            }"""
        )
        self._menu().click()

        self._slider().press("End")

        self.page.wait_for_function("window.bursts === 1")
        expect(self.page.locator(".reasoning-burst")).to_have_count(0)
        self._slider().press("End")
        self._slider().press("ArrowLeft")
        self.page.wait_for_timeout(200)
        self.assertEqual(self.page.evaluate("window.bursts"), 1)

    def test_a_conversation_between_people_has_no_slider(self):
        self._open(self._conversation_with(self.create_user(username="peer")))

        expect(self.page.locator(".ProseMirror")).to_be_visible()
        expect(self._menu()).to_have_count(0)

    def test_a_phone_has_it_next_to_the_attachments(self):
        self.page.set_viewport_size({"width": 375, "height": 740})
        self._open()

        self._menu().click()

        panel = self._slider().locator("xpath=ancestor::*[contains(@class, 'w-64')]")
        box = panel.bounding_box()
        self.assertGreaterEqual(box["x"], 0)
        self.assertLessEqual(box["x"] + box["width"], 375)


class RegenerateTests(_BotConversationCase):
    def _buttons(self):
        return self.page.locator(".msg-regenerate").locator("visible=true")

    def _bubble(self, message):
        return self.page.locator(f"#msg-{message.pk}")

    def test_only_the_reply_the_conversation_ends_on_offers_it(self):
        self._message(self.user, "First?")
        self._reply("One.")
        self._message(self.user, "Second?")
        self._reply("Two.")
        last = self._reply("Three.")
        self._open()

        expect(self._bubble(last)).to_be_visible()
        expect(self._buttons()).to_have_count(1)
        self.assertEqual(
            self._buttons().evaluate(
                "el => el.closest('.msg-item').querySelector('.msg-bubble').id"
            ),
            f"msg-{last.pk}",
        )

    def test_a_scheduled_message_does_not(self):
        self._message(self.user, "Hi")
        reminder = self._reply("Drink water.", schedule_id="s1")
        self._open()

        expect(self._bubble(reminder)).to_be_visible()
        expect(self._buttons()).to_have_count(0)

    def test_the_reply_goes_and_another_one_is_asked_for(self):
        set_setting(self.user, "chat", "preferences", {"reasoningEffort": "high"})
        asked = self._message(self.user, "What is 17 times 3?")
        wrong = self._reply("52.")
        self._open()

        self._bubble(wrong).hover()
        # The page shows the assistant thinking before the server has answered.
        with self.page.expect_response("**/retry"):
            self._buttons().click()

        expect(self._bubble(wrong)).to_have_count(0)
        expect(self.page.locator(".ai-thinking-bubble")).to_be_visible()
        task = AITask.objects.get(status=AITask.Status.PENDING)
        self.assertEqual(
            task.input_data,
            {
                "conversation_id": str(self.conversation.pk),
                "message_id": str(asked.pk),
                "replaces": str(wrong.pk),
                "reasoning_effort": "high",
            },
        )

    def test_the_menu_asks_first_when_the_reply_used_tools(self):
        self._message(self.user, "Add milk to my tasks")
        reply = self._reply(
            "Done.",
            tool_data=[
                {
                    "assistant_content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "create_task", "arguments": "{}"},
                        }
                    ],
                    "results": [{"tool_call_id": "c1", "content": "ok"}],
                }
            ],
        )
        self._open()

        self._bubble(reply).locator(".msg-body").click(button="right")
        self.page.locator("#message-context-menu").get_by_text(
            "Regenerate", exact=True
        ).click()

        dialog = self.page.get_by_role("dialog").filter(has_text="used tools")
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name=re.compile("Cancel")).click()
        expect(self._bubble(reply)).to_be_visible()
        self.assertFalse(AITask.objects.filter(status=AITask.Status.PENDING).exists())
