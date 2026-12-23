"""Pictures an HTML body embeds from its own message (RFC 2392 ``cid:``).

The stored body keeps its ``cid:`` references. They are resolved when the
message is read, against that message's attachments only: an id that names
none of them is dropped, so a body can never point at another message's part.
"""

from django.urls import reverse


class InlineImages:
    """Maps the ``cid:`` references of one message to its stored attachments.

    ``sources`` is the address of each part a body may show, by Content-ID.
    The attachments the body does show end up in ``embedded``, by UUID.
    """

    def __init__(self, attachments):
        self._by_content_id = {}
        for attachment in attachments:
            content_id = attachment.content_id.strip()
            # Only a picture can be what an <img> shows: a file of another type
            # named by a cid: stays an attachment, and the reference drops.
            if content_id and attachment.content_type.lower().startswith("image/"):
                self._by_content_id.setdefault(content_id, attachment)
        self.embedded = set()

    @property
    def sources(self):
        return {
            content_id: reverse(
                "mail-attachment-content", kwargs={"uuid": attachment.uuid}
            )
            for content_id, attachment in self._by_content_id.items()
        }

    def mark(self, content_ids):
        """Take note of the *content_ids* a body shows."""
        self.embedded.update(
            self._by_content_id[content_id].uuid
            for content_id in content_ids
            if content_id in self._by_content_id
        )
