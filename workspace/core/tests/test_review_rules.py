"""The automatic review is given the project's guidelines, not a copy of them."""

import importlib.util

from django.conf import settings
from django.test import SimpleTestCase


def load_review_rules():
    path = settings.BASE_DIR / "scripts" / "review_rules.py"
    spec = importlib.util.spec_from_file_location("review_rules", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


review_rules = load_review_rules()


def _rule(names, path):
    entries = review_rules.rules_for(names)["rules"]
    return next(entry["rule"] for entry in entries if entry["path"] == path)


class TopicTests(SimpleTestCase):
    def test_a_file_brings_the_topics_whose_paths_name_it(self):
        rule = _rule(["workspace/chat/views/messages.py"], "**/*.py")
        self.assertIn("<topic name='backend/api.md'", rule)
        self.assertIn("<topic name='modules/chat.md'", rule)
        self.assertNotIn("<topic name='modules/vault.md'", rule)
        self.assertNotIn("<topic name='frontend/alpine.md'", rule)

    def test_the_files_of_an_extension_share_one_entry(self):
        names = ["workspace/chat/models.py", "workspace/vault/models.py"]
        entries = review_rules.rules_for(names)["rules"]
        self.assertEqual([entry["path"] for entry in entries], ["**/*.py"])
        self.assertIn("<topic name='modules/chat.md'", entries[0]["rule"])
        self.assertIn("<topic name='modules/vault.md'", entries[0]["rule"])

    def test_a_file_without_an_extension_has_an_entry_of_its_own(self):
        names = ["Dockerfile", ".gitignore"]
        entries = review_rules.rules_for(names)["rules"]
        self.assertEqual(
            [entry["path"] for entry in entries], ["**/.gitignore", "**/Dockerfile"]
        )

    def test_the_built_in_rules_of_the_language_are_kept(self):
        entries = review_rules.rules_for(["workspace/chat/models.py"])["rules"]
        self.assertTrue(entries[0]["merge_system_rule"])

    def test_every_entry_opens_with_what_deserves_a_finding(self):
        names = ["workspace/chat/models.py", "Dockerfile"]
        for entry in review_rules.rules_for(names)["rules"]:
            with self.subTest(path=entry["path"]):
                self.assertTrue(entry["rule"].startswith(review_rules.THRESHOLD))

    def test_the_files_the_reviewer_is_not_shown_are_named(self):
        catalog = "workspace/mail/locale/fr/LC_MESSAGES/djangojs"
        bundle = "workspace/files/ui/static/files/ui/js/vendor/monaco/editor.js"
        code = "workspace/mail/queries.py"
        rule = _rule([f"{catalog}.po", f"{catalog}.mo", bundle, code], "**/*.po")
        self.assertIn(f"\n- {catalog}.mo\n- {bundle}", rule)
        self.assertNotIn(f"- {catalog}.po", rule)
        self.assertNotIn(f"- {code}", rule)

    def test_nothing_is_said_when_the_reviewer_sees_every_file(self):
        rule = _rule(["workspace/mail/queries.py"], "**/*.py")
        self.assertNotIn(review_rules.UNSEEN, rule)

    def test_the_tests_are_reviewed_with_the_code(self):
        included = review_rules.rules_for([])["include"]
        for name in [
            "workspace/chat/tests/test_views.py",
            "workspace/chat/tests/js/composer.test.js",
        ]:
            with self.subTest(name=name):
                self.assertTrue(review_rules.is_about(included, name))

    def test_braces_and_folders_match_as_they_do_in_a_rule_file(self):
        paths = ["workspace/*/{views,urls}.py", "workspace/*/views/**"]
        for name, expected in [
            ("workspace/chat/urls.py", True),
            ("workspace/chat/views/calls/join.py", True),
            ("workspace/chat/models.py", False),
        ]:
            with self.subTest(name=name):
                self.assertIs(review_rules.is_about(paths, name), expected)


class GeneralGuidelinesTests(SimpleTestCase):
    def test_a_section_about_the_code_is_kept(self):
        rule = _rule(["workspace/chat/models.py"], "**/*.py")
        self.assertIn("### Models", rule)
        self.assertIn("### Code Comments", rule)

    def test_what_is_not_about_the_code_is_left_out(self):
        text = (
            "Preamble\n## Commands\nrun it\n### Git\nbranch\n"
            "### API - `backend/api.md`\ngist\n### Models\nuse a UUID\n"
            "```python\n## not a heading\n```\n## Empty\n### Kept\ntext\n"
        )
        self.assertEqual(
            review_rules.general_guidelines(text),
            "### Models\nuse a UUID\n```python\n## not a heading\n```\n\n### Kept\ntext",
        )

    def test_every_section_left_out_exists(self):
        lines = review_rules.GUIDELINES.read_text(encoding="utf-8").splitlines()
        titles = {line.lstrip("# ") for line in lines if line.startswith("##")}
        self.assertLessEqual(review_rules.NOT_ABOUT_THE_CODE, titles)
