# Chat

The Chat module is for direct and group conversations, with messages
delivered live. It also has threads, voice messages and audio and video calls.
Conversations with an AI assistant take place here as well: see
[AI Assistants](../ai/README.md).

![Chat](../images/chat_1.png)

## Conversations

- **New conversation** (`Alt+N`): pick one person for a direct message, or
  several people and a name for a group. The *Groups* tab starts a
  conversation with one or more user groups instead. Its members then follow
  those groups, joining and leaving the conversation as people join and leave
  the groups.
- **The list** holds direct messages and groups together, most recent first,
  with unread badges and a filter box. Pinned conversations stay on top and
  can be dragged into any order.
- **Group admins**: the creator is the first admin. Only admins add and
  remove members, rename the group, change its description or picture, and
  make other members admins. When the last admin leaves, the oldest member
  takes over.
- **The conversation menu** (right-click in the list, or the button in the
  header on a phone) can rename, add members, copy a link, pin, leave and
  open the info panel.
- **The info panel** (`Alt+I`) shows the members, the description, some
  statistics (message counts, top contributors, reactions), the shared media
  and files, and the pinned messages.

A conversation that every person has left is deleted with its messages and
files.

## Messages

- **The message box shows formatting as you type**: bold, italic, code,
  strikethrough, lists and links, from the toolbar or the usual shortcuts.
  One click switches to plain Markdown, and the choice is remembered. Code
  blocks get syntax highlighting. `Shift+Enter` starts a new line.
- **Diagrams**: a code block whose language is `mermaid` is drawn as a
  diagram, in the colours of your theme: a flowchart, a sequence, a schedule,
  a pie chart and every other type [Mermaid](https://mermaid.js.org) knows.
  The button in its corner shows the source again. A block that is not a
  valid diagram stays a code block, with what is wrong under it. A message
  posted before diagrams were drawn keeps its code block until it is edited,
  or until an administrator re-renders the messages (see *Administration*).
- **Drafts** are kept per conversation in the browser.
- **@mentions** suggest members as you type and notify the person mentioned.
  In a group, `@everyone` notifies all members.
- **Reactions**: the hover bar offers the six emoji you used most over the
  last month, and the emoji picker has the rest.
- **Right-click a message** to Reply, Add reaction, Copy text or Pin it. On
  your own messages you can also Edit and Delete. `↑` in an empty box edits
  your last message. A deleted message is gone for good, with its images,
  files and voice notes.
- **Read receipts** show who read a message and when. A typing indicator and
  presence rings show who is around.
- **Link previews** show a card for the URLs in a message.
- **Preferences** (in the sidebar) cover a compact conversation list, a
  compact message view and the animation for new messages (Slide, Pop, Fade,
  Bounce or None).

## Threads

![Thread](../images/chat_2.png)

Replying to a message opens the discussion in a side panel instead of the
main conversation. The original message shows how many replies it has.
Only the people who took part in a thread see it as unread, so a long side
discussion does not mark the conversation unread for everyone else. The
preference *Show thread replies in the conversation* puts replies back in
the main flow, as quoted replies.

## Attachments and voice messages

- **Attach** files from your computer, or pick them from Files without
  uploading them again. Files picked this way are copied, so deleting the
  original later does not affect the message.
- Several photos or videos display as a mosaic. The viewer browses all of
  the conversation's media with previous and next. *Save to Files* copies an
  attachment into your files.
- **Voice messages**: the microphone button records up to 5 minutes, and the
  message plays inline with its own player.

## Search

- `Ctrl+F` searches the open conversation. You can filter by sender, by
  date (today, the last 7 or 30 days, or a custom range), and by messages
  with files or images.
- The global search (`Ctrl+K`) finds messages too, labelled with their
  conversation.

## Notifications

The bell in the conversation header sets your notification level for that
conversation: *All messages*, *Mentions only* or *Nothing*. A muted
conversation still shows its new messages when you open it. Notifications
also reach your phone as push notifications when the instance has Web Push
set up (see [Notifications](../notifications/README.md)).

## Calls

The phone button in the header of a direct message or a group opens its
audio and video call: see [Calls](../calls/README.md).

## Administration

### Background work

The Celery worker fetches link previews. Every day Celery beat runs
`chat.purge_orphan_attachments`, which deletes attachment files that no
message uses, and conversations that every person has left. Run it by hand
with `python manage.py purge_orphan_attachments` (`--dry-run` to preview).

`python manage.py rerender_messages` rebuilds the HTML of every stored
message, for example after a Markdown rendering change (`--dry-run` to count
them first). `--contains <text>` keeps to the messages holding a text: after
an upgrade that brings diagrams, `--contains '```mermaid'` draws the ones of
earlier messages without rewriting the rest.

Link previews are fetched by the server. Addresses on private or internal
networks are refused.

### API

All endpoints are under `/api/v1/chat/`. See the [Swagger UI](/api/schema/swagger-ui).
