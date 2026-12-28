"""Coming into a call, staying in it, leaving it."""

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from workspace.core.events import emit

from ..events import (
    CallEnded,
    CallStarted,
    ParticipantJoined,
    ParticipantLeft,
    ParticipantUpdated,
)
from ..models import Call, Participant
from ..sources import call_source_registry
from . import presence


class CallFull(Exception):
    """One more would exceed ``CHAT_CALL_MAX_PARTICIPANTS``."""


def enter(call, user):
    """*user* comes in. Someone is in a call once: coming in from a second
    page takes them out of the first."""
    participant = Participant(call=call, user=user)
    presence.beat(participant.uuid, presence.FIRST_MEDIA_STATE)
    silent = _silent(call)
    with transaction.atomic():
        call = Call.objects.select_for_update().get(pk=call.pk)
        _remove(call.participants.filter(pk__in=silent))
        _remove(call.participants.filter(user=user), actor=user)
        if call.participants.count() >= settings.CHAT_CALL_MAX_PARTICIPANTS:
            raise CallFull
        if call.live_since is None:
            call.live_since = timezone.now()
            call.save(update_fields=["live_since"])
            call_source_registry.get(call.source_type).started(call, user)
            emit(CallStarted, call, actor=user)
        participant.save(force_insert=True)
        emit(
            ParticipantJoined,
            participant,
            actor=user,
            media_state=presence.FIRST_MEDIA_STATE,
        )
    return participant


def report(participant, media_state):
    """*participant* is still there, sending *media_state*."""
    if presence.beat(participant.uuid, media_state):
        emit(
            ParticipantUpdated,
            participant,
            actor=participant.user,
            media_state=media_state,
        )


def leave(participant):
    _take_out(participant.call_id, [participant.pk], actor=participant.user)


def drop_silent():
    """Take whoever stopped answering out of their call, and end the calls
    nobody is left in."""
    for call in Call.objects.filter(live_since__isnull=False):
        silent = _silent(call)
        if silent or not call.participants.exists():
            _take_out(call.pk, silent)


def _silent(call):
    """Uuids of the participants who stopped answering."""
    inside = set(call.participants.values_list("uuid", flat=True))
    return inside - presence.media_states(inside).keys()


def _remove(participants, actor=None):
    gone = list(participants.select_related("user"))
    participants.delete()
    for participant in gone:
        emit(ParticipantLeft, participant, actor=actor)


@transaction.atomic
def _take_out(call_uuid, participant_uuids, actor=None):
    call = Call.objects.select_for_update().filter(pk=call_uuid).first()
    if call is None:
        return
    _remove(call.participants.filter(pk__in=participant_uuids), actor)
    if call.live_since and not call.participants.exists():
        seconds = call.seconds_live
        call_source_registry.get(call.source_type).ended(call, seconds)
        emit(CallEnded, call, duration=seconds)
        call.live_since = None
        call.save(update_fields=["live_since"])
