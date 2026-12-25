---
paths:
  - "workspace/*/ui/static/**/*.js"
  - "workspace/*/static/**/*.js"
---

# JavaScript

## `const`/`let`, never `var` - and camelCase for every global a script publishes

Production JS files are classic scripts, not ES modules, but that is a loading concern - it says nothing about how a binding is declared. Use `const` by default and `let` for what is genuinely reassigned; `var` is not the house style anywhere in `workspace/*/ui/static/`.

The one thing `var` buys is function-scope hoisting, and code that leans on it is code to rewrite rather than preserve: a `var` declared inside a `try` and read from the matching `catch` works by accident. **Declare it above the `try` as `let`** - the catch then reads a binding someone can see, and `undefined` means "that attempt never got that far" on purpose instead of by hoisting.

Globals a script publishes are camelCase, matching the rest of the codebase (`window.vaultApp`, `window.folderNav`, `window.pollUtils`) - whether the global is an Alpine component factory or a plain helper namespace. SCREAMING_SNAKE_CASE is for constants (`window.TAG_CHIP_COLORS`), and PascalCase is reserved for what is called with `new` or reads as a constructor (`VaultApiError`).

**The node:vm test caveat:** top-level `const`/`let` are not reachable as properties of the context the loader returns (see `project/js-tests.md`), so a test asserting on a module-level constant needs it published on `window`. Two scripts loaded into the same context still see each other's top-level `const` - they share one global lexical scope - so cross-file constants do not need `var`.

## Drag & drop - the source must declare an `effectAllowed` containing the target's `dropEffect`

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

## Lucide icons - drawn through `LucideUtils`, never `lucide.createIcons`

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

## Browser history - go through `navHistory`, never `history.*`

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

## Refused requests - read the body through `apiErrorMessage`

A page that tells the user why the server refused a request reads the body through `window.apiErrorMessage(body, fallback)` or `window.apiErrorFrom(response, fallback)` (`common/static/ui/js/api_errors.js`, loaded by `base.html` and `files/ui/shared_base.html`), never `data.detail` alone: a refused value comes back under its own field (`{"folder": [...]}`), and a page reading `detail` shows its generic sentence instead. The helper reads `detail`, then `non_field_errors`, then the first field message at any depth, and counts the rows a request names as gone (under `uuids` or any other list) instead of showing their uuids. The call site's own sentence is the fallback, kept for a body that says nothing (a 500 page) and for a request that got no response (`apiErrorFrom(null, ...)`): the browser's own words for a dropped connection are English, never shown. A JS test of a refusal path loads `uuid.js` and `api_errors.js` next to the script under test, as `base.html` does.
