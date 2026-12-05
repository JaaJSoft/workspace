"""The events the ai module announces."""

from rest_framework import serializers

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
    type = "ai.generation.finished"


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


class ActiveTasksChanged(Event):
    """The reader's tasks still queued or running: listed by the stream when
    it opens, emitted by nobody."""

    type = "ai.active_tasks.changed"

    tasks = serializers.ListField(child=serializers.DictField())


class _AboutATask(Event):
    uuid = serializers.UUIDField(source="pk")
    task_type = serializers.CharField()
    status = serializers.CharField()
    result = serializers.CharField(allow_null=True)
    error = serializers.CharField(allow_null=True)

    @staticmethod
    def recipients(ai_task, context):
        from .models import AITask

        # A chat reply belongs to its bot, which reads no stream.
        if ai_task.task_type == AITask.TaskType.CHAT:
            return []
        return [ai_task.owner_id]


class TaskCompleted(_AboutATask):
    type = "ai.task.completed"


class TaskFailed(_AboutATask):
    type = "ai.task.failed"
