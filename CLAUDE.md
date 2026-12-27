# Claude Code Instructions

This file is read with every request, so it only holds what every change needs and the gist of each rule. The rules themselves, with their examples and exceptions, are in `.claude/rules/`, one file per topic, named below from that folder.

**Before writing code, open the topic files of what you are about to change**, unless they are already in your context:

| You are about to change | Open first |
|---|---|
| An endpoint, a serializer, a filter | `backend/api.md`, `backend/access-control.md`, `modules/<module>.md` |
| A service, a query | `backend/row-writes.md`, `modules/<module>.md`, and `backend/file-queries.md` when it reads files or photos |
| A model, a migration | `backend/migrations.md` |
| A task, an AI tool, anything that holds a date | `backend/dates.md` |
| What the app announces to its open pages | `backend/stream-events.md` |
| A preference of the user | `backend/user-settings.md` |
| A blob, an upload, an attachment | `backend/stored-files.md` |
| A template, a component, a script | `frontend/alpine.md`, `frontend/javascript.md`, `frontend/ui-kit.md`, `frontend/translations.md` |
| A menu or a button that acts on a file | `frontend/file-actions.md` |
| What reads a text in a known format, or a regular expression | `backend/regular-expressions.md` |
| Tests | `project/tests.md`, `project/js-tests.md` |

- **A topic file also comes in by itself** when a file its `paths:` name is opened, edited or created on its own: with the Read, Edit and Write tools, or a plain `cat`, `head`, `sed -n` or `grep` of that one file. It does not through a pipe, a search over a folder, a script or `git show`, nor for a worktree outside the project folder.
- **A new rule** is a line here, under its topic, and the rest in the topic's file, named here. The `paths:` of that file give places, never one file, which a rename would lose: a module, a layer (`views/**`), a word (`*avatar*`), or all of `workspace/**/*.py` when the rule holds wherever Python is written. `core.tests.test_guidelines` fails on a pattern that names a single file or matches nothing, and on a topic file this one does not name.

## Commands

```bash
# Setup
uv sync                                        # install dependencies
uv run python manage.py migrate                # apply migrations
uv run python manage.py runserver 127.0.0.1:$port --noreload   # NEVER :8000 in agent sessions - pick a free port, see .claude/skills/running-the-app

# Tests (per module - matches CI matrix)
uv run python manage.py test workspace.<module>             # e.g. workspace.files
uv run python manage.py test workspace.<module> --parallel  # one process per core
uv run coverage run manage.py test workspace.<module>       # with coverage

# Face bench - detection and grouping on real photo libraries, before and
# after any change to workspace/photos/services/face_* or detection/
# (downloads ~370 MB once; see docs/photos/face-bench.md)
uv run python scripts/face_bench.py --json before.json
uv run python scripts/face_bench.py --compare before.json

# Embedding bench - search, near-duplicate and similar-photo quality and cost
# of every photo embedding model, on Open Images photos, before and after any
# change to workspace/photos/services/embedding/ (see docs/photos/embedding-bench.md)
uv run python scripts/embedding_bench.py --json before.json
uv run python scripts/embedding_bench.py --compare before.json

# Agent evals - a bot through fixed scenarios on a real model, before and
# after any change to the chat system prompt, a tool's description,
# workspace/ai/services/bot_runs.py or llm.py, or a bump of pydantic-ai-slim
# (needs AI_API_KEY and spends tokens; see docs/ai/agent-evals.md)
uv run python scripts/agent_evals.py --runs 3 --json before.json
uv run python scripts/agent_evals.py --runs 3 --compare before.json

# Translations - extract a module's strings into its locale/fr/*.po, then
# compile (needs GNU gettext; commit the .po and .mo together;
# see docs/guides/translations.md)
uv run python manage.py translations <module>
uv run python manage.py translations <module> --compile-only

# Release - once CHANGELOG.md has its `## <version>` entry: sets the version in
# pyproject.toml, LICENSE and README.md, commits `chore(release): v<version>`
# and tags it (pushes nothing)
uv run python scripts/release.py <version>

# Async stack
uv run celery -A workspace worker -l info
uv run celery -A workspace beat -l info

