from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings
from pydantic_ai.messages import BinaryContent

from workspace.ai.services.edit_prompts import (
    PromptRefinementError,
    refine_edit_prompt,
)

PNG = b"\x89PNG picture"


@override_settings(AI_API_KEY="k", AI_MODEL="main", AI_VISION_MODEL="eyes")
class RefineEditPromptTests(SimpleTestCase):
    def _refine(self, output="Remove the man in red.", **mock):
        with patch(
            "workspace.ai.services.llm.run_prompt",
            return_value=MagicMock(output=output),
            **mock,
        ) as self.run:
            return refine_edit_prompt(PNG, "remove the guy")

    def test_the_vision_model_is_shown_the_picture_and_the_request(self):
        self.assertEqual(self._refine(), "Remove the man in red.")
        messages = self.run.call_args[0][0]
        request, picture = messages[0].parts[1].content
        self.assertIn("remove the guy", request)
        self.assertIsInstance(picture, BinaryContent)
        self.assertEqual((picture.data, picture.media_type), (PNG, "image/png"))
        self.assertEqual(self.run.call_args[1]["model"], "eyes")

    @override_settings(AI_VISION_MODEL="")
    def test_the_main_model_stands_in_for_a_vision_one(self):
        self._refine()
        self.assertEqual(self.run.call_args[1]["model"], "main")

    def test_an_empty_answer_is_a_failure(self):
        with self.assertRaises(PromptRefinementError):
            self._refine(output="  \n")

    def test_a_backend_error_is_a_failure(self):
        with self.assertRaises(PromptRefinementError):
            self._refine(side_effect=RuntimeError("no images here"))
