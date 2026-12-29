import time
from datetime import datetime, timedelta

from django.utils import timezone

from workspace.ai.events import (
    STREAM,
    ActiveTasksChanged,
    GenerationFinished,
    GenerationProgressed,
    GenerationStarted,
    ToolCallFinished,
    ToolCallStarted,
)
from workspace.ai.models import AITask
from workspace.core.events import envelope
from workspace.core.sse_registry import SSEProvider, read_user_events

# How often a connection re-announces the generations still under way. The
# chat page drops its typing bubble when nothing has kept it alive for a few
# minutes (a cancelled generation ends without posting anything), so this has
# to be well under that failsafe, or a reply that takes long to compose loses
# its bubble while the model is still working.
GENERATING_HEARTBEAT_SECONDS = 60

_TOOL_CALLS = {ToolCallStarted.type, ToolCallFinished.type}


class AIStreamSSEProvider(SSEProvider):
    """A bot at work in the reader's conversations.

    The services emit the tools it runs and the start and end of each reply.
    The stream adds what nobody emits: the replies under way when a page
    arrives, their repetition while they last, and the end of one whose worker
    died without a word.
    """

    slug = STREAM

    def __init__(self, user, resumed=False):
        super().__init__(user, resumed)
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
            *(
                self._generation(GenerationFinished, c, message=None)
                for c in sorted(ended)
            ),
        ]

    @staticmethod
    def _generation(event_cls, conversation, **data):
        return envelope(event_cls, {"conversation": conversation, **data})

    @staticmethod
    def _reply_starts(running):
        """When the reply under way in each of *running* started.

        A reply queued behind another starts once that one is done, which
        then says nothing of its end: the start of the reply under way is
        what tells its work from the one before.
        """
        from workspace.ai.services.chat_generations import active_chat_tasks

        starts = {}
        for data, started_at in active_chat_tasks().values_list(
            "input_data", "started_at"
        ):
            conversation = str((data or {}).get("conversation_id"))
            if conversation in running and started_at is not None:
                known = starts.get(conversation)
                starts[conversation] = min(known, started_at) if known else started_at
        return starts

    def _steps_so_far(self, running):
        """The tool steps already shown of the replies under way, and the
        latest round of each.

        A page load lands with no memory of what came before it: without
        these the bubble would stay bare until the next tool starts, a minute
        away on an image. Nothing from before the reply under way started is
        replayed, nor anything while the next reply waits in the queue, so a
        reload never shows work that is done. A round is kept
        however old, as long as the log has it: it is the status line, and a
        round of slow tools outlasts the steps' window.
        """
        from workspace.ai.services.stream_steps import STEP_REPLAY_SECONDS

        since = timezone.now() - timedelta(seconds=STEP_REPLAY_SECONDS)
        starts = self._reply_starts(running)
        entries, _position = read_user_events(self.slug, self.user.id)
        steps, rounds = [], {}
        for _position, event in entries:
            conversation = event["data"].get("conversation")
            if conversation not in running:
                continue
            # A conversation whose next reply waits in the queue has
            # nothing of its own to show yet.
            at = datetime.fromisoformat(event["time"])
            if conversation not in starts or at < starts[conversation]:
                continue
            if event["type"] == GenerationProgressed.type:
                rounds[conversation] = event
            elif event["type"] in _TOOL_CALLS and at >= since:
                steps.append(event)
        return [*rounds.values(), *steps]

    def get_initial_events(self):
        running = self._conversations_generating()
        events = self._generations(running)
        if running and not self.resumed:
            events.extend(self._steps_so_far(running))
        return events

    def relay(self, event, *, replayed=False):
        conversation = event["data"].get("conversation")
        if event["type"] == GenerationStarted.type:
            self._announced = self._announced | {conversation}
        elif event["type"] == GenerationFinished.type:
            self._announced = self._announced - {conversation}
        return True

    def poll(self, dirty):
        events = []
        if time.monotonic() - self._last_check >= GENERATING_HEARTBEAT_SECONDS:
            running = self._conversations_generating()
            # Once nothing runs and the page was told so, the heartbeat goes
            # quiet: nothing to repeat, nothing to end.
            if running or self._announced:
                events.extend(self._generations(running))
            else:
                self._last_check = time.monotonic()
        return events


class AISSEProvider(SSEProvider):
    """The reader's own AI tasks: those under way when the stream opens. What
    happens to each one afterwards is emitted as it happens."""

    slug = "ai"

    def get_initial_events(self):
        tasks = AITask.objects.filter(
            owner=self.user,
            status__in=[AITask.Status.PENDING, AITask.Status.RUNNING],
        ).values("uuid", "task_type", "status")
        events = []
        if tasks:
            active = [{**task, "uuid": str(task["uuid"])} for task in tasks]
            events.append(envelope(ActiveTasksChanged, {"tasks": active}))
        return events
