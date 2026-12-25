---
paths:
  - "CHANGELOG.md"
  - "scripts/release.py"
---

# Changelog

## Changelog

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
