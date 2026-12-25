---
paths:
  - "workspace/*/{queries,serializers,sse_provider}.py"
  - "workspace/*/views.py"
  - "workspace/*/views/**"
  - "workspace/*/ui/views.py"
  - "workspace/*/ai_tools.py"
  - "workspace/ai/tools.py"
  - "workspace/*/tasks.py"
  - "workspace/*/tasks/**"
  - "workspace/*/actions/**"
  - "workspace/files/webdav/**"
---

# Access control

## Access Control Querysets

Never duplicate access/permission querysets. Always use the centralized helpers, which `modules/<module>.md` explains one by one. Each module exposes its access control logic through its `services/` package or a `queries.py` module. This ensures permission logic is defined once per module and stays consistent across views, API endpoints, and background tasks.

**Rules:**
- Never write raw ORM filters to check access rights (e.g. `File.objects.filter(owner=user)`) - always call the corresponding helper.
- When adding a new view or API endpoint, import and use the existing helper rather than reimplementing the logic.
- If a module doesn't have a helper yet, create one in its `services/` package or `queries.py` and use it everywhere.

## Authorization rules - where the helpers are not enough

The access helpers answer "can this user see this row". An audit of every module found a dozen holes where the helper existed but was not asked at the right place, or was asked the wrong question. Each rule below is one of those holes. Before adding or reviewing an endpoint, a viewset action, a WebDAV handler, an AI tool or a Celery task that acts for a user, run the `reviewing-access-control` skill (`.claude/skills/reviewing-access-control/`).

1. **Every identifier from the request goes through an access helper - on create too.** A UUID in a body field, a query param, a serializer `PrimaryKeyRelatedField` or a tool argument names a row the caller may not reach. A `ModelSerializer` FK defaults to `Model.objects.all()`, so `parent`, `group`, `calendar`, `project` are accepted as-is unless something checks them. Validation written for the update path (`validate_move_target` on a move) does not run on create: `POST /api/v1/files` dropped files into another user's private folder that way, and `GET /api/v1/events?calendar_ids=` listed every event of any calendar whose UUID leaked. Narrow the queryset, or check in `validate()` through the module helper - for a collection filter, intersect with the visible set rather than trusting the list.
2. **Being in the room is not being allowed to act.** Membership (`get_active_membership`, a project role, a group) answers "may read", not "may change someone else's thing". Rewriting another member's agent goal, clearing every member's messages, or adding a bot the caller cannot use were all open to any member. Decide per action who may do it (creator, admin, owner) and put that decision in a service helper (`can_manage_bot_task`, `can_clear_conversation`), never inline in the view.
3. **Ownership is not access when the row lives in a shared space.** `owner_id == user.id` is not MANAGE on a group node once the owner has left the group: a former member kept downloading, sharing and linking what others added below their folder. Any shortcut on the owner must still apply the space's membership rule (`get_permissions_bulk`, `owned_files_qs`), and leaving the space must revoke what the user handed out there (links, shares).
4. **The action registry is a write-path gate, not a menu filter.** `ActionRegistry.is_available()` (files, projects, vault) is the source of truth for every path that performs the action - REST, WebDAV, AI tools, bulk endpoints - not only for the context menu that hides it. Group root folders could be moved and trashed through `PATCH`/`DELETE` and WebDAV because only the UI asked `CutAction`/`DeleteAction`; a quarantined file came out unblocked through copy. Enforce the rule in the service (`tree.move` refuses a group root) so that every entry point inherits it.
5. **Deferred work re-checks access when it runs.** A scheduled message, an agent goal, a queued bot reply runs minutes or months after it was authorized, with the creator's identity and their mail, files and calendar. Check at run time that the user is still active, still a member, still allowed to use the bot (`ai/services/bot_access.py run_refusal`), and stop the job instead of running it when they are not.
6. **Never serialize someone else's credential.** A token that proves who you are (`voter_token` of a poll guest, a share password, a push subscription key) is the caller's to know about their own row only. Poll payloads listed every guest's token, which let anyone with the link impersonate them. Mark the caller's rows with a flag (`is_mine`), keep the credential in an HttpOnly cookie, and never accept it from a query string.

7. **A row the caller cannot see answers exactly like a row that does not exist.** Same status code, same body, same side effect - on a single-row endpoint and inside a batch alike. Otherwise the answer is an oracle: anyone holding a UUID learns whether it is a file of a folder they left, or an item of an album they cannot see. Photos shipped three of them. Reordering an album answered 204 for a hidden item and 400 for an unknown one. Removing items answered 403 to a contributor, or removed the item for a manager, where an unknown UUID got `{"removed": 0}`. Unhiding listed in `still_hidden` the files of a group folder the caller had left. So narrow the request to the visible set **before** deciding anything (`visible_item_ids`, `hideable_among`, the module helper), then treat what fell out as unknown. That means ignoring it where unknown UUIDs are ignored, and refusing the batch with the same 400 and the same message where they are refused. Use a 404 for a single row, or the same 400 a nonexistent UUID gets (`FileSerializer` raises `unreachable("parent")` for a parent the caller cannot write into). Never a 403 that only an existing row can earn. The regression test sends the hidden UUID and a fresh `uuid4()` and asserts the two responses are equal, `(status_code, content)` against `(status_code, content)` (`photos/tests/test_album_api.py::InvisibleItemsAnswerLikeAbsentOnesTests`). It does not assert that the hidden one is refused.
