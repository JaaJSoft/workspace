---
paths:
  - "workspace/**/templates/**/*.html"
  - "workspace/*/ui/static/**/*.js"
  - "workspace/*/static/**/*.js"
---

# Templates and Alpine

## Django template comments - `{# #}` is single-line ONLY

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

## Alpine `init()` is auto-called - never add `x-init="init()"` on top of it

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

## Never put a `get` accessor in a spread mixin - use a method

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

## `:style` takes an object, never a string, on anything `x-show` also touches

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

## `$root` is a DOM element, not the parent component's data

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

## `x-show` hides, `x-if` instantiates - it matters for `x-data` arguments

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

## Embedding view data into JS - use `|json_script`, never `json.dumps + |safe`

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

## Django values inside Alpine expressions - `|escapejs` on every quoted value, a JS literal for everything else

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

## Server-rendered partial swaps - use alpine-ajax, never raw `fetch`

Whenever a piece of UI needs to be refreshed from a Django partial (lists, feeds, sidebars, popovers, folder trees, anything rendered server-side), **use [alpine-ajax](https://alpine-ajax.js.org)**. The library is already loaded globally in `base.html`.

**Never** write a hand-rolled `fetch(...).then(r.text()).then(html => el.innerHTML = html)`, `DOMParser` parsing of an HTML response, or `target.replaceWith(newNode)` + `Alpine.initTree()` pipeline. That pattern silently destroys every Alpine binding inside the swapped subtree (context menus, drag-and-drop handlers, `x-show` state, `x-model` bindings) because raw `innerHTML` assignment doesn't morph - it rebuilds the tree from scratch.

### How to trigger a swap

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

### Lifecycle events

`ajax:before`, `ajax:send`, `ajax:success`, `ajax:error`, `ajax:after` bubble up the DOM. Listen on the component root with `@ajax:error="AppAlert.error('Failed')"` instead of wrapping the call in a `try/catch`.

### Server side

Return the partial template directly - no JSON envelope, no wrapping. The endpoint often checks `request.headers.get('X-Alpine-Request')` so the same URL can serve the full page (browser refresh) and the fragment (alpine-ajax swap). Existing examples: `workspace/chat/ui/views.py:conversation_list_view`, `workspace/users/ui/views.py:profile_activity_feed`, `workspace/files/ui/views.py` (the `#folder-browser` branch).
