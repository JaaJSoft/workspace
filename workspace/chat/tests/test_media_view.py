import uuid

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
)

User = get_user_model()


class ConversationMediaViewTests(APITestCase):
    """Pins the media panel partition: the media tab against the files tab,
    as GET /api/v1/chat/conversations/<uuid>/attachments?type= answers them."""

    def setUp(self):
        self.owner = User.objects.create_user(username="mediaowner", password="pass")
        self.outsider = User.objects.create_user(username="mediaout", password="pass")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="Media",
            created_by=self.owner,
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.owner)
        self.message = Message.objects.create(
            conversation=self.conv,
            author=self.owner,
            body="attachments",
        )
        self.client.force_authenticate(self.owner)

    def url(self, **params):
        base = f"/api/v1/chat/conversations/{self.conv.uuid}/attachments"
        if params:
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            return f"{base}?{qs}"
        return base

    def _attach(self, name, mime, category, viewer=""):
        return MessageAttachment.objects.create(
            message=self.message,
            file=SimpleUploadedFile(name, b"x", content_type=mime),
            original_name=name,
            mime_type=mime,
            type="unknown",
            category=category,
            viewer=viewer,
            size=1,
        )

    def _names(self, resp):
        return {item["original_name"] for item in resp.json()}

    def test_images_tab_returns_images_and_videos(self):
        self._attach("pic.png", "image/png", "image")
        self._attach("clip.mp4", "video/mp4", "video")
        self._attach("doc.pdf", "application/pdf", "document")
        resp = self.client.get(self.url(type="media"))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._names(resp), {"pic.png", "clip.mp4"})
        self.assertEqual(len(resp.json()), 2)

    def test_files_tab_returns_the_complement(self):
        self._attach("pic.png", "image/png", "image")
        self._attach("doc.pdf", "application/pdf", "document")
        self._attach("data.csv", "text/csv", "text")
        resp = self.client.get(self.url(type="file"))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self._names(resp), {"doc.pdf", "data.csv"})

    def test_legacy_unknown_category_rows_partition_by_mime(self):
        """Rows created before category detection existed have
        category='unknown' and must still land in the right tab, mirroring
        the is_image/is_video model properties."""
        self._attach("old-pic.png", "image/png", "unknown")
        self._attach("old-clip.mp4", "video/mp4", "unknown")
        self._attach("old-doc.pdf", "application/pdf", "unknown")
        images = self.client.get(self.url(type="media"))
        self.assertEqual(self._names(images), {"old-pic.png", "old-clip.mp4"})
        files = self.client.get(self.url(type="file"))
        self.assertEqual(self._names(files), {"old-doc.pdf"})

    def test_a_voice_message_lands_in_the_files_tab(self):
        """A voice message is a WebM container, so detection calls it video and
        only the pin says otherwise. The media grid would render it as a black
        video tile with a play overlay."""
        self._attach("pic.png", "image/png", "image")
        self._attach("clip.webm", "video/webm", "video")
        self._attach("voice.webm", "video/webm", "video", viewer="audio")

        images = self.client.get(self.url(type="media"))
        self.assertEqual(self._names(images), {"pic.png", "clip.webm"})
        self.assertEqual(len(images.json()), 2)

        files = self.client.get(self.url(type="file"))
        self.assertEqual(self._names(files), {"voice.webm"})

    def test_the_all_tab_flags_a_voice_message_as_audio(self):
        """The 'all' tab re-partitions client-side, so it needs the flag: a
        voice message reads is_video=True and would land in the grid."""
        self._attach("voice.webm", "video/webm", "video", viewer="audio")
        self._attach("clip.webm", "video/webm", "video")

        items = {i["original_name"]: i for i in self.client.get(self.url()).json()}

        self.assertTrue(items["voice.webm"]["is_audio"])
        self.assertFalse(items["clip.webm"]["is_audio"])

    def test_all_returns_everything(self):
        self._attach("pic.png", "image/png", "image")
        self._attach("doc.pdf", "application/pdf", "document")
        resp = self.client.get(self.url())
        self.assertEqual(self._names(resp), {"pic.png", "doc.pdf"})

    def test_invalid_type_returns_400(self):
        resp = self.client.get(self.url(type="bogus"))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.json()), ["type"])

    def test_a_conversation_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self._attach("pic.png", "image/png", "image")
        self.client.force_authenticate(self.outsider)

        def answer(conversation_uuid):
            resp = self.client.get(
                f"/api/v1/chat/conversations/{conversation_uuid}/attachments"
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.conv.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.conv.uuid)[0], status.HTTP_404_NOT_FOUND)

    def test_pagination_total_and_slice(self):
        for i in range(5):
            self._attach(f"pic{i}.png", "image/png", "image")
        resp = self.client.get(self.url(type="media", offset=0, limit=2, count="true"))
        self.assertEqual(resp["X-Total-Count"], "5")
        self.assertEqual(resp["X-Has-More"], "true")
        self.assertEqual(len(resp.json()), 2)
        last = self.client.get(self.url(type="media", offset=4, limit=2))
        self.assertEqual(last["X-Has-More"], "false")
        self.assertEqual(len(last.json()), 1)

    def test_an_attachment_names_its_message_its_author_and_where_its_bytes_are(self):
        attachment = self._attach("pic.png", "image/png", "image")
        [item] = self.client.get(self.url()).json()
        self.assertEqual(
            item,
            {
                "uuid": str(attachment.uuid),
                "original_name": "pic.png",
                "mime_type": "image/png",
                "type": "unknown",
                "size": 1,
                "is_image": True,
                "is_video": False,
                "is_audio": False,
                "duration_seconds": None,
                "content_url": f"/api/v1/chat/attachments/{attachment.uuid}/content",
                "download_url": f"/api/v1/chat/attachments/{attachment.uuid}/download",
                "created_at": item["created_at"],
                "message": str(self.message.uuid),
                "author": {
                    "id": self.owner.id,
                    "username": "mediaowner",
                    "first_name": "",
                    "last_name": "",
                    "avatar_url": item["author"]["avatar_url"],
                },
            },
        )
        self.assertTrue(item["created_at"].endswith("Z"))

    def test_the_attachments_of_a_deleted_message_are_left_out(self):
        self._attach("pic.png", "image/png", "image")
        Message.objects.filter(pk=self.message.pk).update(deleted_at=timezone.now())
        self.assertEqual(self.client.get(self.url()).json(), [])
