import base64
import inspect
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase, override_settings
from pydantic_ai import RunContext
from pydantic_ai.messages import ToolReturn

from workspace.ai.models import BotProfile, UserMemory
from workspace.ai.prompts.base import prompt
from workspace.ai.services.bot_runs import run_bot
from workspace.ai.tool_registry import (
    ToolDeps,
    ToolError,
    ToolProvider,
    ToolRegistry,
    tool,
    tool_registry,
)
from workspace.ai.tools import GenerateImageParams, ImageToolProvider
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.common.search import fts5_available

from .agents import call, reply, run_tool, scripted, tool_context

User = get_user_model()


class ChatToolDefinitionTests(TestCase):
    def test_tools_are_registered(self):
        tools = tool_registry.get_all()
        self.assertIsInstance(tools, list)
        names = [registered.name for registered in tools]
        self.assertIn("save_memory", names)
        self.assertIn("delete_memory", names)
        self.assertIn("search_messages", names)
        self.assertIn("get_current_user_info", names)
        self.assertIn("get_weather", names)
        self.assertIn("search_everything", names)
        self.assertIn("search_users", names)


TOOL_MODULES = [
    "workspace.ai.tools",
    "workspace.calendar.ai_tools",
    "workspace.chat.ai_tools",
    "workspace.files.ai_tools",
    "workspace.mail.ai_tools",
    "workspace.projects.ai_tools",
    "workspace.users.ai_tools",
]


class BadgeLabelTests(TestCase):
    def test_running_label_is_returned_alongside_the_past_tense_one(self):
        badge = tool_registry.get_badge("get_current_user_info")
        self.assertEqual(badge["label"], "Looked up profile")
        self.assertEqual(badge["running_label"], "Looking up profile")

    def test_every_tool_declares_a_running_label(self):
        # A tool that forgets badge_running_label falls back to the past
        # tense, and then reads "Generated image" while it is still running.
        # Walks the declarations rather than the registry: the image and web
        # providers only register when their settings are configured.
        missing = []
        for module_name in TOOL_MODULES:
            module = import_module(module_name)
            for _, cls in inspect.getmembers(module, inspect.isclass):
                if not issubclass(cls, ToolProvider) or cls is ToolProvider:
                    continue
                for name, member in vars(cls).items():
                    meta = getattr(member, "_tool_meta", None)
                    if meta and not meta["badge_running_label"]:
                        missing.append(f"{cls.__name__}.{name}")
        self.assertEqual(missing, [])

    def test_unknown_tool_falls_back_to_its_name_for_both_tenses(self):
        badge = tool_registry.get_badge("nope_tool")
        self.assertEqual(badge["label"], "nope_tool")
        self.assertEqual(badge["running_label"], "nope_tool")
        self.assertEqual(badge["asked_label"], "nope_tool")

    def test_every_tool_that_asks_to_confirm_names_the_asking(self):
        # Without it, a question reads in the timeline as the thing done.
        asking = {
            registered.name
            for registered in tool_registry.get_all()
            if {"confirm", "confirmation_token"}
            & set(
                json.dumps(registered.function_schema.json_schema)
                .replace('"', " ")
                .split()
            )
        }
        self.assertGreaterEqual(
            asking, {"send_email", "update_file", "update_event", "cancel_event"}
        )
        for name in asking:
            badge = tool_registry.get_badge(name)
            self.assertNotEqual(badge["asked_label"], badge["label"], name)

    def test_running_label_defaults_to_the_declared_label(self):
        registry = ToolRegistry()

        class Provider(ToolProvider):
            @tool(badge_label="Waited")
            def wait(self, ctx: RunContext[ToolDeps]) -> str:
                """Wait."""

        registry.register_provider(Provider())

        self.assertEqual(registry.get_badge("wait")["running_label"], "Waited")


class BadgeDetailTests(TestCase):
    def _registry_with_detail_key(self, key):
        registry = ToolRegistry()

        class Provider(ToolProvider):
            @tool(detail_key=key)
            def run(self, ctx: RunContext[ToolDeps]) -> str:
                """Run."""

        registry.register_provider(Provider())
        return registry

    def test_list_argument_is_read_out_on_the_badge(self):
        registry = self._registry_with_detail_key("queries")

        detail = registry.get_detail("run", {"queries": ["alpha", "beta"]})

        self.assertEqual(detail, "alpha, beta")

    def test_missing_argument_yields_no_detail(self):
        registry = self._registry_with_detail_key("queries")

        self.assertEqual(registry.get_detail("run", {}), "")


