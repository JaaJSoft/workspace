"""Who may be in which call: what the source of each one says."""

from django.db.models import Q

from .models import Call, Participant
from .sources import call_source_registry


def reachable_calls(user):
    """The calls *user* may be in."""
    condition = Q(pk__in=[])
    for source in call_source_registry.all():
        condition |= Q(source_type=source.slug, source_uuid__in=source.rows(user))
    return Call.objects.filter(condition)


def own_participants(user):
    """*user* in every call they are in, one they may no longer be in too:
    nobody needs to be allowed to leave."""
    return Participant.objects.filter(user=user)


def acting_participants(user):
    """*user* in the calls they may still be in: being put out of a
    conversation ends what they do in its call."""
    return own_participants(user).filter(call__in=reachable_calls(user))


def people_in(call):
    """The participants of *call* who may still be in it."""
    source = call_source_registry.get(call.source_type)
    return call.participants.filter(user__in=source.audience(call.source_uuid))
