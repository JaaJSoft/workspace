---
paths:
  - "workspace/*/{views,serializers,filters,urls}.py"
  - "workspace/*/views/**"
---

# REST API

## API

All API endpoints must be prefixed with `/api/` and have no trailing slashes.

**The REST API is a product of its own, not the frontend's private backend.** Users drive their workspace headless (scripts, API tokens, other tools), so every main feature the UI offers is reachable under `/api/v1/...`, including the ones a page serves through a server-rendered view or an alpine-ajax partial.

- An endpoint with no in-app caller is not dead code. A dead-code audit never proposes removing one on that ground.
- An endpoint that is badly designed (it duplicates another, takes an awkward shape, names things the UI no longer does) gets redesigned, not dropped: the capability stays reachable through the API after the change.
- A new feature ships its API alongside its UI, under the same access helpers and action registries (see *Authorization rules* in `backend/access-control.md`).

### API standard - the shape every endpoint takes

One contract for the whole API, so a client that learned one module can guess the next. Every module follows it, and a new or modified endpoint does from its first commit.

**Paths**

- The first segment after `/api/v1` is the module (`/mail/...`, `/calendar/polls`, `/files/tags`). At the root: `/events`, `/calendars`, `/groups`, and what spans modules (`/search`, `/commands`, `/settings`, `/activity`, `/modules`, `/stream`, `/auth`).
- Kebab-case plural nouns. No verb for what an HTTP method already says: never `delete`, `remove`, `clear`, `list` or `search` in a path.
- The resource a path addresses is `{uuid}`, a parent before it is `{<resource>_uuid}`. An integer id keeps `{user_id}`, a public link is `{token}`.
- One parent at most. A resource with its own UUID is addressed without its ancestors: list and create under the parent (`/projects/{project_uuid}/tasks`), read, update and delete at `/projects/tasks/{uuid}`. A link identified by the pair keeps both (`/chat/conversations/{conversation_uuid}/members/{user_id}`).
- A collection is the caller's own without saying so (`/notifications`, `/auth/tokens`). `/users/me` is the profile and its attributes only (`/users/me/groups`); someone else's rows are a `?user=` filter.

**Methods and answers**

| Need | Shape | Answer |
|---|---|---|
| List | `GET` on the collection | 200, a bare array |
| Read | `GET /{uuid}` | 200, the object |
| Create | `POST` on the collection | 201, the full object, as `GET` returns it |
| Update | `PATCH` (partial) on every updatable resource. `PUT` (full replacement) is added next to it where a route has a use for one, never instead of it | 200, the full object |
| Delete | `DELETE`; a simple parameter goes in the query (`?move_to=<uuid>`) | 204 |
| State that is one field | `PATCH` that field | 200, the full object |
| Action with side effects (send, sync, complete a sprint) | `POST /{uuid}/<verb>`, or `POST /<collection>/<verb>` when it acts on the collection as a whole (`/notifications/mark-all-read`) | 204, or 200 with the resource when it changed |
| Yes/no link between the caller and a resource (pin, favorite, watch, reaction) | `PUT` sets it, `DELETE` removes it, both idempotent - never a toggle | 204 |
| Batch | `POST /<resources>/batch` with `{"action", "uuids", "data"}`, all or nothing | 200 with the bare array of changed resources, 204 for a delete. One unknown or unreachable uuid: 400 naming it, nothing applied. A batch whose rows change on a remote server (messages of a mailbox) cannot be undone: it still refuses the whole request on one unknown uuid, then answers the rows that changed, leaving out those the server refused. A batch that reviews rows one by one (faces to confirm or reject) skips the ones that cannot take the change, since telling which is the point: it answers 200 with an object, `{"changed": [...], "skipped": [{"uuid", "reason"}]}` and what else it has to say (an `undo_token`), and still refuses the whole request on one unknown uuid |
| Batch on a whole listing | The same `POST`, with `"query": {...}` in place of `"uuids"`, never both: the listing as its page names it (its view, its filters, its sort, the rows left out in `exclude`). The server reads the rows the query lists when the request is served, however many, through the listing service the page reads | 204, the rows being the ones the query lists. One row that refuses the action: 400 or 403, nothing applied. A query naming a parent out of reach is refused like one naming a parent that does not exist |
| Reorder | `POST /<collection>/reorder` with `{"uuids": [...]}`, the full ordered list | 204 |
| Which actions are available | `POST /<resources>/available-actions` with `{"uuids": [...]}` | 200, an object keyed by uuid |
| Which actions a batch may take | `POST /<resources>/batch/available-actions` with `{"uuids": [...]}` or `{"query": {...}}` | 200, `{"count", "actions": [...]}`: how many rows the selection holds and the bulk actions every one of them takes. A toggle carries in `state` whether every row already has its mark |
| Long job (import, copy, archive) | `POST` creates a tracking resource, read with `GET` | 202 with `{"uuid", "status", "progress", "error"}`; `status` is `pending`, `running`, `completed`, `failed` or `cancelled`; `progress` is a number from 0 to 1 the server computes, `null` while it cannot tell (before the job starts, while it lists what there is to do). What a module counts on top goes in fields of its own (`stats`). A bare "wake the sync" answers 202 with no body |