# Vendored frontend assets - Alpine bundle, Lucide icons, Milkdown editor
# bundle + theme CSS, chat composer editor, Monaco editor + workers + CSS, emoji picker + data,
# force-graph, Mermaid diagram renderer, foliate-js e-book renderer, FullCalendar and Cropper builds,
# vault crypto bundles, password strength estimator, Tailwind stylesheet
# (rebuild after bumping any dependency in scripts/frontend/package.json;
# templates load the built artifacts, never a CDN - core.tests.test_asset_origins
# fails on any CDN host in a template)
cd scripts/frontend && npm run build
cd scripts/frontend && npm run build:css      # Tailwind only, after template/JS class changes
# Vault crypto only - the main bundle has a 75 KB gzipped budget enforced by
# workspace/vault/tests/js/vault_bundle.test.js
cd scripts/frontend && npm run build:vault && npm run build:vault-onboarding
```

## Module Map

Each Django app under `workspace/` follows the same shape (`models.py`, `views.py` or `views/`, `services/`, `tests/`, `ui/`, `urls.py`):

| Module | Purpose |
|---|---|
| `ai` | LLM tools, AI assistants, prompt routing |
| `calendar` | Events, recurrence, external calendar sync |
| `chat` | Conversations, messages, typing indicators, link previews |
| `common` | Toolbox: Python helpers, DRF plumbing, blob storage, full-text search and vector index abstractions, UI kit. Names no other app - see *core vs common* below |
| `core` | The app itself: plugin registries (modules, search, activity, SSE), unified search and activity endpoints, health and `/metrics`, changelog, onboarding, admin dashboard, DB maintenance, project-level tests |
| `dashboard` | User home page widgets |
| `files` | File/folder model, permissions, WebDAV, thumbnails, sharing |
| `imports` | Import data from other clouds (WebDAV/Nextcloud, later OAuth drives) |
| `mail` | IMAP/SMTP, OAuth2 providers, labels, autodiscover |
| `notes` | Markdown notes built on the files module |
| `notifications` | Web push, in-app notifications |
| `people` | Address book: persons and contact lists per user or group, linked workspace accounts, section registry for other modules |
| `photos` | Photo and video library built on the files module: capture-date timeline, EXIF and ffprobe metadata read off-request |
| `projects` | Projects and kanban boards: tasks, statuses, members, comments, task references |
| `users` | User model, settings, profile, activity feed |
| `vault` | End-to-end encrypted password vault (preview) |

### `core` vs `common`

`common` is a **leaf**, `core` is the **root**. One rule, the same on the Python side and the frontend side.

- **`common` is the toolbox**: code that would work unchanged in another Django project. Helpers, DRF mixins/pagination/filters, the full-text search and vector index abstractions, the UI kit (partials, custom elements, JS helpers, CSS, vendored bundles), test helpers. It has no `urls.py`, no models, no Celery tasks, no setting keys, and it **never names another app**: no `from workspace.<app>`, no `{% url 'app:...' %}`, no `{% include 'app/...' %}`, no hard-coded `/api/v1/...` or `/<app>/...` path. What a widget needs from a module is a parameter - `comments.html` takes `list_url`, `iconPicker()` takes `apiEndpoint`.
- **`core` is the app itself**: whatever is neither a business module nor a generic tool. The registries modules plug into (`module_registry`, `activity_registry`, `sse_registry`), the pages and endpoints that span modules (unified search, activity feed, health, `/metrics`, changelog, onboarding), deployment plumbing (DB maintenance, PostgreSQL migration, admin dashboard) and the project-level tests (CI matrix, settings layout, media root). `core` is the composition root: it may import from any module. Nothing generic belongs there - a helper that does not need to know about the app is `common`.
- **Shared but module-specific stays in the module that owns the concept.** Two modules needing the same file picker, avatar widget or WebRTC config is not a reason to put it in `common` or `core`: it goes in `files`, `users`, `chat`, and the other module imports or includes it - `notes` already builds on `files` that way.

Decide with three questions, in order. Does it name a module (import, URL name, endpoint, template path)? Then it belongs to that module - or to `core` when it names several, because then it *is* the app (the navbar, the service worker). Is it about running this app - a page, an endpoint, a registry, a task, a management command? Then `core`. Otherwise `common`.

`core/tests/test_core_common_layout.py` enforces the leaf half mechanically: it fails on any `workspace.<app>` import, `{% url %}` namespace, app template path or hard-coded endpoint under `common`. The shell lives in `core` (`base.html`, the navbar, the notification drawer, the service worker, the global stores), module widgets live in their module (`files/ui/partials/file_picker.html`, `users/ui/js/user_avatar.js`, `calendar/ui/js/event_card.js`) and `base.html` composes them - that is what `core` is for.

## Infrastructure

- **Cache & sessions:** Redis (`django-redis`). Sessions are NOT in the DB in production - don't count `SELECT django_session` as a prod cost.
- **Async tasks:** Celery + Redis broker. Background work (mail sync, thumbnails, push) runs via tasks; never block a request on it. Every task declares `@shared_task(priority=...)` from the four-level scale in `workspace/common/task_priority.py` - interactive (someone is watching a spinner), normal (follow-up of an action or a due time), low (periodic sync, long bulk jobs), background (housekeeping, catch-up backlogs). A task sent without one gets 0 and jumps ahead of every chat reply; `core/tests/test_task_priorities.py` fails on it. A call site whose use case differs from the task's main one (a manual "sync now") overrides with `apply_async(..., priority=...)`.
- **Database:** SQLite (WAL mode) is the default in every environment, production included: the Docker Compose and Kubernetes deployments run on it, and a self-hosted instance may never leave it. PostgreSQL is the option for larger, multi-worker instances (`core/management/commands/migrate_to_postgres.py`, `docs/guides/sqlite-to-postgres.md`). Code must work on both, and SQLite's limits (one writer at a time, 32766 bound parameters per query) are production constraints, not test-only ones. The image runs the interpreter of a development machine, `uv`'s standalone Python, for the SQLite it carries: a distribution's Python runs on the distribution's, which stays at the version its release shipped with. SQLite before 3.47 is not supported: at some row estimates its planner leaves the `ORDER BY` out and sorts a whole listing to show a page of it (`common.W003`, `workspace/common/db/checks.py`). The CI jobs still run on their runner's SQLite, an older one, so a query plan that goes wrong only there is the runner's doing. Every `transaction.atomic()` takes SQLite's write lock at `BEGIN` and holds it until it ends, so a request that finds nothing to write opens none (look up first, open the transaction only to create), and cache, Celery and network calls stay out of a transaction (`transaction.on_commit`). Under gevent the backend hands greenlets their turn at the lock and waits for another process's without blocking (`common/db/pooled_sqlite/write_turns.py`), so a slip costs every other writer that long rather than freezing the worker. A thread checkpoints the WAL there (`checkpoints.py`), because on an SD card the copy takes up to seconds; a request's commit only does it when the WAL grows ten times past the usual threshold, or on SQLite before 3.51.

## Workflow

### Git

- Committing on your own initiative (without being asked) is fine, as long as the current branch is not `master`/`main`.
- **Forbidden: commit to `master`/`main`.** These branches are protected - no direct commits ever, even if explicitly requested. If we're on `master`/`main` and a commit is warranted, create a feature branch first (`type/short-subject`, e.g. `feat/theme-picker`) and commit there. **Committing to any other branch has no restrictions.**
- Git worktrees are allowed - use one when isolating work from the current workspace is useful. Otherwise work directly on the current branch (creating a feature branch when the current branch is `master`/`main`, per the rule above).
- **Stay on the current branch and PR for the whole conversation.** Once a branch has an open PR, every follow-up in the same chat is an iteration on that PR: commit to the same branch, push, and update the existing PR body. Never open a second PR, switch branches, or start a new feature branch on your own initiative - only when the user explicitly asks for a separate PR. A follow-up that looks like "a different topic" is still the user's call, not yours.
- Never mention "Claude", "Claude Code", "CLAUDE.md", or any AI/assistant attribution in commit messages, commit titles, PR titles, or PR descriptions. The user wants commits and PRs to read as if a human wrote them. This includes the trailing "🤖 Generated with [Claude Code]" footer and the "Co-Authored-By: Claude" trailer - omit both. References to project rules should cite the rule itself ("per the no-logic-change refactor contract"), not the file ("per CLAUDE.md").
- All commit messages **and** PR titles must follow the Conventional Commits format `type(scope): subject` (e.g. `feat(theme): split theme picker into light and dark slots`, `fix(chat): prevent duplicate retry`). Allowed types: `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`, `style`, `build`, `ci`, `revert`. Subject is lowercase, imperative mood, no trailing period. This applies to PR titles too - don't pass a free-form title to `gh pr create`, prefix it.

### Issues

Issues use GitHub's native **issue type** field, not a label. Conventional Commits stay on commits and PR titles - an issue title never carries a `type(scope):` prefix, because the type field and the `module:*` labels already encode both halves of it.

- **Type** (mandatory, one of three): `Bug` for something that behaves differently from what it should, `Feature` for a capability that doesn't exist yet, `Task` for everything else - refactor, perf, chore, docs, test, build, ci. Set it with `gh issue edit <n> --type Bug`; the templates in `.github/ISSUE_TEMPLATE/` set it automatically for issues opened from the web UI.
- **Title**: `Module: Description`, e.g. `Files: Support S3-compatible object storage`, `Mail: The Sent copy of a message drops its Bcc recipients`. The prefix is the module name capitalized (`AI` for `ai`, `Build` for tooling that isn't a Django app); the description is a sentence, capitalized, no trailing period.
- **One module in the title - the main one.** An issue spanning `projects` and `calendar` reads `Projects: ...`; the fact that it also touches the calendar lives in a `module:calendar` label. The labels are the source of truth for the full scope, the title prefix is a navigation aid. Never widen the prefix into `Projects, Calendar: ...`.
- **Labels**: one `module:*` per module actually touched. Never re-introduce `type:*` labels - they were deleted precisely because they duplicated the type field and drifted from it.
- Opening an issue from the CLI bypasses the template's prompts, so the type, the `Module:` title prefix and the `module:*` label all have to be passed by hand - none of them is inferred: `gh issue create --type Feature --title "Files: Support S3-compatible object storage" --label module:files --body "..."`. `gh issue create --template Feature` (the template's display name, not its filename) only seeds the body, so it still needs `--type`, `--title` and `--label`.

### PR Descriptions

PR descriptions must follow the structure of `.github/PULL_REQUEST_TEMPLATE.md` (Summary / Changes / Screenshots / Testing / Notes). GitHub only pre-fills that template when no body is provided, and `gh pr create --body` bypasses it - so when writing a body, reproduce the structure manually. Rules:

- Write for a human reviewer and for whoever reads the PR in a year. Explain intent and impact; never paraphrase the diff line by line - the diff is right below.
- `Summary` is mandatory: 2-5 sentences, outcome first, approach only if non-obvious.
- Every other section is optional - **delete** sections that don't apply, never leave empty headings or "N/A". Small PRs often need only `Summary` and `Testing`.
- `Changes` lists only what a reviewer needs to navigate the diff. Omit mechanical fallout (renames, import updates, generated files, "updated tests accordingly") and process narration ("verified X still works", "explored Y before choosing Z").
- `Testing` is factual: suites run with results, what new regression tests pin down, manual checks performed. No checklists, no ✅ theater.
- `Notes` only when there is real content: breaking changes, known limitations, deliberate follow-ups, review focus areas.
- The PR is the project's public face: no internal tooling details, no self-congratulation, and (per the attribution rule above) nothing that reads as machine-generated.

#### Screenshots are mandatory for any UI change

Any PR that touches what a user sees (templates, Tailwind/daisyUI classes, Alpine components, JS that changes rendering, new pages or dialogs) **must** carry screenshots of the real result in its `Screenshots` section, looked at one by one before they are attached: 1280x900, plus a mobile width when the layout is responsive, before/after when it fixes something visual, both themes when it involves colours. They go on the shared branch `pr-assets`, under `pr-<n>/`, never in the feature branch. The `attaching-screenshots` skill has the recipe. A pure backend PR drops the section.

### Opening and Following a PR

**When to open one:**

- **An issue handed over, even as a bare link or number, is a request to fix it**, all the way to a pull request whose body closes it (`Closes #<n>`). Only a message that asks something else about the issue (an opinion, a plan, a triage) stops short of it.
- **Without an issue, it is a judgement call**: open one when the context makes it the logical end of the work (a finished fix or feature, ready to be reviewed), not for a question, a trial, or work the user is still shaping. When none is opened, say where the change stands.

