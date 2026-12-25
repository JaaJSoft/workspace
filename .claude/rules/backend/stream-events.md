---
paths:
  - "workspace/*/{events,sse_provider}.py"
  - "workspace/*/services/{announcements,events}.py"
  - "workspace/core/{event_log,sse_hub,sse_registry}.py"
  - "workspace/core/views/sse.py"
  - "workspace/core/services/stream_access.py"
  - "workspace/**/static/**/sse.js"
  - "workspace/core/tests/{streams,test_event*,test_sse*,test_stream*}.py"
---

# Stream events

## Stream events

The app announces what happens as events: one class per type, one call to say it happened. `GET /api/v1/stream` hands them to every open page as server-sent events, and a page is only their first reader: nothing in an event is written for the frontend. One contract for all of them, so a page that learned one module can guess the next. `core/tests/test_sse_event_names.py` holds the mechanical half.

**Envelope**

```json
{"specversion": "1.0", "id": "0193...", "type": "chat.message.updated", "source": "/chat",
 "subject": "8a41...", "time": "2026-12-01T10:02:11.482Z",
 "actor": {"id": 4, "username": "alice", "first_name": "Alice", "last_name": "", "avatar_url": "..."},
 "data": {"uuid": "8a41...", "conversation": "7f3c...", "edited_at": "2026-12-01T10:02:11.482Z"}}
```

- The attribute names are those of CloudEvents. `id` is unique per event and the same for everyone told, `source` is the module (`/chat`), `time` is when it was made.
- `subject` is the resource the event speaks of, always `data.uuid`: an event about no single resource (a count, who is typing) has none.
- `actor` is who did it, as the `users` summary object, and `null` when the server did it by itself (a preview generated, a count recounted). `data` still names its users under their role (`pinned_by`, `sender`): `actor` adds to it, never replaces it.

**Types**

- `<module>.<resource>.<verb>`, lowercase, the verb in the past: `chat.message.created`, `files.lock.released`, `imports.job.progressed`. A compound word takes an underscore (`chat.call_participant.joined`), never a dash.
- The first segment is the module that owns the resource, not the slug of the stream that carries it: the `presence` stream carries `users.presence.changed`.
- One type per verb, never one type with an `action` field: `chat.reaction.added` and `chat.reaction.removed`.
- **A fact, emitted by the code that made it happen, whenever someone or something did it**: a message posted, someone typing (`chat.typing.started`), a reply a bot starts and ends (`ai.generation.started`, `ai.generation.finished`), a notification created. Never a state the stream works out by polling when a service could say it.
- A value nobody emits because it is recounted (an unread count), or that the clock alone changes (online turning away), is `<module>.<thing>.changed` and carries the value itself: a page replaces what it had, or merges a map keyed by identifier. The provider sends it, in the same envelope, with no actor.
- An event nobody listens to is fine: whoever emits one does not know its readers.
- **A resource is announced from its first event to its last.** A type that says something began comes with the one that says it ended (`trashed` and `restored`, `added` and `removed`, `started` and `finished`), and a resource that is created is announced when it is gone for good. Whatever code makes the change announces it: an import, a nightly purge and an admin action like a click on a page. A reader of the stream must be able to keep its own copy of a resource up to date without ever reading it back to find out what it was not told. A resource announced by halves describes the app wrongly: Files once announced a file back from the trash and never its going there. `test_sse_event_names.py` fails on a type whose counterpart no type of its resource declares (its `COUNTERPARTS` table: `created` and `deleted`, `acquired` and `released`, `started` and `finished`, `ended`, `completed` or `failed`); a type that ends by itself after its `lifetime` (someone typing) needs none.

**Data**

- The words of the API standard: the event's own resource is `uuid`, a relation is its bare name holding the identifier (`conversation`, `file`, `call`), a user is the `users` summary object under the name of their role (`user`, `sender`, `pinned_by`), an instant is UTC. Never a `type` key: the envelope has it.
- An event about something with no identifier of its own names what it belongs to: `files.lock.released` carries `file`, not `uuid`.
- Thin by default: identifiers, and the reader gets the rest through the API. An event carries no HTML and no translated text: it is built once for everyone told, in the instance's language. `chat.message.created` says which message, where and whose, and `chat.message.updated` that it was edited: a page reads the content again. What has no resource to read back carries its facts (`ai.tool_call.started`: the tool and its arguments), and the page draws them (`<chat-tool-call>`, the element the finished reply's timeline is made of).