Never `{"ok": true}` or `{"status": "done"}`: an answer is a resource, an array of them, or nothing.

An action that checks something outside the app (testing an import connection, a mail account) succeeds when the check ran, whatever it found: 200 with the resource, the failure in one of its fields (`last_error`). An error status is for a request that could not be served. Creating or changing a connection the remote refuses is one: nothing was saved, so it answers 400 with the remote's message in `detail`.

**Lists**

- A collection answers a bare array, and nothing rides along: what used to sit next to the rows gets its own endpoint (`/activity/sources`). A computed view that is not a collection (counts, stats, a graph) answers an object with a declared schema and is never paginated.
- `limit` (default 50, maximum 1000) and `offset`. The `X-Has-More: true|false` header says whether a next page exists, and an empty array is always the end. `count=true` adds `X-Total-Count`; no `COUNT` runs otherwise.
- A collection small by nature declares itself unpaginated and returns everything: a project's statuses and labels, calendars, mail accounts, tags.
- A list whose rows arrive while it is paged still pages by `offset`, and its client drops the rows it already holds (the notifications store). Never a row's uuid as a cursor: the row is looked up again on the next page, and by then it may be deleted or may have moved up the list - a notification merged by a new message does. Notifications shipped that cursor once and came back from it; `core/tests/e2e/test_notifications_store.py` holds the cases.

**Query parameters**

| Need | Parameter |
|---|---|
| Text search | `q` on the list, combined with its other filters. A dedicated path only where there is no list to filter (global `/search`, an autocomplete) |
| Relation | The bare name, the value is the identifier: `account=`, `calendar=`, `assignee=`. Never `_id`, `_ids` or `_uuid`. A filter on a user also takes the reserved word `me`: `assignee=me`, `owner=me` |
| Relation, by what a person calls it | A second parameter, `<relation>_<key>`, next to the one by identifier: nobody should have to look a uuid up to filter. The key is the one readable key of the resource, the same wherever it appears: `_name` (a tag, a status, a label, a folder, a calendar, an album), `_username` (a user), `_key` (a project), `_email` (a mail account). `status_name=in progress`, `assignee_username=alice`, `folder_name=INBOX`. The whole value must match, ignoring case and accents; a fragment of text is what `q` is for. A value naming nothing the caller can see matches no row: an empty list, never a 400 |
| Several values | Singular name, repeated (`tag=a&tag=b`) or comma-separated (`tag=a,b`), both accepted. Values of one filter are OR, distinct filters are AND |
| No value | The reserved word `none`: `assignee=none`, `parent=none` |
| Boolean | Three states: absent is no filter, `true`, `false`. Named after the JSON field without `is_`, same polarity (`read=false`, never `unread=true`); `has_x` for "holds at least one"; `include_x` to add rows left out by default. Never `show_` |
| Date range | `<field>_after` and `<field>_before`, inclusive. A calendar window keeps `start` and `end` |
| Kind of thing | `type`. Another word only for a second axis on the same resource (`node_type` next to `type` on a file) |
| Sort | `ordering=<field>` or `-<field>`, one field. The server appends a stable tie-break |
| Space | `scope`, only for "whose rows": `mine`, `shared`, `all`, a group. `filter` is never a parameter name |

An invalid value answers 400 naming the parameter: a bad integer, UUID, date, enum, boolean or ordering field, a `limit` past the maximum. An unknown parameter is ignored.

**JSON**

