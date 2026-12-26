"""Chat module: messages and voice messages."""

# Hard ceiling for a recorded voice message, enforced both by the browser
# (auto-stop) and by the message endpoint.
CHAT_VOICE_MAX_SECONDS = 300

# Longest message body, in characters, the message endpoint accepts on a send
# or an edit; the composer counts down to it.
CHAT_MESSAGE_MAX_LENGTH = 20000