class DescribeCallTests(TestCase):
    def _registry(self):
        registry = ToolRegistry()

        class Provider(ToolProvider):
            @tool(detail_key="url")
            def read(self, ctx: RunContext[ToolDeps]) -> str:
                """Read."""

        registry.register_provider(Provider())
        return registry

    def test_identifying_argument_names_the_call(self):
        registry = self._registry()

        self.assertEqual(
            registry.describe_call("read", '{"url": "https://a.test/doc"}'),
            "read(https://a.test/doc)",
        )

    def test_unknown_tool_and_unparsable_arguments_degrade_to_the_name(self):
        registry = self._registry()

        self.assertEqual(registry.describe_call("read", "not json"), "read")
        self.assertEqual(registry.describe_call("nope", '{"url": "x"}'), "nope")

    def test_long_detail_is_cut_to_stay_one_short_line(self):
        registry = self._registry()

        described = registry.describe_call(
            "read", json.dumps({"url": "https://a.test/" + "x" * 400})
        )

        self.assertLessEqual(len(described), 140)
        self.assertTrue(described.endswith("…)"))


class ExecuteToolCallTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(username="bot", password="pass123")
        BotProfile.objects.create(user=self.bot_user)

    def test_save_memory_creates(self):
        # The arguments as a model sends them: JSON text.
        result = run_tool(
            "save_memory",
            json.dumps({"key": "name", "content": "Pierre"}),
            user=self.user,
            bot=self.bot_user,
        )

        self.assertIn("Saved", result)
        mem = UserMemory.objects.get(user=self.user, bot=self.bot_user, key="name")
        self.assertEqual(mem.content, "Pierre")

    def test_save_memory_updates_existing(self):
        UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="name", content="Pierre"
        )

        run_tool(
            "save_memory",
            {"key": "name", "content": "Paul"},
            user=self.user,
            bot=self.bot_user,
        )

        mem = UserMemory.objects.get(user=self.user, bot=self.bot_user, key="name")
        self.assertEqual(mem.content, "Paul")

    def test_delete_memory(self):
        UserMemory.objects.create(
            user=self.user, bot=self.bot_user, key="name", content="Pierre"
        )

        result = run_tool(
            "delete_memory", {"key": "name"}, user=self.user, bot=self.bot_user
        )

        self.assertIn("Deleted", result)
        self.assertFalse(
            UserMemory.objects.filter(
                user=self.user, bot=self.bot_user, key="name"
            ).exists()
        )

    def test_delete_memory_not_found(self):
        with self.assertRaises(ToolError) as caught:
            run_tool(
                "delete_memory",
                {"key": "nonexistent"},
                user=self.user,
                bot=self.bot_user,
            )

        self.assertEqual(caught.exception.reason, 'Memory "nonexistent" not found.')

    def test_unknown_tool(self):
        self.assertNotIn(
            "unknown_tool", [registered.name for registered in tool_registry.get_all()]
        )

        with scripted(reply("", call("unknown_tool", {}, "call_5")), reply("done")):
            run = run_bot(
                self.bot_user.bot_profile,
                self.user,
                self.bot_user,
                None,
                prompt("be helpful", "go"),
            )

        # The model is told which name it got wrong, and the reply goes on.
        (result,) = run.tool_data[0]["results"]
        self.assertEqual(result["outcome"], "failed")
        self.assertIn("unknown_tool", result["content"])
        self.assertEqual(run.output, "done")

    def test_search_messages(self):
        conv = Conversation.objects.create(created_by=self.user)
        ConversationMember.objects.create(conversation=conv, user=self.user)
        Message.objects.create(conversation=conv, author=self.user, body="Hello world")
        Message.objects.create(
            conversation=conv, author=self.user, body="Goodbye world"
        )
        Message.objects.create(conversation=conv, author=self.user, body="Nothing here")

        result = run_tool(
            "search_messages",
            {"query": "world"},
            user=self.user,
            bot=self.bot_user,
            conversation_id=str(conv.pk),
        )

        self.assertIn("Hello world", result)
        self.assertIn("Goodbye world", result)
        self.assertNotIn("Nothing here", result)

    def test_search_messages_ranked_by_relevance(self):
        # top is created first (older) but far more relevant; a plain
        # -created_at ordering would incorrectly rank it second.
        if connection.vendor == "sqlite" and not fts5_available():
            self.skipTest("relevance ranking needs FTS5 on SQLite")
        conv = Conversation.objects.create(created_by=self.user)
        ConversationMember.objects.create(conversation=conv, user=self.user)
        Message.objects.create(
            conversation=conv, author=self.user, body="duckling duckling duckling"
        )
        Message.objects.create(conversation=conv, author=self.user, body="duckling")

        result = run_tool(
            "search_messages",
            {"query": "duckling"},
            user=self.user,
            bot=self.bot_user,
            conversation_id=str(conv.pk),
        )

        data = json.loads(result)
        self.assertEqual(data[0]["body"], "duckling duckling duckling")

    def test_search_messages_no_results(self):
        conv = Conversation.objects.create(created_by=self.user)

        result = run_tool(
            "search_messages",
            {"query": "nonexistent"},
            user=self.user,
            bot=self.bot_user,
            conversation_id=str(conv.pk),
        )

        self.assertIn("No messages found", result)

    @patch("workspace.ai.services.weather.get_current_weather")
    def test_get_weather(self, mock_weather):
        mock_weather.return_value = {
            "location": "Paris, France",
            "temperature": 15,
            "conditions": "Overcast",
        }

        result = run_tool(
            "get_weather", {"location": "Paris"}, user=self.user, bot=self.bot_user
        )

        data = json.loads(result)
        self.assertEqual(data["location"], "Paris, France")
        self.assertEqual(data["conditions"], "Overcast")
        mock_weather.assert_called_once_with("Paris")

    @patch("workspace.ai.services.weather.get_current_weather")
    def test_get_weather_not_found(self, mock_weather):
        mock_weather.return_value = None

        with self.assertRaises(ToolError) as caught:
            run_tool(
                "get_weather",
                {"location": "Nowhereville"},
                user=self.user,
                bot=self.bot_user,
            )

        self.assertIn('No place named "Nowhereville"', caught.exception.reason)
        self.assertFalse(caught.exception.retryable)

    def test_get_weather_from_a_service_that_is_down_may_be_retried(self):
        with (
            patch(
                "workspace.ai.services.weather.httpx2.Client.get",
                side_effect=httpx2.ConnectError("boom"),
            ),
            self.assertLogs("workspace.ai.services.weather", level="ERROR"),
            self.assertRaises(ToolError) as caught,
        ):
            run_tool(
                "get_weather", {"location": "Paris"}, user=self.user, bot=self.bot_user
            )

        self.assertIn("weather service could not be reached", caught.exception.reason)
        self.assertTrue(caught.exception.retryable)

    def test_get_weather_missing_location(self):
        with self.assertRaises(ToolError) as caught:
            run_tool(
                "get_weather", {"location": "  "}, user=self.user, bot=self.bot_user
            )

        self.assertEqual(caught.exception.reason, "location is required")
        self.assertFalse(caught.exception.retryable)

    def test_get_current_user_info(self):
        self.user.first_name = "Pierre"
        self.user.last_name = "Dupont"
        self.user.email = "pierre@example.com"
        self.user.save()

        result = run_tool(
            "get_current_user_info", "{}", user=self.user, bot=self.bot_user
        )

        data = json.loads(result)
        self.assertEqual(data["username"], "user")
        self.assertEqual(data["first_name"], "Pierre")
        self.assertEqual(data["last_name"], "Dupont")
        self.assertEqual(data["email"], "pierre@example.com")