- The identifier is `uuid`; `id` is the integer of a user or a group.
- A relation is a small object on read (identifier plus what displaying it takes: name, color, avatar) and its identifier on write, under the same field name. The vault is the one exception: a vault, a folder and a tag read as a bare uuid, because their names are ciphertext - the server has nothing to display - and the value goes as it is into the payload the browser signs.
- A resource always carries the same keys: `null`, `[]` or `""` for an empty one, never a missing key.
- A write names a field the way the read returns it. Booleans are `is_x` or `has_x`. One saying what the caller may do to the resource is `can_x` (`can_clear`, `can_manage`): it changes from one reader to the next, where `is_x` describes the resource itself.
- An instant is UTC with `Z`. A calendar day (a due date, an all-day event) is a date alone.
- An enum value is a lowercase snake_case singular string, the same on read, on write and as a filter. Never an integer or a translated label.
- A link to another endpoint is a path without host in a field ending in `_url`. A bare `url` is the resource's page in the web app.

**Errors**

- `{"detail": "..."}` for the request as a whole, `{"<field>": ["..."]}` for validation: what DRF produces. Every error has a body, and `detail` is translated to the caller's language - a script relies on the status code.
- 400: malformed or invalid. 404: absent or not visible to the caller. 403: visible, action refused. 409: valid, refused by the current state (a sprint already active, the last admin leaving). A value another row already holds is a validation error on its field, a 400 - except an identifier the client minted (the uuid of a vault record, bound into its keys before the request exists), which answers 409: it is what a request sent again after a lost answer gets, and a script tells it apart by the status. 410: the row existed and is gone for good, so the same request will never pass (a public link past its expiry, an undo asked for after its window closed). 423 and 412 stay with file locks and conditional writes. 429: the same costly work was asked for a moment ago (a second sorting of a mailbox within five minutes). 502: a server this one had to reach for the request failed or refused (the mail server would not rename the folder): nothing in the request is wrong, and the same request may pass later. 503: the server lacks what the request needs and nothing in the request can change that (no AI provider configured, no face grouping, no map). Never 422.
- An identifier the API cannot resolve, unknown or out of the caller's reach, is refused in one readable sentence, the same for both: `UNREACHABLE` on a relation (`common/serializers.py`, bound on every primary key relation when `common` loads, so a `SummaryField` and a foreign key `ModelSerializer` builds both say it), `UNREACHABLE_ROW` naming each row of a batch (`unknown_rows`). A view or a `validate_*` that resolves an identifier itself raises `unreachable(field)` from the same module. Never build a refusal from DRF's `does_not_exist` text, which prints the raw uuid.

**Binary content**

- A resource's path answers JSON. Its bytes are at `/content` (inline), `/download` (attachment) and `/thumbnail?size=`. An image that is the resource itself (an avatar) is served at its path.
- An upload is `multipart/form-data` with the bytes in a field named `file`; large files go through `/files/uploads`. Replacing the content of an existing resource is a `PUT` of the raw bytes on `/content`. Never base64 inside JSON.

**In the code**

- **Written once, in `common`.** What the standard says of every endpoint is code of `workspace/common/`, never of a module. A module declares only what is its own: its visible queryset, its fields, its actions.

  | Piece | Where | What it carries |
  |---|---|---|
  | `ListPagination` | `common/pagination.py` | `limit`, `offset`, `count`, the two headers. The default of every generic view; a list small by nature sets `pagination_class = None` |
  | `BooleanFilter`, `MultiValueFilter`, `TextSearchFilter` | `common/filters.py` | Three states, several values with `none` and `me`, `q`. A date range is django-filter's own `DateFromToRangeFilter` over a `DateTimeField`; its bounds are instants, so a `DateField` takes two `DateFilter` (`due_after`, `due_before`) |
  | `KeyFilter` | `common/filters.py` | A relation by its readable key (`status_name`), matched whole through the `fiexact` lookup of `common/folding.py` |
  | `OrderingFilter` | `common/filters.py` | `ordering` on one declared field, empty values last, a tie-break that makes the order total |
  | `ApiModelSerializer`, `InstantField` | `common/serializers.py` | Instants in UTC with `Z`. Every model serializer of the API extends the first |
  | `SummaryField` | `common/serializers.py` | A relation: small object on read, identifier on write. `narrow=` says which rows the caller may name, and a writable field cannot be declared without it |
  | `UuidListSerializer` | `common/serializers.py` | `{"uuids": [...]}`, each named once, a thousand at most |
  | `UuidsOrQuerySerializer` | `common/serializers.py` | The rows named one by one in `uuids` or by the `query` that lists them, one of the two. A subclass declares `query` with the serializer of its module's listing; `named_one_way` is the check for a body whose rows go under another name (`items`) |
  | `ValuesField`, `CallerOrIdField` | `common/serializers.py` | The query string of a view whose list is no queryset: several values repeated or separated by commas, a user named by id or by `me` |
  | `AvatarUploadSerializer` | `common/serializers.py` | A picture to set as an avatar: `file` and the square of it to keep, each refusal under its own field |
  | `BatchView`, `ReorderView`, `AvailableActionsView`, `LinkView` | `common/views.py` | The repeated patterns. Each refuses a row out of reach, runs in one transaction and answers as the table above says. `BatchView.atomic = False` is for the batch that goes through a remote server, `BatchView.batch_answer` names the serializer of the batch that skips rows, `BatchView.batch_query` the serializer of the listing a batch may name in place of `uuids` (`get_queried_rows` reads its rows) |
  | `Conflict`, `Gone`, `BadGateway`, `Unavailable` | `common/exceptions.py` | The 409, the 410, the 502 and the 503 DRF has no class for |
  | `UserSummarySerializer`, `GroupSummarySerializer` | `users/serializers.py` | The one small object a user, and a group, is shown as |

  When a piece is missing, the first module that needs it writes it in `common`, not at home. `projects/views/tasks.py`, `projects/filters.py` and the `TaskSerializer` are the worked example of every piece above.
