"""What the people of a call send each other through the server. Nothing of it
is kept."""

from workspace.core.events import emit

from ..events import DiagnosticSignalSent, MessageSent, SignalSent


def send_signal(participant, recipient, signal):
    """Hand a WebRTC *signal* of *participant* over to *recipient*."""
    emit(
        SignalSent,
        {
            "participant": participant.uuid,
            "recipient": recipient.uuid,
            "signal": signal,
        },
        actor=participant.user,
        to=recipient.user_id,
    )


def say(participant, text):
    """Write *text* in the call's chat."""
    emit(MessageSent, participant, actor=participant.user, text=text)


def echo_diagnostic_signal(user, signal):
    """Send *user* back a signal of their connection diagnostic, whose two ends
    are in their own page: what goes through the server is what is tested."""
    emit(DiagnosticSignalSent, signal, actor=user, to=user)
