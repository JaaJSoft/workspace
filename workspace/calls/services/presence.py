"""Who still answers in a call, and what they send.

A page in a call says it is there every few seconds, and the cache forgets the
ones that stopped: a closed laptop takes its owner out of the call, although
nobody left.
"""

from django.conf import settings
from django.core.cache import cache

# What someone who just came in sends.
FIRST_MEDIA_STATE = {"audio": True, "video": False, "screen": False}


def _key(participant_uuid):
    return f"calls:presence:{participant_uuid}"


def beat(participant_uuid, media_state):
    """Keep a participant in their call. Returns whether *media_state* is news."""
    key = _key(participant_uuid)
    known = cache.get(key)
    cache.set(key, media_state, settings.CHAT_CALL_PRESENCE_TTL)
    return media_state != known


def media_states(participant_uuids):
    """What each participant who still answers sends, by uuid."""
    keys = {_key(uuid): uuid for uuid in participant_uuids}
    return {keys[key]: state for key, state in cache.get_many(keys).items()}
