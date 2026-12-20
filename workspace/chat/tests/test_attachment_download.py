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
from workspace.common.cache import invalidate_tags

User = get_user_model()


class AttachmentDownloadTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pass")
        self.member = User.objects.create_user(username="member", password="pass")
        self.outsider = User.objects.create_user(username="outsider", password="pass")
        self.left_user = User.objects.create_user(username="left", password="pass")

        self.group = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="Group",
            created_by=self.owner,
        )
        ConversationMember.objects.create(conversation=self.group, user=self.owner)
        ConversationMember.objects.create(conversation=self.group, user=self.member)
        ConversationMember.objects.create(
            conversation=self.group,
            user=self.left_user,
            left_at=timezone.now(),
        )

        self.message = Message.objects.create(
            conversation=self.group,
            author=self.owner,
            body="hi",
        )
        self.attachment = MessageAttachment.objects.create(
            message=self.message,
            file=SimpleUploadedFile(
                "doc.pdf", b"pdf-bytes", content_type="application/pdf"
            ),
            original_name="doc.pdf",
            mime_type="application/pdf",
            size=9,
        )

    def url(self, uuid, bytes_as="content"):
        return f"/api/v1/chat/attachments/{uuid}/{bytes_as}"

    def _consume(self, response):
        # FileResponse is a streaming response - consume it so the file handle
        # is released before the TestCase tears down the temporary storage.
        try:
            b"".join(response.streaming_content)
        except AttributeError:
            # Non-streaming responses (e.g. JSON error bodies) have no
            # streaming_content attribute: nothing to consume.
            pass

    def test_unauthenticated_rejected(self):
        resp = self.client.get(self.url(self.attachment.uuid))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_owner_can_download(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.get(self.url(self.attachment.uuid))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertIn('filename="doc.pdf"', resp["Content-Disposition"])
        self.assertEqual(resp["Cache-Control"], "private, max-age=604800, immutable")
        self.assertEqual(resp["Accept-Ranges"], "bytes")
        self._consume(resp)

    def test_the_download_path_answers_the_same_bytes_as_a_file_to_save(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.get(self.url(self.attachment.uuid, "download"))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp["Content-Disposition"].startswith("attachment"))
        self.assertIn('filename="doc.pdf"', resp["Content-Disposition"])
        self.assertEqual(b"".join(resp.streaming_content), b"pdf-bytes")

    def test_the_attachment_itself_answers_json(self):
        self.client.force_authenticate(self.member)
        resp = self.client.get(f"/api/v1/chat/attachments/{self.attachment.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        attachment = resp.json()
        self.assertEqual(attachment["uuid"], str(self.attachment.uuid))
        self.assertEqual(attachment["original_name"], "doc.pdf")
        self.assertEqual(attachment["message"], str(self.message.uuid))
        self.assertEqual(attachment["author"]["id"], self.owner.id)
        self.assertEqual(attachment["content_url"], self.url(self.attachment.uuid))
        self.assertEqual(
            attachment["download_url"], self.url(self.attachment.uuid, "download")
        )
        self.assertNotIn("url", attachment)

    def test_range_request_returns_206_partial(self):
        """Video attachments need 206 for seeking; pdf-bytes is enough to pin behavior."""
        self.client.force_authenticate(self.owner)
        resp = self.client.get(
            self.url(self.attachment.uuid),
            HTTP_RANGE="bytes=2-5",
        )
        self.assertEqual(resp.status_code, status.HTTP_206_PARTIAL_CONTENT)
        self.assertEqual(resp["Content-Range"], "bytes 2-5/9")
        self.assertEqual(resp["Content-Length"], "4")
        self.assertEqual(resp["Accept-Ranges"], "bytes")
        body = b"".join(resp.streaming_content)
        # Payload is b'pdf-bytes' (9 bytes); bytes 2-5 inclusive = b'f-by'.
        self.assertEqual(body, b"f-by")

    def test_unsatisfiable_range_returns_416(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.get(
            self.url(self.attachment.uuid),
            HTTP_RANGE="bytes=100-200",
        )
        self.assertEqual(resp.status_code, 416)
        self.assertEqual(resp["Content-Range"], "bytes */9")

    def test_member_can_download(self):
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.attachment.uuid))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self._consume(resp)

    def test_an_attachment_out_of_reach_answers_like_an_unknown_one(self):
        missing = "00000000-0000-0000-0000-000000000000"
        for user in (self.outsider, self.left_user):
            self.client.force_authenticate(user)
            for path in ("", "/content", "/download"):
                with self.subTest(user=user.username, path=path):

                    def answer(attachment_uuid, path=path):
                        resp = self.client.get(
                            f"/api/v1/chat/attachments/{attachment_uuid}{path}"
                        )
                        return resp.status_code, resp.content

                    self.assertEqual(answer(self.attachment.uuid), answer(missing))
                    self.assertEqual(
                        answer(self.attachment.uuid)[0], status.HTTP_404_NOT_FOUND
                    )

    def test_unknown_uuid_returns_404(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.get(self.url("00000000-0000-0000-0000-000000000000"))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_filename_is_sanitized(self):
        evil = MessageAttachment.objects.create(
            message=self.message,
            file=SimpleUploadedFile("x.pdf", b"x", content_type="application/pdf"),
            original_name='na"me\nwith\rbad.pdf',
            mime_type="application/pdf",
            size=1,
        )
        self.client.force_authenticate(self.owner)
        resp = self.client.get(self.url(evil.uuid))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        disposition = resp["Content-Disposition"]
        self.assertNotIn("\n", disposition)
        self.assertNotIn("\r", disposition)
        self.assertEqual(
            disposition, "inline; filename*=utf-8''na%22me%0Awith%0Dbad.pdf"
        )
        self._consume(resp)

    def _warm(self, user):
        """Trigger PresenceMiddleware's DB sync, then invalidate the attachment
        tag so the next request re-exercises the view's DB path from a cold state."""
        self.client.force_authenticate(user)
        self._consume(self.client.get(self.url(self.attachment.uuid)))
        invalidate_tags(f"att:{self.attachment.uuid}")

    def test_cold_query_count_is_two(self):
        """First download: attachment+join-message (1) + membership (1)."""
        self._warm(self.owner)
        with self.assertNumQueries(2):
            resp = self.client.get(self.url(self.attachment.uuid))
            self._consume(resp)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_second_request_hits_meta_cache(self):
        """Second request reuses the cached attachment metadata, but still
        re-checks membership on every call (so revocations take effect
        immediately)."""
        self._warm(self.owner)
        self._consume(self.client.get(self.url(self.attachment.uuid)))  # populate cache
        with self.assertNumQueries(1):
            resp = self.client.get(self.url(self.attachment.uuid))
            self._consume(resp)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_cache_is_per_user(self):
        """A user's cached meta must never let another user download."""
        self.client.force_authenticate(self.owner)
        self._consume(self.client.get(self.url(self.attachment.uuid)))

        self.client.force_authenticate(self.outsider)
        resp = self.client.get(self.url(self.attachment.uuid))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_member_who_leaves_after_caching_is_rejected(self):
        """Regression: caching the resolved meta (including the membership
        decision) used to keep a user authorised for up to 60s after they
        were kicked or left the conversation. Authorisation must be checked
        on every request, not memoised alongside the immutable metadata.
        """
        # Warm the cache: member can download.
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.attachment.uuid))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self._consume(resp)

        # Member leaves the conversation. The leave path doesn't invalidate
        # the attachment cache, so the cache is still warm for this user.
        cm = ConversationMember.objects.get(
            conversation=self.group,
            user=self.member,
        )
        cm.left_at = timezone.now()
        cm.save(update_fields=["left_at"])

        resp = self.client.get(self.url(self.attachment.uuid))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_missing_file_invalidates_cache_and_returns_404(self):
        """If the underlying file has disappeared, the cache is flushed and the
        next request re-validates from the DB (which still sees the metadata)."""
        from django.core.files.storage import default_storage

        self.client.force_authenticate(self.owner)
        self._consume(self.client.get(self.url(self.attachment.uuid)))
        default_storage.delete(self.attachment.file.name)

        resp = self.client.get(self.url(self.attachment.uuid))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def tearDown(self):
        from django.core.cache import cache

        cache.clear()

    def test_an_svg_attachment_downloads_behind_the_sandbox(self):
        # Opened directly, a scripted SVG would run with the viewer's session.
        svg = MessageAttachment.objects.create(
            message=self.message,
            file=SimpleUploadedFile(
                "logo.svg", b"<svg><script>alert(1)</script></svg>"
            ),
            original_name="logo.svg",
            mime_type="image/svg+xml",
            size=37,
        )
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(svg.uuid))
        self._consume(resp)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp["Content-Disposition"].startswith("attachment"))
        self.assertIn("sandbox", resp["Content-Security-Policy"])

    def test_a_pdf_attachment_stays_inline_for_the_pdf_viewer(self):
        self.client.force_authenticate(self.member)
        resp = self.client.get(self.url(self.attachment.uuid))
        self._consume(resp)
        self.assertTrue(resp["Content-Disposition"].startswith("inline"))
        self.assertEqual(resp["X-Frame-Options"], "SAMEORIGIN")
