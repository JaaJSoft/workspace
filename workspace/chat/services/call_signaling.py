"""Call events (lifecycle + WebRTC signaling), carried by the chat mailbox.

Every stream of the recipient reads them from its own cursor, so the voice
room gets a signal whatever other page of that user is open.
A signal wakes the stream clean (``dirty=False``): it changes nothing in the database.
A lifecycle event stays dirty, because the call's system message changes with it.
Nothing here is durable - the source of truth for call state is the DB.
"""

from workspace.core.sse_registry import push_user_event
from workspace.users.serializers import UserSummarySerializer

from .notifications import SSE_SLUG


def push_call_event(user_id, event_type, data, *, dirty=True):
    """Queue a call event for *user_id* and wake their streams."""
    push_user_event(SSE_SLUG, user_id, event_type, data, dirty=dirty)


def send_signal(session_id, to_user_id, sender, signal):
    """Deliver a WebRTC signal envelope to a single peer."""
    push_call_event(
        to_user_id,
        "chat.call_signal.sent",
        {
            "call": str(session_id),
            "sender": dict(UserSummarySerializer(sender).data),
            "signal": signal,
        },
        dirty=False,
    )


DIAGNOSTIC_LANES = ("to_caller", "to_callee")


def send_diagnostic_signal(user_id, lane, signal, run_id):
    """Echo a diagnostic WebRTC signal back to its own sender.

    Used by the call connection diagnostic: two local peer connections in the
    same browser exchange SDP/ICE through the server, so this delivers the
    signal to the originating user (not a remote peer). The ``lane`` tells the
    client which of its two local connections the echo is destined for.
    """
    push_call_event(
        user_id,
        "chat.call_diagnostic_signal.sent",
        {"lane": lane, "signal": signal, "run_id": run_id},
        dirty=False,
    )
