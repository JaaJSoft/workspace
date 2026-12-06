"""The AI's first look at the mail a folder held before Workspace synced it.

A first sync (a new account, a UIDVALIDITY reset) imports up to 200 messages
per folder. Handed to the AI on the spot, they would cost thousands of LLM
calls in the minutes after an account is added and hold up the mail that
keeps arriving. They are classified and searched for events during the
owner's next night instead, at the lowest priority.
"""

import logging
from itertools import batched

from django.utils import timezone

from workspace.common.logging import scrub
from workspace.common.task_priority import BACKGROUND_PRIORITY

logger = logging.getLogger(__name__)

# Local hour of the owner's night at which a folder's backlog is sent.
BACKFILL_HOUR = 2
# Messages per AI task: one LLM call per message for extraction, and a task
# has to end well within CELERY_TASK_SOFT_TIME_LIMIT.
BACKFILL_BATCH = 20


def schedule_backfill(folder):
    """Leave the messages a first sync just imported in `folder` to the
    nightly backfill."""
    from ..models import MailFolder

    MailFolder.objects.filter(pk=folder.pk).update(ai_backfill_uid=folder.last_sync_uid)


def backfill_due_folders():
    """Send the backlog of every folder whose owner's night it is.

    Runs hourly, like every "at night" of the app: one hour of the day is
    the owner's night in only some of the zones. Returns how many folders
    were handled.
    """
    from workspace.ai.client import is_ai_enabled
    from workspace.users.services.settings import get_user_timezones

    from ..models import MailFolder

    if not is_ai_enabled():
        return 0
    folders = list(
        MailFolder.objects.filter(
            ai_backfill_uid__isnull=False,
            account__is_active=True,
            account__owner__is_active=True,
        ).select_related("account__owner")
    )
    zones = get_user_timezones({folder.account.owner_id for folder in folders})
    now = timezone.now()
    handled = 0
    for folder in folders:
        if now.astimezone(zones[folder.account.owner_id]).hour != BACKFILL_HOUR:
            continue
        try:
            backfill_folder(folder)
            handled += 1
        except Exception:
            logger.exception("AI backfill of %s failed", scrub(folder.name))
    return handled


def backfill_folder(folder):
    """Hand the messages waiting in `folder` to classification and event
    extraction, as the owner's settings allow."""
    from workspace.ai.models import AITask
    from workspace.ai.services.dispatch import dispatch

    from ..models import MailFolder, MailMessage
    from .ai_settings import is_mail_ai_feature_enabled

    # Claimed before anything is sent: a second run, or a UIDVALIDITY reset
    # that scheduled a new backlog meanwhile, finds nothing left to take.
    claimed = MailFolder.objects.filter(
        pk=folder.pk, ai_backfill_uid=folder.ai_backfill_uid
    ).update(ai_backfill_uid=None)
    if not claimed or not folder.receives_new_mail:
        return

    owner = folder.account.owner
    waiting = MailMessage.objects.filter(
        folder=folder,
        deleted_at__isnull=True,
        imap_uid__lte=folder.ai_backfill_uid,
    ).order_by("-date")
    tasks = []
    if (
        is_mail_ai_feature_enabled(owner, "classify")
        and not folder.ai_classify_disabled
    ):
        # A message a rule or the sparkles button labelled since is sorted.
        unsorted = waiting.filter(message_labels__isnull=True)
        tasks.append(
            (
                AITask.TaskType.CLASSIFY,
                unsorted.values_list("uuid", flat=True),
                # Mail that old is no news: a label is not worth a push.
                {"suppress_notifications": True},
            )
        )
    if is_mail_ai_feature_enabled(owner, "extract"):
        tasks.append(
            (AITask.TaskType.EXTRACT, waiting.values_list("uuid", flat=True), {})
        )
    for task_type, uuids, options in tasks:
        for batch in batched(map(str, uuids), BACKFILL_BATCH, strict=False):
            dispatch(
                owner=owner,
                task_type=task_type,
                input_data={"message_uuids": list(batch), **options},
                priority=BACKGROUND_PRIORITY,
            )
