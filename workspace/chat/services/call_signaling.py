"""Call events (lifecycle + WebRTC signaling), carried by the chat mailbox.

Every stream of the recipient reads them from its own cursor, so the voice
room gets a signal whatever other page of that user is open.
A signal wakes the stream clean (``dirty=False``): it changes nothing in the database.
A lifecycle event stays dirty, because the call's system message changes with it.
Nothing here is durable - the source of truth for call state is the DB.
"""

from workspace.core.events import emit

from ..events import CallDiagnosticSignalSent, CallSignalSent


def send_signal(session_id, to_user_id, sender, signal):
    """Deliver a WebRTC signal envelope to a single peer."""
    emit(
        CallSignalSent,
        {"call": session_id, "signal": signal},
        actor=sender,
        to=to_user_id,
    )


DIAGNOSTIC_LANES = ("to_caller", "to_callee")


def send_diagnostic_signal(user, lane, signal, run_id):
    """Echo a diagnostic WebRTC signal back to its own sender.

    Used by the call connection diagnostic: two local peer connections in the
    same browser exchange SDP/ICE through the server, so this delivers the
    signal to the originating user (not a remote peer). The ``lane`` tells the
    client which of its two local connections the echo is destined for.
    """
    emit(
        CallDiagnosticSignalSent,
        {"lane": lane, "signal": signal, "run_id": run_id},
        actor=user,
        to=user,
    )
