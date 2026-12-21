import base64
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from pydantic_ai.messages import BinaryContent

from workspace.ai.services import llm
from workspace.ai.tasks.captions import (
    enqueue_caption_if_image,
    enqueue_caption_retry,
    generate_attachment_caption,
)
from workspace.chat.models import Conversation, Message, MessageAttachment

from .agents import reply, scripted

User = get_user_model()

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABh6FO1AAAAABJRU5ErkJggg=="
)


def make_attachment(message, name="pic.png", category="image", ai_description=""):
    att = MessageAttachment(
        message=message,
        original_name=name,
        mime_type="image/png",
        type="png",
        category=category,
        size=len(PNG_BYTES),
        ai_description=ai_description,
    )
    att.file.save(name, ContentFile(PNG_BYTES), save=False)
    att.save()
    return att


class CaptionTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="capuser", email="c@test.com", password="pw"
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        self.msg = Message.objects.create(
            conversation=self.conv, author=self.user, body="look"
        )

    def _caption(self, att, text="A red square."):
        """Caption *att* with a model answering *text*: the script, the model asked."""
        with scripted(reply(text)) as script:
            generate_attachment_caption(str(att.uuid))
            # scripted() stands in for get_model: its calls name the models asked.
            asked = [call.args[0] for call in llm.get_model.call_args_list]
        return script, asked

    def test_writes_caption(self):
        att = make_attachment(self.msg)
        script, _ = self._caption(att, "A red square on white background.")
        self.assertEqual(len(script.requests), 1)
        att.refresh_from_db()
        self.assertEqual(att.ai_description, "A red square on white background.")

    @override_settings(AI_MAX_TOKENS=2048)
    def test_a_caption_is_given_room_for_a_model_that_reasons_first(self):
        # A cap sized for two sentences is spent on reasoning before a word
        # of the caption is written, and the image never gets one.
        att = make_attachment(self.msg)
        script, _ = self._caption(att)
        self.assertEqual(script.settings[0]["max_tokens"], 2048)

    @override_settings(AI_VISION_MODEL="vision-model", AI_MODEL="big-model")
    def test_captions_go_to_the_vision_model(self):
        att = make_attachment(self.msg)
        _, asked = self._caption(att)
        self.assertEqual(asked, ["vision-model"])

    @override_settings(AI_VISION_MODEL="", AI_MODEL="big-model")
    def test_the_main_model_captions_when_no_vision_model_is_set(self):
        att = make_attachment(self.msg)
        _, asked = self._caption(att)
        self.assertEqual(asked, ["big-model"])

    def test_idempotent_when_caption_exists(self):
        att = make_attachment(self.msg, ai_description="already here")
        script, _ = self._caption(att)
        self.assertEqual(script.requests, [])
        att.refresh_from_db()
        self.assertEqual(att.ai_description, "already here")

    def test_llm_failure_leaves_caption_empty(self):
        att = make_attachment(self.msg)
        with patch(
            "workspace.ai.services.llm.get_model", side_effect=RuntimeError("down")
        ):
            generate_attachment_caption(str(att.uuid))  # must not raise
        att.refresh_from_db()
        self.assertEqual(att.ai_description, "")

    def test_skips_non_image(self):
        att = make_attachment(self.msg, name="doc.pdf", category="document")
        script, _ = self._caption(att)
        self.assertEqual(script.requests, [])

    def test_missing_attachment_does_not_raise(self):
        generate_attachment_caption("00000000-0000-0000-0000-000000000000")

    def _svg_attachment(self, data):
        att = MessageAttachment(
            message=self.msg,
            original_name="plan.svg",
            mime_type="image/svg+xml",
            type="svg",
            category="image",
            size=len(data),
        )
        att.file.save("plan.svg", ContentFile(data), save=False)
        att.save()
        return att

    def test_an_svg_is_captioned_from_a_picture_of_it(self):
        # A backend decodes rasters only: sent as it is, an SVG fails the request.
        att = self._svg_attachment(
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
            b'<rect width="5" height="5"/></svg>'
        )

        script, _ = self._caption(att)

        (messages, _tools) = script.requests[0]
        images = [
            item
            for message in messages
            for part in message.parts
            if isinstance(part.content, list)
            for item in part.content
            if isinstance(item, BinaryContent)
        ]
        self.assertEqual([image.media_type for image in images], ["image/png"])

    def test_an_svg_that_cannot_be_drawn_is_not_sent(self):
        att = self._svg_attachment(b"<svg>broken")

        script, _ = self._caption(att)

        self.assertEqual(script.requests, [])


class EnqueueHelperTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="equser", email="eq@test.com", password="pw"
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        self.msg = Message.objects.create(
            conversation=self.conv, author=self.user, body="x"
        )

    @override_settings(AI_API_KEY="k")
    def test_enqueues_for_image(self):
        att = make_attachment(self.msg)
        with patch(
            "workspace.ai.tasks.captions.generate_attachment_caption.delay"
        ) as mock_delay:
            enqueue_caption_if_image(att)
        mock_delay.assert_called_once_with(str(att.uuid))

    @override_settings(AI_API_KEY="k")
    def test_skips_non_image(self):
        att = make_attachment(self.msg, name="doc.pdf", category="document")
        with patch(
            "workspace.ai.tasks.captions.generate_attachment_caption.delay"
        ) as mock_delay:
            enqueue_caption_if_image(att)
        mock_delay.assert_not_called()

    @override_settings(AI_API_KEY="")
    def test_skips_when_ai_not_configured(self):
        att = make_attachment(self.msg)
        with patch(
            "workspace.ai.tasks.captions.generate_attachment_caption.delay"
        ) as mock_delay:
            enqueue_caption_if_image(att)
        mock_delay.assert_not_called()


class EnqueueRetryHelperTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="retryuser", email="retry@test.com", password="pw"
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        self.msg = Message.objects.create(
            conversation=self.conv, author=self.user, body="x"
        )

    def tearDown(self):
        cache.clear()

    @override_settings(AI_API_KEY="k")
    def test_enqueues_once(self):
        att = make_attachment(self.msg)
        with patch(
            "workspace.ai.tasks.captions.generate_attachment_caption.delay"
        ) as mock_delay:
            enqueue_caption_retry(att)
        mock_delay.assert_called_once_with(str(att.uuid))

    @override_settings(AI_API_KEY="k")
    def test_second_call_within_ttl_does_not_enqueue(self):
        att = make_attachment(self.msg)
        with patch(
            "workspace.ai.tasks.captions.generate_attachment_caption.delay"
        ) as mock_delay:
            enqueue_caption_retry(att)
            enqueue_caption_retry(att)
        mock_delay.assert_called_once_with(str(att.uuid))

    @override_settings(AI_API_KEY="")
    def test_skips_when_ai_not_configured(self):
        att = make_attachment(self.msg)
        with patch(
            "workspace.ai.tasks.captions.generate_attachment_caption.delay"
        ) as mock_delay:
            enqueue_caption_retry(att)
        mock_delay.assert_not_called()

    @override_settings(AI_API_KEY="k")
    def test_skips_non_image(self):
        att = make_attachment(self.msg, name="doc.pdf", category="document")
        with patch(
            "workspace.ai.tasks.captions.generate_attachment_caption.delay"
        ) as mock_delay:
            enqueue_caption_retry(att)
        mock_delay.assert_not_called()
