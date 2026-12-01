"""Call lifecycle, presence and cleanup for chat voice rooms.

Durable state (CallSession, CallParticipant, the system message) is in the DB.
Live presence is a cache heartbeat (auto-expiring) so a crashed/closed tab is
reaped without a clean "leave". Lifecycle mutations fan out events via
``call_signaling`` so the SSE poll delivers them in near real time.
"""

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone, translation
from django.utils.translation import gettext

from workspace.users.serializers import UserSummarySerializer

from .call_signaling import push_call_event

DEFAULT_MEDIA_STATE = {"audio": True}


def format_duration(seconds):
    """Human label for a call duration, in the active language.

    No em-dash; uses 'min' / 'h'.
    """
    if seconds < 60:
        # Translators: a call duration under a minute, "45s".
        return gettext("%(seconds)ss") % {"seconds": seconds}
    if seconds < 3600:
        # Translators: a call duration under an hour, "12 min".
        return gettext("%(minutes)s min") % {"minutes": seconds // 60}
    # Translators: a call duration of an hour or more, "1 h 05".
    return gettext("%(hours)s h %(minutes)s") % {
        "hours": seconds // 3600,
        "minutes": f"{(seconds % 3600) // 60:02d}",
    }


def call_duration_label(tool_data):
    """A call message's duration in the active language, or "" while it runs.

    Formatted from the stored seconds at read time: the label stored next to
    them was written once, in the source language, for every member.
    """
    seconds = tool_data.get("duration_seconds")
    if isinstance(seconds, int):
        return format_duration(seconds)
    return tool_data.get("duration_label") or ""


def presence_ttl():
    return int(getattr(settings, "CHAT_CALL_PRESENCE_TTL", 12))


def _presence_key(session_id):
    return f"chat:call_presence:{session_id}"


def touch_presence(session_id, user_id, media_state):
    """Refresh *user_id*'s heartbeat. Returns True if media_state changed."""
    key = _presence_key(session_id)
    data = cache.get(key) or {}
    prev = data.get(str(user_id))
    changed = prev != media_state
    data[str(user_id)] = media_state
    cache.set(key, data, presence_ttl())
    return changed


def get_presence(session_id):
    """Return `{user_id_str: media_state}` for users with a fresh heartbeat."""
    return cache.get(_presence_key(session_id)) or {}


def drop_presence(session_id, user_id):
    key = _presence_key(session_id)
    data = cache.get(key)
    if data and str(user_id) in data:
        del data[str(user_id)]
        cache.set(key, data, presence_ttl())


class CallFull(Exception):
    """Raised when a join would exceed CHAT_CALL_MAX_PARTICIPANTS."""


def max_participants():
    return int(getattr(settings, "CHAT_CALL_MAX_PARTICIPANTS", 6))


def get_active_call(conversation_id):
    from ..models import CallSession

    session = (
        CallSession.objects.filter(
            conversation_id=conversation_id, state=CallSession.State.ACTIVE
        )
        .select_related("system_message", "started_by")
        .first()
    )
    if session is None:
        return None
    # Self-heal on read: a call is only really "in progress" if at least one
    # participant still has a live heartbeat. Reconcile the durable ACTIVE row
    # against ephemeral presence so a phantom call (tab crash, lost network,
    # server or cache restart, or the Celery beat sweep not running) is ended on
    # the next read instead of advertising a dead call forever. The cheap stale
    # check avoids taking the cleanup write-lock on every healthy read.
    if _has_stale_participants(session) and cleanup_stale_participants(session):
        return None
    return session


def _has_stale_participants(session):
    """Whether any active participant lacks a fresh heartbeat (no DB lock)."""
    from ..models import CallParticipant

    fresh = set(get_presence(session.uuid).keys())
    active_ids = CallParticipant.objects.filter(
        session=session, left_at__isnull=True
    ).values_list("user_id", flat=True)
    return any(str(uid) not in fresh for uid in active_ids)


def list_active_participants(session):
    from ..models import CallParticipant

    return list(
        CallParticipant.objects.filter(session=session, left_at__isnull=True)
        .select_related("user")
        .order_by("joined_at")
    )


def _active_member_ids(conversation_id):
    from ..models import ConversationMember

    return list(
        ConversationMember.objects.filter(
            conversation_id=conversation_id, left_at__isnull=True
        ).values_list("user_id", flat=True)
    )


def user_summary(user):
    """*user* as a call event shows them."""
    return dict(UserSummarySerializer(user).data)


def _broadcast(
    conversation_id, event_type, data, exclude_user_id=None, member_ids=None
):
    """Fan a call event out to every active conversation member, then wake them.

    Sent once the call change commits: one rolled back is never announced.
    """
    if member_ids is None:
        member_ids = _active_member_ids(conversation_id)
    recipients = [uid for uid in member_ids if uid != exclude_user_id]

    def push():
        for uid in recipients:
            push_call_event(uid, event_type, data)

    transaction.on_commit(push, robust=True)


def system_call_label(tool_data):
    """What a call's system message says, in the active language."""
    if tool_data.get("state") == "ended":
        if duration := call_duration_label(tool_data):
            return gettext("Call ended - %(duration)s") % {"duration": duration}
        return gettext("Call ended")
    return gettext("Call started")


def _render_system_call_body(state, duration_seconds=None):
    """Plain-text fallback body. The visible bubble is rendered by the template
    from tool_data, and the sidebar preview by system_call_label, each in the
    reader's language; the body is stored once for every member, so it stays
    in the source language."""
    with translation.override(settings.LANGUAGE_CODE):
        return system_call_label({"state": state, "duration_seconds": duration_seconds})


def _active_session_for_update(conversation_id):
    """Locked read of the conversation's active call session (or None).

    Isolated as a single mockable seam: the first-join race tests simulate the
    loser's stale "no active call" read by patching this one function. (The
    retry re-reads because start_or_join_call re-invokes the whole atomic body,
    not because this lookup is a separate function.)
    """
    from ..models import CallSession

    return (
        CallSession.objects.select_for_update()
        .filter(conversation_id=conversation_id, state=CallSession.State.ACTIVE)
        .first()
    )


@transaction.atomic
def _start_or_join_once(user, conversation_id):
    from ..models import CallParticipant, CallSession, Conversation, Message
    from .posting import post_message

    session = _active_session_for_update(conversation_id)
    created_session = False
    if session is None:
        session = CallSession.objects.create(
            conversation_id=conversation_id, started_by=user
        )
        # The chat.call.started broadcast below is the message's live delivery;
        # a call moves no unread counter and rings no bell.
        msg = post_message(
            Conversation.objects.get(pk=conversation_id),
            user,
            _render_system_call_body("active"),
            deliver=False,
            kind=Message.Kind.SYSTEM,
            tool_data={
                "type": "call",
                "session_id": str(session.uuid),
                "media_kind": session.media_kind,
                "state": "active",
            },
        )
        session.system_message = msg
        session.save(update_fields=["system_message"])
        created_session = True

    # Capacity check counts currently-active participants (excluding a rejoin).
    active_qs = CallParticipant.objects.filter(session=session, left_at__isnull=True)
    if not active_qs.filter(user=user).exists():
        if active_qs.count() >= max_participants():
            raise CallFull()

    participant, _ = CallParticipant.objects.get_or_create(
        session=session, user=user, defaults={"left_at": None}
    )
    if participant.left_at is not None:
        participant.left_at = None
        participant.save(update_fields=["left_at"])

    touch_presence(session.uuid, user.id, DEFAULT_MEDIA_STATE)

    if created_session:
        _broadcast(
            conversation_id,
            "chat.call.started",
            {
                "uuid": str(session.uuid),
                "conversation": str(conversation_id),
                "started_by": user_summary(user),
                "media_kind": session.media_kind,
            },
        )
    else:
        _broadcast(
            conversation_id,
            "chat.call_participant.joined",
            {
                "call": str(session.uuid),
                "user": user_summary(user),
                "media_state": DEFAULT_MEDIA_STATE,
            },
        )

    return session, participant, created_session


def start_or_join_call(user, conversation_id):
    from ..models import CallSession

    # Only the first-join race is recoverable: a competing request committed the
    # active session between our "no active call" read and our INSERT, tripping
    # the one_active_call_per_conversation partial unique constraint. That race is
    # identifiable by an active session now existing (our atomic block rolled
    # back). Any other IntegrityError is a real failure and must propagate rather
    # than be masked by a blind retry.
    #
    # A single retry only closes the two-party race; retry a bounded number of
    # times so a rarer compound race (the winner ends its call and a third member
    # starts a fresh one in the gap, re-tripping the constraint) also recovers
    # instead of surfacing as a 500. The bound guarantees termination.
    max_attempts = 4
    for attempt in range(max_attempts):
        try:
            return _start_or_join_once(user, conversation_id)
        except IntegrityError:
            race_winner_exists = CallSession.objects.filter(
                conversation_id=conversation_id, state=CallSession.State.ACTIVE
            ).exists()
            if not race_winner_exists or attempt == max_attempts - 1:
                raise
    # Unreachable: the final iteration either returns or re-raises above. Kept as
    # a defensive guard so the function never falls through to an implicit None.
    raise RuntimeError("start_or_join_call exhausted retries without returning")


@transaction.atomic
def leave_call(user, conversation_id):
    from ..models import CallParticipant, CallSession

    session = (
        CallSession.objects.select_for_update()
        .filter(conversation_id=conversation_id, state=CallSession.State.ACTIVE)
        .first()
    )
    if session is None:
        return None

    CallParticipant.objects.filter(
        session=session, user=user, left_at__isnull=True
    ).update(left_at=timezone.now())
    drop_presence(session.uuid, user.id)

    if CallParticipant.objects.filter(session=session, left_at__isnull=True).exists():
        _broadcast(
            conversation_id,
            "chat.call_participant.left",
            {"call": str(session.uuid), "user": user_summary(user)},
        )
        return session

    return _end_call(session)


def _end_call(session):
    """Mark a session ended, finalize its system message, broadcast chat.call.ended."""
    from ..models import CallSession

    session.state = CallSession.State.ENDED
    session.ended_at = timezone.now()
    session.save(update_fields=["state", "ended_at"])

    duration = session.duration_seconds or 0
    with translation.override(settings.LANGUAGE_CODE):
        label = format_duration(duration)
    msg = session.system_message
    if msg is not None:
        data = dict(msg.tool_data or {})
        data["state"] = "ended"
        data["duration_seconds"] = duration
        data["duration_label"] = label
        msg.tool_data = data
        msg.body = _render_system_call_body("ended", duration)
        msg.edited_at = timezone.now()
        msg.save(update_fields=["tool_data", "body", "edited_at"])

    _broadcast(
        session.conversation_id,
        "chat.call.ended",
        {
            "uuid": str(session.uuid),
            "duration": duration,
            "duration_label": label,
        },
    )
    return session


@transaction.atomic
def cleanup_stale_participants(session):
    """Reap participants whose heartbeat expired; end the call if none remain."""
    from ..models import CallParticipant, CallSession

    # Lock the session row and re-read its state: concurrent sweeps (or a racing
    # leave_call) must not both run the end-call path on the same session, which
    # would fire chat.call.ended twice and finalize the system message twice.
    session = (
        CallSession.objects.select_for_update()
        .filter(pk=session.pk, state=CallSession.State.ACTIVE)
        .first()
    )
    if session is None:
        return False

    fresh = set(get_presence(session.uuid).keys())
    stale = CallParticipant.objects.filter(
        session=session, left_at__isnull=True
    ).exclude(user_id__in=[int(uid) for uid in fresh])
    left = [participant.user for participant in stale.select_related("user")]
    if left:
        stale.update(left_at=timezone.now())
        member_ids = _active_member_ids(session.conversation_id)
        for user in left:
            _broadcast(
                session.conversation_id,
                "chat.call_participant.left",
                {"call": str(session.uuid), "user": user_summary(user)},
                member_ids=member_ids,
            )

    if not CallParticipant.objects.filter(
        session=session, left_at__isnull=True
    ).exists():
        # State is guaranteed ACTIVE here (locked + filtered above).
        _end_call(session)
        return True
    return False


def end_stale_calls():
    """Celery-driven sweep: end every active call with no live participants."""
    from ..models import CallSession

    ended = 0
    for session in CallSession.objects.filter(state=CallSession.State.ACTIVE).only(
        "pk"
    ):
        if cleanup_stale_participants(session):
            ended += 1
    return ended


NO_CALL = {
    "is_active": False,
    "uuid": None,
    "started_by": None,
    "started_at": None,
    "media_kind": None,
    "participants": [],
}


def call_state(session):
    """What the API answers about *session*, or about a conversation with no
    call when it is None: the same keys either way."""
    if session is None:
        return dict(NO_CALL)
    presence = get_presence(session.uuid)
    return {
        "is_active": session.state == session.State.ACTIVE,
        "uuid": session.uuid,
        "started_by": session.started_by,
        "started_at": session.started_at,
        "media_kind": session.media_kind,
        "participants": [
            {
                "user": participant.user,
                "media_state": presence.get(
                    str(participant.user_id), dict(DEFAULT_MEDIA_STATE)
                ),
            }
            for participant in list_active_participants(session)
        ],
    }
