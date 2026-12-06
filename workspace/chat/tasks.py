"""Celery tasks for chat maintenance and link previews."""

import logging

from celery import shared_task

from workspace.common.task_priority import (
    BACKGROUND_PRIORITY,
    INTERACTIVE_PRIORITY,
    NORMAL_PRIORITY,
)

from .models import Message
from .services.link_preview import attach_previews

logger = logging.getLogger(__name__)


@shared_task(
    name="chat.purge_orphan_attachments",
    priority=BACKGROUND_PRIORITY,
    bind=True,
    max_retries=0,
)
def purge_orphan_attachments(self):
    """Delete chat attachment files on disk with no matching DB row."""
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    call_command("purge_orphan_attachments", stdout=out)
    result = out.getvalue().strip()
    logger.info("purge_orphan_attachments: %s", result)
    return result


@shared_task(
    name="chat.fetch_link_previews",
    priority=INTERACTIVE_PRIORITY,
    ignore_result=True,
    soft_time_limit=60,
)
def fetch_link_previews(message_uuid: str, urls: list[str]):
    """Fetch OpenGraph metadata for URLs found in a chat message.

    Creates/reuses LinkPreview rows and links them to the message, whose
    conversation is told when it gained one.
    """
    try:
        message = Message.objects.select_related("conversation").get(pk=message_uuid)
    except Message.DoesNotExist:
        logger.warning("fetch_link_previews: message %s not found", message_uuid)
        return
    attach_previews(message, urls)


@shared_task(name="chat.end_stale_calls", priority=NORMAL_PRIORITY, ignore_result=True)
def end_stale_calls():
    """Reap call sessions whose participants all stopped sending heartbeats."""
    from .services.calls import end_stale_calls as _end_stale_calls

    count = _end_stale_calls()
    if count:
        logger.info("end_stale_calls: ended %s stale call(s)", count)
    return count
