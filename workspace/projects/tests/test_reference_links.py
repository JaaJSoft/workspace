from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.projects.services.projects import create_project
from workspace.projects.services.reference_links import (
    link_references,
    reachable_references,
    references_in,
)
from workspace.projects.services.rendering import render_task_description
from workspace.projects.services.tasks import create_task

from .base import ProjectTestMixin


class ReferencesInTests(SimpleTestCase):
    def test_finds_the_references_of_running_text(self):
        self.assertEqual(
            references_in(["Blocked by WR-42, see AB2-7.", "(WR-1)"]),
            {"WR-42", "AB2-7", "WR-1"},
        )

    def test_a_number_written_with_leading_zeros_names_the_same_task(self):
        self.assertEqual(references_in(["WR-042"]), {"WR-42"})

    def test_what_only_looks_like_a_reference_is_left_out(self):
        self.assertEqual(
            references_in(
                [
                    "covid-19 utf-8",  # lowercase: ordinary words
                    "/docs/WR-42 WR-42/docs #WR-42 @WR-42",  # paths, an anchor, a mention
                    "WR-42.txt WR-42x WR-42-3 X-1",  # a file, a glued word, a key too short
                ]
            ),
            set(),
        )


class _Task:
    def __init__(self, title="Fix it"):
        self.uuid = "8a41"
        self.project_id = "7f3c"
        self.title = title

    def get_absolute_url(self):
        return "/projects/7f3c?task=8a41"


class LinkReferencesTests(SimpleTestCase):
    def test_a_reachable_reference_becomes_a_link_to_its_task(self):
        self.assertEqual(
            link_references("<p>see WR-42.</p>", {"WR-42": _Task()}),
            '<p>see <a href="/projects/7f3c?task=8a41" class="task-reference"'
            ' data-task="8a41" data-project="7f3c" title="Fix it">WR-42</a>.</p>',
        )

    def test_the_reference_keeps_the_way_it_was_written(self):
        html = link_references("WR-042", {"WR-42": _Task()})
        self.assertIn(">WR-042</a>", html)

    def test_code_and_existing_links_are_left_alone(self):
        html = (
            '<p><code>WR-42</code></p><pre><code><span class="n">WR-42</span>'
            '</code></pre><p><a href="https://x.test/WR-42">WR-42</a></p>'
        )
        self.assertEqual(link_references(html, {"WR-42": _Task()}), html)

    def test_text_after_a_code_span_is_linked_again(self):
        html = link_references(
            "<p><code>WR-42</code> and WR-42</p>", {"WR-42": _Task()}
        )
        self.assertEqual(html.count("task-reference"), 1)
        self.assertTrue(html.startswith("<p><code>WR-42</code> and <a "))

    def test_an_address_in_plain_text_is_left_alone(self):
        html = "see https://x.test/?ticket=WR-42 and WR-42"
        linked = link_references(html, {"WR-42": _Task()})
        self.assertEqual(linked.count("task-reference"), 1)
        self.assertTrue(linked.startswith("see https://x.test/?ticket=WR-42 and <a "))

    def test_an_address_is_recognised_in_any_case(self):
        for html in ("HTTPS://x.test/?ticket=WR-42", "WWW.x.test/WR-42"):
            self.assertEqual(link_references(html, {"WR-42": _Task()}), html, html)

    def test_a_reference_glued_to_an_address_stays_text(self):
        html = link_references("WR-42 and WR-42http://x.test", {"WR-42": _Task()})
        self.assertEqual(html.count("task-reference"), 1)
        self.assertTrue(html.endswith("</a> and WR-42http://x.test"), html)

    def test_inline_markup_does_not_hide_what_follows_a_reference(self):
        for html in ("<strong>WR-42</strong>.txt", "WR-42<strong>x</strong>"):
            self.assertEqual(link_references(html, {"WR-42": _Task()}), html, html)

    def test_a_reference_in_inline_markup_is_linked(self):
        html = link_references(
            "<p><strong>WR-42</strong>, done</p>", {"WR-42": _Task()}
        )
        self.assertTrue(html.startswith('<p><strong><a href="'), html)

    def test_a_block_boundary_ends_the_word_before_it(self):
        html = link_references("<p>WR-42</p><p>x</p>", {"WR-42": _Task()})
        self.assertIn(">WR-42</a></p>", html)

    def test_the_task_title_is_escaped(self):
        html = link_references("WR-42", {"WR-42": _Task(title='"><script>')})
        self.assertIn('title="&quot;&gt;&lt;script&gt;"', html)
        self.assertNotIn("<script>", html)


class ReachableReferencesTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Fix the login")
        self.reference = f"{self.project.key}-{self.task.number}"
        self.private = create_project(self.outsider, name="Secret plans")
        self.private_task = create_task(self.private, self.outsider, title="Hidden")
        self.private_reference = f"{self.private.key}-{self.private_task.number}"

    def test_a_member_reaches_the_task(self):
        self.assertEqual(
            reachable_references(self.member, [f"see {self.reference}"]),
            {self.reference: self.task},
        )

    def test_a_task_of_a_project_out_of_reach_is_not_reached(self):
        self.assertEqual(
            reachable_references(self.member, [self.private_reference]), {}
        )

    def test_an_archived_project_still_opens(self):
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.assertIn(
            self.reference, reachable_references(self.member, [self.reference])
        )

    def test_pairs_are_matched_whole(self):
        second = create_task(self.project, self.admin, title="Second")
        mobile = create_project(self.admin, name="Mobile app")
        create_task(mobile, self.admin, title="Only one")
        # Both columns are asked for, yet no task is Mobile's second one.
        crossed = f"{mobile.key}-{second.number}"
        self.assertEqual(
            reachable_references(self.admin, [crossed, f"{mobile.key}-1"]).keys(),
            {f"{mobile.key}-1"},
        )

    def test_every_reference_of_every_text_resolves_at_once(self):
        second = create_task(self.project, self.admin, title="Second")
        texts = [
            self.reference,
            f"{self.project.key}-{second.number} and {self.private_reference}",
        ]
        # The caller's projects, then every task named in any of the texts.
        with self.assertNumQueries(2):
            reachable = reachable_references(self.admin, texts)
            [task.get_absolute_url() for task in reachable.values()]
        self.assertEqual(len(reachable), 2)

    def test_no_reference_costs_no_query(self):
        with self.assertNumQueries(0):
            self.assertEqual(reachable_references(self.member, ["nothing here"]), {})


class DescriptionReferenceTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Fix the login")
        self.reference = f"{self.project.key}-{self.task.number}"

    def test_a_reader_who_can_open_the_task_gets_a_link(self):
        html = render_task_description(f"Blocked by {self.reference}", self.member)
        self.assertIn(f'href="{self.task.get_absolute_url()}"', html)
        self.assertIn(f">{self.reference}</a>", html)

    def test_an_inaccessible_reference_reads_like_an_unknown_one(self):
        unknown = f"{self.project.key}-999"
        self.assertEqual(
            render_task_description(f"Blocked by {self.reference}", self.outsider),
            render_task_description(f"Blocked by {unknown}", self.outsider).replace(
                unknown, self.reference
            ),
        )

    def test_a_reference_in_code_stays_code(self):
        html = render_task_description(f"`{self.reference}`", self.member)
        self.assertNotIn("task-reference", html)


class CommentReferenceApiTests(ProjectTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Ship the thing")
        self.reference = f"{self.project.key}-{self.task.number}"
        self.url = f"/api/v1/projects/tasks/{self.task.uuid}/comments"

    def test_a_comment_links_the_tasks_its_reader_can_open(self):
        self.task.comments.create(author=self.admin, body=f"dup of {self.reference}")
        self.client.force_authenticate(self.member)
        (comment,) = self.client.get(self.url).data
        self.assertIn(f'href="{self.task.get_absolute_url()}"', comment["body_html"])

    def test_an_inaccessible_reference_reads_like_an_unknown_one(self):
        secret = create_project(self.outsider, name="Secret plans")
        secret_task = create_task(secret, self.outsider, title="Hidden")
        hidden = f"{secret.key}-{secret_task.number}"
        unknown = f"{secret.key}-999"
        self.task.comments.create(author=self.admin, body=f"see {hidden}")
        self.task.comments.create(author=self.admin, body=f"see {unknown}")
        self.client.force_authenticate(self.member)
        first, second = self.client.get(self.url).data
        self.assertEqual(
            first["body_html"], second["body_html"].replace(unknown, hidden)
        )
        self.assertNotIn("<a", first["body_html"])

    def test_a_page_of_comments_resolves_its_references_in_one_query(self):
        self.task.comments.create(author=self.admin, body=f"one {self.reference}")
        self.client.force_authenticate(self.member)
        self.client.get(self.url)

        def resolving(queries):
            return [q for q in queries if "reference_text" in q["sql"]]

        with CaptureQueriesContext(connection) as one:
            self.client.get(self.url)
        for index in range(4):
            self.task.comments.create(
                author=self.admin, body=f"{index} {self.reference}"
            )
        with CaptureQueriesContext(connection) as five:
            response = self.client.get(self.url)
        self.assertEqual(len(response.data), 5)
        self.assertEqual(len(resolving(one.captured_queries)), 1)
        self.assertEqual(len(resolving(five.captured_queries)), 1)

    def test_a_created_comment_comes_back_linked(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            self.url, {"body": f"see {self.reference}"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("task-reference", response.data["body_html"])


class ReferenceFilterApiTests(ProjectTestMixin, APITestCase):
    URL = "/api/v1/projects/tasks"

    def setUp(self):
        super().setUp()
        self.first = create_task(self.project, self.admin, title="First")
        self.second = create_task(self.project, self.admin, title="Second")
        create_task(self.project, self.admin, title="Third")
        self.secret = create_project(self.outsider, name="Secret plans")
        self.hidden = create_task(self.secret, self.outsider, title="Hidden")

    def _titles(self, **params):
        response = self.client.get(self.URL, params)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        return sorted(item["title"] for item in response.data)

    def test_lists_the_tasks_the_references_name(self):
        self.client.force_authenticate(self.member)
        key = self.project.key
        self.assertEqual(
            self._titles(
                reference=f"{key}-{self.first.number},{key.lower()}-{self.second.number}"
            ),
            ["First", "Second"],
        )

    def test_a_task_out_of_reach_is_not_listed(self):
        self.client.force_authenticate(self.member)
        self.assertEqual(
            self._titles(reference=f"{self.secret.key}-{self.hidden.number}"), []
        )

    def test_a_value_that_is_no_reference_is_refused(self):
        self.client.force_authenticate(self.member)
        response = self.client.get(self.URL, {"reference": "not a reference"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("reference", response.data)
