# Calls

Audio and video calls between the members of a conversation, with screen
sharing. A call takes place in a tab of its own, so it goes on while you use
the rest of the app.

## Calling

- **Start or join**: the phone button in the header of a direct message or a
  group opens its call. The other members see a *Call in progress* banner
  there and can join at any time. The call ends when the last person leaves.
  Calls are not available in conversations with a bot.
- **The tab** opens from the conversation, so pop-ups must be allowed.
  Closing it leaves the call.
- **One page at a time**: joining from another tab or another device takes
  you out of the first one.
- **The conversation keeps a line** saying when each call started, and then
  how long it lasted.

## In a call

- Mute yourself, turn your camera on or share your screen. Your camera and
  your screen take turns: showing one hides the other.
- Click someone to show them large, and once more to go back to everyone.
  Whoever shares their screen is shown large without asking.
- A green border shows who is speaking.
- **The chat of the call** is plain text, read by those who are in the call.
  Nothing of it is kept, and someone who comes in later does not see what was
  written before. Files, reactions and threads are in the conversation, still
  open in its own tab.
- A call that drops after a network change reconnects by itself.

Two settings are in the preferences of the chat:

- **Call sounds** plays a short tone when someone joins or leaves, and when
  you mute yourself.
- **Test call connection** checks your microphone, the network path and a
  full loopback through the server, without starting a call. The *Connection
  diagnostic* button of a call runs the same check.

## Administration

### Background work

Celery beat runs `calls.drop_silent` every minute. It takes out of their call
the people whose browser stopped answering, after a lost network or a closed
laptop, and ends the calls nobody is left in.

### Network

Call audio and video travel directly between the participants' browsers,
one connection per pair of participants. The server only relays the setup
messages. Out of the box the browsers find each other through Google's
public STUN server. Users behind strict NATs or firewalls need a TURN
server, and a TURN server also avoids contacting Google.

| Variable | Default | Meaning |
|---|---|---|
| `CHAT_CALL_ICE_SERVERS` | `stun:stun.l.google.com:19302` | Comma-separated STUN and TURN URLs. |
| `CHAT_CALL_TURN_USERNAME` | empty | Username added to every `turn:` and `turns:` URL. |
| `CHAT_CALL_TURN_CREDENTIAL` | empty | Credential added to every `turn:` and `turns:` URL. |
| `CHAT_CALL_MAX_PARTICIPANTS` | `6` | Most people in one call. Each participant sends their stream to every other one, so keep it low. |
| `CHAT_CALL_PRESENCE_TTL` | `12` | Seconds before a participant who stopped responding is dropped from the call. |

```bash
CHAT_CALL_ICE_SERVERS=stun:stun.l.google.com:19302,turn:turn.example.com:3478
CHAT_CALL_TURN_USERNAME=workspace
CHAT_CALL_TURN_CREDENTIAL=...
```

A TURN server without credentials makes browsers refuse the whole list, and
no call connects. The connection diagnostic says so.

### API

All endpoints are under `/api/v1/calls`. See the [Swagger UI](/api/schema/swagger-ui).
