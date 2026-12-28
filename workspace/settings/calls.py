"""Calls: how many people, and what their browsers connect through."""

import os

from workspace.calls.services.webrtc import build_ice_servers

from . import env  # noqa: F401 - loads .env

# ICE servers (STUN/TURN) of the calls. See workspace.calls.services.webrtc for
# the env-var format.
CHAT_CALL_ICE_SERVERS = build_ice_servers()
CHAT_CALL_MAX_PARTICIPANTS = int(os.getenv("CHAT_CALL_MAX_PARTICIPANTS", "6"))
# Seconds without a heartbeat after which someone is no longer in a call.
CHAT_CALL_PRESENCE_TTL = int(os.getenv("CHAT_CALL_PRESENCE_TTL", "12"))
