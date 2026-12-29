---
paths:
  - "workspace/chat/**"
---

# Chat

## Chat - `workspace.chat.services.conversations`

```python
from workspace.chat.services.conversations import user_conversation_ids, get_active_membership

conv_ids = user_conversation_ids(user)  # returns queryset of conversation UUIDs

# Single-conversation access check - returns ConversationMember or None:
membership = get_active_membership(user, conversation_id)
```

- `user_conversation_ids`: returns conversation UUIDs where the user is an active member (`left_at__isnull=True`).
- `listed_conversation_ids`: the same without the temporary ones (`Conversation.is_temporary`, a question asked to a bot from the command palette). Whatever lists, searches or counts conversations uses it; an access check never does, since a temporary conversation is its person's to read and write in. What gives a reason to come back to one, such as a schedule or a goal, calls `keep_conversation` (`services/temporary.py`); the others are purged a week after their last message.
- `get_active_membership`: returns the active `ConversationMember` for a specific conversation, or `None`. Use this for per-view access checks.