**Every pull request opened or pushed to is then followed, without the user asking.** The watch and the scheduled relaunch below are their standing request:

1. Watch it as soon as it is pushed: `watch_pull_request` where the session has it. A wake-up is there to be acted on: fix what CI or a review found, push, answer the thread.
2. **CodeRabbit is often rate limited**: its summary comment, or its reply to a command, then says "Review limit reached" or "included review limit is currently reached", and in how many minutes the next review is available. Its check still completes, as neutral, so green checks do not mean it reviewed. Look for that message at each wake-up, and before saying the PR is ready.
3. **The limit is one review an hour for the whole repository**, and a push to any PR takes it too: relaunches sent together are all refused but one. The pending ones are therefore a queue, one an hour, and whoever follows a limited PR finds it a free slot before scheduling anything:
   - Read the limit message of **every open PR**, not only this one. The next review is available at the latest time they give, each counted from when CodeRabbit wrote it: the end of its check on the head commit, or the last edit of its comment when it answers a relaunch. With no time given, one hour.
   - Read the relaunches already pending (`list_scheduled_tasks`, titled `Relaunch CodeRabbit on #<n>`, whichever thread they belong to).
   - Schedule this PR's under that same title (`schedule_task`, type `once`, in this thread), at the later of two minutes after the next review is available and one hour after the last pending relaunch. Behind three PRs that is several hours away, and that is fine.
   - Read the list again: when another agent took the same hour meanwhile, the PR with the higher number moves behind.

   A PR never has two relaunches pending.
