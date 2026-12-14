"""A task reference (WR-42) in a message links to the task for who can open it."""

from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APITestCase

from workspace.chat.models import Message
from workspace.chat.services.rendering import render_message_body
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import create_task

from .test_chat import ChatTestMixin


class MessageTaskReferenceTests(ChatTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        # The creator has the project; the member of the conversation does not.
        self.project = create_project(self.creator, name="Website")
        self.task = create_task(self.project, self.creator, title="Fix the login")
        self.reference = f"{self.project.key}-{self.task.number}"
        self.unknown = f"{self.project.key}-999"
        self.message = self._post(f"blocked by {self.reference}")

    def tearDown(self):
        cache.clear()

    def _post(self, body):
        return Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body=body,
            body_html=render_message_body(body),
        )

    def _listed(self, user):
        self.client.force_authenticate(user)
        response = self.client.get(
            f"/api/v1/chat/conversations/{self.group.uuid}/messages"
        )
        self.assertEqual(response.status_code, 200, response.data)
        return {item["uuid"]: item["body_html"] for item in response.json()}

    def test_a_reader_who_can_open_the_task_gets_a_link(self):
        html = self._listed(self.creator)[str(self.message.uuid)]
        self.assertIn(f'href="{self.task.get_absolute_url()}"', html)
        self.assertIn(f">{self.reference}</a>", html)

    def test_an_inaccessible_reference_reads_like_an_unknown_one(self):
        unknown = self._post(f"blocked by {self.unknown}")
        listed = self._listed(self.member)
        self.assertEqual(
            listed[str(self.message.uuid)],
            listed[str(unknown.uuid)].replace(self.unknown, self.reference),
        )
        self.assertNotIn("<a", listed[str(self.message.uuid)])

    def test_the_stored_html_never_carries_a_reader_s_links(self):
        self._listed(self.creator)
        self.client.get(
            reverse(
                "chat_ui:conversation_messages",
                kwargs={"conversation_uuid": self.group.uuid},
            )
        )
        self.message.refresh_from_db()
        self.assertNotIn("task-reference", self.message.body_html)

    def test_the_rendered_conversation_links_the_reference(self):
        url = reverse(
            "chat_ui:conversation_messages",
            kwargs={"conversation_uuid": self.group.uuid},
        )
        self.client.force_login(self.creator)
        self.assertContains(self.client.get(url), f">{self.reference}</a>")
        self.client.force_login(self.member)
        response = self.client.get(url)
        self.assertContains(response, f"blocked by {self.reference}")
        self.assertNotContains(response, "task-reference")

    def test_a_thread_links_the_reference_too(self):
        reply = Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body=f"and {self.reference}",
            body_html=render_message_body(f"and {self.reference}"),
            thread_root=self.message,
        )
        self.client.force_login(self.creator)
        response = self.client.get(
            reverse("chat_ui:thread_messages", kwargs={"root_uuid": self.message.uuid})
        )
        self.assertContains(response, "task-reference", count=2)
        self.assertContains(response, reply.body)

    def test_a_reference_in_code_stays_code(self):
        message = self._post(f"`{self.reference}`")
        self.assertNotIn(
            "task-reference", self._listed(self.creator)[str(message.uuid)]
        )