- **A resource is DRF generic views** (`ListCreateAPIView`, `RetrieveUpdateDestroyAPIView`) or a ViewSet, so the lookup, the 404 with a body, the 201 with the full object, pagination and filtering are DRF's. `APIView` is for what is not a resource (an action, a computed view), and still declares its serializers. A generic view names its model with `queryset = Model.objects.none()`, which is all the schema reads, and narrows it in `get_queryset()` through the module's access helper: no `swagger_fake_view` guard. `notifications/views.py` is the worked example. A view of a resource addressed without its parent finds the parent from the row (`ProjectRowMixin` in `projects/views/context.py`), and answers a row of a parent out of reach like one that does not exist.
- **One serializer per resource.** The shared relation field renders the small object on read and takes the identifier on write, so a second write serializer exists only when the write shape really differs (a password, fields that cannot be read back). A user is always the one summary serializer of `users` (`id`, `username`, `first_name`, `last_name`, `avatar_url`), never a module's own.
- **Every answer has a `Serializer` class**, in the module's `serializers.py`, a count or a stats object included: no hand-built dict, no inline declaration, no free-form object. The service returns objects or dicts, the serializer is the contract, and the OpenAPI schema generates without a warning. The one answer a serializer cannot describe is an object keyed by identifier (the presence of each user asked about, the actions available per uuid): its keys are data, not fields. Its schema is declared by hand, as a named constant next to the module's serializers (`PRESENCE_MAP_SCHEMA` in `users/serializers.py`) with `additionalProperties` saying what each value is, and the view hands it to `extend_schema(responses=...)`. A keyed answer that is one of the repeated patterns is declared once, by its shared view (`AvailableActionsView`), never again by a module. Each value is still built by a serializer when it is an object.
- **The serializer validates, the service acts.** A serializer checks the shape and that each identifier it is handed is one the caller can reach (rule 1 of *Authorization rules*, `backend/access-control.md`); the view hands the validated data to the service. No business logic in `create()` or `update()`: the same service serves the API, an AI tool and a Celery task.
- **Every list filter is a `FilterSet`**, in the module's `filters.py`, wired with `filterset_class`. A view never reads `request.query_params` for a filter; a page view sharing the same filters reuses the `FilterSet` (`projects.filters.filter_tasks`). What only the API takes - `ordering`, a filter whose name a page already reads for something else - goes in a subclass the pages do not use. A view whose list is no queryset (a feed merged from every module, a search across them) has nothing for a `FilterSet` to narrow: it declares a query serializer in the module's `serializers.py`, hands it to `extend_schema(parameters=[...])` and reads the query string through it whole (`Serializer(data=request.query_params)`), so the names, the several values and the 400s stay the standard's. `core/views/activity.py` is the worked example.

`core/tests/test_api_standard.py` holds the mechanical half: path and parameter names, nesting, a schema that generates without a complaint, no query parameter read by hand, no error without a body, no paginator but `ListPagination`. It fails on anything that departs from one of them: there is no list of exceptions to add an endpoint to.
