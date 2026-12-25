# Claude Code Instructions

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

An agent working unattended has no one looking over its shoulder: the reviewer sees the diff, not the running app. Any PR that touches what a user sees (templates, Tailwind/daisyUI classes, Alpine components, JS that changes rendering, new pages or dialogs) **must** carry screenshots of the real result in the `Screenshots` section - not a description of what it "should look like", not a Playwright test that passed. No screenshot means the change is unverified, and the reviewer will send it back. Pure backend PRs (models, services, API, Celery, tests, CI) drop the section entirely, as usual.

**What to shoot:** the changed surface in its final state, at the desktop viewport (1280x900) and, when the layout is responsive, a mobile-width capture too. Before/after pairs when the PR fixes something visual. Both light and dark theme when the change involves colours or theming - the theme is a per-user setting, so switch it with `set_setting(user, 'core', 'theme', 'dark')` (or `PUT /api/v1/settings/core/theme`) between the two runs. Crop nothing that a reviewer would need to judge the surrounding layout.

**How to produce them** (all steps run locally, no external tool):

1. Boot the app on a free port with seeded data - the `seeding-demo-data` and `running-the-app` skills cover both (`demo` / `demo1234`, never port 8000).
2. Drive headless Chromium with Playwright, already in the `dev` dependency group (`uv run playwright install chromium` once). Log in through `/login`, navigate to the changed page, wait for the `load` event plus a short settle time (as `capture()` does; an open page holds its event stream, so do not count on the network going idle), then `page.screenshot(path=..., full_page=False)`. `scripts/screenshots.py` (`capture()`, `_dismiss_overlays()`, `CONTEXT_OPTIONS`) is the reference implementation to crib from - it pins the viewport, locale and timezone so captures don't depend on the host machine.
3. **Look at each capture before attaching it.** A screenshot of a blank page, an error toast, or a modal that never opened proves the opposite of what the PR claims - and it is exactly what a naive script produces when a selector was wrong. Open the PNG (Read tool) and check it shows the feature working.

**How to attach them** - GitHub offers no CLI upload for PR-body images, and committing PNGs into the PR pollutes the tree forever, so every screenshot goes on the shared orphan branch **`pr-assets`** (never merged). It holds exactly one directory per pull request, named after the PR number - `pr-702/`, `pr-703/`, ... - nothing else: no issue numbers, no branch names, no free-form slugs. A flat, monotonically growing list is what makes it trivial to find a PR's captures a year later and to prune everything below a given number. That means the PR exists **before** the captures are pushed: open it first (`gh pr create` prints the URL, so the number is known), push the images under `pr-<n>/`, then add the links with `gh pr edit <n> --body-file`, keeping the rest of the body intact.

Add to the branch through a temporary worktree - never `git checkout pr-assets` in your working copy, and never `git checkout --orphan` there either (cleaning that up wipes `.venv`, `db.sqlite3` and `.env`):

```bash
n=<pr number>
shots=/tmp/pr-shots-$n wt=/tmp/pr-assets-wt-$n   # one of each per PR: parallel sessions share /tmp. Write the captures in $shots, outside the repo
git fetch -q origin pr-assets && git worktree add -q "$wt" origin/pr-assets
mkdir -p "$wt/pr-$n" && cp "$shots"/*.png "$wt/pr-$n/"
git -C "$wt" add . && git -C "$wt" commit -qm "chore(assets): screenshots for #$n"
git -C "$wt" push -q origin HEAD:pr-assets || { git -C "$wt" pull -q --rebase origin pr-assets && git -C "$wt" push -q origin HEAD:pr-assets; }
git worktree remove --force "$wt"
```

The `|| pull --rebase` handles another agent having pushed to `pr-assets` in the meantime - directories never overlap, so the rebase is always clean. Reference each image in the PR body as `https://raw.githubusercontent.com/<owner>/<repo>/pr-assets/pr-<n>/<file>.png` (with `![caption](url)`, or `<img src=... width=...>` for side-by-side mobile shots). Never commit the PNGs to the feature branch itself, and never link to a path under `docs/` or `.github/` on a feature-branch commit - the link dies when the branch is deleted after merge, and the file lands in `main` for nothing.

### Backward Compatibility

By default, do not preserve backward compatibility. In doubt, ask the user.

Rationale: APIs, data formats, query parameters, and behavior are not semver'd internally - API clients are promised no stable contract. Shipping a breaking change (renamed field, redesigned endpoint, modified response shape, stricter validation) is the right call if it simplifies the code or model: update all call sites and remove the old path - no legacy aliases, shims, deprecated parameters, or dual code paths kept around "just in case". This never covers dropping a capability from the REST API: it stays reachable after the change (see *API* below). Only preserve compatibility when:

- The change would require a migration strategy (data export/re-import, user-facing schema changes).
- A production system or external integration actively depends on the old interface.
- You're explicitly unsure whether a caller exists - ask the user before breaking it.

When in doubt between "the old way is dead code" and "someone might use this," ask rather than guessing.

### Dependency licenses - permissive, or weak copyleft under conditions

The project ships under the Business Source License 1.1 and converts to MIT on the change date (`LICENSE`). A GPL or AGPL dependency fits neither: the GPL forbids the use restrictions of the Additional Use Grant, and nothing relicenses it to MIT in 2029. Check the licence of every runtime dependency (Python, npm, vendored asset, native library inside a wheel, model weights) **before adding it** and when a bump crosses a major version.

| Licence | Verdict |
|---|---|
| MIT, BSD-2/3-Clause, Apache-2.0, ISC, PSF, ZPL-2.1, Zlib, 0BSD, HPND, CC0, Unlicense | Allowed |
| LGPL, MPL-2.0 | Allowed on conditions: installed unmodified from the package index, never vendored, patched or copied into the tree, and replaceable. A browser build under LGPL (`heic-to`) stays a file of its own, never merged into a bundle. MPL copyleft is per file |
| GPL, AGPL, SSPL, non-commercial, no licence, unknown | Forbidden |
| Dual or multi licence | Allowed if one option is allowed (`MIT OR GPL-2.0`); `AND` needs every part allowed |

- **Read the licence of what ships, not of the package.** A BSD wheel can bundle GPL libraries: `pillow-heif`'s wheels carry `libx265` (GPL-2.0), which is why the application depends on `pi-heif-decoder`, the decode-only twin without it (module `pi_heif`). Read what a wheel bundles for its security too, not only its license: the system's updates never patch a library inside a wheel, and vulnerability scanners do not see it. `pi-heif`, dropped upstream, kept shipping a libheif from before its memory-safety fixes. For anything shipping native code read `<package>.libs/`, `*.dist-info/licenses/` and `LICENSES_bundled.txt`. The `License` metadata field is often empty, `UNKNOWN` or a free-text blob (`myl-discovery` declared "GNU GENERAL PUBLIC LICENSE"): open the licence file.
- **Dev dependencies are exempt, application code is not.** The image installs with `--no-dev`, so nothing in `[dependency-groups] dev` is distributed and a GPL test tool is tolerated there. It is never imported by application code, and the `pyproject.toml` comment says why it is there (`pillow-heif` encodes the HEIC test fixtures).
- **Model weights and datasets carry their own licence.** A non-commercial one stays opt-in and documented (`docs/photos/README.md`, *Weights licence*).
- **A GPL-only candidate is a stop-and-ask**, not a reason to hand-write a replacement (see *File formats and protocols*). Look for a permissive alternative first, and check its release history: one release years ago is not maintained.
- **A subprocess or a service is not a dependency.** ffmpeg, the ClamAV daemon or Cairo reached through a socket, a pipe or a command line are separate programs, outside this policy.

`scripts/check_licenses.py` applies this table to the runtime Python packages of `uv.lock` and the bundled npm packages of the frontend lockfile, and flags a wheel whose bundled-libraries notice names a GPL library. The `License policy` job of `.github/workflows/audit.yml` runs it on every change to the manifests, and `core.tests.test_license_policy` runs its npm half in the suite. A package whose metadata says nothing usable goes in the script's `REVIEWED` table with the reason it is fine - a new entry is a decision, never a way to get green.

```bash
uv sync --frozen --no-dev && uv run --no-sync python scripts/check_licenses.py   # then `uv sync --frozen` to get the dev group back
```

The Docker image label `org.opencontainers.image.licenses` carries the SPDX identifier of the project's own licence (`BUSL-1.1`).

### Refactoring & Optimization

Before any refactor or optimization, verify that at least one test covers the code being touched. If no test exists, **write the test first** (it must pass against the current code), then start the refactor. The test acts as a safety net to guarantee the behavior is preserved.

### Bug Fixes

Every bug fix must ship with a regression test. Write the test alongside the fix and **verify it fails against the buggy code** (e.g. by stashing the fix, running the test, then re-applying), so you have evidence the test actually pins the bug down rather than accidentally passing for unrelated reasons. Without this proof the test is decorative: a future regression of the same bug would slip through CI. The test belongs in the same module's `tests/` package as the code being fixed.

**Exception - purely visual/CSS fixes don't get a unit test.** This rule targets *behavioral* bugs (backend logic, parsing, permissions, data handling). For a fix that only changes presentation (Tailwind/daisyUI classes, template markup, spacing, alignment, responsive layout) with no change in behavior, **do not** add a test that asserts CSS class strings are present in rendered HTML (`assertIn('h-auto', html)`). Such tests are worthless: they re-encode the template's class list at the same level of abstraction, they pass even when the layout is visually broken (a class string being present proves nothing about how it renders), and they break on any equally-correct restyle. Validate visual fixes by eye (or a real browser/Playwright rendering test that checks computed geometry if a genuine safety net is warranted) - never by class-presence assertions. Recompiling the CSS bundle after class changes is still required.

### Code Comments

Comment only when it helps someone understand the code when re-reading it cold in 6 months - never to explain the change to the PR reviewer. "Now uses X", "moved from Y", "replaces the old Z", justifications of why the change is correct: that context belongs in the commit message and PR description, and becomes noise the moment the PR merges. Always prefer making the code self-explanatory through variable and function names over adding a comment; a comment that paraphrases what the code already says is noise to delete. The comments worth writing state what the code cannot: an invariant, a non-obvious constraint, a gotcha, why the seemingly simpler approach doesn't work.

### Changelog

`CHANGELOG.md` is written for **end users**, not developers. Each release describes what changed from the user's perspective, in plain language.

**Structure of a release entry:**

1. `## <version> - <title>` heading. The title is a short thematic label (2-4 words) summarizing the release theme: *Performance & Reliability*, *Calendar Overhaul*, *Profile & Rich Media*. It shows up next to the version number in the in-app "What's new" modal. Separate the version from the title with ` - ` or `: `; the title is optional but recommended for non-patch releases.
2. `### Highlights` - 1-2 punchy sentences selling the release: what users will notice, phrased to make the update feel worth installing, without overselling. Keep it short relative to the sections below (those carry the detail). No bullet list here.
3. Then one `###` section per user-facing area (module name or feature theme: *Chat*, *Files & Notes*, *Calendar*, *WebDAV*, *Profile & UI*, *Performance*, *Fixes*, …).

**What to include:** new features, visible improvements, behavior changes, user-visible bug fixes, performance gains phrased as *"faster X"* / *"quicker Y"*, new integrations the user connects from the interface.

**What to exclude (do not write these in the changelog):**
- Refactors with no visible effect (`services.py` → `services/` package, extracting helpers, centralizing logic, moving code between modules)
- The API: endpoints, parameters, response shapes, tokens. A change that also shows in the interface is described by what the interface now does
- Internal test additions, coverage thresholds, CI changes
- Documentation-only changes (including CLAUDE.md updates)
- Dependency bumps, unless they bring a user-visible feature or fix
- Implementation details: library names (Knox, alpine-ajax, Celery…), query patterns (N+1, `bulk_update`, composite indexes, prefetch), internal APIs (`tree.move`, `ActionRegistry`, `$ajax`), framework-specific terms (`transaction.atomic`, `x-target`, serializer fields)

**Tone:** describe the outcome, not the mechanism. ✅ *"Faster conversation listings"* ❌ *"Added composite index on `conversation_member(user_id, left_at)`"*. ✅ *"Large uploads are more reliable on slow networks"* ❌ *"Streamed WebDAV PUT for TCP backpressure"*.

**Process:** when preparing a release, read commits since the last tag (`git log v<last>..HEAD --oneline`), group them by user-facing theme, then translate each group into one bullet the user can understand. Commits that map to nothing user-visible are dropped - not every commit deserves an entry.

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

### Media root

`MEDIA_ROOT` defaults to `BASE_DIR`, so a test that saves file content would write real blobs into the checkout under `files/users/<username>/` - a path `.gitignore` hides, so nothing surfaces it. `TEST_RUNNER` (`workspace/test_runner.py`) redirects the media root to a temporary directory for the whole run and removes it afterwards, so **no test needs its own `MEDIA_ROOT` override to stay out of the tree**. Never re-introduce the `override_settings(MEDIA_ROOT=tempfile.mkdtemp())` idiom for that purpose; write content and read `settings.MEDIA_ROOT` when a path is needed.

Under `--parallel` each worker gets its own `worker-<pid>/` subdirectory of that root: Django clones the database per worker but never the media tree, and storage paths are built from fixture names that repeat across test classes (`files/users/alice/`, `files/groups/Team/`), so a shared root lets one worker overwrite a blob another is asserting on.

The one case that still warrants an isolated root is a test that **walks** the media tree - a sync reconciliation asserting how many nodes it created, a purge command deleting every blob no row points at. A rolled-back transaction takes the rows away but leaves the files, so those tests would see earlier tests' leftovers. Use `IsolatedMediaRootMixin` from `workspace/common/tests/media.py` (mixed in before the `TestCase` base, `super().setUp()` first); it exposes the fresh directory as `self.media_root`.

### Object storage

The `files` suite also runs with every blob on a real S3-compatible server (`s3-live` in CI; locally `WORKSPACE_TEST_STORAGE=s3` plus the `WORKSPACE_S3_*` connection variables of `workspace/common/tests/s3.py`). The runner gives the run a bucket of its own, and `IsolatedMediaRootMixin` gives a test an empty prefix of it, so a test written against the storage API holds on both backends. Read and write blobs through `default_storage` (`is_file`, `is_dir`, `iter_blobs`, `open`), never `os.path` under `MEDIA_ROOT`. A test that can only hold on a disk - a patched `os` call, a file's permission bits, a path handed to a tool - says so with `@local_storage_only`.

The two backends do not lay the file tree out the same way (see *Stored blobs* below): a disk mirrors it, a bucket keeps each blob under an opaque key. Find a file's blob through its row (`node.content.name`), never by building its tree path, and run the commit hook of a content write (`captureOnCommitCallbacks(execute=True)`) before asserting that the blob it replaced is gone: a bucket drops it only once the write's transaction commits. A test that asserts where the tree layout puts a blob or a directory, or that runs the disk sync, says so with `@tree_layout_only` (`workspace/files/tests/layouts.py`). The files flows under opaque keys are tested on a moto bucket in every run, on `ObjectStorageTestCase` (`workspace/files/tests/object_storage.py`): what a tree-only test pins down on a disk gets its counterpart there.

### CI

Tests run in CI with one job per module (see `.github/workflows/tests.yml`), in two matrices: `test` (Django) and `e2e` (Playwright). When creating a new Django app module, add it to the `test` matrix; add it to the `e2e` matrix as soon as it grows a `tests/e2e/` case. `core.tests.test_ci_workflow` fails when a test file is in no job of its matrix, or in two. One `js` job runs every Node test, with nothing to declare.

- **Each job runs `manage.py test --parallel`**, which hands the test classes out to one process per core. A class is the smallest piece: a job takes at least as long as its longest class, so a browser test class past about a minute gets split.
- **A matrix lists its longest modules first.** The account runs about twenty jobs at a time, every workflow and pull request together, and the rest wait. A module that outlasts the others takes two jobs, its files cut by a pattern (`files:`, see the vault).
- **A test runs next to others**: a browser test waits for what it expects (`expect(...)`, `wait_for_function`), never for a fixed time that an idle machine happens to meet.

**CI coverage floors** (`.github/workflows/tests.yml`): each module pins a `min_coverage` (45-95%). Lowering a threshold is forbidden by the workflow's own comment - raise it after adding coverage, never lower it.

**The migrated test database is kept between runs** (`workspace/test_database.py`), in CI and on a development machine: a run on SQLite starts from a copy of `.cache/test-db/<hash>.sqlite3` instead of replaying every migration. The hash covers the migrations, what they import from the project, the declarations of the search and vector indexes and `uv.lock`. Code that `migrate` runs from anywhere else (a new `post_migrate` receiver) is added to `SCHEMA_CODE` there, or a change to it goes unseen. An environment variable a migration reads goes in `SCHEMA_ENVIRONMENT`. `WORKSPACE_TEST_DB_CACHE=0` starts from nothing.

**Steps that do not wait for each other run together**, with GitHub's own `background: true` and `wait` / `wait-all`. The Docker workflow migrates SQLite to PostgreSQL while the image builds, then scans and checks the image all at once: a new check is a step with `background: true` above the `wait-all`, its containers and ports named apart from the others'. A step inside a composite action cannot run in the background.

**An Ubuntu package a job needs is installed by `.github/actions/apt-install`**, never by an `apt-get` of its own: the archive hangs for minutes one run out of ten, so the action installs the packages from the cache.

