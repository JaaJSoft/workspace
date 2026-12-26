---
name: attaching-screenshots
description: Use when a pull request touches what a user sees (templates, CSS classes, Alpine components, JS that changes rendering, a new page or dialog) and needs its screenshots taken and attached, or when a PR body has to show an image. Covers what to shoot, driving the seeded app with Playwright, and publishing the images on the `pr-assets` branch.
---

# Attaching Screenshots

## Screenshots are mandatory for any UI change

An agent working unattended has no one looking over its shoulder: the reviewer sees the diff, not the running app. Any PR that touches what a user sees (templates, Tailwind/daisyUI classes, Alpine components, JS that changes rendering, new pages or dialogs) **must** carry screenshots of the real result in the `Screenshots` section - not a description of what it "should look like", not a Playwright test that passed. No screenshot means the change is unverified, and the reviewer will send it back. Pure backend PRs (models, services, API, Celery, tests, CI) drop the section entirely, as usual.

**What to shoot:** the changed surface in its final state, at the desktop viewport (1280x900) and, when the layout is responsive, a mobile-width capture too. Before/after pairs when the PR fixes something visual. Both light and dark theme when the change involves colours or theming - the theme is a per-user setting, so switch it with `set_setting(user, 'core', 'theme', 'dark')` (or `PUT /api/v1/settings/core/theme`) between the two runs. Crop nothing that a reviewer would need to judge the surrounding layout.

**How to produce them** (all steps run locally, no external tool):

1. Boot the app on a free port with seeded data - the `seeding-demo-data` and `running-the-app` skills cover both (`demo` / `demo1234`, never port 8000).
2. Drive headless Chromium with Playwright, already in the `dev` dependency group (`uv run playwright install chromium` once). Log in through `/login`, navigate to the changed page, wait for the `load` event plus a short settle time (as `capture()` does; an open page holds its event stream, so do not count on the network going idle), then `page.screenshot(path=..., full_page=False)`. `scripts/screenshots.py` (`capture()`, `_dismiss_overlays()`, `CONTEXT_OPTIONS`) is the reference implementation to crib from - it pins the viewport, locale and timezone so captures don't depend on the host machine.
3. **Look at each capture before attaching it.** A screenshot of a blank page, an error toast, or a modal that never opened proves the opposite of what the PR claims - and it is exactly what a naive script produces when a selector was wrong. Open the PNG (Read tool) and check it shows the feature working.

**How to attach them** - GitHub offers no CLI upload for PR-body images, and committing images into the PR pollutes the tree forever, so every screenshot goes on the shared orphan branch **`pr-assets`** (never merged). It holds exactly one directory per pull request, named after the PR number - `pr-702/`, `pr-703/`, ... - nothing else: no issue numbers, no branch names, no free-form slugs. A flat, monotonically growing list is what makes it trivial to find a PR's captures a year later and to prune everything below a given number. That means the PR exists **before** the captures are pushed: open it first (`gh pr create` prints the URL, so the number is known), push the images under `pr-<n>/`, then add the links with `gh pr edit <n> --body-file`, keeping the rest of the body intact.

Add to the branch through a temporary clone that only holds this PR's directory: the whole branch is about 100 MB, and a worktree or a plain fetch brings all of it. Never `git checkout pr-assets` in your working copy, and never `git checkout --orphan` there either (cleaning that up wipes `.venv`, `db.sqlite3` and `.env`):

```bash
n=<pr number>
shots=/tmp/pr-shots-$n assets=/tmp/pr-assets-$n   # one of each per PR: parallel sessions share /tmp. Write the captures in $shots, outside the repo
git clone -q --depth 1 --filter=blob:none --sparse --branch pr-assets "$(git remote get-url origin)" "$assets"
git -C "$assets" sparse-checkout add "pr-$n"
mkdir -p "$assets/pr-$n"
uv run python - "$shots" "$assets/pr-$n" <<'PY'   # WebP, at most 1280 px wide
import pathlib, sys
from PIL import Image

source, target = map(pathlib.Path, sys.argv[1:])
for shot in source.glob("*.png"):
    image = Image.open(shot)
    image.thumbnail((1280, image.height), Image.Resampling.LANCZOS)
    image.save(target / f"{shot.stem}.webp", quality=85, method=6)
PY
git -C "$assets" add . && git -C "$assets" commit -qm "chore(assets): screenshots for #$n"
git -C "$assets" push -q origin HEAD:pr-assets || { git -C "$assets" pull -q --rebase origin pr-assets && git -C "$assets" push -q origin HEAD:pr-assets; }
rm -rf "$assets"
```

The `|| pull --rebase` handles another agent having pushed to `pr-assets` in the meantime - directories never overlap, so the rebase is always clean. Reference each image in the PR body as `https://raw.githubusercontent.com/<owner>/<repo>/pr-assets/pr-<n>/<file>.webp` (with `![caption](url)`, or `<img src=... width=...>` for side-by-side mobile shots). Only WebP goes on the branch, never the PNG captures. Never commit images to the feature branch itself, and never link to a path under `docs/` or `.github/` on a feature-branch commit - the link dies when the branch is deleted after merge, and the file lands in `main` for nothing.