4. When the relaunch runs, read the PR again first. **Merged or closed: post nothing and stop.** Head commit already reviewed, or a review in progress: nothing to post either. The limit messages of the open PRs now give a time still to come, because another PR took the review: post nothing and find a new slot, as in step 3. Otherwise comment `@coderabbitai review`, that text alone, once: a refusal means a new slot, never a second comment right away.
5. Once the PR is merged or closed, delete the relaunch still pending.

### Backward Compatibility

By default, do not preserve backward compatibility. In doubt, ask the user.

Rationale: APIs, data formats, query parameters, and behavior are not semver'd internally - API clients are promised no stable contract. Shipping a breaking change (renamed field, redesigned endpoint, modified response shape, stricter validation) is the right call if it simplifies the code or model: update all call sites and remove the old path - no legacy aliases, shims, deprecated parameters, or dual code paths kept around "just in case". This never covers dropping a capability from the REST API: it stays reachable after the change (see *API* below). Only preserve compatibility when:

- The change would require a migration strategy (data export/re-import, user-facing schema changes).
- A production system or external integration actively depends on the old interface.
- You're explicitly unsure whether a caller exists - ask the user before breaking it.

When in doubt between "the old way is dead code" and "someone might use this," ask rather than guessing.

### Dependency licenses - `project/dependency-licenses.md`