**CI only runs what a change can affect.** Every workflow carries a `paths` filter, so docs-only commits (`*.md` except `CHANGELOG.md`, `docs/` except the YAML of `docs/deployments/`, issue/PR templates, `.claude/`) start no run at all, and the Docker workflow skips anything `.dockerignore` keeps out of the image (tests, docs); the Trivy workflow only runs on its nightly schedule (per-commit scanning lives in the Docker workflow), and so does `postgres-nightly`, which runs every module suite on PostgreSQL in one job (no matrix) - the per-commit matrix only ever runs SQLite. Inside `tests.yml` a `changes` job (`dorny/paths-filter`) further gates the narrow jobs: `lint` needs a Python/`pyproject.toml`/`uv.lock` change for ruff and a `workspace/**.html` or manifest change for djlint, `js` a `workspace/**.js` or `scripts/frontend` change, `webdav-mount` a change under `files`/`common`/`users`/`core`/`settings` or the dependency manifests, `nextcloud-live` (the imports run against a real Nextcloud service container, `workspace/imports/tests/test_nextcloud_live.py`, skipped everywhere else) a change under `imports`/`people`/`files`/`common`/`settings` or the manifests, `imap-live` (the mail services run against two real Dovecot servers, one as shipped and one hiding MOVE, UIDPLUS and CONDSTORE, `workspace/mail/tests/test_imap_live.py`, skipped everywhere else) a change under `mail`/`notifications`/`common`/`settings` or the manifests. `pgvector` (the vector index tests run on PostgreSQL against a `pgvector/pgvector` service, the only place its pgvector backend runs, along with the other PostgreSQL-only checks: the vault envelope rotation, the `ficontains` lookup, the array form of a long `__in`, `bulk_update`, full-text search, the task file links, the two cleanups raced by a second connection, the trash purge and an extraction's take-back, and the writes to what a vault holds raced the same way) a change under `common/vectors`, its commands and tests, `common/folding.py`, `common/in_lists.py`, `common/bulk_update.py`, `common/search`, `common/migrations` and their tests, `common/apps.py`, the files search index, `projects/services/file_links.py`, the files purge, extraction, trash and tree services and the `File` model, the vault services, `settings` or the manifests. `redis-live` (the per-user event log on Redis streams and an event reaching a waiting stream over Pub/Sub, against a real Redis, where every other job keeps its logs in memory) a change to `core/event_log.py`, `core/events.py`, `core/sse_hub.py`, `core/sse_registry.py`, `core/views/sse.py`, their tests, the files event its test emits end to end (`files/events.py`, `files/sse_provider.py`, `files/services/tree.py`), `settings` or the manifests. `s3-live` (the object storage tests - the storage contract, the files flows, signed downloads, `verify_file_storage`, `copy_blobs` and the change of backend - run against a real S3-compatible server, `versity/versitygw`, instead of moto, then the whole `files` suite again with every blob on that server) a change under `common/storage`, `files`, `settings`, the `copy_blobs` command or the manifests. The Django and E2E matrices always run once the workflow triggers - they render templates and read static assets, so almost any change can reach them. When a job grows a new dependency (e.g. the mount test starts importing from `mail`), extend its filter in the `changes` job; when in doubt, err on running the job.

### JS unit tests

Frontend helpers are tested with Node's built-in test runner - no npm dependencies, no package.json:

```bash
node --test "workspace/*/tests/js/**/*.test.js"    # Node >= 22
```

- Test files live in `workspace/<module>/tests/js/<name>.test.js`, next to the module's Python tests. No `__init__.py` in `js/`, so Django test discovery ignores it.
- Production JS files are classic scripts (globals + `window.X = ...`), not ES modules - they can't be `require()`d. Load them through the shared loader (`workspace/common/tests/js/loader.js`), which executes the file in a `node:vm` context with browser-like `window === globalThis` semantics and returns the context:

```js
const { loadScript } = require('../../../common/tests/js/loader');
const ctx = loadScript('workspace/common/static/ui/js/uuid.js');
assert.equal(ctx.isValidUuid('...'), true);
```

- Only top-level `function`/`var` declarations and `window.X` assignments are reachable on the returned context; top-level `const`/`let` are not (global lexical scope). Test the public surface.
- If a script touches `document`/`fetch` at load time, pass stubs: `loadScript(path, { document: stub })`.
- **Cross-realm gotcha:** arrays/objects created inside the vm carry that realm's prototypes, so `assert.deepStrictEqual` fails its prototype check against test-side literals ("same structure but not reference-equal"). Normalize first: `Array.from(ctx.fn(...))` or `{ ...result }`.
- **Cross-realm, the dangerous half:** it is not only assertions. A value built on the test side and passed *into* the vm carries the outer realm's prototypes, and a bundled library that branches on `constructor === Array` (or any other identity check against a built-in) then takes a different path than it would in a browser - same input, different output, silently. We hit this with `cbor-x`, which fell through to its iterator branch and emitted indefinite-length CBOR arrays that a browser encodes with a definite length; the suite reported 142 failures that did not exist in production. **When the test feeds data to the bundle, build that data inside the vm:** pass the JSON as a string through `extraGlobals` and parse it in the context (`vm.runInContext('JSON.parse(__text)', ctx)`), rather than parsing on the test side. If the output has to match a browser byte for byte, assert it in a real browser too - see `workspace/vault/tests/e2e/test_crypto_browser.py`.
- CI runs them all in the `js` job of `.github/workflows/tests.yml`.

## Backend Conventions

### Settings

Project settings live in the `workspace/settings/` **package**, one module per topic (`base`, `security`, `db`, `files`, `mail`, `oidc`, ...; `__init__.py` lists them all). `__init__.py` only star-imports those modules - that is the mechanism Django uses to read settings as attributes of `workspace.settings`, and the one sanctioned exception to the no-re-export rule.

- Add a new setting to the module that owns its topic, **never** to `__init__.py`. A new module must be added to the star-import list; `workspace/core/tests/test_settings_layout.py` fails if it isn't.
- Each setting is assigned in exactly one module (the same test enforces it), so import order carries no meaning - a module needing a value from another one imports it explicitly (`from .base import DEBUG`).
- Values that are wiring rather than settings (derived Redis URLs, env scratch variables) are `_`-prefixed so the star import keeps them out of `django.conf.settings`.
- Read env vars through `env_bool` / `env_list` from `workspace/settings/env.py`; importing that module is also what loads `.env`.

### API

All API endpoints must be prefixed with `/api/` and have no trailing slashes.

**The REST API is a product of its own, not the frontend's private backend.** Users drive their workspace headless (scripts, API tokens, other tools), so every main feature the UI offers is reachable under `/api/v1/...`, including the ones a page serves through a server-rendered view or an alpine-ajax partial.

- An endpoint with no in-app caller is not dead code. A dead-code audit never proposes removing one on that ground.
- An endpoint that is badly designed (it duplicates another, takes an awkward shape, names things the UI no longer does) gets redesigned, not dropped: the capability stays reachable through the API after the change.
- A new feature ships its API alongside its UI, under the same access helpers and action registries (see *Authorization rules* below).

#### API standard - the shape every endpoint takes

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
  | `BooleanFilter`, `MultiValueFilter`, `TextSearchFilter` | `common/filters.py` | Three states, several values with `none` and `me`, `q`. A date range is django-filter's own `DateFromToRangeFilter` |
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
- **The serializer validates, the service acts.** A serializer checks the shape and that each identifier it is handed is one the caller can reach (rule 1 of *Authorization rules*); the view hands the validated data to the service. No business logic in `create()` or `update()`: the same service serves the API, an AI tool and a Celery task.
- **Every list filter is a `FilterSet`**, in the module's `filters.py`, wired with `filterset_class`. A view never reads `request.query_params` for a filter; a page view sharing the same filters reuses the `FilterSet` (`projects.filters.filter_tasks`). What only the API takes - `ordering`, a filter whose name a page already reads for something else - goes in a subclass the pages do not use. A view whose list is no queryset (a feed merged from every module, a search across them) has nothing for a `FilterSet` to narrow: it declares a query serializer in the module's `serializers.py`, hands it to `extend_schema(parameters=[...])` and reads the query string through it whole (`Serializer(data=request.query_params)`), so the names, the several values and the 400s stay the standard's. `core/views/activity.py` is the worked example.

`core/tests/test_api_standard.py` holds the mechanical half: path and parameter names, nesting, a schema that generates without a complaint, no query parameter read by hand, no error without a body, no paginator but `ListPagination`. It fails on anything that departs from one of them: there is no list of exceptions to add an endpoint to.

### Stream events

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

### Models

Every model must use a UUID primary key with the `uuid_v7_or_v4` helper as default. Never use Django's auto-incremented `id` or `uuid.uuid4` directly.

```python
from workspace.common.uuids import uuid_v7_or_v4

class MyModel(models.Model):
    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
```

### Data migrations - always query the connection being migrated

A `RunPython` callable receives a `schema_editor`, but the ORM never reads it. A bare `Model.objects` goes to the **default** database, which is the right one only while there is a single database. `migrate_to_postgres` migrates a PostgreSQL target while SQLite stays the default, and there an unrouted migration silently reads and writes the source instead of the target.

Take the alias from the schema editor and pass it to every manager:

```python
def forwards(apps, schema_editor):
    Event = apps.get_model("calendar", "Event")
    db = schema_editor.connection.alias
    for event in Event.objects.using(db).filter(...).iterator():
        ...
    Event.objects.using(db).bulk_update(batch, ["field"])
```

**When the work lives in a helper, give the helper a `using` parameter** rather than letting it default. Several migrations hand historical models to a service function (`chat.services.threads.backfill_threads`, `chat.services.deletion.purge_deleted_message_backlog`); the connection is the same kind of argument as the models, and a default keeps existing callers working:

```python
def backfill_threads(message_model, participant_model, member_model, using=DEFAULT_DB_ALIAS):
    message_model.objects.using(using).filter(...)
```

**Rules:**

- Route **every** manager access, including a queryset built only to be wrapped in `Subquery()` or `Exists()`. Routing a correlated subquery is a no-op (it compiles against the outer query's connection), but one uniform rule beats reasoning case by case about which accesses matter.
- Never name a database with a literal. `.using("default")` routes every manager and still points at whichever database the migration was not asked to touch.
- Instance `save()` and `delete()` need nothing extra: they inherit `_state.db` from the queryset that loaded the object, so they follow automatically once that queryset is routed.
- A migration is a historical record. Do not import live application code that could change meaning under it - inline the logic instead. The exceptions above pass their models in precisely so the function keeps working against historical model classes.
- `core/tests/test_migration_db_alias.py` enforces all of this mechanically. It exists because the mistake is invisible to the rest of the suite: under a single database `.using(default)` **is** the default, so correct and incorrect code behave identically and no test can tell them apart. Only the SQLite-to-PostgreSQL path in the Docker workflow exercises the difference.

### Services

Business logic that doesn't belong in views, models, or tasks lives in **services**. Services are reusable across views, REST endpoints, Celery tasks, and management commands.

#### Layout

Every module exposes its services through a `services/` **package** (directory with `__init__.py`), never a single `services.py` file:

```
workspace/<module>/
├── services/
│   ├── __init__.py    # empty - DO NOT re-export
│   ├── <name1>.py
│   └── <name2>.py
├── tests/
│   ├── test_<name1>.py
│   └── test_<name2>.py
└── ...
```

Examples in the codebase: `files/services/{tree,trash,content_writes,names,sharing,events}.py`, `chat/services/{conversations,notifications,rendering,avatar,posting,link_preview}.py`, `mail/services/{imap_connection,imap_folders,imap_mailbox,imap_messages,imap_parse,imap_sync,counts,smtp,oauth2}.py`.

#### Naming rules

- File names describe **what the file contains** (a feature, an entity, an integration) - they **never contain the word "service"**. ✅ `chat/services/conversations.py` ❌ `chat/services/conversation_service.py`
- One distinct concern per file. If a single file mixes 3+ unrelated topics (membership / notifications / rendering), split it.
- Tests follow the same naming: `tests/test_<name>.py` - never `tests/test_<name>_service.py`.

#### Imports

- Default: import from the explicit submodule - `from workspace.<module>.services.<name> import X`. Keep `__init__.py` empty.
- Re-exports in `__init__.py` are allowed **only** for a canonical class/value that defines the module's core entity. Never re-export functions you patch in tests - `@patch('workspace.X.services.fn')` would patch the alias in `__init__`, not the call site, and silently do nothing.
- Relative imports inside a service file must escape the `services/` package with `..`:
  ```python
  # In workspace/chat/services/conversations.py
  from ..models import Conversation, ConversationMember   # ✅
  from .models import Conversation                        # ❌ resolves to services/models - doesn't exist
  ```
- For unavoidable package-style imports (`from workspace.X import old_name_service`), alias to keep call sites unchanged:
  ```python
  from workspace.users.services import settings as settings_service
  ```
  Use this only when many call sites read `settings_service.X` and renaming all of them is out of scope.

#### Test patches

`@patch('workspace.<module>.services.<name>.symbol')` patches the symbol at its **definition site**. Patch there, not at a re-export alias - patches at an alias site bind a different name and the actual call site keeps running unmocked.

### Views - one file while it fits, a `views/` package once it doesn't

A module starts with a flat `views.py`. The moment it needs a second view module, it becomes a
`views/` **package** with an empty `__init__.py` - never a sprawl of `views_<topic>.py` siblings at
the module root. Most modules are already there; one that still holds a single `views.py` has the
right shape until it needs a second.

```
workspace/<module>/
├── views/
│   ├── __init__.py    # empty - DO NOT re-export
│   ├── <topic1>.py
│   └── <topic2>.py
└── urls.py
```

- File names are the topic alone, never prefixed: `chat/views/messages.py`, not
  `chat/views/views_messages.py` and not `chat/views_messages.py`.
- The module's original `views.py` gets a name too, after what it actually holds
  (`chat/views/conversations.py`, `mail/views/accounts.py`, `files/views/files.py`). A file called
  `views/views.py` is never the answer.
- `urls.py` imports the submodules, not the package: `from .views import messages, pins`.
- Moving a view one directory deeper changes every relative import inside it - `from .models import X`
  becomes `from ..models import X`, including the lazy ones inside function bodies. Cross-app imports
  that were `from ..common.x import y` become absolute `from workspace.common.x import y` rather than
  growing a third dot.
- Sibling views import each other by their real module (`from .context import ConversationMixin`).
  `from ..views import ...` would resolve to the empty `__init__.py` and fail.
- The same applies to `@patch` targets: `workspace.people.views.persons.update_person`,
  never `workspace.people.views.update_person`. The latter raises `AttributeError` against the
  empty package, so a stale patch string fails loudly rather than silently - but only if a test
  exercises it.

### Re-exports - ask before adding

Re-exporting a symbol (via `__all__`, a top-level `from .x import y` whose only purpose is to surface `y` from a different module, or any other indirection that lets a caller `from workspace.A import X` when `X` is actually defined in `workspace.B`) creates a "where is this defined?" maze. It also breaks `@patch` at the call site (see *Test patches* above) and makes refactors that move the definition silently leak the old path.

**Never introduce a new re-export - even to preserve a single test import, even to keep a constant reachable from where it used to live - without explicit user approval.** Default: update the call sites (including tests) to import from the definition module directly. When you genuinely think a re-export is warranted (e.g. a canonical class that defines the module's core entity), say so and ask before adding it.

### Row writes - `save()` writes the columns you changed, never the whole row

`Model.save()` writes **every** column from the instance in memory. A mutation that means to change one field therefore republishes the snapshot it was loaded from, and anything another writer landed on that row in between is silently reverted. The instance is loaded when a request begins and saved when it ends, so the window is the whole request.

```python
file_obj.name = new_name
file_obj.save()                                   # ❌ also rewrites content_hash,
                                                  #    size, locked_by, deleted_at...
file_obj.save(update_fields=["name", "content"])  # ✅ the two columns a rename changes
```

We shipped this twice on the same model. A rename moves the blob and writes the row afterwards, so a save that landed in between kept its bytes on storage while the row went back to the previous version's hash and size - the row describing content it no longer had. The lock was the same story: both pre-write checks passed against the stale snapshot, then the save put `locked_by` back to `NULL`.

**Rules:**

- Any `save()` on a row that already exists names its `update_fields`. A freshly constructed row is exempt - an insert writes every column by definition.
- List the columns the code actually assigned, the ones a helper assigned on its behalf included (`rename` writes `name` **and** `content`, because the storage move repointed `content.name`). `File.save()` adds `path` itself.
- Prefer a queryset `.update()` when nothing needs the instance afterwards, and a **conditional** one whenever the write must not land on a row somebody else moved - see `content_writes._write_content_row`, where the `UPDATE` carrying the lock predicate *is* the content write.
- Never widen an `update_fields` list to "fix" a value that looks stale. A column that belongs to another writer is not yours to publish.

`workspace/common/tests/row_writes.py` enforces this mechanically for `File`, armed for the whole suite by `workspace/test_runner.py`: a bare `save()` from application code fails the test at its own call site. Test code is exempt - a fixture setting `deleted_at` and saving is building state, not racing anybody. It exists because the mistake is invisible otherwise: under a single writer the row ends up identical either way, and only a race tells the two apart.

### Access Control Querysets

Never duplicate access/permission querysets. Always use the centralized helpers listed below. Each module exposes its access control logic through its `services/` package or a `queries.py` module. This ensures permission logic is defined once per module and stays consistent across views, API endpoints, and background tasks.

**Rules:**
- Never write raw ORM filters to check access rights (e.g. `File.objects.filter(owner=user)`) - always call the corresponding helper.
- When adding a new view or API endpoint, import and use the existing helper rather than reimplementing the logic.
- If a module doesn't have a helper yet, create one in its `services/` package or `queries.py` and use it everywhere.

#### Chat - `workspace.chat.services.conversations`

```python
from workspace.chat.services.conversations import user_conversation_ids, get_active_membership

conv_ids = user_conversation_ids(user)  # returns queryset of conversation UUIDs

# Single-conversation access check - returns ConversationMember or None:
membership = get_active_membership(user, conversation_id)
```

- `user_conversation_ids`: returns conversation UUIDs where the user is an active member (`left_at__isnull=True`).
- `get_active_membership`: returns the active `ConversationMember` for a specific conversation, or `None`. Use this for per-view access checks.

#### Mail - `workspace.mail.queries`

```python
from workspace.mail.queries import (
    reachable_account, reachable_message, user_account_ids, user_accounts,
    user_folders, user_labels, user_messages, user_rules,
)
account_ids = user_account_ids(user)            # returns queryset of account UUIDs
account = reachable_account(user, uuid)         # the account or None - 404 on None
msg = reachable_message(user, uuid)             # a non-deleted message or None
folder = user_folders(user).filter(uuid=uuid).first()   # same for labels, messages, rules
```

Returns mail account UUIDs owned by the user. Use for filtering messages: `MailMessage.objects.filter(account_id__in=account_ids, ...)`. Never compare `obj.account.owner` with the user in a view: start from the `user_*` queryset, so a row of another user's account and a missing row both come back as `None`.

#### Calendar - `workspace.calendar.queries`

```python
from workspace.calendar.queries import (
    reachable_calendars, undeclined_events, visible_calendar_ids, visible_calendars, visible_events_q,
)
from workspace.calendar.services.event_listing import EventListing, find_occurrence

# For calendar-level queries - all visible IDs (owned incl. external + subscribed):
cal_ids = visible_calendar_ids(user)

# The same calendars as one queryset, what the API lists and reads one from:
calendars = reachable_calendars(user)

# For UI display - split owned (excl. external) / subscribed querysets:
owned, subscribed = visible_calendars(user)

# For event-level queries (owned calendars + subscribed calendars + event membership):
events = Event.objects.filter(visible_events_q(user), title__icontains=query)
events = undeclined_events(events, user)      # without the invitations the user declined

# What a person sees over time, recurring series expanded into occurrences:
rows = EventListing(user, start=window_start, end=window_end)[:1000]   # each row has .data

# One event, or with a slot one occurrence of a series - None when out of reach:
occurrence = find_occurrence(user, event_uuid, original_start)
```

An occurrence changed on its own is a row with its own invitees: `EventListing` and `find_occurrence` only show it to someone who can see that row, so a person invited to the series and taken off one occurrence finds its slot empty. Never draw the exceptions of a visible series without asking `visible_events_q` again.

#### Files - `workspace.files.queries`

```python
from workspace.files.queries import (
    accessible_files_q, can_access, get_permission, owned_files_qs, owned_share_links,
    reachable_files, reachable_hits, restorable_files_qs, tree_files_qs, user_files_qs,
    user_group_files_qs,
)

# All accessible files (owned + group + shared) - returns Q filter, does NOT filter deleted_at:
q = accessible_files_q(user)

# The live nodes the user can open, as a queryset: what the API lists and reads one from.
qs = reachable_files(user)

# The same nodes for a full-text search (mine=True: user_files_qs), access asked of each match:
qs = apply_fulltext(reachable_hits(user, mime_type="text/markdown"), query, index=FILES_FTS)

# Personal files only (owned, non-deleted, no group):
qs = user_files_qs(user)

# Nodes the user owns and still manages (personal + group nodes of groups they are still in), deleted_at NOT filtered:
qs = owned_files_qs(user)

# Public links the user manages: those of the live nodes they own (not a shared file's, not another member's):
links = owned_share_links(user)

# Trashed nodes the user may restore (personal + every node of their groups), deleted_at NOT filtered;
# trash_permission(user, file_obj) is get_permission with EDIT on the group's trashed nodes for its members:
qs = restorable_files_qs(user)

# Group files only (non-deleted, from user's groups):
qs = user_group_files_qs(user)

# Both: the live nodes of the user's trees, personal and groups', what they may change short of a share:
qs = tree_files_qs(user)

# Single-file permission check - returns FilePermission (MANAGE/EDIT/WRITE/VIEW) or None:
perm = get_permission(user, file_obj)

# Quick boolean access check:
if can_access(user, file_obj):
    ...
```

#### Projects - `workspace.projects.queries`

```python
from workspace.projects.queries import get_project_role, project_users, user_project_ids

# Projects the user can access (active membership OR attached auth.Group):
project_ids = user_project_ids(user)

# Admin-only narrowing (group access never grants admin):
admin_ids = user_project_ids(user, role='admin')

# Single-project role check - returns 'admin', 'member', or None:
role = get_project_role(user, project)

# Reverse direction - all users who can access a project (members + group members):
users = project_users(project)
```

Task-level queries filter with `project_id__in=user_project_ids(user)` - see `assigned_open_tasks` in the same module for the canonical pattern (it also excludes archived projects and done statuses).

#### Photos - `workspace.photos.queries`

```python
from workspace.photos.queries import (
    ALL, MINE, SHARED, contributable_among, has_shared_photos, hidden_entries, hideable_among,
    library_among, library_files, library_groups, library_hits, library_tags, media_among,
)

files = library_files(user)          # the user's personal analyzed photos and videos, as live File rows
files = library_files(user, SHARED)  # photos other people shared with the user (directly, via a group or a project)
files = library_files(user, ALL)     # every photo the user can open (files.queries.accessible_file_ids)
files = library_files(user, group)   # one group's folder; empty for a group the user is not in
tags = library_tags(user, scope)     # the user's tags carried by a photo in scope, with photo_count
groups = library_groups(user)        # the user's groups whose folder holds a photo
shared = has_shared_photos(user)     # whether the Shared with me tab has anything to show
hits = library_hits(user)            # library_files(user, ALL) for a full-text search (mine=True: the personal ones)
hidden = hidden_entries(user)        # the photos, videos and folders the user hid and can still open, as HiddenFile rows

# A request about the files it names checks those rows alone, never the whole library:
files = library_among(user, uuids)        # library_files(user, ALL) among uuids
media = media_among(user, uuids)          # the same, hidden ones included, each carrying is_hidden
rows = hideable_among(user, uuids)        # the photos they can open and the folders of their own tree, as a list
files = contributable_among(user, uuids)  # what an invited album member may add: their own and their groups'
```

What the user hid from their library is out of every scope unless `hidden=` asks for it: `True` for it alone, `None` along with the rest. `GET /api/v1/photos/media` lists `library_files(user, scope, hidden=None)` with `with_hidden_flag`, where a filter decides (`filters.listed_media`). `library_files(user, ALL)` reads everything the user can open before anything narrows it: a list starts from it, a request naming files asks a `*_among` helper, whose cost is what it names. The scopes start from the `files.queries` helpers and `FileShare.objects.reaching`, so trashed files drop out and come back on restore without touching their `MediaItem` row, and quarantined files are excluded. A raster image or a video without a `MediaItem` row has not been analyzed yet; it is not in the library. `MediaItem.media_type` tells photos and videos apart, and a video container pinned to the audio viewer (a voice recording) is neither.

A `MediaItem` row carries its file's tree (`owner`, `group`), copied for one purpose: an index holding a library and its capture dates together (`media_item_personal_idx`, `media_item_group_idx`), which a page of the timeline is read from in order instead of sorting the library. The copy is written by the analysis, follows a move in `handlers.follow_moved_photo`, and a row out of step is pending again for the hourly catch-up. It is never read for access: `in_capture_order(user, scope, files)` adds the tree on the `MediaItem` side of a queryset that keeps every condition on the files, so a copy a move has not reached yet keeps a photo out of a page and never shows one. Nor is it a reason to delete a row: `owner` is `SET_NULL`, so an account deleted while a late copy still names it leaves the row with its file, without an owner and pending again. Only a whole library goes through it (the two timeline views, `_paged`): narrowed to a few photos (favorites, a tag, a person, the hidden ones), SQLite without statistics walks the index past every other photo where it should start from the filter.

Albums have their own helpers in the same module:

```python
from workspace.photos.queries import album_files, get_album_role, reachable_album, user_albums

albums = user_albums(user)                # personal albums + the user's groups' albums
album = reachable_album(user, album_uuid) # the album or None - 404 on None
role = get_album_role(user, album)        # 'owner' | None
files = album_files(user, album)          # its items the user can open, as live File rows
```

`album_files` is `library_files(user, ALL)` narrowed to the album's items, so an item whose file was trashed, quarantined or stopped being shared with the viewer drops out instead of leaking through the album. Album writes are gated by `AlbumActionRegistry` (`POST /api/v1/photos/albums/available-actions`).

#### Vault - `workspace.vault.queries`

```python
from workspace.vault.models import VaultEntry, EntryField, VaultFolder, VaultTag
from workspace.vault.queries import (
    accessible_entries_q, accessible_entry_fields_q, accessible_folders_q, accessible_tags_q,
    active_identity, get_vault_role, reachable_vault, user_vault_ids, visible_folders, visible_tags,
)

vault_ids = user_vault_ids(user)              # vaults the user can open
vault = reachable_vault(user, vault_uuid)     # the vault or None - 404 on None
role = get_vault_role(user, vault)            # 'owner' | 'member' | None
qs = VaultEntry.objects.filter(accessible_entries_q(user))  # does NOT filter deleted_at
fields = EntryField.objects.filter(accessible_entry_fields_q(user))   # trashed entries included
folders = VaultFolder.objects.filter(accessible_folders_q(user))  # every vault, not just one
tags = VaultTag.objects.filter(accessible_tags_q(user))           # every vault, not just one
folders = visible_folders(user, vault)        # empty queryset when the vault is out of reach
tags = visible_tags(user, vault)              # empty queryset when the vault is out of reach
identity = active_identity(user)              # the user's finished AccountIdentity, or None
```

`accessible_entries_q` does not filter `deleted_at` - the trash is a legitimate view, and the caller decides.

`active_identity` excludes a pending `AccountIdentity`: `POST /api/v1/vault/account` created the row but the browser never came back with the sealed private keys, so the account can seal nothing and open nothing yet. A write that needs one answers 409 (`require_identity` in `vault/views/context.py`).

**A vault record is signed whole, and the server cannot sign.** A vault, a folder, a tag and an entry each carry `metadata_sig`, the browser's signature over their own attributes, so every change of a signed attribute arrives re-signed. That shapes the vault's writes:

- An update (`PATCH`, and `PUT` on an entry) carries the fields that change and, always, two signatures: `expected_sig`, the one the record was read with, and `metadata_sig`, over the record as it will be stored. The service refuses the write once the row no longer carries `expected_sig` (409, `services/records.py::expect_signature`), lays the body over the stored columns, rebuilds the payload from them and verifies (`verify_signature`), then writes where the row still carries that signature (`store_signed`). `metadata_sig` alone is no precondition: two clients changing the same field each sign a record the server would accept, and the second would silently replace the first.
- Never verify bytes the client chose, and never store a column the payload was not rebuilt from.
- Deleting a folder or a tag changes the entries that held it, so they travel re-signed with the deletion, in the batch (`POST /api/v1/vault/folders/batch`, `/tags/batch`, `data.entries`), and all of it lands in one transaction (`services/removals.py`). A plain `DELETE` only takes a folder or a tag no entry uses, and answers 409 otherwise.
- A folder tree and the entries filed in it are checked as a whole (no cycle, no subfolder left behind, every entry of a deleted folder re-signed) and written one row at a time. Every write to what a vault holds - an entry created or changed, a folder or a tag created, a folder moved or deleted, a tag deleted - takes `services/records.py::lock_contents` inside its transaction before it reads. Without it two changes checked side by side put A under B and B under A; taken first, it is also the one lock order, so a move that holds its entry and needs its folder cannot deadlock with a deletion that holds the folder and needs the entry. `vault/tests/test_write_races.py` races them on PostgreSQL, the only place the lock acts.
- The trash is outside the signature: trashing, restoring and destroying an entry are unsigned (`services/trash.py`).
- The wording of a refusal is a literal chosen in `views/context.py` (`refusals()`), never an exception's text and never a value the caller chose.

### Authorization rules - where the helpers are not enough

The helpers above answer "can this user see this row". An audit of every module found a dozen holes where the helper existed but was not asked at the right place, or was asked the wrong question. Each rule below is one of those holes. Before adding or reviewing an endpoint, a viewset action, a WebDAV handler, an AI tool or a Celery task that acts for a user, run the `reviewing-access-control` skill (`.claude/skills/reviewing-access-control/`).

1. **Every identifier from the request goes through an access helper - on create too.** A UUID in a body field, a query param, a serializer `PrimaryKeyRelatedField` or a tool argument names a row the caller may not reach. A `ModelSerializer` FK defaults to `Model.objects.all()`, so `parent`, `group`, `calendar`, `project` are accepted as-is unless something checks them. Validation written for the update path (`validate_move_target` on a move) does not run on create: `POST /api/v1/files` dropped files into another user's private folder that way, and `GET /api/v1/events?calendar_ids=` listed every event of any calendar whose UUID leaked. Narrow the queryset, or check in `validate()` through the module helper - for a collection filter, intersect with the visible set rather than trusting the list.
2. **Being in the room is not being allowed to act.** Membership (`get_active_membership`, a project role, a group) answers "may read", not "may change someone else's thing". Rewriting another member's agent goal, clearing every member's messages, or adding a bot the caller cannot use were all open to any member. Decide per action who may do it (creator, admin, owner) and put that decision in a service helper (`can_manage_bot_task`, `can_clear_conversation`), never inline in the view.
3. **Ownership is not access when the row lives in a shared space.** `owner_id == user.id` is not MANAGE on a group node once the owner has left the group: a former member kept downloading, sharing and linking what others added below their folder. Any shortcut on the owner must still apply the space's membership rule (`get_permissions_bulk`, `owned_files_qs`), and leaving the space must revoke what the user handed out there (links, shares).
4. **The action registry is a write-path gate, not a menu filter.** `ActionRegistry.is_available()` (files, projects, vault) is the source of truth for every path that performs the action - REST, WebDAV, AI tools, bulk endpoints - not only for the context menu that hides it. Group root folders could be moved and trashed through `PATCH`/`DELETE` and WebDAV because only the UI asked `CutAction`/`DeleteAction`; a quarantined file came out unblocked through copy. Enforce the rule in the service (`tree.move` refuses a group root) so that every entry point inherits it.
5. **Deferred work re-checks access when it runs.** A scheduled message, an agent goal, a queued bot reply runs minutes or months after it was authorized, with the creator's identity and their mail, files and calendar. Check at run time that the user is still active, still a member, still allowed to use the bot (`ai/services/bot_access.py run_refusal`), and stop the job instead of running it when they are not.
6. **Never serialize someone else's credential.** A token that proves who you are (`voter_token` of a poll guest, a share password, a push subscription key) is the caller's to know about their own row only. Poll payloads listed every guest's token, which let anyone with the link impersonate them. Mark the caller's rows with a flag (`is_mine`), keep the credential in an HttpOnly cookie, and never accept it from a query string.

7. **A row the caller cannot see answers exactly like a row that does not exist.** Same status code, same body, same side effect - on a single-row endpoint and inside a batch alike. Otherwise the answer is an oracle: anyone holding a UUID learns whether it is a file of a folder they left, or an item of an album they cannot see. Photos shipped three of them. Reordering an album answered 204 for a hidden item and 400 for an unknown one. Removing items answered 403 to a contributor, or removed the item for a manager, where an unknown UUID got `{"removed": 0}`. Unhiding listed in `still_hidden` the files of a group folder the caller had left. So narrow the request to the visible set **before** deciding anything (`visible_item_ids`, `hideable_among`, the module helper), then treat what fell out as unknown. That means ignoring it where unknown UUIDs are ignored, and refusing the batch with the same 400 and the same message where they are refused. Use a 404 for a single row, or the same 400 a nonexistent UUID gets (`FileSerializer` raises `unreachable("parent")` for a parent the caller cannot write into). Never a 403 that only an existing row can earn. The regression test sends the hidden UUID and a fresh `uuid4()` and asserts the two responses are equal, `(status_code, content)` against `(status_code, content)` (`photos/tests/test_album_api.py::InvisibleItemsAnswerLikeAbsentOnesTests`). It does not assert that the hidden one is refused.

### User Settings - always go through `workspace.users.services.settings`

Per-user preferences live in the `UserSetting(user, module, key, value)` model and are wrapped by service helpers that maintain a **5-minute cache** on reads and **invalidate that cache on every write**. Never touch `UserSetting.objects` directly from views, serializers, tasks, or other services - the cache will go stale and subsequent reads will silently return the previous value until the TTL expires or the process restarts.

```python
from workspace.users.services.settings import (
    get_setting, set_setting, delete_setting, get_module_settings,
)

# Read with default (cached, 5-min TTL):
unit = get_setting(user, 'dashboard', 'temperature_unit', default='celsius')

# Write (updates DB AND invalidates cache):
set_setting(user, 'dashboard', 'temperature_unit', 'fahrenheit')

# Delete (DB row removed AND cache invalidated):
delete_setting(user, 'dashboard', 'temperature_unit')

# Read all keys for a module at once (cached 5 min, invalidated on any set/delete in that module):
prefs = get_module_settings(user, 'dashboard')
```

**Rules:**
- Never call `UserSetting.objects.create/update/delete/update_or_create` from application code - use `set_setting`/`delete_setting` instead. Raw ORM bypasses the cache invalidation and causes "F5 reverts my setting" bugs.
- Within a request, each `(user, module)` is read from the cache once: `SettingsReadOnceMiddleware` wraps the view in `read_once()`, so the middlewares, context processors and view reading the same module cost one round trip to Redis, not one each. A write through the service drops what the request read, so it reads its own writes back; a raw ORM write is not even seen by the rest of the request. Outside a request (a Celery task, a streaming body) every read reaches the cache, so a long-running reader sees changes made elsewhere. Each read hands back a copy: changing the dict a read returned changes no later read.
- The REST endpoint `PUT/DELETE /api/v1/settings/<module>/<key>` already delegates to these helpers - new UI that toggles a setting should just call it through `window.saveUserSetting(module, key, value)` (`core/static/core/js/user_settings.js`, loaded by `base.html` on every page), which rejects when the server refuses the value so the caller can roll back; the rejection carries the response as `error.response` when there was one. `window.saveUserSettings(module, values)` writes several keys of a module in one request. `window.deleteUserSetting(module, key)` removes one, so its readers get their default back. The public share pages load the helper too (`files/ui/shared_base.html`). Never hand-write the `fetch`. It only writes a setting its module declared - see below.
- A test needs no `cache.clear()` of its own. Django's `LocMemCache` is process-global and a rolled-back transaction leaves it as it was, while user ids repeat from one test to the next, so `TEST_RUNNER` (`workspace/test_runner.py`) empties every in-memory cache before each test: a setting or a kept figure written by an earlier test is never read by the next.

#### Declaring a setting - each module owns its own, in `user_settings.py`

The settings API writes a key only when the module it belongs to declared it. A module describes its settings in `workspace/<module>/user_settings.py`, as a DRF serializer with one field per key, and registers it from its `AppConfig.ready()`:

```python
# workspace/photos/user_settings.py
class PhotosSettings(SidebarSettings):                 # SidebarSettings adds sidebar_collapsed
    tile_size = serializers.IntegerField(min_value=1, max_value=5)
    tile_shape = serializers.ChoiceField(choices=TILE_SHAPES)
    import_folder = serializers.UUIDField(read_only=True)   # written by the server only

# workspace/photos/apps.py, in ready()
user_settings_registry.register("photos", PhotosSettings)
```

`workspace/users/settings_registry.py` holds the registry and `write_settings(user, module, values)` (`users/services/settings.py`) is the one function a client's values go through: it checks them against the fields, stores what the fields made of them, and writes nothing when one is refused. `users` knows no module's rules, and never grows an `if module == ...`.

- **A new setting is a new field**, in the module that owns it, with the tightest type that fits: `ChoiceField` over the definition the reader already uses (`NOTIFY_MODES`, `Level.choices`), bounded `IntegerField`, `max_length` on every string and list. A setting nobody declared answers 404, and a page writing it with a fire-and-forget `fetch` never notices: `core/tests/test_user_settings.py` scans the scripts, templates and services and fails on any key they use that no module declares.
- **A setting the server writes is `read_only`** (`has_avatar`, `last_project`, `import_folder`): declared so a module's keys are all in one place, refused when a client sends it. `set_setting` itself checks nothing - it stores a value the server computed.
- **Null is unset.** A `null` value removes the row, in a single write and in a bulk one, so a reader's `default=` applies. No field takes `allow_null`.
- **Several options sent as one object** (a module's `preferences`) are a nested `Preferences` serializer. A write replaces the object; an option the schema does not declare is left out rather than refused, because an object stored before an option was retired still carries it.
- **A reader still falls back to its default** on a value it cannot use: rows written before a rule existed are still in the database.
- A module's settings are tested in its own `tests/test_user_settings.py`, on `SettingsApiTestCase` (`users/tests/settings_api.py`): `assertAccepts(key, values)` and `assertRefuses(key, values)`.

### Dates and timezones - every user has their own

Users of the same instance live in different timezones (`core` / `timezone`, read with `get_user_timezone(user)`), and the server runs in UTC. A date computed in the wrong zone is off by one day for part of the world and right for the rest, so it passes every test written in UTC and every manual check made from Paris. An audit found some twenty of these across calendar, AI, projects, mail and chat; each rule below is one of them.

**Which zone is active.** `TimezoneMiddleware` activates the user's zone for an HTTP request (for a token, which DRF reads inside the view, the authentication class of `users/authentication.py` does, language included), so `localdate()`, `localtime()`, `|date`, `__date` and `TruncDate` are the viewer's there - and only there. Celery tasks, AI tools (the bot runs in a worker), SSE generators, push and mail texts run in **UTC**. Anything that reads "today", formats a time or cuts a day outside a request takes the zone explicitly: `get_user_timezone(user)`, or `get_user_timezones(user_ids)` for a fan-out.

```python
today = timezone.localdate(timezone=get_user_timezone(user))   # ✅ in a task or a tool
when = event.start.astimezone(tz).strftime("%Y-%m-%d %H:%M")   # ✅ what the model reads
today = timezone.localdate()                                   # ❌ UTC in a worker
```

**Rules:**

- **Never `now().date()`, `date.today()`, `datetime.now()`.** The first two are the UTC date, the last a naive server time.
- **A computation for user B uses B's zone, not the actor's.** A reminder, a notification text, a settle that clears every recipient's rows: the active zone is the actor's. When one decision has to hold for several users at once, judge it where it is safe for all of them - `earliest_local_date()` (`common/datetimes.py`) is the oldest date anyone has today.
- **A cron "every morning" is hourly and per user.** A single `crontab(hour=7)` is 7:00 UTC: the afternoon in Tokyo, the night before in Los Angeles. Run hourly and pick the users whose local hour it is (`calendar.notify_today_events`, `projects.notify_due_tasks`).
- **Naive values are anchored in the user's zone, never assumed UTC and never left naive.** A naive and an aware datetime do not even compare (`TypeError`), and the `except` around it turns the bug into silence. Typed or model-written strings go through `parse_local_datetime(value, tz)`; an LLM structured output or a stored rule value that may lack an offset gets `replace(tzinfo=user_tz)`.
- **Day windows are built in the zone the database truncates in.** `local_date_range(date_from, date_to, tz)` for `[start, end)` bounds; buckets compared to `TruncDate`/`TruncWeek` values are built from `localdate()` in the same zone, with that `tzinfo=` passed to the truncation.
- **Weekdays and month days of a recurrence are the user's**, with or without a time of day: "every Monday" from Tokyo starts on Sunday in UTC.
- **A `DateField` is a calendar day, not an instant.** Compare it with the local date of whoever it is for (`due_date > localdate(timezone=tz)`), never with a UTC date.
- **Text for a model or a user names the zone or is local.** A bare `dt.strftime(...)` or `dt.isoformat()` of a stored value is UTC, which the model presents as local time.

#### All-day events are day labels, not instants

`Event.start`/`end` of an all-day event are stored at **UTC midnight of the day they name** (`calendar/services/timezones.py`). The UTC date *is* the day, for every reader. Treating that value as an instant is the most common bug in the module:

```python
label = all_day_label(local_today)                    # ✅ the stored value of that day
day = event.start.astimezone(UTC).date()              # ✅ the day an all-day event is on
timezone.localtime(event.start).date()                # ❌ the previous day west of UTC
Event.objects.filter(start__lt=local_end, end__gt=local_start)  # ❌ yesterday's all-day
                                                      #    event overlaps 00:30 in Paris
```

- **Reading:** an all-day value is shown as its UTC date - `EventSerializer` sends it date-only (`"2026-08-05"`), the frontend formats date-only values in `'UTC'`, Python reads `.astimezone(UTC).date()`. Never `localtime()`, `|date` or `astimezone(user_tz)` on it.
- **Comparing with someone's day:** match the label of their local date (`all_day_label(today)`), not the instants of their local day. Timed and all-day rows take two separate conditions; `get_upcoming_for_user` and `check_availability` are the worked examples.
- **Writing:** a date typed or extracted for an all-day event is anchored on **its own date** (`all_day_label(value.date())`), never through `normalize_all_day`, which takes the UTC date - local midnight east of UTC is the previous UTC day.
- **Ordering:** an all-day event sorts at the start of its day *in the reader's zone*, not at its storage instant, or a west-of-UTC reader sees tomorrow's all-day event among tonight's.
- A bare-date `UNTIL` (bounded all-day series) stays a `date` end to end; it is not midnight UTC.

#### Frontend

- The user's zone is the configured one (`<html data-timezone>`), not the browser's: a laptop travelling with its owner keeps the setting. `window.getUserTimeZone()`, `window.userTzDayKey(date)` for "today", `window.wallClockToIso(value, tz)` / `window.isoToWallClock(iso, tz)` for every `datetime-local` input. Never `new Date(value)` on an input value, `getHours()`/`getDate()`, `toISOString().slice(0, 10)` for "today", or `toLocaleDateString` without `timeZone`.
- A date-only string (`'YYYY-MM-DD'`) parses as UTC midnight: format it with `timeZone: 'UTC'`.

#### Tests

A timezone bug only shows outside UTC, so its regression test pins a zone on the side where the naive code breaks: east of UTC (Paris, Tokyo, Auckland) for "yesterday leaks into today", west (New York, Los Angeles) for "today ends early". Freeze the clock (`patch("django.utils.timezone.now", ...)`, set before any DB write) at an hour where the local and UTC dates differ, and set the user's zone with `set_setting(user, "core", "timezone", ...)`. Two gotchas:

- A stored datetime is **UTC when loaded from the database**. A test that hands a model a `tzinfo=TOKYO` value directly exercises a path production never takes - convert with `.astimezone(UTC)` first.
- `APIClient.force_authenticate` sets the user after the middleware ran, so the request runs in **UTC**, not the user's zone. A test about the request's active zone logs in with `force_login`.

### Logging - sanitize user-controlled values with `scrub()`

Any value taken from request data, request headers, URL path/query, filenames, DB rows that originated in user input (a stored push-subscription endpoint, a free-text title, an email/domain, etc.), or third-party API responses **must** pass through `scrub()` before reaching a `logger.X(...)` call. This prevents log injection (CWE-117): without it, `\r\n` in user input forges fake log lines and breaks SIEM parsers.

```python
from workspace.common.logging import scrub

logger.info("Autodiscover failed for domain %s", scrub(domain))
logger.warning("Push failed for %s: %s", scrub(sub.endpoint[:60]), e)
logger.exception("Activity provider '%s' failed", scrub(source))
```

**Rules:**

- Sanitize at the logger call site even when the value looks "safe" (a validated UUID, an enum slug, an email that passed `EmailField`). Validation runs at the view boundary, but the same value flows through Celery tasks, signals, and services to loggers far from where it was checked. CodeQL traces taint, not validation - the `py/log-injection` alert fires regardless.
- Never log full request bodies or headers. If you must, scrub them.
- Internal/system values that never touched user input (settings keys, hard-coded enum members, `__name__`, computed counts) don't need `scrub()`. Apply it to the *tainted* fields, not the whole format string.
- The helper lives in `workspace/common/logging.py`. The `str(...).replace('\r','').replace('\n','')` chain inside is the exact form CodeQL recognizes as a sanitizer for `py/log-injection` - do not refactor the replaces away or wrap them in another helper.

**Secrets are a separate concern.** `scrub()` stops log injection; it hides nothing. Fields whose
*name* marks them secret - `password`, `secret_key`, `session_key`, anything prefixed `wrapped_` or
`encrypted_`, anything suffixed `token` or `_encrypted` - are redacted by
`workspace/common/redaction.py`, on the console log handler and on
`DEFAULT_EXCEPTION_REPORTER_FILTER`. Extend that catalogue rather than remembering not to log a
field. Names that describe a secret without holding one (`has_password`, `password_verified`,
`claim_token`) and public key material (`sig_public`) are deliberately left legible. It does not
reach access logs (`django.server` and gunicorn own theirs), so never put a secret in a URL.

Name matching cannot reach a frame's locals either - the local holding a wrapped key is called
`data`, not `wrapped_kex_priv` - so **a view handling secrets must declare it**. On a JSON API that
means `@sensitive_variables()`: `@sensitive_post_parameters` cleanses `request.POST`, which a JSON
body leaves empty. It is still worth keeping, because the default parser list also accepts a
form-encoded body, and on that request it is the only thing standing between the field and the
technical 500 page. `workspace/vault/views/account.py` is the worked example.

### Substring search - `__ficontains`, never `__icontains`

A search box that matches a column by substring uses the `ficontains` lookup from `workspace/common/folding.py`, registered on every `CharField` and `TextField`. It folds case and accents on both sides, in the database: `title__ficontains="reunion"` finds "Réunion", and `"élodie"` finds "ÉLODIE". A plain `__icontains` does neither on SQLite (`LIKE` only folds ASCII case) and ignores accents on PostgreSQL, so the same query finds a note through the full-text index and misses the conversation next to it.

```python
qs.filter(Q(title__ficontains=q) | Q(description__ficontains=q))
qs.annotate(folded=Fold("name"))   # the folded value itself, when one is needed
```

- It compiles to `lower(f_unaccent(...))` on PostgreSQL and to a `fold_text` function registered on every SQLite connection. No index serves it - it scans, like the `icontains` it replaces. A hot, short field can keep a folded shadow column instead (`Person.search_text`, folded with `fold_text`).
- Exact matches on identifiers (`username__iexact`, an email, a slug) are not searches: leave them alone.

### Long `__in` lists - any size, nothing to do at the call site

`field__in=values` binds one parameter per value, and SQLite refuses a statement carrying more than its build allows: 32766 by default (the SQLite a `uv`-managed Python embeds, the image's included), 250000 with Debian's library. A list sized by the data - every message of a folder, every file of a tree, every recipient of a fan-out - gets there on a large account and nowhere else, so no test and no manual check sees it. Mail sync shipped it: a folder past that size failed its flag reconcile on every pass.

`workspace/common/in_lists.py` gives Django's own `In` lookup a form of its own on each database, bound once when `common` loads. A long list goes to the database as **one** parameter and takes the same indexes as the placeholders it replaces: a JSON array SQLite reads back with `json_each`, an array PostgreSQL compares with `= ANY`. It applies to every `__in` there is: filters, excludes, updates, related fields, `prefetch_related`, the admin, third-party apps. PostgreSQL has no limit to stay under while Django inlines its parameters (client-side binding, the default this project keeps); there the array is about cost, one array being cheaper for the driver to format and for the server to plan than thousands of placeholders (15 to 35% off a 30000-value query).

```python
MailMessage.objects.filter(folder=folder, imap_uid__in=uids).update(is_read=True)   # any number of uids
```

**Rules:**

- Write `__in` and pass the whole list. Never cut a list with `itertools.batched` to keep it under the limit: the result stays one queryset to order, count, update or delete, where batches have to be merged by hand. Batching remains right when the work itself is what must be cut - an IMAP command, a blob operation per item, rows loaded into memory, a transaction to keep short.
- On SQLite it takes over a list of text or integer values on one column, longer than 1/64 of the connection's limit. UUIDs, dates and datetimes are text there, so they are covered. Floats, booleans, binary values, a composite key and a list holding expressions keep one placeholder per value, and the limit with them.
- On PostgreSQL it takes over a list of more than 1023 integers or UUIDs, or of text for a text column. An array is typed by its elements where a lone placeholder takes the column's type, so text for any other column (`inet`, a date) keeps its placeholders, as do a list holding an integer past the size of its column and every other value type.
- It covers `__in` and nothing else. A statement that grows with its input another way still meets a limit: a raw query with one placeholder per value, and above all a chain of `Q(...) | Q(...)` built in a loop, which SQLite refuses past **1000** terms (`Expression tree is too large`), long before the parameter limit. To match rows on two columns at once, narrow by each column with its own `__in` and pair the results in Python (`photos/services/album_revocation.py::_made_by`); its regression test lowers that limit with `sqlite_expression_depth(n)`, next to `sqlite_parameter_limit`. `bulk_update` is the one other case handled centrally, see below.
- The regression test of such a path lowers the limit rather than creating 32766 rows: `sqlite_parameter_limit(n)` from `workspace/common/tests/parameter_limit.py`, wrapped around the call under test only.
- It leans on two internals of Django's lookup (`rhs_is_direct_value`, `batch_process_rhs`). `common/tests/test_in_lists.py` fails if a Django upgrade moves them; fix `in_lists.py` then, never the call sites.

**`bulk_update` is rewritten once, never pass a `batch_size` for the limit or for speed.** `workspace/common/bulk_update.py` wraps `QuerySet.bulk_update`, and every caller keeps writing `bulk_update`. Plain values go out as one `UPDATE ... FROM (VALUES ...)` through `django-fast-update`: a single pass over the rows, where Django writes a `CASE` holding one `WHEN` per object and per field, whose cost is the square of the batch. 12000 rows on three fields take 0.2 s instead of 3.5 s on SQLite, 0.6 s instead of 4.2 s on PostgreSQL. What that form cannot express stays with Django's own - a value that is an expression (`F()`), an object listed twice, a model spread over several tables, a queryset that is filtered or sliced - and there the wrapper sizes the batches: 500 objects per statement unless the caller names a `batch_size`, and never more than the statement really binds. Django sizes them wrong twice: as wide as the database allows, which on PostgreSQL is every object in one statement (four minutes for those 12000 rows), and as if an object bound one parameter per field plus two where it binds two per field plus one, which overran SQLite's limit from 6553 objects on three fields. `common/tests/test_bulk_update.py` holds a test that fails the day Django counts its parameters right.

### The trash column - a query on `File` starts from the user's rows, never from `deleted_at`

Nearly every row of `files_file` is out of the trash, so `deleted_at IS NULL` narrows nothing, but SQLite does not know that. Without statistics on the table (`sqlite_stat1`, written by `ANALYZE` - the maintenance pass runs a plain `PRAGMA optimize`, which only analyzes the tables its own connection used), the planner takes the condition for the most selective one and starts the query from the single-column `deleted_at` index. With statistics it may scan the table instead. Either way the query reads every live file of the instance, every user's, to keep the few it was about. Its cost follows the size of the instance, not the user's data, so a dev database and the whole test suite never show it. The photos sidebar shipped it on every page: 2 s on an instance of 365k files, 0.18 s once fixed. `accessible_file_ids`, `_live_among`, `photos.queries._opened` and the files graph had each been rewritten for it before.

The trap is a query that reads `File`, directly or through a subquery, and tests `deleted_at` next to conditions SQLite cannot rate as narrower: a `pk__in` list or subquery, a join from another table (`file__deleted_at__isnull=True`), a `file_id__in=` a queryset of files. A filter that pairs `deleted_at` with the user on a composite index (`owner`/`deleted_at`, `group`/`deleted_at`) is safe: that is what those indexes are for.

```python
# ❌ plans from the deleted_at index: every live file, to find the few named
File.objects.filter(pk__in=shares.values("file_id"), deleted_at__isnull=True)
AlbumItem.objects.filter(file_id__in=live_media, album__in=albums)

# ✅ driven from the user's rows, each file looked up by its key
AlbumItem.objects.filter(Exists(live_media.filter(pk=OuterRef("file_id"))), album__in=albums)
File.objects.filter(pk__in=_live_shares(shares).values("file_id"))
```

**Rules:**

- Start from what is the user's - their shares, albums, groups, tree - and reach the files by key: a correlated `Exists(files.filter(pk=OuterRef("file_id")))`, or one question per row with `OuterRef("pk")` (`photos.queries.library_groups` asks group by group). Narrowing the list first (`pk__in=` an album's items) does not change the plan.
- Test the trash where it cannot drive the plan: inside each arm of a UNION, next to the owner or the group (`accessible_file_ids(user, include_deleted=False)`, never `deleted_at__isnull=True` on the outer query); through an expression on rows read from another table (`files.queries._live_shares`); in Python on rows a request named by key (`_live_among`, `photos.queries._opened`).
- A full-text search starts from its matches, and any equality on an indexed column of the searched table (`mime_type`, the owner, `deleted_at`) looks like a better start to SQLite without statistics. Those conditions go inside `reachable_hits(user, **narrowed)` or `library_hits(user)`, which ask them of each match by its key, never on the queryset handed to `apply_fulltext`; the parent of a hit is prefetched, not joined. `core/tests/test_search_plans.py` reads the plan of every provider of the palette.
- Reach for the access helpers first (`shared_files_qs`, `accessible_file_ids`, `user_files_qs`, `user_group_files_qs`): they already avoid it.
- A query that reads files is tested on its plan, not on a query count or a timing. `instance_walks(run)` from `workspace/files/tests/plans.py` runs the call, explains every `SELECT` it made and returns the steps that scan `files_file` or read it from the `deleted_at` index: assert it returns nothing. Keep a control test next to it that runs the old shape and sees the walk, so the assertion is known to bite (`photos/tests/test_library_plans.py`, `files/tests/test_request_cost.py::SharedFilesPlanTests`). The test database has no statistics, which is the case that breaks.

### Indexes - one that starts another is a copy to write, not always one to drop

A foreign key brings its own index, and an index on `(file, -created_at)` starts with the same column: every insert then writes both, about one page of WAL each. When a new index starts with a foreign key's column, the foreign key takes `db_index=False`. A `models.Index` on that column alone is the same index a second time: leave it out. `core/tests/test_redundant_indexes.py` fails on an index that is the start of another one and is not on its lists, and on a foreign key without an index that nothing else serves.

Dropping one that has been there is another matter, because on SQLite `(a)` is more than the start of `(a, b)`. Every index ends with the rowid, so it is really `(a, rowid)`:

- A full-text search in one conversation, folder or account looks each match up by `a=? AND rowid=?`. Only the narrow index can: without it the search reads the whole folder (3,000 steps became 518,000).
- It reads the rows in the order the table stores them. `(a, b)` does too when `b` grows with the insertions (`created_at`), and jumps around the table when it does not (`size`, `updated_at`): the same plan, the same steps, four times the pages.

**Rules:**

- Compare the plans **and the pages read**, on a large database, with the statistics of `ANALYZE` and without: SQLite chooses differently in each. The queries the tests make are not enough, combine the filters of the lists that read the table.
- Drop the index alone: `RunSQL("DROP INDEX ...")` in a `SeparateDatabaseAndState` whose state operation is the `AlterField` (`files/migrations/0087_drop_fileevent_file_index.py`). A plain `AlterField` has SQLite rebuild the table, which takes its full-text triggers away, and PostgreSQL create the foreign key again.

### Prefetch - a page view opts in with `@prefetchable`, never by default

`base.html` renders Speculation Rules (`{% speculation_rules %}`): hovering a link to a prefetchable page downloads it ahead of the click. The view therefore runs for someone who may never open the page, so only views marked `@prefetchable` (`workspace/common/prefetch.py`) take part. The decorator is the only list: the rules name the paths of the marked routes without a parameter (walked from the resolver, reversed with `reverse()`), and `PrefetchGateMiddleware` refuses a speculative request (`Sec-Purpose: prefetch`) for any other view with a 403, before it runs. Never mirror the list on links or in a template.

```python
@prefetchable
@login_required
def index(request): ...
```

- Mark a view only when a visit leaves nothing behind: no "last opened" setting (`projects.overview` records one, so `/projects` is not marked), no mark-as-read, no activity entry, no task sent. Idempotent first-visit setup is fine. `core/tests/test_prefetchable_views.py` visits every marked route as a prefetch and fails on any write or task; a marked route with a parameter needs a case in its `PARAMETER_CASES`, keyed by URL name.
- A view that redirects is only worth marking when its target is marked too: the browser follows the redirect as a prefetch, and the gate refuses it.
- Prefetch only, never prerender: a prerender runs the page's scripts, and the gate always refuses it.
- A route with a parameter is never in the rules (naming it would take a URL Pattern regex): marking its view only lets it answer a prefetch, and the no-write test still visits it.
- Links alpine-ajax intercepts (`x-target`, `x-target.push`, `x-target.replace`) are left out of the rules: their click never navigates.
- A page under its own `script-src` policy (the vault) empties `{% block speculation_rules %}`: the browser refuses an inline rule set there.
- An invalid rule set is dropped by the browser without an error. `core/tests/e2e/test_prefetch.py` checks in a real browser that the click is served from the prefetch.

### Query parameter parsing - never trust raw values from `request.query_params` or `request.data`

Two recurring bugs land here, both because Python's loose typing or Django's deep-cleaning layer surface as confusing 500s instead of clean 4xxs:

**UUID parameters - validate at the boundary.** Passing a raw string straight to `Model.objects.get(uuid=...)`, `filter(uuid=...)`, or `Q(...uuid=...)` lets `UUIDField.to_python` raise `ValidationError` deep inside Django's cleaning layer. The surrounding `except Model.DoesNotExist` does **not** catch it - the exception escapes the view as a 500. Use `workspace.common.uuids.parse_uuid_or_none` instead:

```python
from workspace.common.uuids import parse_uuid_or_none

account_id = request.query_params.get('account')
if account_id:
    account_uuid = parse_uuid_or_none(account_id)
    if account_uuid is None:
        return Response(status=status.HTTP_404_NOT_FOUND)  # or 400 for collection filters
    try:
        account = MailAccount.objects.get(uuid=account_uuid, owner=request.user)
    except MailAccount.DoesNotExist:
        return Response(status=status.HTTP_404_NOT_FOUND)
```

When the UUID identifies a single resource (folder, account, label by id), map malformed input to **404** - the resource doesn't exist either way and 404 avoids leaking "format invalid" vs "not found". When it's a collection filter (e.g. `?account_id=` on a search endpoint), prefer **400** so the client sees the bug. URL kwargs declared with the `<uuid:>` path converter (e.g. `path('.../<uuid:uuid>', ...)`) are validated by Django at routing time, so they don't need this helper.

**Boolean parameters - never use Python truthiness on a string.** `if request.query_params.get('unread'):` is wrong: a non-empty string like `'false'` or `'0'` is truthy in Python, so a URL like `?unread=false` *enables* the filter the user is trying to disable. Use `workspace.common.booleans.is_truthy`, which mirrors DRF's `BooleanField.TRUE_VALUES`:

```python
from workspace.common.booleans import is_truthy

if is_truthy(request.query_params.get('unread')):
    qs = qs.filter(is_read=False)
```

Accepted true values: `true`, `1`, `yes`, `on`, `t`, `y` (case-insensitive). Everything else - including unknown strings, empty, `None`, and the false values - yields `False`. That is for a flag read outside a list filter. A boolean list filter is a `BooleanFilter` of the module's `FilterSet`: three states, and a malformed value answers 400 (see *API standard*).

**Rules:**

- Every `objects.get(uuid=<request_value>)` or `filter(uuid=<request_value>)` in a view, AI tool args, or SSE handler must validate via `parse_uuid_or_none` first - unless the value is already typed (DRF serializer `UUIDField`, Pydantic `UUID`, URL `<uuid:>` converter).
- Every `if request.query_params.get('<flag>'):` that gates a filter or feature must use `is_truthy(...)` instead.
- For Pydantic-backed AI tool args, type the field as `uuid.UUID` rather than `str` so Pydantic rejects garbage at the tool-call boundary with a diagnostic error.

### Regular expressions - the last resort, after a library

A regex is fragile and hard to read: it answers the inputs its author had in mind, says nothing about the ones it gets wrong, and the next reader has to run it in their head. Reach for one only when nothing else does the job. In Python and in JS alike, in this order:

1. A string method: `startswith`, `removeprefix`, `partition`, `split`, `rstrip`, `replaceAll`, `endsWith`.
2. The standard library, Django or the browser: `datetime.fromisoformat`, `email.utils`, `urllib.parse`, Django's validators and `urlize`, `URL`, `URLSearchParams`, the DOM.
3. A library the project already depends on, or a helper that wraps one.
4. A new library, under *Dependency licenses*.
5. A regex.

**One exception puts the regex first: a real performance gain, measured.** Reading the links of a 1 MB note takes 12 ms with a pattern and 895 ms through mistune's syntax tree (`files/services/links.py`). The numbers, the size they were taken on and what the pattern misses next to the library go in a comment above it. "A regex is faster" without a figure is not a reason, and neither is a gain nobody would notice on the sizes the code really sees.

**Outside that exception, a structured format is never read with a regex**, not even "just one attribute of it":

| To read | Use |
|---|---|
| HTML | `nh3` to clean it, `html_to_text` (`common/html_text.py`) or `trafilatura` for its text, `lxml` for its elements. In JS, the DOM |
| XML | `parse_xml` (`common/safe_xml.py`), which refuses a DTD whatever the encoding; `lxml` for a document that is not all there or not well formed |
| Markdown | `mistune`: `common/markdown.py` reads the links, the headings and the text off its syntax tree |
| CSS | `tinycss2` |
| A URL, its query, its host | `urllib.parse`, `DomainNameValidator`. In JS, `URL` and `URLSearchParams` |
| iCalendar, vCard | `icalendar` (`Contentline` for a single line), `parse_vcards` (`people/services/vcard.py`) |
| Email addresses and headers | `email.utils`, `email.policy.default` |
| Dates, UTC offsets | `datetime.fromisoformat`, `strptime`, `parse_local_datetime` |
| Phone numbers | `phonenumbers` |

What two such shortcuts cost us:

```python
# ❌ Quadratic: 1.6 s of a request for a chat message whose URL holds 20,000 dots
re.sub(r"[.,;:!?)]+$", "", url)
# ✅ Same answer, no measurable time
url.rstrip(".,;:!?)")

# ❌ Scans bytes for a DTD: the same body in UTF-16 goes through, a CDATA quoting one is refused
re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", body, re.IGNORECASE)
# ✅ The parser knows what a DTD is
parse_xml(body)
```

**A regex that stays** is there for the performance case above, or for a short token no library reads: a marker or a reference of our own (`WEB-12`), the prefix of a file name. Then:

- **It has a name and one definition.** A module-level constant named after what it matches. A second module that needs it imports it, and a frontend that needs the answer gets it from the server (see *Static lists*).
- **It says why it is there**: one comment line naming what was ruled out, when the name does not make it obvious. In Python, one that takes more than a glance to read is written with `re.VERBOSE`, a comment per part.
- **It validates with `fullmatch`**, never `match` with `$`, which lets a trailing newline through.
- **It is linear on hostile input.** `x+$` handed to `search` or `sub` is quadratic on a long run of `x`, and so is an opening delimiter whose closing one never comes (`\[[^\]]*\]`). Time it on a long run of the repeated character, at the largest size the caller lets through.
- **Case is ignored with `re.IGNORECASE`**, never by lowercasing the pattern: `\S` becomes `\s` and the pattern means the opposite.
- **Its tests hold what breaks it**: the delimiter inside a value, an empty match, accents, a trailing newline, not only the example it was written for.

### UUID patterns - the shared helpers, never a hand-written regex

Each language has one definition of what a UUID looks like. Never spell the format into a regex (`[0-9a-f-]{36}`, `[0-9a-f]{8}-...`): every copy accepts a slightly different set of strings, so the same id parses in one place and not in the next.

- **Python, a value on its own** (a query param, a body field): `parse_uuid_or_none` from `workspace/common/uuids.py` - see the section above.
- **Python, a UUID inside a longer string** (a URL, a note's text, a cursor, a DRF `lookup_value_regex`): `UUID_PATTERN` from the same module, interpolated into the regex - `re.compile(rf"/files/({UUID_PATTERN})/content")`, `lookup_value_regex = UUID_PATTERN`.
- **JS**: `isValidUuid(s)` from `common/static/ui/js/uuid.js`. Capture the segment loosely, then check it: `/^\/chat\/([^/]+)\/?$/` and `window.isValidUuid(match[1])`. `base.html` loads `uuid.js` on every page; a page that does not extend it (`files/ui/shared_base.html`) loads it itself, and a JS test loads it next to the script under test (`loadScripts([...uuid.js, ...])`).

### Copying file content between rows - never assign a `FieldFile` directly

When duplicating an existing file/attachment into a new row (chat `save-to-files`, mail `save-to-files`, files `copy_node`, anything similar), **never** assign the source `FieldFile` straight to the destination model's `FileField`. Doing so makes both rows point at the same blob in storage, so deleting the source later silently breaks the destination.

The mechanism: Django's `FileField.pre_save` only invokes `storage.save()` (which generates a fresh storage path) when the value's `_committed` attribute is `False`. `FieldFile` (the descriptor returned for an existing row's `FileField`) carries `_committed=True`, so assigning it as-is is treated as "already in storage, do nothing" - the destination row gets the source's path verbatim.

```python
# ❌ Both rows now share the same blob. Delete the source -> destination orphans.
new_file.content = source.content                         # FieldFile, committed
new_file.save()
```

The fix is to wrap in `django.core.files.File` (or any other non-`FieldFile` `File` subclass: `ContentFile`, `UploadedFile`, ...). Those default to `_committed=False`, so `storage.save()` runs and streams the source via `content.chunks()` (default 64KB blocks) into a fresh path. This handles streaming AND the copy-correctness invariant in one move.

```python
# ✅ Streamed copy into a fresh storage path.
from django.core.files.base import File as DjangoFile

with source.content.open('rb') as f:
    new_file.content = DjangoFile(f, name=source.name)
    new_file.save()
```

**Rules:**

- Always pin this with a regression test that asserts `dest.content.name != source.content.name` after the copy AND that the bytes round-trip. Don't rely on a "content equality" check alone - the buggy version with a shared blob also passes a content check (it's the same blob).
- Wrap the open + save in `try/except (FileNotFoundError, OSError)` whenever copying user-uploaded content. A vanished blob otherwise surfaces as a bare 500 with no breadcrumbs. Mirror the response code of the closest read endpoint (404 for chat / mail attachment paths) and log the path through `scrub()` before re-raising or returning.
- `ContentFile(source.read(), ...)` happens to be _committed=False so it copies correctly, but it buffers the entire file in memory before re-emitting it. For anything that could grow (>1MB), prefer the `DjangoFile(open_stream, ...)` idiom.
- Existing precedent in the codebase: `workspace/chat/views/attachments.py:AttachmentSaveToFilesView`, `workspace/mail/views/attachments.py:MailAttachmentSaveToFilesView`, `workspace/files/services/storage_ops.py:copy_node`.

### Static lists - one definition, everything else derives from it

A list of file formats, extensions, MIME types, labels or any other static values is written down **once**. Every other place that needs it - another module, a template, a JS file - gets it from that definition: Python imports or computes from it, templates and JS receive it from the view through `|json_script`. A copy in a JS constant, a second one in a template attribute and a third in a Python module drift apart the first time one of them is edited, and nothing fails when they do.

```python
# ✅ photos/services/analysis.py - derived from what the library reads
def library_extensions():
    return sorted({
        extension
        for label in MEDIA_LABELS
        for extension in get_label_info(label).get("extensions", [])
    })
```

```django
{# ✅ the picker and the drop filter read the same list #}
{{ library_extensions|json_script:"photos-library-extensions-data" }}
<input type="file" accept="{% for extension in library_extensions %}.{{ extension }}{% if not forloop.last %},{% endif %}{% endfor %}">
```

```js
// ❌ a second copy of what the server already knows
const PHOTOS_UNTYPED_MEDIA = /\.(heic|heif|avif|jxl)$/i;
```

**Rules:**

- Before writing a literal list, look for the definition it should derive from: a registry, a label set (`RASTER_LABELS`, `MEDIA_LABELS`, `RAW_FORMATS`), the type table behind `detection.get_label_info`. When none exists, create it server-side, in the module that owns the concept, and pass it down.
- A frontend that needs a server-side list reads it from the page (`|json_script`) or from an endpoint, never from a constant of its own. A frontend that needs one fact about the current object (is this file a RAW?) gets the answer from the view, not the list to work it out.
- The one exception is a data migration: it copies what it needs, because a migration is a historical record that must not change meaning when live code does (see *Data migrations* above). Say so in its docstring.

### File formats and protocols - a maintained library, never a hand-written parser

Reading a binary format (image and video containers, EXIF, TIFF directories, JPEG markers, ISO boxes, archives, office documents) or speaking a protocol is a library's job. A parser written for the occasion handles the three sample files it was written against, carries its own denial-of-service holes (an unbounded scan, a whole file read into memory), and has to be written a second time in JS the day the browser needs the same answer. We shipped exactly that for camera RAW photos - TIFF directory walking, CR3 box lookup and JPEG marker scanning, server side and again in the viewer - and replaced all of it with LibRaw (`rawpy` on the server, the vendored `libraw-wasm` in the viewer).

**Rules:**

- Search before writing: PyPI and npm, for a maintained library with wheels for our Python version (3.14) on Linux, macOS and Windows, or a browser build that runs without a CDN. Its licence must fit *Dependency licenses*. Prefer the established native library's bindings (LibRaw, libheif, ffmpeg, exiv2) over a pure-Python or pure-JS reimplementation.
- Check the candidate on real files before adopting it, not on synthetic bytes: a content-sniffing library that files a NEF under TIFF and a CR3 under audio is not an answer, however clean its API.
- Server-side decoding plugs in where the rest of the code already looks: a Pillow plugin registered in `files/services/raster_formats.py` (`pi-heif-decoder`, `rawpy`), so thumbnails, EXIF and faces need no new branch. A format the browser cannot show gets the vendored library on the image viewer's `<img>` error path, the way `heic-to` and `libraw-wasm` do, never a server-side rendition route.
- When a library covers most of the need, take its output and adapt the last mile (the RAW plugin copies LibRaw's `DateTime` into `DateTimeOriginal`), rather than parsing the file a second time to fill the gap.
- When no library fits, stop and ask before writing a parser. If one is agreed, it caps what it reads (size, iterations), is tested against real files, and exists once - a JS twin of a Python parser is the same mistake twice.
- A test fixture may build a format by hand (a minimal DNG in `files/tests/rasters.py`), provided the real library accepts it: that is the check that the fixture is the format and not an imitation of it.
- Mail follows the same rule for its protocol and its format: IMAP goes through IMAPClient (`mail/services/imap_connection.py`), messages are read and built with the standard library's modern email API (`email.policy.default`), never with raw `imaplib`, `email.mime` or `email.header`. `mail/tests/test_protocol_libraries.py` fails on such an import. A change to the IMAP services is checked against real servers with `mail/tests/test_imap_live.py` (its docstring has the `docker run` line), and a change to message parsing against the corpus in `mail/tests/corpus/`: the unit tests run on an in-memory server (`mail/tests/imap_fake.py`) that only the live suite holds to the protocol.

### Stored blobs - go through `BlobStorage`, never a filesystem path

Every FileField and `default_storage` resolve to `BlobStorage` (`workspace/common/storage/facade.py`): Django's Storage API plus the verbs it lacks - `is_dir` / `is_file`, `scan` (one directory level), `make_dir`, `remove_dir_if_empty`, `delete_prefix`, `move` (`overwrite=True` replaces a blob at the destination), `move_exclusive` (a move to a name nothing holds, refused with `FileExistsError` when something does - on a disk even something that appeared after the caller looked), `moves_by_rename` (whether a move is a rename, so bytes written ahead of their name can be put under it for nothing), `staged_writer` (bytes that only replace the blob on `commit()`, staged out of every tree a walk reads), `purge_staged` (drops the staged writes a dead worker left), `free_bytes` (what the store can still take, None when it sets no limit), `move_in` (puts a local file in place without copying it, where the backend can), `replace` (a save that swaps the blob in one step, renaming an upload Django spooled to disk into place when `move_in` can) and `local_path` (a path an external tool can read, a bounded temporary copy where the backend has none). A backend implements them (`backend.py`); `LocalBackend` composes Django's `FileSystemStorage` and passes straight through to it.

A blob is not guaranteed a filesystem path - an object store has none - so outside `workspace/common/storage/` never call `storage.path()` or `<field_file>.path`, read `MEDIA_ROOT` or `storage.location`, or build a `FileSystemStorage`. `core/tests/test_storage_paths.py` fails on each of them. When the code needs something no verb offers, add the verb to `Backend`, implement it in every backend, and give it a case in `BlobStorageContract` (`common/tests/test_storage.py`) so every backend answers it the same way.

- Storage names are `/`-separated whatever the platform: build them with `posixpath`, never `os.path`.
- Node names are stored composed (Unicode NFC), and on a disk a blob's key is its node's tree path, so the two forms of one visible name (macOS sends it decomposed) resolve to one row and one key. The tree services (`files/services/tree.py`) compose every name they are handed with `canonical_name()` (`files/models.py`); compose one wherever else a name enters, and match a name a client sent with `name_forms()`, since a node named before names were composed can still be stored decomposed. The live-name constraints compare `name_key` (`caseless()`), which folds the two forms and every case variant into one name whichever form is stored.
- Two aliases share the backend and differ in what a save under a taken name does. `"files"` holds `File.content` and overwrites, because on a disk a node's blob lives at its tree path. `"default"` keeps both blobs, because mail attachments are keyed by their file name. A FileField whose names can collide never goes on `"files"`.
- **The file tree has two layouts on storage, by backend** (`files/storage_layout.py`). A disk mirrors the tree: a blob sits at its node's tree path (`files/users/<username>/...`, under `trash/` while trashed), a folder is a directory, and a file dropped into it by hand is adopted by the sync. A bucket has no rename, so there a blob sits under an opaque key minted for each write (`blobs/<uuid>`), a folder is a row and nothing else, and renaming, moving, trashing or restoring a node changes rows only. On both, `File.content` is the one record of where a blob is: read a blob through it, never by deriving its path. Code that depends on the layout asks `mirrors_tree()`, never the backend or `STORAGE_BACKEND`. `storage_ops` and `names` already do, so a tree operation built on them needs no branch of its own.
- Where the storage mirrors the tree, every move is journaled (`files/services/relocations.py`) from before it touches a blob until nothing of it is left to drop. The sync leaves journaled paths alone, and a daily task settles an entry a day old: a crash or a rollback had left the bytes and the rows on different sides, and each blob goes back to the side its row points at. A new kind of move goes through `storage_ops._relocate` and gets this for free.
- Under the opaque layout a write never replaces a blob in place. It stores the bytes under a new key before any transaction opens, points the row at it with the one conditional `UPDATE` that is the content write, and drops the blob the row named once that commits (`content_writes._store_as_new_blob`, `storage_ops.drop_blob_on_commit`). A refused write deletes the blob it stored. Never delete a blob a row may still name inside the transaction that repoints it: a rollback would leave the row on nothing. What a crash leaves, a blob no row names, is swept once it is a day old (`files/services/orphan_blobs.py`): a new write path needs no journal, only to store before it names and to drop after it commits.
- One backend, one layout: a bucket never holds a tree path, nor a disk an opaque key. Changing backend is `copy_blobs`, which takes each file's blob to where the destination lays it out and, with `--switch`, points the rows at the copies (`files/services/storage_migration.py`). So never build a tree path on object storage to find, move or delete something: nothing is there, which is why deleting a folder there deletes the blobs of its rows and never a prefix.

### Prefer the standard library over hand-rolled collection plumbing

We target Python 3.14, so reach for a stdlib primitive before writing manual loops over lists/sets: `itertools.batched` (chunking), `itertools.pairwise` (adjacent pairs), `itertools.chain.from_iterable` (flattening), `collections.Counter` (counting), `collections.defaultdict` (grouping), `dict.fromkeys` (order-preserving dedup), plus `math.prod` / `itertools.accumulate` / `statistics`.

Favour clarity, not cleverness: leave a loop explicit when it carries per-iteration side effects, and mind the [Refactoring & Optimization](#refactoring--optimization) rule (a test must cover the code first; the swap must preserve behavior). Two `batched` gotchas: it yields **tuples** (not slices), and ruff (`B911`) requires an explicit `strict=` - use `strict=False` for the usual short-final-batch case.

### Multi-type except clauses - unparenthesized is the house style (PEP 758)

We target Python 3.14, where PEP 758 makes `except ValueError, TypeError:` valid without parentheses (as long as there is no `as` capture). The codebase uses that form everywhere:

```python
try:
    return uuid.UUID(str(value))
except ValueError, TypeError:          # ✅ house style (no `as`)
    return None

except (ValueError, TypeError) as exc: # ✅ parentheses still MANDATORY with `as`
    ...
```

**Never rewrite these into `except (ValueError, TypeError):`.** If the code raises `SyntaxError` at import, you are running Python <= 3.13 (an old venv, a sandbox): that is an environment problem, fix the interpreter, not the code. A blanket parenthesization "fix" touches 40+ files of pure noise and has already been reverted once.

## Frontend Conventions

### `const`/`let`, never `var` - and camelCase for every global a script publishes

Production JS files are classic scripts, not ES modules, but that is a loading concern - it says nothing about how a binding is declared. Use `const` by default and `let` for what is genuinely reassigned; `var` is not the house style anywhere in `workspace/*/ui/static/`.

The one thing `var` buys is function-scope hoisting, and code that leans on it is code to rewrite rather than preserve: a `var` declared inside a `try` and read from the matching `catch` works by accident. **Declare it above the `try` as `let`** - the catch then reads a binding someone can see, and `undefined` means "that attempt never got that far" on purpose instead of by hoisting.

Globals a script publishes are camelCase, matching the rest of the codebase (`window.vaultApp`, `window.folderNav`, `window.pollUtils`) - whether the global is an Alpine component factory or a plain helper namespace. SCREAMING_SNAKE_CASE is for constants (`window.TAG_CHIP_COLORS`), and PascalCase is reserved for what is called with `new` or reads as a constructor (`VaultApiError`).

**The node:vm test caveat:** top-level `const`/`let` are not reachable as properties of the context the loader returns (see *JS unit tests* above), so a test asserting on a module-level constant needs it published on `window`. Two scripts loaded into the same context still see each other's top-level `const` - they share one global lexical scope - so cross-file constants do not need `var`.

### Drag & drop - the source must declare an `effectAllowed` containing the target's `dropEffect`

`preventDefault()` on `dragover` is **not** enough to accept a drop. The browser also checks that the `dropEffect` the target asks for is a member of the `effectAllowed` the source declared; if it isn't, it resets `dropEffect` to `none` and refuses the drop. No `drop` event fires, no request goes out, no error is raised - the zone still highlights, so it looks like the handler ran and did nothing.

Leaving `effectAllowed` unset does **not** mean "anything goes": the browser derives a default that varies by platform and drag source. Chrome on Linux derives `copyMove`, which excludes `link` - and clamps an explicit `effectAllowed = 'link'` down to `copy`.

```js
// ❌ WRONG - source says nothing, target asks for 'link'. Silently refused on Chrome/Linux.
onDragStart(e) { e.dataTransfer.setData('application/x-thing', id); }
onDragOver(e)  { e.dataTransfer.dropEffect = 'link'; }

// ✅ Correct - both sides name the same effect.
onDragStart(e) { e.dataTransfer.effectAllowed = 'copy'; e.dataTransfer.setData('application/x-thing', id); }
onDragOver(e)  { e.dataTransfer.dropEffect = 'copy'; }
```

**Rules:**
- Every `dragstart` handler sets `effectAllowed` explicitly. Every matching `dragover` sets a `dropEffect` that is a member of it. Grep both sides together: `grep -rn "dropEffect\|effectAllowed" --include=*.js --include=*.html workspace/`.
- Prefer `copy` for "add a reference to this" gestures and `move` for reordering. **Avoid `link`** - it is the one effect missing from `copyMove`, the most common derived default, and Chrome refuses it outright on Linux.
- Playwright cannot catch this. Its synthesized drags report `effectAllowed = 'all'`, which contains every effect, so the drop succeeds under test even when it is refused in a real browser. Assert the *negotiated values* on both sides (`effectAllowed` at `dragstart`, `dropEffect` at `dragover`), never just "did the drop land" - see `files/tests/e2e/test_pinned_drag_and_drop.py`.
- To diagnose a drop that never fires, log `effectAllowed`, `dropEffect` and `defaultPrevented` from a `dragover` listener in the real browser. `prevented=true` with `dropEffect=none` is this bug.

### Django template comments - `{# #}` is single-line ONLY

Django's lexer matches `{#.*?#}` **without** the DOTALL flag, so a `{# #}` whose closing delimiter is on another line is not a comment at all. The template engine treats the whole block as literal text and **renders your comment into the page**, visible to the user and shipped in the HTML.

```django
{# ✅ single line, opener and closer on the SAME line #}

{# ❌ WRONG - renders verbatim into the page
   this second line means the block was never a comment #}

{% comment %}
  ✅ Correct for anything spanning more than one line.
{% endcomment %}
```

There is no error, no warning, and no failing test - templates have no syntax check for this. The rendered page just grows a paragraph of prose in the middle of a table cell, and it survives review because the diff looks like a comment.

**Rules:**
- One line → `{# ... #}`. Two or more → `{% comment %}` / `{% endcomment %}`. No exceptions, no judgement call.
- Never wrap the same note in both.
- Don't use reStructuredText markup (``` ``double backticks`` ```) inside a template comment - that convention belongs to Python docstrings. Write plain prose.
- After touching a template comment, grep the rendered output rather than trusting the diff: `curl -s <url> | grep "<a few words of the comment>"` must return nothing.

### Alpine `init()` is auto-called - never add `x-init="init()"` on top of it

If your `x-data` component defines an `init()` method (`x-data="myApp()"` where `myApp` returns an object with `init() { ... }`), Alpine **automatically** invokes it when the element mounts. Adding `x-init="init()"` next to `x-data="myApp()"` runs `init()` a **second time**, silently:

```html
<!-- ❌ WRONG - init() runs twice -->
<div x-data="chatApp()" x-init="init()"></div>

<!-- ✅ Correct - Alpine auto-calls init() once -->
<div x-data="chatApp()"></div>
```

The bug is invisible: the second pass overwrites the first with the same data, no console warning, no broken UI. The visible cost is **double API calls and double event-listener registration** for everything in `init()`. We hit this in 4 modules (chat, mail, notes, dashboard) and the only diagnostic was a network-level audit.

**Rules:**
- Component objects with an `init()` method must rely on Alpine's auto-call. Do **not** also write `x-init="init()"`.
- `destroy()` is the matching teardown hook: Alpine auto-invokes it when the element leaves the DOM (alpine-ajax view swaps included). Only define it for cleanup - never name an action `destroy()`. We shipped a settings page whose "delete the project" confirm dialog popped up on every navigation away because the delete action was named `destroy()`.
- `x-init` is only for **inline expressions** on components that don't define an `init()` method (e.g., `<div x-data="{ open: false }" x-init="$watch('open', ...)">`).
- When adding event listeners inside `init()`, remember they will be added once per mount - if you ever do see two listeners firing, suspect a duplicate `x-init` or a duplicate `x-data` instantiation of the same component (see `filePreferences()` in `files/ui/index.html`, instantiated twice intentionally - its `init()` should be guarded against re-fetching).

### Never put a `get` accessor in a spread mixin - use a method

Components composed from mixins (`chatApp()`, `mailApp()`, `fileBrowser()`…) build themselves with object spread:

```js
return {
  ...chatBotMixin(),
  ...chatPanelsMixin(),
  ...
};
```

Object spread copies **values**, not property descriptors. A `get foo()` inside a mixin is therefore *called once* at spread time and the result is baked in as a plain data property. It never recomputes, Alpine has nothing to track, and the UI renders whatever the state happened to be before any fetch resolved - usually an empty array.

```js
// ❌ WRONG - inside a mixin that gets spread. Frozen to [] forever.
window.chatBotMixin = function chatBotMixin() {
  return {
    botMemories: [],
    get filteredBotMemories() { return this.botMemories.filter(...); },
  };
};

// ✅ Correct - a method is copied as a function and re-evaluated on every read.
window.chatBotMixin = function chatBotMixin() {
  return {
    botMemories: [],
    filteredBotMemories() { return this.botMemories.filter(...); },
  };
};
```

```html
<template x-for="mem in filteredBotMemories()" :key="mem.id">
```

The failure mode is silent and easy to misread: no console error, and sibling bindings that read the raw state (`x-text="botMemories.length"`) keep working, so the badge shows "3" next to an empty list. We shipped this twice - the AI Memory panel in chat, and the hidden-folders picker in mail.

**Rules:**
- A mixin (any function whose result is spread into a component) must never expose a `get` accessor. Write a method and call it with `()` from the template.
- A getter is fine **only** on the component's own root object literal - the one that isn't spread into anything. `filteredHiddenFolders` in `mail/ui/static/mail/ui/js/mail.js` is declared there for exactly this reason; keep the comment that says why.
- Reviewing a mixin: `grep -n "get [a-zA-Z_]*()" workspace/*/ui/static/*/ui/js/*.js` and check each hit is on a root literal.
- Getters on Alpine **stores** (`Alpine.store(...)`) are safe - stores are registered as objects, not spread.

### The module sidebar's width is server-rendered - never leave it to `:class` alone

Alpine is loaded with `defer`, so it binds `:class` only after the whole document is parsed - after the first paint on any page of real size. A sidebar `<aside>` whose width lives only in that binding paints content-sized (or as the mobile rail) and snaps to its real width a few frames later, shifting the entire page. No `x-cloak` fixes this: cloaking hides content, it does not size the box.

The collapsed preference is therefore a per-module user setting (`<module>` / `sidebar_collapsed`, key `SIDEBAR_COLLAPSED` in `core/setting_keys.py`), not `localStorage`. The core context processor exposes it as `workspace_sidebar_collapsed` for the current module, the template puts the final width class in the static `class` attribute, and the binding uses the **object form** so Alpine removes the static class when the state changes - the string form never removes a class that was in the HTML.

```html
<!-- ✅ drawer hidden on mobile (lg:drawer-open): swap the two widths -->
<aside class="... {% if workspace_sidebar_collapsed %}w-16{% else %}w-72{% endif %}"
       :class="{ 'w-16': collapsed, 'w-72': !collapsed }">

<!-- ✅ drawer open on mobile too (drawer-open): the rail is always there, desktop opens it -->
<aside class="... w-16{% if not workspace_sidebar_collapsed %} lg:w-72{% endif %}"
       :class="{ 'lg:w-72': !collapsed }">

<!-- ❌ no static width, string form: first paint is content-sized, then jumps -->
<aside class="..." :class="collapsed ? 'w-16' : 'w-72'">
```

The preference is a desktop one. A drawer that is off-canvas on mobile (`lg:drawer-open`) opens as the full sidebar whatever the preference says: the templates bind on a `sidebarCollapsed()` method that returns `false` below `lg`, and `toggleCollapse()` is a no-op there - a 64px icon rail is no use on a phone. Every `collapse_expr` in those templates is `"sidebarCollapsed()"`, never the bare `collapsed`.

The same goes for what the aside contains. `ui/partials/drawer_item.html`, `core/partials/module_switcher.html` and `ui/partials/preferences_popover.html` (with `show_expr`) take `collapsed_initial=workspace_sidebar_collapsed` and `mobile_rail=True|False` next to `collapse_expr`: they put the collapsed classes (`hidden` on the label, the 40px square on the item) in the static `class` attribute, with `max-lg:` variants when the drawer is the rail below `lg`, and bind them in the object form so Alpine drops them on mount. A label hidden with `x-show` alone paints in full on the 64px rail until Alpine runs. Module-specific blocks that come and go with the rail (a header button row, a "New" item shown only when collapsed) follow the same recipe by hand: `class="...{% if workspace_sidebar_collapsed %} hidden{% endif %}" :class="{ hidden: sidebarCollapsed() }"`. `core/tests/e2e/test_sidebar_rail_first_paint.py` measures every visible descendant of the aside on each parser step before Alpine appears and fails on anything painted past the rail's edge.

On the JS side the component seeds `collapsed` from `window.sidebarPreference.initial()` (the value the shell embeds in `#sidebar-collapsed-data`, the same one the server sized the aside with) and writes toggles back with `window.sidebarPreference.save('<module>', collapsed)` - both in `core/static/core/js/sidebar_preference.js`. A drawer that is open on mobile seeds `collapsed` with `matchMedia('(max-width: 1023px)').matches || ...` so the first bind never opens the rail below `lg`. `core/tests/e2e/test_sidebar_first_paint.py` records the class list and every painted width of each module's aside from the first frame and fails on any change.

### `:style` takes an object, never a string, on anything `x-show` also touches

Alpine binds a **string** `:style` by writing the whole `style` attribute, and
that erases whatever else lives there - including the `display: none` `x-show`
had just put on the same element. Given an **object** it sets one property at a
time and leaves the rest alone.

```html
<!-- ❌ WRONG - the two directives fight over one attribute -->
<div x-show="menu.open" :style="'left:' + menu.x + 'px; top:' + menu.y + 'px'">

<!-- ✅ Correct - property by property, display untouched -->
<div x-show="menu.open" :style="{ left: menu.x + 'px', top: menu.y + 'px' }">
```

The failure is intermittent, which is what makes it expensive: both effects
re-run when the state they read changes, and only the flush order decides
whether `x-show`'s `display: none` survives. A hidden element reappears -
empty, at whatever coordinates it last held - long after the interaction that
should have closed it. We shipped it on the vault's context menu, where the
menu stayed on screen at 0,0 with no row behind it.

**Rules:**
- Any element carrying both `x-show` (or `x-transition`, or `x-collapse`) and
  `:style` must use the object form. When in doubt, use the object form: it is
  never wrong.
- The string form is only safe on an element nothing else styles at runtime.
- A unit test cannot see this - it is the browser's style attribute, and a
  browser test only catches the effect order that happened to run.
  `core/tests/test_alpine_style_binding.py` checks the templates instead: it
  fails on a string `:style` on any element `x-show`, `x-transition` or
  `x-collapse` also touches.

### Safe areas - the page spans the screen, and keeps clear of a phone's bars itself

`base.html` asks for `viewport-fit=cover`: installed on a phone, a page is drawn under the status bar, the home indicator and the gesture bar, and `env(safe-area-inset-*)` says how far in they reach. They are 0 everywhere else, so a desktop and the whole test suite never show a mistake here. We shipped it: the bottom bar of the Chat list and the composer of a conversation sat under the gesture bar. The rules live in the *Safe areas* section of `scripts/frontend/input.css`.

- **What is in the flow of a page needs nothing.** The `body` pads itself by the four insets. Never add an inset to something the body already holds: it counts twice.
- **What is fixed to the viewport is outside that padding and steps aside itself.** A floating element (a toast, a floating button, a banner) takes `m-safe` next to its `bottom-4 right-4`. A dialog is laid out between the bars by `.modal`; a bottom sheet reaches the edge and pads its own content. A bar that runs its surface on under a system bar (the navbar, `ui/partials/bottom_bar.html`) climbs back over the body's padding and pads itself by as much.
- **`100vw` and `w-screen` are the screen, not the body.** A phone held sideways has insets on its sides, and the body is narrower by both: what has to span the body takes them off, as the Chat list does below `lg`.
- **A panel a script opens at a point is handed the point, never clamped.** Every context menu is `ui/partials/context_menu_panel.html`, whose `.floating-panel` moves back by whatever part of it would leave the screen or reach under a bar: its script sets `x` and `y` to the cursor or to the corner of a button, and measures nothing. A panel a script still has to place, because it picks a side of its trigger (a hover card, the emoji picker), asks `window.safeViewport()` (`common/static/ui/js/safe_viewport.js`) for the room the bars leave.
- **Never read `window.innerWidth` or `window.innerHeight`**: they count what the bars cover. `core/tests/test_viewport_reads.py` fails on either outside `safe_viewport.js`. Every module once clamped its own menu against them, sixteen times, half of them against a guessed height.
- A change here is checked under insets, not by eye on a desktop: `core/tests/e2e/test_safe_areas.py` sets them through the DevTools protocol (`Emulation.setSafeAreaInsetsOverride`) and asserts on computed geometry. The protocol reports the insets to any page, where a phone only does to one that asks for `viewport-fit=cover`: a "before" capture of a page that does not is taken without the override, the bars drawn over it.

### `$root` is a DOM element, not the parent component's data

`$root` resolves to `closestRoot(el)`: the nearest ancestor carrying `x-data`, **including the element's own component root**. Reading a data property off it therefore yields `undefined` whenever the expression sits inside a nested `x-data`, because you are asking a DOM node for a property it doesn't have.

```html
<!-- ❌ WRONG - $root is the inner chatAudioPlayer div, which has no recordedUrl -->
<div x-data="chatRecorderMixin()">
  <div x-data="chatAudioPlayer('preview', recordedDuration)">
    <audio :src="$root.recordedUrl"></audio>
  </div>
</div>

<!-- ✅ Correct - nested scopes inherit prototypally, so the bare name resolves -->
<audio :src="recordedUrl"></audio>
```

Alpine binds `:attr="undefined"` by **removing the attribute**, so the failure is completely silent: no console error, no broken layout, just an element quietly missing its `src`. We shipped this in the chat voice-message preview, where it produced a player with no audio source.

**Rules:**
- To read a property from an enclosing component, use the bare name. Nested `x-data` scopes inherit through the prototype chain; no qualifier is needed or correct.
- `$root` is for DOM work only - `this.$root.close()`, `this.$root.querySelector(...)`. Every legitimate use in this codebase is of that shape.
- When an `:attr` binding produces nothing at runtime, suspect an `undefined` expression before suspecting the attribute.

### `x-show` hides, `x-if` instantiates - it matters for `x-data` arguments

A component's `x-data` expression is evaluated **once**, when the element is first bound. `x-show` only toggles CSS, so a block that starts hidden is still constructed at page load, with whatever the surrounding state happened to be at that instant - usually empty.

```html
<!-- ❌ WRONG - evaluated at mount, when recordedDuration is still 0, and never again -->
<div x-show="recorderState === 'preview'" x-data="chatAudioPlayer('preview', recordedDuration)">

<!-- ✅ Correct - the component is constructed fresh each time the condition turns true -->
<template x-if="recorderState === 'preview'">
  <div x-data="chatAudioPlayer('preview', recordedDuration)">
```

The symptom is a component permanently stuck on its initial values while sibling bindings that read the state directly stay correct - the same misleading shape as the spread-getter bug above. In the voice-message preview it produced `0:03 / 0:00`, a progress bar frozen at zero and a dead seek bar.

**Rules:**
- If an `x-data` expression takes arguments that are not known at page load, gate the element with `x-if`, not `x-show`.
- `x-show` stays correct for a component whose constructor arguments are static, and it is cheaper - it does not tear down and rebuild the subtree.
- Never put both on the same element. `x-if` already controls presence; a leftover `x-show` is dead weight that hides the intent.
- `x-if` teardown runs the component's `destroy()`, so anything registered in `init()` must be released there or it accumulates across cycles.

### Lucide icons - drawn through `LucideUtils`, never `lucide.createIcons`

An icon is an `<i data-lucide="name">` placeholder that `common/static/ui/js/lucide.js` swaps for an svg. The icons the server rendered are drawn as Alpine starts, before it binds the page; those of a `<template>` once, before Alpine clones it for an x-for row or an x-if block; and the observer draws whatever an alpine-ajax swap or a script inserts later. A template or a component needs no call of its own. A custom element that builds its own icons in `connectedCallback` draws them itself, with `window.LucideUtils.draw(this)`, which clones one cached svg per icon name.

```js
// ❌ ~0.25 ms per call, however few icons `this` holds
lucide.createIcons({ root: this });

// ✅ the same markup, from the per-icon template cache
if (typeof lucide !== 'undefined' && window.LucideUtils) window.LucideUtils.draw(this);
```

`lucide.createIcons` goes over Lucide's whole icon set (some two thousand entries) on every call and rebuilds each svg node by node. Called once per element, that fixed cost is the whole bill: a conversation connecting 200 message groups paid 125 ms where the cached draw takes 14, and 200 inline alerts 103 ms where it takes 5. Without a `root` it also redraws every icon of the document, already drawn ones included.

**Rules:**
- Never call `lucide.createIcons`. `core/tests/test_lucide_create_icons.py` fails on any call outside the standalone offline page, which loads the Lucide bundle without the helper.
- `LucideUtils.draw(root)` is for a subtree Alpine has not bound yet - what a `connectedCallback` just built. Alpine binds the svgs, directives included, when it reaches them.
- `renderLucideIcons(root)` is for icons Alpine may already have bound: it releases the placeholders' directives and binds the new svgs itself, hiding the swap from Alpine's observer. It costs a little more than `draw`, nothing like `createIcons`.
- An icon whose name is bound (`:data-lucide`, `x-bind:data-lucide`, an object-form `x-bind`) stays a placeholder until Alpine has named it: drawn earlier, the svg would keep the paths of its static name. A new way of binding an attribute joins `LUCIDE_NAMED_PLACEHOLDERS` in `lucide.js`.
- Never draw the whole document after load (`renderLucideIcons(document)`): it redraws every svg of the page. `IconScopeMixin` (`common/tests/e2e/icons.py`) catches a page that does. `initLucideIcons()` (`LucideUtils.init()`) only draws the placeholders left.

### Translations - every new user-facing string is marked

The interface is translated one module at a time (docs/guides/translations.md). In a module that has a `locale/` directory, every new or changed user-facing string is marked and its French `msgstr` filled in the same PR; in the others, marking is welcome and never required.

- Templates: `{% load i18n %}`, `{% translate %}`, `{% blocktranslate trimmed count %}` for anything with a number. A translated string that lands in JavaScript goes through `{% translate "..." as var %}` and `'{{ var|escapejs }}'`.
- Python: `gettext` at request time, `gettext_lazy` at import time (`verbose_name`, `choices`, action labels), named placeholders.
- `.js` files: `gettext('literal')`, `ngettext`, `interpolate(..., true)` - only literals, which is all extraction can see. Dates and numbers take `window.getUserLocale()`, never `undefined`.
- Work outside a request (tasks, push, mail) wraps its text in `translation.override(get_user_language(recipient))`.
- Never commit a `.po` without its recompiled `.mo`: `core.tests.test_translation_catalogs` fails on the drift.
- Translate whole sentences, never fragments glued together: word order differs between languages. A greeting built in JS is one translated sentence with a `%(name)s` placeholder, not a translated word followed by `, {{ name }}`.
- **A translation stays about as long as its source, judged by where it renders.** French runs 20-30% longer than English. That is fine in a paragraph that wraps, not in a fixed-width slot: a module tile, a tab, a button, a badge, a table header, a rail item, a `truncate`d title or a toast. There, the extra characters are cut and the label reads "Tableau d…". Before filling a `msgstr`, open the template the `#:` comment points to and pick the wording that fits the slot: a shorter synonym, no article ("Fichiers récents", not "Les fichiers récents"), a verb without its object when the context carries it. When the string sits in such a slot, look at the French page at the narrowest width it supports (the mobile capture of the PR). A string shared through `common` must fit the narrowest of the places that use it.
- A plural entry fills **every** form the language's `Plural-Forms` declares (three in French). `makemessages` only writes two `msgstr[]` slots; the missing one compiles fine and falls back to English for every count that selects it. The catalog test fails on it.
- Dates go through a translatable format, not a hard-coded English one: `{% translate "M j" context "short due date format" as fmt %}` then `|date:fmt`, with a `{# Translators: ... #}` comment on the line above.
- **Workspace is the product name and is never translated** - "Workspace usage" is "Utilisation de Workspace", not "de l'espace de travail".
- **Words every module uses are translated once, in `common`** - along with the text of `common`'s UI kit. Generic words ("Cancel", "Save", "Name", "Tags") that no `common` template or script uses live in `workspace/common/vocabulary.py`, a `gettext_noop` list that exists only for extraction. `common`'s server-side catalog is merged into the JavaScript catalog, so the same msgid serves templates, Python and `.js` files. `manage.py translations <module>` leaves out every msgid `common` already holds (a `djangojs.po` leaves out both of `common`'s catalogs), and `core.tests.test_translation_catalogs` fails on a catalog that repeats one. Before translating a generic word in a module, add it to the vocabulary instead. `common`, not `core`: a word that names no module is toolbox material (see *core vs common*). A word whose meaning depends on the page takes a context at its call site (`{% translate "Back" context "history navigation" %}`, `pgettext('table column', 'Select')`). An adjective whose French agrees with its noun ("Created", "New", "All") stays in the module that knows the noun.

### Refused requests - read the body through `apiErrorMessage`

A page that tells the user why the server refused a request reads the body through `window.apiErrorMessage(body, fallback)` or `window.apiErrorFrom(response, fallback)` (`common/static/ui/js/api_errors.js`, loaded by `base.html` and `files/ui/shared_base.html`), never `data.detail` alone: a refused value comes back under its own field (`{"folder": [...]}`), and a page reading `detail` shows its generic sentence instead. The helper reads `detail`, then `non_field_errors`, then the first field message at any depth, and counts the rows a request names as gone (under `uuids` or any other list) instead of showing their uuids. The call site's own sentence is the fallback, kept for a body that says nothing (a 500 page) and for a request that got no response (`apiErrorFrom(null, ...)`): the browser's own words for a dropped connection are English, never shown. A JS test of a refusal path loads `uuid.js` and `api_errors.js` next to the script under test, as `base.html` does.

### Embedding view data into JS - use `|json_script`, never `json.dumps + |safe`

When a Django view needs to hand off data to client-side JS (initial state, server-rendered preferences, serialized querysets that would otherwise force a redundant API call), **pass the raw Python object in context** and render it with Django's built-in `|json_script` filter:

```python
# View - pass the raw dict/list (NOT a JSON string)
return render(request, 'mail/ui/index.html', {
    'accounts': MailAccountSerializer(accounts, many=True).data,
    'oauth_providers': get_available_providers(),
})
```

```django
{# Template - |json_script renders <script id="..." type="application/json">...</script> #}
{{ accounts|json_script:"accounts-data" }}
{{ oauth_providers|json_script:"oauth-providers-data" }}
```

```js
// JS - read from the DOM
const accounts = JSON.parse(document.getElementById('accounts-data').textContent);
const providers = JSON.parse(document.getElementById('oauth-providers-data').textContent);
```

**Never** do this:

```python
# ❌ Manual dump in the view
'accounts_json': json.dumps(serializer.data),
```
```django
{# ❌ Inline raw JSON via |safe - XSS surface, no auto-escaping of </script> #}
<script id="accounts-data" type="application/json">{{ accounts_json|safe }}</script>
```

**Why `|json_script` is mandatory here:**
- It escapes `<`, `>`, `&`, `'`, `\u2028`, `\u2029` as JS-safe Unicode escapes - `</script>` injection is impossible even if the data contains user-controlled strings. Manual `|safe` defeats Django's auto-escape entirely; you'd have to remember to do `.replace('</', '<\\/')` everywhere (and inevitably forget once).
- It produces a `<script type="application/json">` block, which the browser parses as data, not code - no eval, no parser tricks.
- It's built into Django (since 2.1) - no extra import, no `json` boilerplate in the view.

**Naming convention - drop `_json` from context variable names:** the value passed to the template is now a Python dict/list, not a JSON string. Naming it `accounts_json` is a lie. Always name the context variable for what it *is*:

| ❌ Old name | ✅ New name | Type at the view boundary |
|---|---|---|
| `accounts_json` | `accounts` | dict / list |
| `prefs_json` | `prefs` | dict |
| `calendars_json` | `calendars` | dict |
| `folders_json` | `folders` | list |

The script tag's `id` attribute is the right place for the `*-data` suffix (e.g., `id="accounts-data"`), not the Python context key.

**Exception** - when a context variable name collides with another already in context (e.g., a view passes both a queryset of accounts and the serialized version), check whether the queryset version is actually used in the template. It is often **dead context** (the template only reads `accounts` from the JS side via the embedded script tag). If so, delete the dead key; don't keep both.

### Django values inside Alpine expressions - `|escapejs` on every quoted value, a JS literal for everything else

`x-data`, `x-init`, `x-show`, `x-if`, `x-for`, `x-text`, `x-html`, `x-model`, `x-effect`, `@event` and `:attr` are JavaScript, and the browser decodes HTML entities before Alpine reads them. Django's autoescape writes `&#x27;` for a quote, and by the time the expression runs it is a quote again. So a value interpolated into a JS string can close the string and append code, and autoescape does not help:

```django
{# ❌ ?folder=');alert(document.domain);// runs script #}
x-data="notesApp({ id: '{{ initial_id }}' })"

{# ✅ ' stays inside the string #}
x-data="notesApp({ id: '{{ initial_id|escapejs }}' })"
```

We shipped this three times:
- the notes deep link (`?folder=`);
- the dashboard activity tab (`?source=`);
- chat reaction badges. The emoji is a 32-character free-text field, so any conversation member could run script in everyone else's browser.

CSP does not stop it: the Alpine build needs `unsafe-eval` and evaluates these attributes by design (see `settings/security.py`).

What the template renders must be a valid JS literal of the right type, and nothing else:

| Value | Write | Why |
|---|---|---|
| String (name, slug, UUID, URL, enum value) | `'{{ value\|escapejs }}'` | Every quoted value needs it, even one that "can only be a UUID". The template does not know it is one, and the next field quoted the same way may be free text |
| Boolean | `{{ flag\|yesno:"true,false" }}` | A bare `{{ flag }}` renders `True`, which Alpine reads as an undefined variable. The result is a `ReferenceError` and a dead component, not an XSS |
| Integer | `{{ count }}` | Only for a value that is an `int` on the server (a pk, a count, `forloop.counter`) |
| Float | `{% localize off %}{{ value }}{% endlocalize %}` | A localized `1,5` reads as two arguments, not one number |
| Nullable | `{{ value\|default_if_none:'null' }}` | `None` renders `None`, an undefined variable |
| List, dict, or several fields | `{{ data\|json_script:"x-data" }}`, then `JSON.parse(...)` in JS | See the section above |

**Rules:**

- Every `{{ }}` inside quotes in an Alpine-evaluated attribute ends with `|escapejs` (`|safe` may follow it). Don't judge whether the value can contain a quote.
- Never interpolate into a JS template literal (`` `/files/{{ id }}` ``). `|escapejs` leaves `${` alone, so nothing makes it safe. Use a quoted string and concatenate.
- Validate a value read from the request in the view, before it reaches the context. That covers `request.GET` and any URL segment that is not a `<uuid:>` converter. Use `parse_uuid_or_none`, or an allowlist for enum-like params (`?view=`, `?tab=`). Escaping keeps the page safe; validating keeps garbage out of the component state.
- Partial parameters ending in `_expr` (`model_expr`, `collapse_expr`, `show_expr`...) are code by design. The including template writes them, never a view. Never feed them a value from the context.

`core/tests/test_alpine_template_escaping.py` enforces the first two rules mechanically. It walks every template and fails on two cases in an Alpine-evaluated attribute: a quoted interpolation without `|escapejs`, and any interpolation inside backticks. The type rules (booleans, floats, `None`) are not checked, because the template does not know a value's type. A wrong type fails loudly in the console rather than silently.

### Server-rendered partial swaps - use alpine-ajax, never raw `fetch`

Whenever a piece of UI needs to be refreshed from a Django partial (lists, feeds, sidebars, popovers, folder trees, anything rendered server-side), **use [alpine-ajax](https://alpine-ajax.js.org)**. The library is already loaded globally in `base.html`.

**Never** write a hand-rolled `fetch(...).then(r.text()).then(html => el.innerHTML = html)`, `DOMParser` parsing of an HTML response, or `target.replaceWith(newNode)` + `Alpine.initTree()` pipeline. That pattern silently destroys every Alpine binding inside the swapped subtree (context menus, drag-and-drop handlers, `x-show` state, `x-model` bindings) because raw `innerHTML` assignment doesn't morph - it rebuilds the tree from scratch.

#### How to trigger a swap

**Declarative (user-triggered):** put `x-target="<target-id>"` on the `<a>` / `<form>` / `<button>` the user interacts with. The response must contain an element with matching `id`.

```html
<a href="{% url 'chat_ui:conversation_list' %}" x-target="conversation-list">Refresh</a>

<div id="conversation-list">
  {% include "chat/ui/partials/conversation_list.html" %}
</div>
```

**Programmatic (from an Alpine expression or a component method):** use the `$ajax(url, options)` magic. This is the **only** supported way to initiate a request from JavaScript - do not fake a user click on a hidden link.

```html
<!-- Inline Alpine expression -->
<input @input.debounce.300ms="$ajax('/chat/conversations?q=' + encodeURIComponent(query), { target: 'conversation-list' })">
```

```js
// Inside a component method (x-data): `this.$ajax` is available just like `this.$refs`.
refreshList() {
  this.$ajax('/chat/conversations', { target: 'conversation-list' });
}
```

Available `$ajax` options: `method` (default `'GET'`), `target` (id of the element to swap, **without** a `#`), `targets` (array, overrides `target`), `body`, `headers`, `focus`, `sync`.

#### Lifecycle events

`ajax:before`, `ajax:send`, `ajax:success`, `ajax:error`, `ajax:after` bubble up the DOM. Listen on the component root with `@ajax:error="AppAlert.error('Failed')"` instead of wrapping the call in a `try/catch`.

#### Server side

Return the partial template directly - no JSON envelope, no wrapping. The endpoint often checks `request.headers.get('X-Alpine-Request')` so the same URL can serve the full page (browser refresh) and the fragment (alpine-ajax swap). Existing examples: `workspace/chat/ui/views.py:conversation_list_view`, `workspace/users/ui/views.py:profile_activity_feed`, `workspace/files/ui/views.py` (the `#folder-browser` branch).

### Browser history - go through `navHistory`, never `history.*`

`common/static/ui/js/nav_history.js` owns browser history. It is loaded in `<head>` before Alpine, wraps `pushState`/`replaceState` (alpine-ajax's `x-target.push` included) and tags every entry with the page load and the swapped content it shows. That is what lets a back or forward tell whether the page on screen still matches the entry it lands on, and a back button tell an in-app page from the outside world. Each module that hand-rolled its own history grew its own bug: content left on screen under another URL, a close that pushed an entry so back reopened the panel, a back arrow that left the app.

```js
navHistory.push(url, state)     // opening an item from a list
navHistory.replace(url, state)  // switching items in an open panel, filters, dates, one-shot params
navHistory.returnTo(listUrl)    // closing: steps back when the entry was pushed from listUrl, else rewrites it
navHistory.canGoBack() / back() / canGoForward() / forward()

window.addEventListener('nav:restore', (e) => {
  // e.detail.state: what was stored with the entry; rebuild the UI from it or the URL, writing no history
  // e.detail.stale: the content on screen belongs to another entry - refresh it and preventDefault(), or the page reloads
});
```

```html
<!-- Back to the previous in-app page, or the href when there is none (opened from outside) -->
<a href="{{ fallback_url }}" x-target.push="..." data-nav-back>
```

**Rules:**
- Never call `history.pushState`/`replaceState`/`back`/`forward`/`go` and never listen to `popstate`. `core/tests/test_nav_history_owner.py` fails on any of them outside the helper (`500.html`, which loads no script, is the one exception).
- A restore path never writes history: the open/select/close functions it calls take a flag that skips the write. A restore that pushes cuts off the forward history; one that pushes on every back loops.
- Opening pushes, switching replaces, closing calls `returnTo`. Closing must never push: back would reopen what was just closed.
- The decision does not depend on the screen size: a mobile back arrow calls the same close method as the desktop close button.

### Incoming - what the operating system hands to the installed app

"Incoming" is the word for anything another app or the operating system hands to Workspace: today the manifest's `share_target` (the system share sheet on Android and Windows), later `file_handlers` ("Open with") or `protocol_handlers`. Never call it "share": in this codebase a share is a file, album or vault entry shared with someone (`FileShare`, `_share_target`, "Shared with me"), and the two must not be confused in URLs, names or the UI.

- **One entry point, owned by `core`.** The manifest allows a single `share_target`, so files, text and links shared from another app all arrive at `POST /incoming`, whatever module they end up in. Its URL is part of every installed app's manifest and changing it waits on each browser refreshing that manifest: it does not move. `sw.js` answers it (`receiveIncoming`) and `core/views/incoming.py` is the fallback when no service worker ran.
- **`core` dispatches, the module receives.** The service worker keeps what arrived in the browser (IndexedDB, through a store the receiving module owns - `files/ui/js/incoming_files.js`) and redirects to that module's page with `?incoming=<id>`. The module's page reads it, asks what it needs (Files: the folder picker), sends it through its usual path (Files: the upload queue), then drops the id from the address with `navHistory.replace`. A new kind of content gets a branch in `receiveIncoming` and a landing page in the module that owns it, never a second action URL.
- **Nothing is posted to the server on arrival.** The share carries no CSRF token and the user has not said where it goes yet; the bytes leave the browser through the module's authenticated API once they have.
- **An empty or unknown id is reported, not ignored**: the user shared something and must learn it did not arrive.

### UI Partials

Always use the existing UI partials located in `workspace/common/templates/ui/partials/` instead of writing inline HTML for common components.

#### Alerts

Use the `<inline-alert>` custom element for all inline alert messages (defined in `workspace/common/static/ui/js/inline_alert.js`, loaded globally by `base.html`). One implementation for both rendering paths: Django templates write the element directly, runtime JS creates it with `document.createElement('inline-alert')` and the same attributes.

```django
<inline-alert type="error" message="Your error message"></inline-alert>
<inline-alert type="warning" message="Heads up" class="mb-4"></inline-alert>
<inline-alert type="success" title="Saved" message="Your changes are in." dismissible></inline-alert>
```

Available attributes:
- `type`: 'info' (default), 'success', 'warning', 'error'
- `message`: plain-text body
- `title`: optional bold heading above the message
- `dismissible`: boolean attribute - adds a close button that removes the alert
- `icon`: lucide icon name override; `icon="none"` hides the icon
- `class`: additional CSS classes (e.g., "mb-4"), merged with the element's own

Dynamic or rich content goes in as child content instead of `message` (slot mode); action buttons are children with `slot="actions"` (style them yourself, `data-dismiss` also removes the alert):

```django
<inline-alert type="error"><span x-text="error"></span></inline-alert>
<inline-alert message="A new version is available.">
  <button slot="actions" class="btn btn-xs btn-primary" @click="reload()">Reload</button>
  <button slot="actions" class="btn btn-xs btn-ghost" data-dismiss>Ignore</button>
</inline-alert>
```

Attributes and children are read once, when the element first connects - author them before inserting it, and use slot mode (not attribute bindings) for text that changes afterwards.

#### Dialogs

A confirmation, a prompt or a message goes through `AppDialog` (`common/static/ui/js/dialogs.js`, its markup already in `base.html`). A module's own dialog is a `<dialog class="modal">` whose `modal-box` starts with `ui/partials/dialog_header.html`, included with `only`.

#### Other Available Partials

- `app_logo.html` - Application logo
- `breadcrumbs.html` - Breadcrumb navigation
- `comments.html` - comment thread (list + collapsed-until-focused composer + inline edit) backed by `commentsComponent()` from `common/static/ui/js/comments.js`. Params: `list_url` (collection endpoint, a bare array that may be paged), `item_url` (one comment is at `<item_url>/<uuid>`), `mentions_url` (the users who can be mentioned), `current_user_id`, `can_comment`. Used by the files properties panel and the task panel - reuse it for any new commentable entity instead of copying the markup.
- `empty_state.html` - a box with nothing to show: muted icon, title, optional message. Params: `icon`, `title`, optional `message` and `class` (`h-full` to fill its box). A state with Alpine-driven text or action buttons writes the `.empty-state`, `.empty-state-icon` and `.empty-state-title` classes itself (`mail/ui/index.html`); never a size or an opacity of its own.
- `size_slider.html` - the 1-5 tile size range of a grid view (Files mosaic, Photos timeline). Params: `model` (Alpine expression bound with `x-model.number`), `change` (run on release, to save), optional `initial_value`. What a step measures is the caller's business.
- `refresh_button.html` - Alpine-AJAX refresh button (spins while `loading` is truthy). Params: `url_expr`, `target`, optional `loading_expr` / `title` / `size`.
- `context_menu_panel.html` + `context_menu_item.html` - the floating shell of every right-click menu and its rows. The panel keeps itself on screen (see *Safe areas*): hand it the point it opens at, as Alpine expressions `x` and `y`, and never place it from a script.
- `user_chip.html` - removable avatar+name chip for "selected users" lists (guests, invitees, assignees, member pickers). Params are Alpine expression fragments: `user_id_expr`, `username_expr`, optional `remove_expr` (omit for read-only) and `remove_show_expr`. Never hand-roll this chip again - every hand-rolled copy has ended up with an off-center avatar.
- `bottom_bar.html` + `bottom_bar_item.html` - the action bar a module puts under its list below `lg` (icon over a short label, `primary=True` for the module-coloured pill in the middle). `bottom_sheet.html` + `bottom_sheet_row.html` - the panel that slides up from the bottom with a few choices; a row closes it before running its `onclick`, and the page loads `ui/js/bottom_sheet.js` for the drag-to-close. Both wrap markup of the caller's, captured with `{% capture as rows %}...{% endcapture %}` from `ui_tags`. Chat and People are the worked examples. Never hand-roll either again.
- `group_selector.html` - search-as-you-type group picker dispatching a custom event on select (see the comment block at the top of the file for params). Its user counterpart is `users/ui/partials/user_selector.html`, and the `<user-avatar>` element comes from `users/ui/js/user_avatar.js` - both loaded for every page by `base.html`

### File Actions

Any frontend element that triggers an action on a file or folder (rename, delete, favorite, share, move, pin, download, etc.) **must** check availability against `POST /api/v1/files/available-actions` before letting the user click. Never hard-code availability rules in the frontend (no "is journal note?", no "is owner?", no "is shared with me?" checks duplicated client-side). The backend `ActionRegistry` (`workspace/files/actions/`) is the single source of truth, and `RenameAction.is_available()` / `DeleteAction.is_available()` / etc. already encode all the rules.

**Rules:**

- Context menus: fetch the action list for the target file(s) through `fileActions.fetchActions(uuids)` and render only the returned actions - never render a static list of menu items.
- Buttons, links, inline inputs (e.g., title input for rename): bind their `:disabled` / `:readonly` attribute to the presence of the corresponding action ID in the fetched list. Default to disabled while the list is loading (fail-safe).
- When implementing a new file-manipulating UI element, first check that an `is_available` entry exists for the action in `workspace/files/actions/`. If not, add it - don't ship the UI without it.
- Defence-in-depth: the JS handler that performs the action (e.g., `renameNote`, `deleteNote`) must also early-return if the action isn't in the cached list. Prevents stale state from producing a request the backend will 403 anyway.

**Endpoint contract:**

```js
// files/ui/js/file_actions.js, loaded by every page that shows files.
const actions = await window.fileActions.fetchActions([fileUuid]);
// actions[fileUuid] is an array of { id, label, icon, category, shortcut, css_class, bulk }
const actionIds = ((actions && actions[fileUuid]) || []).map(a => a.id);
```

On the wire the answer is not keyed by uuid alone, which is why pages go through the helper. The same dozen actions repeat for every file of a listing, so the endpoint answers a catalogue of the distinct ones and, per file, the keys that apply: `{"actions": {"rename": {...}, "toggle_favorite#2": {...}}, "files": {"<uuid>": ["rename", "toggle_favorite#2"]}}`. A key is the action id, suffixed with `#n` when the same action reads differently for some files (a toggle whose label follows the file's state). It is the one module whose answer differs from the shared `AvailableActionsView`, declared as `FILE_ACTIONS_SCHEMA` in `files/serializers.py`. A uuid the caller cannot reach comes back with an empty list, like everywhere else.

Use a race-protection counter (see `_actionsFetchGen` in `workspace/notes/ui/static/notes/ui/js/notes.js`) when the fetched list feeds reactive state that depends on the current selection - rapid selection changes otherwise lead to stale results being applied.

**A selection the page does not hold.** The select-all box of a listing with rows left to load selects the listing itself: `wholeListing` in `files/ui/js/table.js`, named by the query the footer embeds (`#listing-query-data`, `views._listing_query`), less the rows unticked since. No page is loaded for it. The unticked rows are kept in `_excluded`, not read back from the loaded rows: one that leaves them (renamed past the last loaded row) is still left out. The selection is bound to the query it was ticked on (`_wholeListingOf`) and ends when the footer names another, so it never follows the page to another listing. Its count is the one the server answers with its actions. `selection()` hands every bulk action `{uuids, count}` plus that `query`, and the action sends the query in place of the uuids (`POST /api/v1/files/batch`, `/operations`, `/download`: `ListingQuerySerializer`, resolved by `services/listing.queried_nodes`). What such a selection takes cannot be intersected from rows the page does not have: the bulk bar asks `fileActions.fetchBatchActions(selection)` (`POST /api/v1/files/batch/available-actions`, `services/batch_actions.shared_actions`), keeps its buttons disabled until the answer lands, and every path that acts on the selection - the bar, the context menu, the keyboard shortcuts, a drag - goes through `_bulkOffers(actionId)` first. A new bulk action is added to `BULK_TOGGLES` or `BULK_PLAIN_ACTIONS` and its handler in `browser.js` takes a selection, never a bare list of uuids.

**Scope:** applies to the `files` module and every module whose UI manipulates files (notes, mail attachments, chat attachments, etc.). If a module manipulates another kind of entity with its own action registry (not files), follow the same principle against that module's equivalent endpoint - `POST /api/v1/projects/available-actions` for projects and tasks, `POST /api/v1/vault/entries/available-actions` for vault entries and `POST /api/v1/vault/vaults/available-actions` for vaults. None of them answers 404 for a uuid out of reach: every uuid sent comes back with a key, and one the caller cannot reach comes back with an empty list, so a stale uuid does not cost the rest of the batch its answer.
