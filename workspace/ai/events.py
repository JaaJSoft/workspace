"""The events the ai module announces."""

from rest_framework import serializers

from workspace.ai.tool_registry import ToolOutcome
from workspace.chat.services.conversations import member_user_ids
from workspace.common.serializers import InstantField
from workspace.core.events import Event

STREAM = "ai_stream"


class _AboutAGeneration(Event):
    """A bot's reply being written in a conversation, told to its people.

    Its actor is the bot.
    """

    stream = STREAM

    conversation = serializers.UUIDField()

    @staticmethod
    def recipients(generation, context):
        return member_user_ids(generation["conversation"])


class GenerationStarted(_AboutAGeneration):
    """A reply is under way. The stream repeats it while it lasts: a page
    keeps its indicator up for as long as it keeps hearing it."""

    type = "ai.generation.started"


class GenerationFinished(_AboutAGeneration):
    """No reply is being written any more: the last one under way is over."""

    type = "ai.generation.finished"

    # What it answered, for who waits on one answer: the end of the reply
    # before can come after the next question. Null when nobody asked (a
    # schedule, a goal) and when the stream itself finds the reply gone.
    message = serializers.UUIDField(allow_null=True)


class GenerationProgressed(_AboutAGeneration):
    """The reply starts another round of tools: how far it has come, and what
    the model said or thought as it asked for them, cut to a status line."""

    type = "ai.generation.progressed"
    ephemeral = True

    round = serializers.IntegerField()
    # When the reply started running, for a page to count how long it has.
    started = InstantField()
    text = serializers.CharField(allow_blank=True)
    thinking = serializers.CharField(allow_blank=True)


class _AboutAToolCall(Event):
    """A tool the bot runs while it writes, for whoever watches it work.

    ``uuid`` is the id the model gave the call, the one thing naming it.
    """

    stream = STREAM
    ephemeral = True

    uuid = serializers.CharField()
    conversation = serializers.UUIDField()


class ToolCallStarted(_AboutAToolCall):
    type = "ai.tool_call.started"

    tool = serializers.CharField()
    # What the tool was called with, as the JSON text of an object.
    arguments = serializers.CharField(allow_blank=True)


class ToolCallFinished(_AboutAToolCall):
    type = "ai.tool_call.finished"

    outcome = serializers.ChoiceField(
        choices=[outcome.value for outcome in ToolOutcome]
    )


class ActiveTasksChanged(Event):
    """The reader's tasks still queued or running: listed by the stream when
    it opens, emitted by nobody."""

    type = "ai.active_tasks.changed"

    tasks = serializers.ListField(child=serializers.DictField())


def task_readers(owner_id, task_type):
    """Who is told of a task of *task_type* owned by *owner_id*."""
    from .models import AITask

    # A reply in a chat and a check-in on a goal belong to their bot, which
    # reads no stream.
    if task_type in (AITask.TaskType.CHAT, AITask.TaskType.AGENT):
        return []
    return [owner_id]


class _AboutATask(Event):
    """One of the reader's own AI tasks, from the request for it to the purge
    of its row: created, started, completed or failed, deleted."""

    uuid = serializers.UUIDField(source="pk")
    task_type = serializers.CharField()

    @staticmethod
    def recipients(ai_task, context):
        return task_readers(ai_task.owner_id, ai_task.task_type)


class TaskCreated(_AboutATask):
    """Asked for, and waiting for a worker."""

    type = "ai.task.created"


class TaskStarted(_AboutATask):
    """A worker took it."""

    type = "ai.task.started"


class _AboutAnEndedTask(_AboutATask):
    status = serializers.CharField()
    result = serializers.CharField(allow_null=True)
    error = serializers.CharField(allow_null=True)


class TaskCompleted(_AboutAnEndedTask):
    type = "ai.task.completed"


class TaskFailed(_AboutAnEndedTask):
    """It ended without its result: its run raised, its worker died, it was
    cancelled, or no worker could be given it."""

    type = "ai.task.failed"


class TaskDeleted(Event):
    """Its row is gone, purged long after it ended."""

    type = "ai.task.deleted"

    uuid = serializers.UUIDField()