Check the licence of every runtime dependency (Python, npm, vendored asset, native library inside a wheel, model weights) **before adding it** and when a bump crosses a major version, on what ships and not on the package's metadata. MIT, BSD, Apache-2.0, ISC and the like are allowed. LGPL and MPL-2.0 are allowed installed unmodified and replaceable, never vendored or merged into a bundle. GPL, AGPL, SSPL, non-commercial, no licence and unknown are forbidden: stop and ask. A dev dependency is exempt. `scripts/check_licenses.py` applies the table.

### Refactoring & Optimization

Before any refactor or optimization, verify that at least one test covers the code being touched. If no test exists, **write the test first** (it must pass against the current code), then start the refactor. The test acts as a safety net to guarantee the behavior is preserved.

### Bug Fixes

Every bug fix must ship with a regression test. Write the test alongside the fix and **verify it fails against the buggy code** (e.g. by stashing the fix, running the test, then re-applying), so you have evidence the test actually pins the bug down rather than accidentally passing for unrelated reasons. Without this proof the test is decorative: a future regression of the same bug would slip through CI. The test belongs in the same module's `tests/` package as the code being fixed.

**Exception - purely visual/CSS fixes don't get a unit test.** This rule targets *behavioral* bugs (backend logic, parsing, permissions, data handling). For a fix that only changes presentation (Tailwind/daisyUI classes, template markup, spacing, alignment, responsive layout) with no change in behavior, **do not** add a test that asserts CSS class strings are present in rendered HTML (`assertIn('h-auto', html)`). Such tests are worthless: they re-encode the template's class list at the same level of abstraction, they pass even when the layout is visually broken (a class string being present proves nothing about how it renders), and they break on any equally-correct restyle. Validate visual fixes by eye (or a real browser/Playwright rendering test that checks computed geometry if a genuine safety net is warranted) - never by class-presence assertions. Recompiling the CSS bundle after class changes is still required.

### Code Comments

Comment only when it helps someone understand the code when re-reading it cold in 6 months - never to explain the change to the PR reviewer. "Now uses X", "moved from Y", "replaces the old Z", justifications of why the change is correct: that context belongs in the commit message and PR description, and becomes noise the moment the PR merges. Always prefer making the code self-explanatory through variable and function names over adding a comment; a comment that paraphrases what the code already says is noise to delete. The comments worth writing state what the code cannot: an invariant, a non-obvious constraint, a gotcha, why the seemingly simpler approach doesn't work.

### Changelog - `project/changelog.md`

`CHANGELOG.md` is written when a release is prepared, **for end users**: what they will notice, in plain language. Never the API, a refactor, a library's name or how a fix was made. The `preparing-changelog` skill is the workflow.

## Testing

### Structure

Every module must have its tests inside a `tests/` package (directory with `__init__.py`), **not** a single `tests.py` file. Test files must follow the `test_*.py` naming convention (never `tests_*.py`).

```
workspace/<module>/tests/
├── __init__.py
├── test_models.py
├── test_views.py
└── ...
```

### Python tests - `project/tests.md`

- `TEST_RUNNER` sends the media root to a temporary directory: no test needs a `MEDIA_ROOT` override. One that walks the media tree takes `IsolatedMediaRootMixin` (`workspace/common/tests/media.py`).
- A test reads and writes blobs through `default_storage`, so it holds on a bucket too. One that can only hold on a disk says so with `@local_storage_only`, one about the tree layout with `@tree_layout_only`.

### JS unit tests - `project/js-tests.md`

`node --test "workspace/*/tests/js/**/*.test.js"`, on Node >= 22 and without any npm dependency. The scripts are classic scripts: load them through `workspace/common/tests/js/loader.js`. Arrays and objects cross two realms: normalize what comes out (`Array.from(...)`) before a `deepStrictEqual`, and build inside the vm the data a bundled library is given.

### CI - `project/ci.md`

