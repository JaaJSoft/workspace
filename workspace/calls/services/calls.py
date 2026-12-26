"""The call of a row of another module: made when it is first asked for, read
by whoever may be in it, gone with the row."""

from collections import defaultdict

from django.db import transaction

from workspace.core.events import emit

from ..events import CallEnded
from ..models import Call, Participant
from ..sources import call_source_registry
from . import presence


def call_of(user, source_type, source_uuid):
    """The call of a row and whether it was just made, the same one every
    time. ``(None, False)`` for a row *user* may not call from."""
    source = call_source_registry.get(source_type)
    if source is None or not source.rows(user).filter(pk=source_uuid).exists():
        return None, False
    return Call.objects.get_or_create(source_type=source_type, source_uuid=source_uuid)


def with_people(user, calls):
    """*calls* carrying what *user* is shown of them: ``people``, those who
    still answer in each, first come first, with their ``media_state``, and the
    ``source_name`` and ``source_url`` of what it belongs to."""
    calls = list(calls)
    participants = list(
        Participant.objects.filter(call__in=calls)
        .select_related("user")
        .order_by("joined_at", "uuid")
    )
    media_states = presence.media_states([one.uuid for one in participants])
    people = defaultdict(list)
    for participant in participants:
        if participant.uuid in media_states:
            participant.media_state = media_states[participant.uuid]
            people[participant.call_id].append(participant)

    rows = defaultdict(list)
    for call in calls:
        rows[call.source_type].append(call.source_uuid)
    names = {
        source_type: call_source_registry.get(source_type).names(uuids, user)
        for source_type, uuids in rows.items()
    }
    for call in calls:
        call.people = people[call.pk]
        call.source_name = names[call.source_type].get(call.source_uuid, "")
        call.source_url = call_source_registry.get(call.source_type).url(
            call.source_uuid
        )
    return calls


@transaction.atomic
def discard(source_type, source_uuid):
    """The row is about to be deleted: end its call, and delete it too."""
    call = (
        Call.objects.select_for_update()
        .filter(source_type=source_type, source_uuid=source_uuid)
        .first()
    )
    if call is None:
        return
    if call.live_since:
        # Read before the row goes: nobody may be in its call afterwards.
        audience = list(call_source_registry.get(source_type).audience(source_uuid))
        emit(CallEnded, call, to=audience, duration=call.seconds_live)
    # Not through the instance, which would lose the uuid the event reads.
    Call.objects.filter(pk=call.pk).delete()