**In the code**

- A module declares its events in `<module>/events.py`, one class per type extending `Event` (`core/events.py`), and registers them from its `AppConfig.ready()` with `event_registry.register_module(events)`. The class is a DRF serializer: its fields are `data`, read from the object handed to `emit()`, and `recipients(instance, context)` names who is told. `ActorField` is a user of `data` who is the actor.

  ```python
  class MessagePinned(_AboutAMessage):
      type = "chat.message.pinned"

      pinned_by = ActorField()

  emit(MessagePinned, message, actor=request.user)
  ```

- `emit(Type, instance, actor=..., **context)` is the only way to announce. It runs once the transaction commits, where it builds the data and reads the recipients, so a reader refreshing on the event finds the change. `to=` names the recipients for an event meant for someone in particular (a WebRTC signal). Never `push_event` or `notify_sse` from a module to tell a page something happened.
- Emit from the service that makes the change, so the API, an AI tool and a Celery task all announce it.
- A row that also goes by cascade, with what it was about, is announced from a `post_delete` receiver of its model, the one place every deletion crosses: `notifications/signals.py` says a notification is gone whether its recipient deleted it, the nightly prune took it or its conversation was deleted. The receiver reads what the event needs off the instance at once: its identifier is gone by the time the event is built. It announces nothing itself: it hands the row to a function of the module's services (`announce_deleted`), which does.
- **The actor is told like everyone else**, so their other pages and devices follow. A page must take the echo of its own action for what it is: the chat page counts nothing unread for a message of its own user and leaves it to the request that sent it. `skip_actor = True` is for the type whose echo would undo what the actor's page just did (`files.file.updated` would tell an editor to reload over what it is typing).
- **One fact has one emitter: the service that writes it.** A view, an AI tool or a task never announces next to the service it calls, which would say it twice, nor in its place, which would leave every other caller silent. It hands the write to the service, with who is doing it (`actor=`). A write a view still makes by itself (a `serializer.save()`, a row deleted in `perform_destroy`) moves into a service before it is announced. A service that calls another for part of its work leaves the announcing to it, or shares with it a helper that announces nothing (`_move_to_column` under `update_task` and `change_task_status`, `drop_file_link` under `unlink_file` and a task's deletion), so a request that changes a task in two ways says it once. Projects is the worked example: every write goes through `projects/services/`, each announcing through `services/announcements.py`. `core/tests/test_event_emitters.py` holds it for every module: it fails on an `emit()`, a `push_event()` or a `notify_sse()` anywhere but in a module's `services/`, a task and a receiver included.
- `ephemeral = True` is a signal nobody keeps (typing, WebRTC, a tool call in progress): it wakes the stream without having it recount anything, and is never for a reader other than a page.
- `lifetime = <seconds>` is for a signal that stops being true (someone typing, a WebRTC signal): a stream that reads it later than that, a phone waking up, is not told.
- `supersedes = "uuid"` names the field by which a newer event replaces the queued ones (a job's progress).
- An emitted event is queued once per recipient in their log (`core/event_log.py`): one log per user for every module, and a reader holds one position in it. A log keeps its events by their age, however many they are: 5 minutes (`RETENTION_SECONDS`), less for a type that sets a `lifetime`. A page away for longer than that re-syncs when its stream opens again. The count is only a fuse (`MAX_ENTRIES`, 20 000): a flood past it costs a log its oldest events early, so that one log cannot eat the memory of the Redis the sessions and the task queue live in. On Redis a log is a stream, and an event for any number of people costs two round trips (the entries, the wake-ups). Without Redis, in development and in the tests, a process keeps its logs in memory. `core/tests/test_event_log.py` holds both stores to one contract, and the `redis-live` job runs it on a real server: a new verb of the log is written for both and gets a case there.
- `stream` names the provider that carries the type when it is not the module's own (`presence`, `ai_stream`). A provider (`<module>/sse_provider.py`, an `SSEProvider`) registers the slug its module's events are queued under, and the stream sends them by itself (`UserStream` in `core/views/sse.py`). It adds only what nobody emits, built with `envelope(Type, data)`: a count on connect (`get_initial_events`) and when its stream is woken dirty (`poll`), the replies under way when a page arrives. `relay(event)` lets it see an event of its own on the way out, or hold it back.
- Server code reads an event by subscribing to its type, whole or by prefix: `@on_event("chat.message.created")`, `@on_event("files.*")` (`core/events.py`). The function is called as `handler(event)`, with the event as the stream sends it, in a Celery task of its own (`core.run_event_subscriber`, at the `priority=` the decorator names) once the transaction has committed. It does its work there, since it is already off the request: a subscriber that only queued another task would double what a busy day sends. It gets identifiers and reads the rest through the module's services, where a row gone since is nothing to do. It lives in the `services/` of the module that reacts, imported from that module's `AppConfig.ready()` for the side effect, and names the types it follows by their class (`@on_event(FileMoved.type)`). Best effort: a function that raises is logged and not run again, and a task that never got queued is lost, so what must happen with a change stays in the service that makes it. An ephemeral event reaches no subscriber, and one nobody is told (`to=[]`, no recipient) still reaches them. A type nothing declares fails the system check `core.E002` at start-up.
- Two options of `emit()` are about the subscribers alone and never part of the event. `priority=` is for an event of something nobody waits on (a bulk job): its subscribers run no sooner than that level, whatever their own. `delay=` holds them back that many seconds, for a change that repeats (an editor saving while someone types); each subscriber then checks that its event is still the latest news before it works.
- Files is the worked example. `record_event()` (`files/services/events.py`) writes the row of a file's history and announces what happens to the file itself (`files.file.created`, `.updated`, `.renamed`, `.moved`, `.trashed`, `.restored`); the upload pipeline, the search index and the photo library subscribe to some of them. Its end, `files.file.deleted`, is announced by `delete_for_good()` (`files/services/hard_delete.py`), which reads who reached the file before the rows that say it are gone, where `hard_delete_tree()` only takes back rows nobody was told of. An event about a folder speaks for all it holds, to who reaches the folder: access is per node, so someone who reaches a file inside it and not the folder is told of that file (`reached_apart()`), as is the owner of a shortcut that goes with its target. A folder that comes back only because something it holds was restored says so (`is_recursive: false`): the rest of what it held stays in the trash. A deletion cut short announces what it had already taken. `bulk=True` (an import) is announced like any other write and runs what follows at low priority, `settle=True` (an editor's save of a note) runs it once the content has stood still for a minute, and `overtaken(event)` is the check a subscriber of `files.file.updated` makes. A write of a file announces through `record_event`, never with an `emit()` of its own next to it. Who holds a file's lock is announced the same way, at each change of hands (`files.lock.acquired`, `files.lock.released`): the app's endpoint, WOPI and WebDAV all write the holder through `files/services/locks.py`, and keeping one's own lock is no news. A deadline is nothing a reader has to watch: a lock past its own is cleared and announced within the minute (`files.release_expired_locks`), the way anything the clock ends becomes a fact once a task says it.
- A page listens to the window event `sse:<type>`, whose `detail` is `data`. Alpine reads the dots of an event name as modifiers, so a template writes them as dashes and adds `.dot`: `@sse:chat-message-updated.dot.window="..."`. Never a second name for the same event.
- `sse:reconnect` is the one event `sse.js` makes itself: the stream opened again, and the page re-syncs what it may have missed.
- The stream is an endpoint of the API like any other (`StreamView`): a session or an API token opens it, and it is in the OpenAPI schema. `type=` narrows it to some types, named whole or by prefix (`chat.message.created`, `chat.*`), and a provider none of whose types is asked for is not started. `cursor=`, or the `Last-Event-ID` header, resumes after an event. A reader other than a page is sent nothing ephemeral. Every minute a stream asks again whether what opened it still holds (`core/services/stream_access.py`): the session or the token, and the account.
- A test runs the emission with `captureOnCommitCallbacks(execute=True)` and reads what a user was told with `read_user_events(slug, user_id)`. One about what a stream sends opens it with `OpenStream(user, slug)` (`core/tests/streams.py`): `open()`, `wake()` for a notification, `tick()` for a look without one. Every test starts on empty logs (`workspace/test_runner.py`).