A new Django module joins the `test` matrix of `.github/workflows/tests.yml`, and the `e2e` one with its first `tests/e2e/` case. A module's `min_coverage` is never lowered. Tests run next to others: a browser test waits for what it expects (`expect(...)`, `wait_for_function`), never for a fixed time.

## Backend Conventions

### Settings - `backend/settings.md`

A project setting goes in the module of `workspace/settings/` that owns its topic, never in `__init__.py`, and is assigned in that one only. Environment variables are read through `env_bool` / `env_list` (`workspace/settings/env.py`).

### API - `backend/api.md`

- Every endpoint is prefixed with `/api/` and has no trailing slash.
- **The REST API is a product of its own, not the frontend's private backend**: every main feature of the interface is reachable through it, and a new feature ships its API alongside its UI. An endpoint with no in-app caller is not dead code, and a redesign never drops a capability.
- **One standard for all of it**, from an endpoint's first commit: paths, methods and answers, lists, query parameters, JSON, errors, binary content. In short: kebab-case plural nouns and no verb a method already says; a bare array for a list, the full object for a create or an update, 204 for a delete, never `{"ok": true}`; a relation under its bare name (`account`, never `account_id`), a boolean as `is_x`, `has_x` or `can_x`; 400 for an invalid value, 404 for a row out of reach, always with a body.
- It is built from the shared pieces of `workspace/common/` (`ListPagination`, `SummaryField`, `BatchView`, `LinkView`, the filters...), never rewritten in a module. Every answer has a serializer, every list filter is a `FilterSet`, and the service acts where the serializer validates. `projects/views/tasks.py` is the worked example, `core/tests/test_api_standard.py` holds the mechanical half.

### Stream events - `backend/stream-events.md`

What happens is announced once, by the service that makes the change: `emit(Type, instance, actor=...)` (`core/events.py`), never from a view, a task or an AI tool, and never with `push_event` or `notify_sse`. A type is `<module>.<resource>.<verb in the past>`, a class of the module's `events.py`, and one that says something began comes with the one that says it ended. An event carries identifiers, no HTML and no translated text: a page reads the rest through the API.

### Models

Every model must use a UUID primary key with the `uuid_v7_or_v4` helper as default. Never use Django's auto-incremented `id` or `uuid.uuid4` directly.

```python
from workspace.common.uuids import uuid_v7_or_v4

class MyModel(models.Model):
    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
```

### Migrations and indexes - `backend/migrations.md`

- A `RunPython` reads `schema_editor.connection.alias` and routes every manager with `.using(db)`, those of the helpers it calls included: a bare `Model.objects` works on the wrong database while PostgreSQL is being filled.
- A migration imports no live application code: it inlines what it needs.
- An index that starts another one is a second write at every insert: when a new index starts with a foreign key's column, the foreign key takes `db_index=False`. Dropping one that has been there needs its plans and the pages they read compared first.

### Services, views and imports - `backend/code-layout.md`

- Business logic lives in `workspace/<module>/services/<name>.py`, never in a view, a model or a task: one concern per file, named after what it holds and never "service", tested in `tests/test_<name>.py`.
- A module starts with a flat `views.py`. The second view file makes it a `views/` package, one file per topic, whose submodules `urls.py` imports.
- `services/__init__.py` and `views/__init__.py` stay empty. Import a symbol from the module that defines it, and patch it there in a test.
- **Never introduce a re-export without explicit user approval**: update the call sites, tests included.

### Row writes and queries - `backend/row-writes.md`, `backend/file-queries.md`, `backend/long-in-lists.md`

- **`save()` on a row that exists names its `update_fields`**: the columns the code assigned and no other. The instance was loaded when the request began, and a full save reverts what another writer changed since. A write that must not land on a row somebody else moved is a conditional `.update()`.
- What adds, renames, moves, trashes or restores a file or a folder calls `lock_in_tree` before it reads a path or locks a row (`modules/files.md`).
- A search by substring is `__ficontains`, which folds case and accents on both databases, never `__icontains`. An identifier matched exactly keeps `__iexact`.
- **A query on `File` starts from the user's rows** (their shares, albums, groups, tree) and reaches the files by key, never from `deleted_at__isnull=True` next to a `pk__in` or a join: SQLite then reads every live file of the instance. Its test asserts on the plan (`instance_walks`).
- `field__in=values` takes the whole list, however long, and `bulk_update` no `batch_size`: `common` keeps both under SQLite's limits. A chain of `Q(...) | Q(...)` built in a loop is still refused past 1000 terms.

### Access control - `backend/access-control.md`, `modules/<module>.md`

**Never write an access filter by hand** (`File.objects.filter(owner=user)`): call the helper of the module that owns the rows, and create it there when it is missing. Which one answers which question is in `modules/<module>.md`.

