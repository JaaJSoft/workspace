---
paths:
  - "workspace/calls/**"
  - "workspace/*/services/call_source*"
---

# Calls

## Calls - `workspace.calls.queries`

A call belongs to a row of another module, and `calls` imports none of them. The module that owns the row registers a `CallSource` (`calls/sources.py`) from its `AppConfig.ready()`, which says who may be in the call (`rows` from a user, `audience` from a row: the same rule read from both sides), the name and the page of the row, and what to do when the call starts and ends. `chat/services/call_source.py` is the worked example.

```python
from workspace.calls.queries import (
    acting_participants, own_participants, people_in, reachable_calls,
)

reachable_calls(user)      # the calls of the rows the sources let the user call from
acting_participants(user)  # the user in the calls they may still be in: heartbeat, signal, chat
own_participants(user)     # the user in every call: leaving takes no permission
people_in(call)            # its participants who may still be in it: who is signalled and written to
```

- Being in a call is a `Participant` row, for as long as the person stays. Whoever loses the conversation keeps their row until the next sweep: everything they do goes through `acting_participants`, and nothing reaches them through `people_in`.
- `participants.enter`, `leave` and `drop_silent` (`calls/services/participants.py`) are the only writers of `Participant` and of `Call.live_since`: they announce, and they tell the source. A module about to delete a row hands it to `calls.discard`, which ends its call.
- Whether someone still answers is in the cache (`calls/services/presence.py`), never in a column: a heartbeat every five seconds per person is no write for SQLite.
- What people send each other (WebRTC signals, the chat of the call) is an ephemeral event, never a row. What has to last goes in the conversation.
- The other modules open a call by its address, `/calls/<source type>/<uuid>`, in a tab named after the row: a page of the app that embedded one would end it at the first navigation.
