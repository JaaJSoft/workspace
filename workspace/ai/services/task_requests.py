"""Tasks a person starts by hand: a summary, a draft, a reply, a sorting of
their mail, an action on the text they are editing.

Each one is checked against what the server and the person allow before it
is dispatched; the worker does the rest.
"""

from datetime import timedelta

from django.utils import timezone
from django.utils.translation import gettext as _

from ..client import is_ai_enabled
from ..models import AITask
from .dispatch import dispatch

# The mail AI feature a type needs switched on in the person's settings.
MAIL_FEATURES = {
    AITask.TaskType.SUMMARIZE: "manual",
    AITask.TaskType.COMPOSE: "manual",
    AITask.TaskType.REPLY: "manual",
    AITask.TaskType.CLASSIFY: "classify",
}
# One sorting of the mailbox per person in this window, finished ones included.
CLASSIFY_WINDOW = timedelta(minutes=5)
CLASSIFY_BATCH = 500


class TaskRefused(Exception):
    """The task was not started; ``args[0]`` says why, in the caller's language."""


class AIUnavailable(TaskRefused):
    """The server has no AI provider configured."""


class FeatureDisabled(TaskRefused):
    """The person switched this use of AI off."""


class TooSoon(TaskRefused):
    """The same work was asked for a moment ago."""


def check_allowed(user, task_type=None):
    """Raise ``TaskRefused`` unless *user* may start a task now - one of
    *task_type*, when the type is known."""
    from workspace.mail.services.ai_settings import is_mail_ai_feature_enabled

    if not is_ai_enabled():
        raise AIUnavailable(_("AI is not configured."))
    feature = MAIL_FEATURES.get(task_type)
    if feature and not is_mail_ai_feature_enabled(user, feature):
        raise FeatureDisabled(_("Mail AI features are disabled in your settings."))


def start_task(user, task_type, **fields):
    """Dispatch a task of *task_type* for *user* from fields already checked."""
    return dispatch(
        owner=user,
        task_type=task_type,
        input_data=_INPUTS[task_type](user, **fields),
        check=_CHECKS.get(task_type),
    )


def _summarize(user, *, message):
    return {"message_id": str(message.pk)}


def _reply(user, *, message, instructions):
    return {"message_id": str(message.pk), "instructions": instructions}


def _compose(user, *, instructions, context="", account=None):
    data = {"instructions": instructions, "context": context}
    if account is not None:
        data["account_id"] = str(account.pk)
    return data


def _editor(user, *, action, content, language="", filename="", instructions=""):
    data = {
        "action": action,
        "content": content,
        "language": language,
        "filename": filename,
    }
    if instructions:
        data["instructions"] = instructions
    return data


def _refuse_recent_classify(user):
    recent = AITask.objects.filter(
        owner=user,
        task_type=AITask.TaskType.CLASSIFY,
        status__in=[
            AITask.Status.PENDING,
            AITask.Status.RUNNING,
            AITask.Status.COMPLETED,
        ],
        created_at__gte=timezone.now() - CLASSIFY_WINDOW,
    )
    if recent.exists():
        raise TooSoon(
            _("A classification task is already in progress. Try again later.")
        )


def _classify(user, *, account=None, folder=None):
    from workspace.mail.queries import folder_group_ids, user_accounts, user_messages

    # Refused early without the lock; dispatch asks again under it.
    _refuse_recent_classify(user)
    accounts = user_accounts(user)
    if account is not None:
        accounts = accounts.filter(pk=account.pk)
    # Only what carries no label yet.
    unsorted = user_messages(user).filter(
        account__in=accounts, deleted_at__isnull=True, message_labels__isnull=True
    )
    if folder is not None:
        unsorted = unsorted.filter(folder_id__in=folder_group_ids(folder))
    else:
        unsorted = unsorted.filter(folder__folder_type="inbox")
    return {
        "message_uuids": [
            str(uuid)
            for uuid in unsorted.values_list("uuid", flat=True)[:CLASSIFY_BATCH]
        ],
        # A sorting the person asked for is not news about their own
        # action - see _notify_for_notifying_labels.
        "suppress_notifications": True,
    }


_INPUTS = {
    AITask.TaskType.SUMMARIZE: _summarize,
    AITask.TaskType.REPLY: _reply,
    AITask.TaskType.COMPOSE: _compose,
    AITask.TaskType.EDITOR: _editor,
    AITask.TaskType.CLASSIFY: _classify,
}
STARTABLE_TYPES = tuple(_INPUTS)
# Checked by dispatch under a lock on the person, in the transaction that
# creates the task: a double click must not start two of them.
_CHECKS = {AITask.TaskType.CLASSIFY: _refuse_recent_classify}