| Rows of | In `workspace.` | Helpers |
|---|---|---|
| Chat | `chat.services.conversations` | `user_conversation_ids`, `get_active_membership` |
| Mail | `mail.queries` | `user_accounts`, `user_account_ids`, `user_folders`, `user_labels`, `user_messages`, `user_rules`, `reachable_account`, `reachable_message` |
| Calendar | `calendar.queries`, `calendar.services.event_listing` | `reachable_calendars`, `visible_calendars`, `visible_calendar_ids`, `visible_events_q`, `undeclined_events`; `EventListing`, `find_occurrence` |
| Files | `files.queries` | `reachable_files`, `reachable_hits`, `accessible_files_q`, `user_files_qs`, `user_group_files_qs`, `tree_files_qs`, `owned_files_qs`, `owned_share_links`, `restorable_files_qs`, `get_permission`, `can_access` |
| Projects | `projects.queries` | `user_project_ids`, `get_project_role`, `project_users` |
| Photos | `photos.queries` | `library_files`, `library_hits`, `library_among`, `media_among`, `hideable_among`, `contributable_among`, `user_albums`, `reachable_album`, `get_album_role`, `album_files` |
| Vault | `vault.queries` | `user_vault_ids`, `reachable_vault`, `get_vault_role`, `visible_folders`, `visible_tags`, `accessible_entries_q`, `active_identity` |

#### Authorization rules

Seven holes an audit found where a helper existed. Before adding or reviewing an endpoint, a viewset action, a WebDAV handler, an AI tool or a task that acts for a user, run the `reviewing-access-control` skill.

1. Every identifier from the request goes through an access helper, on create too: a serializer's foreign key accepts any row until something checks it.
2. Being a member is "may read", not "may change someone else's thing": who may do an action is decided in a service.
3. Ownership is not access when the row lives in a shared space: the space's membership still applies, and leaving it revokes what the user handed out there.
4. The action registry (`is_available()`) gates every path that performs the action, not only the menu: the service enforces it.
5. Deferred work checks access again when it runs.
6. Someone else's credential is never serialized, and none is accepted from a query string.
7. A row the caller cannot see answers exactly like a row that does not exist: same status, same body, same side effect, inside a batch too. Its test sends the hidden uuid and a fresh `uuid4()` and compares the two answers.

### User settings - `backend/user-settings.md`

A user's preference is read and written through `workspace.users.services.settings` (`get_setting`, `set_setting`, `delete_setting`, `get_module_settings`), never `UserSetting.objects`, which leaves the cache stale. A new one is a field of its module's `user_settings.py`, with the tightest type that fits: the API refuses a key nobody declared. A page writes it with `window.saveUserSetting(module, key, value)`, never its own `fetch`.

### Dates and timezones - `backend/dates.md`

- **Every user has their own timezone and the server runs in UTC.** Only an HTTP request has the viewer's zone active. A task, an AI tool, a stream, the text of a push or a mail take it explicitly, from the person it is for and not from who acted: `timezone.localdate(timezone=get_user_timezone(user))`.
- Never `now().date()`, `date.today()` or `datetime.now()`. A naive value is anchored in the user's zone (`parse_local_datetime`), never taken for UTC. A task of "every morning" runs hourly and picks the users whose local hour it is.
- **An all-day event is the label of a day, stored at UTC midnight**: it is read as its UTC date and compared with `all_day_label(local_today)`, never through `localtime()` or a user's zone.
- In a page the user's zone is `window.getUserTimeZone()`, not the browser's: `userTzDayKey`, `wallClockToIso`, `isoToWallClock`.
- The test of a date freezes the clock and pins a zone where the naive code breaks (Tokyo, Los Angeles).

### Values from outside - `backend/untrusted-values.md`

- A value from a request, a header, a URL, a filename, a text a user stored or a third party goes through `scrub()` (`workspace/common/logging.py`) before a `logger` call. A view that handles secrets declares `@sensitive_variables()`.
- A UUID read from a request goes through `parse_uuid_or_none`, a flag through `is_truthy`: a malformed UUID is otherwise a 500, and the string `"false"` is truthy.
- A UUID is never spelled into a regular expression: `UUID_PATTERN` in Python, `isValidUuid()` in JS.

### Stored files - `backend/stored-files.md`

- A blob goes through `default_storage` and its verbs (`BlobStorage`), never a filesystem path (`.path`, `MEDIA_ROOT`, `os.path`): a bucket has none. It is found through its row (`node.content`), never by building its tree path.
- A row's `FieldFile` is never assigned to another row: both would share one blob, and deleting the first would break the second. Wrap the opened source in `django.core.files.File`.

### File formats and protocols - `backend/file-formats.md`

