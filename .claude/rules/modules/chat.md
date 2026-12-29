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
- `listed_conversation_ids`: the same without the temporary ones (`Conversation.is_temporary`, a question asked to a bot from the command palette). Whatever lists, searches or counts conversations uses it; an access check never does, since a temporary conversation is its person's to read and write in. What gives a reason to come back to one, such as a schedule, a goal or a pin, calls `keep_conversation` (`services/temporary.py`); the others are purged a week after their last message.
- `get_active_membership`: returns the active `ConversationMember` for a specific conversation, or `None`. Use this for per-view access checks.

## A message shown out of the chat page

What a message says is written once, in `chat/ui/partials/_message_content.html`: `message_group.html` puts it in the conversation, `answer.html` in the command palette (`GET /chat/<conversation>/messages/<message>`), with `embedded`. The two draw the same thing, so a change to how a message is drawn goes in that partial or in `<chat-message-group>`, never in one of its hosts. `embedded` takes away the bubble and gives the message the whole width of its host. Under it nothing reads the scope of the chat page (`chatPrefs`, `saveAttachmentToFiles`), and nothing opens over the message: its host is a small box that scrolls, and cuts it. The scripts both need are in `_message_scripts.html`.
