"""Sending a message written by a person: its text, the files uploaded with
it, the files of theirs it attaches, and everything a new message sets off."""

import logging

from django.conf import settings
from django.core.files.base import File as DjangoFile
from django.db import transaction
from django.utils.translation import gettext as _

from workspace.common.logging import scrub

from ..models import MessageAttachment, attachment_blob_name
from . import bot_replies
from .conversations import is_bot_conversation
from .deletion import delete_attachment_blob
from .mentions import build_mention_map
from .posting import post_message
from .rendering import render_message_body
from .threads import resolve_thread_root

logger = logging.getLogger(__name__)

MAX_FILES = 10
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class MessageRefused(Exception):
    """The message cannot be sent: ``field`` is the part of the request at
    fault, ``reason`` what is wrong with it, in the sender's language."""

    def __init__(self, field, reason):
        super().__init__(reason)
        self.field = field
        self.reason = reason


def _check_shape(body, uploads, picked_files, duration):
    if not body and not uploads and not picked_files:
        raise MessageRefused("body", _("Message must have text or at least one file."))
    if len(uploads) + len(picked_files) > MAX_FILES:
        raise MessageRefused("files", _("Maximum 10 files per message."))
    for upload in uploads:
        if upload.size > MAX_UPLOAD_BYTES:
            raise MessageRefused(
                "file",
                _('File "%(name)s" exceeds the 50 MB limit.') % {"name": upload.name},
            )
    if duration is None:
        return
    if len(uploads) != 1 or picked_files:
        raise MessageRefused(
            "duration", _('"duration" requires exactly one uploaded file.')
        )
    if not 0 < duration <= settings.CHAT_VOICE_MAX_SECONDS:
        raise MessageRefused(
            "duration",
            _("Voice messages must last between 0 and %(max)s seconds.")
            % {"max": settings.CHAT_VOICE_MAX_SECONDS},
        )


def _store_attachments(conversation, uploads, detections, viewers, duration, picked):
    """The attachments of a message not posted yet, their bytes already stored.

    Stored before the rows' transaction opens: on SQLite it holds the write
    lock of the whole database, and on object storage each blob is a network
    round trip. The caller drops the blobs if the rows never land.
    """
    field = MessageAttachment._meta.get_field("file")
    attachments = []

    def store(attachment, content, filename):
        attachments.append(attachment)
        name = attachment_blob_name(conversation.pk, attachment.uuid, filename)
        attachment.file = field.storage.save(
            field.storage.generate_filename(name), content, max_length=field.max_length
        )

    try:
        for upload, detection, viewer in zip(uploads, detections, viewers, strict=True):
            attachment = MessageAttachment(
                original_name=upload.name,
                mime_type=detection.mime_type,
                type=detection.label,
                category=detection.group or "unknown",
                viewer=viewer,
                size=upload.size,
                duration_seconds=duration,
            )
            store(attachment, upload, upload.name)
        for picked_file in picked:
            attachment = MessageAttachment(
                original_name=picked_file.name,
                mime_type=picked_file.mime_type or "application/octet-stream",
                type=picked_file.type or "unknown",
                category=picked_file.category or "unknown",
                viewer=picked_file.viewer,
                size=picked_file.size or 0,
            )
            with picked_file.content.open("rb") as source:
                content = DjangoFile(source, name=picked_file.name)
                store(attachment, content, picked_file.name)
    except BaseException:
        _discard_blobs(attachments)
        raise
    return attachments


def _discard_blobs(attachments):
    for attachment in attachments:
        if attachment.file:
            delete_attachment_blob(attachment.file.name)


def send_message(
    conversation,
    author,
    body,
    *,
    reply_to=None,
    uploads=(),
    picked_files=(),
    duration=None,
    reasoning_effort=None,
):
    """Post *author*'s message in *conversation* and set off what follows it:
    the assistant's answer, link previews, image captions.

    *uploads* are the files sent with the request, *picked_files* rows of the
    files module to copy in, *reasoning_effort* how long the assistant may
    think before it answers. Raises ``MessageRefused``.
    """
    from workspace.files.services.detection import detect_from_stream
    from workspace.files.services.filetype import pin_viewer_for_upload

    body = (body or "").strip()
    uploads = list(uploads)
    picked_files = list(picked_files)
    _check_shape(body, uploads, picked_files, duration)

    # Detection runs before the transaction opens: Magika inference is CPU
    # work with no business holding a DB transaction open.
    detections = [detect_from_stream(upload, upload.name) for upload in uploads]
    viewers = [
        pin_viewer_for_upload(detection.label, upload.content_type)
        for detection, upload in zip(detections, uploads, strict=True)
    ]
    if duration is not None and viewers[0] != "audio":
        raise MessageRefused(
            "duration", _('"duration" is only valid for an audio file.')
        )

    mention_map, has_everyone = build_mention_map(body) if body else ({}, False)
    body_html = (
        render_message_body(body, mention_map=mention_map or None) if body else ""
    )

    try:
        attachments = _store_attachments(
            conversation, uploads, detections, viewers, duration, picked_files
        )
    except (FileNotFoundError, OSError) as exc:
        logger.warning("Workspace file content unavailable: %s", scrub(str(exc)))
        raise MessageRefused(
            "files", _("One or more workspace file contents are unavailable.")
        ) from None

    try:
        with transaction.atomic():
            message = post_message(
                conversation,
                author,
                body,
                body_html=body_html,
                reply_to=reply_to,
                thread_root=resolve_thread_root(reply_to) if reply_to else None,
                mentioned_user_ids={uid for uid in mention_map.values() if uid},
                mention_everyone=has_everyone,
            )
            for attachment in attachments:
                attachment.message = message
                attachment.save()
    except BaseException:
        _discard_blobs(attachments)
        raise

    if any(a.is_image for a in attachments) and is_bot_conversation(conversation.pk):
        from workspace.ai.tasks.captions import enqueue_caption_if_image

        for attachment in attachments:
            enqueue_caption_if_image(attachment)

    bot_replies.trigger_bot_response(
        conversation.pk, message, author, reasoning_effort=reasoning_effort
    )

    if body:
        from ..tasks import fetch_link_previews
        from .link_preview import extract_urls

        urls = extract_urls(body)
        if urls:
            fetch_link_previews.delay(str(message.pk), urls)
    return message