A binary format is read, and a protocol spoken, by a maintained library, never by a parser written for the occasion. When none fits, stop and ask.

### Regular expressions - `backend/regular-expressions.md`

- **A regular expression is the last resort**, in Python and in JS: a string method, the standard library, Django or the browser, a library already here, then a new one come first. The one exception is a real performance gain, with its figures in a comment above it.
- A structured text (HTML, XML, Markdown, CSS, a URL, a date, an email address, a vCard) is read by its parser, never with a pattern, not even for one attribute of it.
- One that stays is a named constant, stays linear on hostile input, validates with `fullmatch`, and is tested on what breaks it.

### Python - `backend/python.md`

- A static list (formats, extensions, MIME types, labels) is written down once, in the module that owns it. Python derives from it, templates and scripts get it from the view.
- The standard library before a hand-written loop over lists: `itertools.batched(..., strict=False)`, `pairwise`, `Counter`, `defaultdict`, `dict.fromkeys`.
- `except ValueError, TypeError:` without parentheses is the house style (Python 3.14, PEP 758); they are only for `as`. **Never rewrite it**: a `SyntaxError` there means the wrong interpreter.

### Prefetch - `backend/prefetch.md`

A page view takes `@prefetchable` only when a visit leaves nothing behind (no setting, no mark-as-read, no task sent): it runs for a link that was merely hovered.

## Frontend Conventions

### Templates and Alpine - `frontend/alpine.md`

- `{# #}` holds a single line. Anything longer is rendered into the page: use `{% comment %}`.
- Alpine calls a component's `init()` by itself: never add `x-init="init()"` on top. It calls `destroy()` on the way out: never give an action that name.
- A mixin that is spread into a component never exposes a `get` accessor: write a method, called with `()`.
- `:style` takes an object, never a string, on anything `x-show`, `x-transition` or `x-collapse` also touches.
- `$root` is a DOM element: a property of an enclosing component is read by its bare name.
- An `x-data` whose arguments are not known at page load goes in a `<template x-if>`, not under `x-show`.
- **A Django value inside an Alpine attribute is code**: `'{{ value|escapejs }}'` for every quoted one, `{{ flag|yesno:"true,false" }}` for a boolean, none in a JS template literal. Data for a script goes through `|json_script`, never `json.dumps` and `|safe`.
- A partial rendered by the server is refreshed with alpine-ajax (`x-target`, `$ajax`), never `fetch` and `innerHTML`, which destroys the Alpine bindings inside it.

### JavaScript - `frontend/javascript.md`

- `const` and `let`, never `var`. A global a script publishes is camelCase.
- A `dragstart` sets an `effectAllowed` that contains the `dropEffect` of its target (`copy` or `move`, never `link`): the browser refuses the drop silently otherwise, and Playwright does not see it.
- An icon is an `<i data-lucide="name">`, drawn through `LucideUtils`, never `lucide.createIcons`.
- Browser history goes through `navHistory`, never `history.*` or `popstate`: opening pushes, switching replaces, closing calls `returnTo`.
- Why the server refused a request is read with `apiErrorMessage` or `apiErrorFrom`, never from `data.detail` alone.

### UI kit, safe areas and sidebar - `frontend/ui-kit.md`, `frontend/sidebar.md`

- Look in `workspace/common/templates/ui/partials/` before writing a component: `<inline-alert>` for an alert, `AppDialog` for a confirmation, `dialog_header.html` at the top of a dialog, and partials for empty states, comments, context menus, user chips, mobile bars and sheets.
- A page is drawn under a phone's system bars: what is fixed to the viewport steps aside itself (`m-safe`), what is in the flow adds nothing. Never read `window.innerWidth` or `innerHeight`, and hand a context menu the point it opens at instead of placing it.
- The sidebar's width is rendered by the server (`workspace_sidebar_collapsed`) in the static `class`, with the object form of `:class`.

### Translations - `frontend/translations.md`

In a module that has a `locale/` directory, every new or changed string a user reads is marked (`{% translate %}`, `gettext`) and its French filled in the same PR, about as long as its source. The `.po` is committed with its compiled `.mo`. A generic word goes in `workspace/common/vocabulary.py`. Workspace is the product's name and is never translated.

### File actions - `frontend/file-actions.md`

Anything that lets a user act on a file or a folder asks `POST /api/v1/files/available-actions` first (`fileActions.fetchActions`), offers only what it answers, and stays disabled until then. The frontend holds no availability rule: they all live in `workspace/files/actions/`. Projects, albums and vaults have an endpoint of their own for theirs.

### Incoming - `frontend/incoming.md`

What another app hands to the installed one arrives at `POST /incoming`, an address that does not move, stays in the browser, and is received by a page of the module that owns it. The word is "incoming", never "share".
