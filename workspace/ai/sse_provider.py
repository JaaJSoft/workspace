import time
from datetime import datetime, timedelta

from django.utils import timezone

from workspace.ai.events import (
    STREAM,
    ActiveTasksChanged,
    GenerationFinished,
    GenerationStarted,
    ToolCallFinished,
    ToolCallStarted,
)
from workspace.ai.models import AITask
from workspace.core.events import envelope
from workspace.core.sse_registry import MailboxSSEProvider, read_user_events

# How often a connection re-announces the generations still under way. The
# chat page drops its typing bubble when nothing has kept it alive for a few
# minutes (a cancelled generation ends without posting anything), so this has
# to be well under that failsafe, or a reply that takes long to compose loses
# its bubble while the model is still working.
GENERATING_HEARTBEAT_SECONDS = 60

_TOOL_CALLS = {ToolCallStarted.type, ToolCallFinished.type}


class AIStreamSSEProvider(MailboxSSEProvider):
    """A bot at work in the reader's conversations.

    The services emit the tools it runs and the start and end of each reply.
    The stream adds what nobody emits: the replies under way when a page
    arrives, their repetition while they last, and the end of one whose worker
    died without a word.
    """

    slug = STREAM

    def __init__(self, user, last_event_id):
        super().__init__(user, last_event_id)
        self._announced = set()
        self._last_check = time.monotonic()

    def _conversations_generating(self):
        """Ids of the user's conversations with a bot response under way.

        The chat AITask is owned by the bot, not by the human reading this
        stream, so ownership cannot be the filter here - membership is.
        """
        from workspace.ai.services.chat_generations import active_chat_tasks
        from workspace.chat.services.conversations import user_conversation_ids

        candidates = set()
        for data in active_chat_tasks().values_list("input_data", flat=True):
            conversation_id = (data or {}).get("conversation_id")
            if conversation_id:
                candidates.add(str(conversation_id))
        if not candidates:
            return set()

        mine = user_conversation_ids(self.user).filter(conversation_id__in=candidates)
        return {str(uuid) for uuid in mine}

    def _generations(self, running):
        """A start for each reply under way, an end for each one announced
        that no longer is."""
        ended = self._announced - running
        self._announced = running
        self._last_check = time.monotonic()
        return [
            *(self._generation(GenerationStarted, c) for c in sorted(running)),
            *(self._generation(GenerationFinished, c) for c in sorted(ended)),
        ]

    @staticmethod
    def _generation(event_cls, conversation):
        return (envelope(event_cls, {"conversation": conversation}), None)

    def _steps_so_far(self, running):
        """The tool steps already shown of the replies under way.

        A page load lands with no memory of what came before it: without
        these the bubble would stay bare until the next tool starts, a minute
        away on an image. Steps of a reply that has since finished are left
        out, so a reload never brings back a bubble for work that is done.
        """
        from workspace.ai.services.stream_steps import STEP_REPLAY_SECONDS

        since = timezone.now() - timedelta(seconds=STEP_REPLAY_SECONDS)
        entries, _cursor = read_user_events(self.slug, self.user.id, 0)
        return [
            (event, None)
            for _seq, event in entries
            if event["type"] in _TOOL_CALLS
            and event["data"].get("conversation") in running
            and datetime.fromisoformat(event["time"]) >= since
        ]

    def get_initial_events(self):
        running = self._conversations_generating()
        events = self._generations(running)
        if running and not self.resumed:
            events.extend(self._steps_so_far(running))
        return [*events, *super().get_initial_events()]

    def poll(self, cache_value):
        events = super().poll(cache_value)
        for event, _resume_point in events:
            conversation = event["data"].get("conversation")
            if event["type"] == GenerationStarted.type:
                self._announced = self._announced | {conversation}
            elif event["type"] == GenerationFinished.type:
                self._announced = self._announced - {conversation}

        if time.monotonic() - self._last_check >= GENERATING_HEARTBEAT_SECONDS:
            running = self._conversations_generating()
            # Once nothing runs and the page was told so, the heartbeat goes
            # quiet: nothing to repeat, nothing to end.
            if running or self._announced:
                events.extend(self._generations(running))
            else:
                self._last_check = time.monotonic()
        return events


class AISSEProvider(MailboxSSEProvider):
    """The reader's own AI tasks: those under way when the stream opens, then
    each one as it ends."""

    slug = "ai"

    def get_initial_events(self):
        tasks = AITask.objects.filter(
            owner=self.user,
            status__in=[AITask.Status.PENDING, AITask.Status.RUNNING],
        ).values("uuid", "task_type", "status")
        events = []
        if tasks:
            active = [{**task, "uuid": str(task["uuid"])} for task in tasks]
            events.append((envelope(ActiveTasksChanged, {"tasks": active}), None))
        return [*events, *super().get_initial_events()]