class CurrentUserInfoTimezoneTests(TestCase):
    def tearDown(self):
        cache.clear()

    def test_date_joined_in_user_timezone(self):
        from workspace.ai.tools import CoreToolProvider
        from workspace.users.services.settings import set_setting

        user = User.objects.create_user(username="tzju", password="pw")
        # 23:30 UTC on Jan 31 is already Feb 1 in Paris.
        User.objects.filter(pk=user.pk).update(
            date_joined=datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
        )
        user.refresh_from_db()
        set_setting(user, "core", "timezone", "Europe/Paris")
        result = CoreToolProvider().get_current_user_info(tool_context(user=user))
        self.assertIn("2026-02-01", result)


class EditAttachedImageTests(TestCase):
    def test_a_heic_photo_is_edited_from_a_jpeg_of_it(self):
        from workspace.ai.tools import EditImageParams
        from workspace.chat.models import MessageAttachment
        from workspace.files.tests.rasters import heic_bytes

        user = User.objects.create_user(username="editor", password="pw")
        conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=user
        )
        message = Message.objects.create(
            conversation=conversation, author=user, body="here"
        )
        MessageAttachment.objects.create(
            message=message,
            original_name="photo.heic",
            mime_type="image/heif",
            category="image",
            size=1,
            file=ContentFile(heic_bytes(), name="photo.heic"),
        )

        with patch(
            "workspace.ai.services.image.ai_edit_image", return_value=b"EDITED"
        ) as edit:
            ImageToolProvider().edit_image(
                tool_context(user=user, conversation_id=str(conversation.pk)),
                EditImageParams(prompt="paint it red"),
            )

        self.assertTrue(edit.call_args[0][0].startswith(b"\xff\xd8\xff"))


