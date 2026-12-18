"""What counts as someone being there, through the real middleware stack.

Presence is the person in front of the app. The browser loads images and the
manifest on its own, scripts and DAV clients call with a credential of their
own, and none of that is someone at the screen: counting it would read a
person as online while they are away, and hold back the push to their phone.
"""

import base64

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
)
from workspace.users.services import presence as presence_service
from workspace.users.services import presence_stream
from workspace.users.services.api_tokens import create_token

from .test_presence_stream import PresenceStreamResetMixin

User = get_user_model()


class PresenceActivityTests(PresenceStreamResetMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="pass")

    def _status_others_see(self):
        presence_stream._instance_cache["value"] = None
        return presence_stream.statuses_of([self.user.pk])[self.user.pk]

    def test_a_request_of_the_page_counts(self):
        self.client.force_login(self.user)

        self.client.get("/api/v1/users/me", HTTP_SEC_FETCH_DEST="empty")

        self.assertTrue(presence_service.is_active(self.user.pk))
        self.assertEqual(self._status_others_see(), "online")

    def test_opening_a_page_counts(self):
        self.client.force_login(self.user)

        self.client.get("/api/v1/users/me", HTTP_SEC_FETCH_DEST="document")

        self.assertTrue(presence_service.is_active(self.user.pk))

    def test_an_image_the_browser_loads_does_not_count(self):
        # A message arriving in a tab left open renders its pictures: the
        # browser fetches them with no script in between to say nobody is
        # looking.
        bob = User.objects.create_user(username="bob", password="pass")
        conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Team", created_by=bob
        )
        ConversationMember.objects.create(conversation=conversation, user=bob)
        ConversationMember.objects.create(conversation=conversation, user=self.user)
        attachment = MessageAttachment.objects.create(
            message=Message.objects.create(
                conversation=conversation, author=bob, body="look"
            ),
            file=SimpleUploadedFile("cat.png", b"png", content_type="image/png"),
            original_name="cat.png",
            mime_type="image/png",
            size=3,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            f"/api/v1/chat/attachments/{attachment.uuid}/content",
            HTTP_SEC_FETCH_DEST="image",
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(presence_service.is_active(self.user.pk))
        self.assertEqual(self._status_others_see(), "offline")

    def test_what_the_browser_fetches_for_the_installed_app_does_not_count(self):
        self.client.force_login(self.user)

        self.client.get("/sw.js", HTTP_SEC_FETCH_DEST="serviceworker")
        self.client.get("/manifest.json", HTTP_SEC_FETCH_DEST="manifest")

        self.assertFalse(presence_service.is_active(self.user.pk))

    def test_a_script_with_an_api_token_does_not_count(self):
        _label, token = create_token(self.user, name="cron")

        response = self.client.get(
            "/api/v1/users/me", HTTP_AUTHORIZATION=f"Token {token}"
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(presence_service.is_active(self.user.pk))
        self.assertEqual(self._status_others_see(), "offline")

    def test_a_calendar_sync_does_not_count(self):
        credentials = base64.b64encode(b"alice:pass").decode()

        response = self.client.generic(
            "PROPFIND",
            "/caldav/",
            HTTP_AUTHORIZATION=f"Basic {credentials}",
            HTTP_DEPTH="0",
        )

        self.assertLess(response.status_code, 400)
        self.assertFalse(presence_service.is_active(self.user.pk))
        self.assertEqual(self._status_others_see(), "offline")