class EditImageSameTurnTests(TestCase):
    """Regression: edit_image must edit the image generated earlier in the
    same tool-loop turn (context['images']), not the last DB attachment."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="editu", email="editu@test.com", password="pw"
        )
        self.bot_user = User.objects.create_user(
            username="editbot", email="editbot@test.com", password="pw"
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )

    def test_edit_uses_current_turn_image_over_db(self):
        from workspace.ai.tools import EditImageParams

        provider = ImageToolProvider()
        args = EditImageParams(prompt="make it darker")
        context = {
            "images": [{"data": b"TURN_IMAGE", "prompt": "cat", "size": "1024x1024"}]
        }
        with patch(
            "workspace.ai.services.image.ai_edit_image", return_value=b"EDITED"
        ) as mock_edit:
            result = provider.edit_image(
                tool_context(
                    user=self.user,
                    bot=self.bot_user,
                    conversation_id=str(self.conv.pk),
                    context=context,
                ),
                args,
            )
        mock_edit.assert_called_once()
        self.assertEqual(mock_edit.call_args[0][0], b"TURN_IMAGE")
        self.assertIn("Image edited successfully", result)
        self.assertEqual(context["images"][-1]["data"], b"EDITED")

    def test_a_drawing_is_edited_from_a_picture_of_it(self):
        # An image model decodes rasters only: sent as SVG, the edit fails.
        from workspace.ai.services.drawing import DRAWING_MEDIA, prepare_drawing
        from workspace.ai.tools import EditImageParams

        drawing = prepare_drawing(_svg())
        context = {
            "images": [{"data": drawing.svg, "prompt": "house", "media": DRAWING_MEDIA}]
        }
        with patch(
            "workspace.ai.services.image.ai_edit_image", return_value=b"EDITED"
        ) as mock_edit:
            ImageToolProvider().edit_image(
                tool_context(
                    user=self.user,
                    bot=self.bot_user,
                    conversation_id=str(self.conv.pk),
                    context=context,
                ),
                EditImageParams(prompt="paint it red"),
            )

        self.assertTrue(mock_edit.call_args[0][0].startswith(b"\x89PNG"))


def _fake_image_client(b64):
    response = SimpleNamespace(data=[SimpleNamespace(b64_json=b64)])
    images = SimpleNamespace(
        generate=lambda **kwargs: response, edit=lambda **kwargs: response
    )
    return SimpleNamespace(images=images)


@override_settings(AI_IMAGE_MODEL="img-model")
class GenerateImageVisionTests(TestCase):
    PNG_B64 = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAA"
        "BQABh6FO1AAAAABJRU5ErkJggg=="
    )

    def setUp(self):
        self.user = User.objects.create_user(
            username="genu", email="genu@test.com", password="pw"
        )
        self.bot_user = User.objects.create_user(
            username="genbot", email="genbot@test.com", password="pw"
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )

    def _generate(self, context):
        provider = ImageToolProvider()
        args = GenerateImageParams(prompt="a cat")
        with patch(
            "workspace.ai.services.image.get_image_client",
            return_value=_fake_image_client(self.PNG_B64),
        ):
            return provider.generate_image(
                tool_context(
                    user=self.user,
                    bot=self.bot_user,
                    conversation_id=str(self.conv.pk),
                    context=context,
                ),
                args,
            )

    def test_vision_bot_gets_image_payload(self):
        BotProfile.objects.create(user=self.bot_user, supports_vision=True)
        context = {}
        result = self._generate(context)
        self.assertIsInstance(result, ToolReturn)
        self.assertEqual(result.return_value, "Image generated successfully for: a cat")
        (image,) = result.content
        self.assertEqual(image.data, base64.b64decode(self.PNG_B64))
        self.assertTrue(image.media_type.startswith("image/"))
        self.assertEqual(len(context["images"]), 1)

    def test_non_vision_bot_gets_plain_text(self):
        BotProfile.objects.create(user=self.bot_user, supports_vision=False)
        result = self._generate({})
        self.assertEqual(result, "Image generated successfully for: a cat")

    def test_bot_without_profile_gets_plain_text(self):
        result = self._generate({})
        self.assertEqual(result, "Image generated successfully for: a cat")


SVG_NS = 'xmlns="http://www.w3.org/2000/svg"'


def _svg(shapes='<rect x="5" y="5" width="20" height="20" fill="navy"/>'):
    return f'<svg {SVG_NS} viewBox="0 0 100 50">{shapes}</svg>'


class DrawSvgTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="drawu", password="pw")
        self.bot_user = User.objects.create_user(username="drawbot", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )

    def _draw(self, context, title="A house", svg=None, conversation=True):
        return run_tool(
            "draw_svg",
            {"title": title, "svg": svg or _svg()},
            user=self.user,
            bot=self.bot_user,
            conversation_id=str(self.conv.pk) if conversation else None,
            context=context,
        )

    def test_the_drawing_is_attached_to_the_reply_as_svg(self):
        context = {}

        self._draw(context)

        (image,) = context["images"]
        self.assertEqual(image["prompt"], "A house")
        self.assertEqual(image["media"][1], "image/svg+xml")
        self.assertTrue(image["data"].startswith(b"<svg "))
        self.assertEqual(image["call_id"], "call_test")

    def test_a_vision_bot_sees_what_it_drew(self):
        BotProfile.objects.create(user=self.bot_user, supports_vision=True)

        result = self._draw({})

        self.assertIsInstance(result, ToolReturn)
        (image,) = result.content
        self.assertEqual(image.media_type, "image/png")
        self.assertTrue(image.data.startswith(b"\x89PNG"))
        self.assertIn('with the title "A house"', result.return_value)

    def test_a_bot_without_vision_is_told_it_is_sent(self):
        BotProfile.objects.create(user=self.bot_user, supports_vision=False)

        result = self._draw({})

        self.assertTrue(
            result.startswith('The drawing "A house" is attached to your reply')
        )
        self.assertIn("without writing its SVG", result)

    def test_redrawn_under_the_same_title_it_replaces_the_first(self):
        context = {}
        self._draw(context, title="A house")
        self._draw(context, title="A tree")

        self._draw(
            context, title="a  HOUSE", svg=_svg('<circle cx="50" cy="25" r="9"/>')
        )

        self.assertEqual(
            [i["prompt"] for i in context["images"]], ["A tree", "a HOUSE"]
        )
        self.assertIn(b"<circle", context["images"][-1]["data"])

    def test_a_generated_image_of_the_same_name_is_kept(self):
        context = {"images": [{"data": b"PNG", "prompt": "A house"}]}

        self._draw(context, title="A house")

        self.assertEqual(len(context["images"]), 2)

    def test_a_drawing_that_cannot_be_sent_tells_what_to_fix(self):
        context = {}

        with self.assertRaisesRegex(ToolError, "viewBox"):
            self._draw(context, svg=f"<svg {SVG_NS}><rect width='5' height='5'/></svg>")

        self.assertNotIn("images", context)

    def test_outside_a_conversation_nothing_is_drawn(self):
        with self.assertRaisesRegex(ToolError, "no conversation"):
            self._draw({}, conversation=False)


class ConcurrentToolFlagTests(TestCase):
    """Which tools the loop is allowed to run alongside each other."""

    # Everything that writes, sends, schedules or waits on the user. Running
    # two of these at once, or one of them out of the order the model asked
    # for, is a side effect nobody requested.
    #
    # generate_image is deliberately absent: it bills, but its calls are
    # independent of one another and four images in one breath are the
    # longest wait in the product. edit_image stays here - it edits what an
    # earlier call produced, so it cannot share a batch with it.
    SIDE_EFFECTING = {
        "save_memory",
        "delete_memory",
        "edit_image",
        "draw_svg",
        "create_agent_goal",
        "update_agent_goal",
        "complete_agent_goal",
        "send_user_message",
        "schedule_message",
        "cancel_schedule",
        "ask_user_question",
        "summarize_conversation",
        "create_event",
        "create_task",
        "move_task",
        "update_task",
        "comment_on_task",
        "create_file",
        "update_file",
        "create_folder",
        "move_files",
        "rename_files",
        "copy_files",
        "trash_files",
    }

    def _declared_flags(self):
        """Map every declared tool to its concurrency flag.

        Walks the declarations rather than the registry: the image and web
        providers only register when their settings are configured.
        """
        flags = {}
        for module_name in TOOL_MODULES:
            module = import_module(module_name)
            for _, cls in inspect.getmembers(module, inspect.isclass):
                if not issubclass(cls, ToolProvider) or cls is ToolProvider:
                    continue
                for name, member in vars(cls).items():
                    meta = getattr(member, "_tool_meta", None)
                    if meta:
                        flags[name] = meta["concurrent"]
        return flags

    def test_no_side_effecting_tool_is_marked_concurrent(self):
        flags = self._declared_flags()

        parallel = {name for name in self.SIDE_EFFECTING if flags.get(name)}

        self.assertEqual(parallel, set())

    def test_reading_tools_are_marked_concurrent(self):
        flags = self._declared_flags()

        for name in (
            "web_search",
            "read_webpage",
            "get_weather",
            "search_tasks",
            "generate_image",
        ):
            self.assertTrue(flags[name], f"{name} should run alongside its neighbours")

    def test_a_tool_is_sequential_unless_it_says_otherwise(self):
        registry = ToolRegistry()

        class Provider(ToolProvider):
            @tool()
            def write(self, ctx: RunContext[ToolDeps]) -> str:
                """Write."""

            @tool(concurrent=True)
            def read(self, ctx: RunContext[ToolDeps]) -> str:
                """Read."""

        registry.register_provider(Provider())

        self.assertEqual(
            {t.name: t.tool_def.sequential for t in registry.get_all()},
            {"write": True, "read": False},
        )


class ImageParallelismTests(TestCase):
    """What generating several images at once must not break."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="par-user", email="pu@test.com", password="pw"
        )
        self.bot = User.objects.create_user(
            username="par-bot", email="pb@test.com", password="pw"
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )

    @override_settings(AI_IMAGE_MODEL="img-model")
    def test_a_generated_image_records_where_it_belongs_in_the_reply(self):
        context = {}
        ctx = tool_context(
            user=self.user,
            bot=self.bot,
            conversation_id=str(self.conv.pk),
            context=context,
        )
        with patch(
            "workspace.ai.services.image.ai_generate_image", return_value=b"IMG"
        ):
            ImageToolProvider().generate_image(
                replace(ctx, tool_call_id="call_3"),
                GenerateImageParams(prompt="a cat"),
            )

        # The id of its call is what places it among the calls of the reply.
        self.assertEqual(context["images"][0]["call_id"], "call_3")

    @override_settings(AI_IMAGE_FAILURE_BUDGET=8)
    def test_failures_landing_at_once_each_see_their_own_count(self):
        """The budget is read and written as one step.

        Every failure has to see a different count, or the one that lands on
        the budget reads a number another call has yet to write: no answer
        tells the bot to stop, and a backend that is down keeps being asked.
        """
        from workspace.ai.services.image import ImageGenerationError
        from workspace.ai.tools import _image_failure

        context = {}
        exc = ImageGenerationError("upstream down", attempts=3)
        prompts = [f"prompt {i}" for i in range(8)]
        start = threading.Barrier(len(prompts), timeout=10)

        def fail(prompt):
            start.wait()
            return _image_failure("generate_image", prompt, exc, context)

        with ThreadPoolExecutor(max_workers=len(prompts)) as pool:
            failures = list(pool.map(fail, prompts))

        self.assertEqual(sorted(context["failed_image_prompts"]), sorted(prompts))
        exhausted = [f for f in failures if "Too many image failures" in f.reason]
        self.assertEqual(len(exhausted), 1)
        self.assertFalse(exhausted[0].retryable)

    @override_settings(AI_IMAGE_FAILURE_BUDGET=3)
    def test_the_budget_still_ends_a_bot_that_keeps_failing(self):
        from workspace.ai.services.image import ImageGenerationError
        from workspace.ai.tools import _image_failure

        context = {}
        exc = ImageGenerationError("upstream down", attempts=3)

        failures = [
            _image_failure("generate_image", f"prompt {i}", exc, context)
            for i in range(3)
        ]

        self.assertNotIn("Too many image failures", failures[0].reason)
        self.assertTrue(failures[0].retryable)
        self.assertIn("Too many image failures", failures[-1].reason)
        self.assertFalse(failures[-1].retryable)
