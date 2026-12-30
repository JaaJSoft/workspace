---
paths:
  - "workspace/**/*.{html,css}"
  - "workspace/common/static/**"
  - "scripts/frontend/*.css"
---

# UI kit and safe areas

## UI Partials

Always use the existing UI partials located in `workspace/common/templates/ui/partials/` instead of writing inline HTML for common components.

### Alerts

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

### Dialogs

A confirmation, a prompt or a message goes through `AppDialog` (`common/static/ui/js/dialogs.js`, its markup already in `base.html`). A module's own dialog is a `<dialog class="modal">` whose `modal-box` starts with `ui/partials/dialog_header.html`, included with `only`.

### Other Available Partials

- `app_logo.html` - Application logo
- `breadcrumbs.html` - Breadcrumb navigation
- `comments.html` - comment thread (list + collapsed-until-focused composer + inline edit) backed by `commentsComponent()` from `common/static/ui/js/comments.js`. Params: `list_url` (collection endpoint, a bare array that may be paged), `item_url` (one comment is at `<item_url>/<uuid>`), `mentions_url` (the users who can be mentioned), `current_user_id`, `can_comment`. Used by the files properties panel and the task panel - reuse it for any new commentable entity instead of copying the markup.
- `ai_work_bubble.html` - an assistant at work on a reply: its round, the tools it runs, the dots. The component around spreads `aiWorkMixin()` (`ui/js/ai_work.js`) and hands it what the stream says. Params: `cancel`, the expression that stops the reply; `full_width`, without the bubble and over the whole width of its host, as the command palette shows it. A finished call is an `<ai-tool-call>` (`ui/js/ai_tool_call.js`), and a rendered text sits in `.msg-body` (`ui/css/message-body.css`). Chat and the command palette share all of it.
- `empty_state.html` - a box with nothing to show: muted icon, title, optional message. Params: `icon`, `title`, optional `message` and `class` (`h-full` to fill its box). A state with Alpine-driven text or action buttons writes the `.empty-state`, `.empty-state-icon` and `.empty-state-title` classes itself (`mail/ui/index.html`); never a size or an opacity of its own.
- `size_slider.html` - the 1-5 tile size range of a grid view (Files mosaic, Photos timeline). Params: `model` (Alpine expression bound with `x-model.number`), `change` (run on release, to save), optional `initial_value`. What a step measures is the caller's business.
- `refresh_button.html` - Alpine-AJAX refresh button (spins while `loading` is truthy). Params: `url_expr`, `target`, optional `loading_expr` / `title` / `size`.
- `context_menu_panel.html` + `context_menu_item.html` - the floating shell of every right-click menu and its rows. The panel keeps itself on screen (see *Safe areas*): hand it the point it opens at, as Alpine expressions `x` and `y`, and never place it from a script.
- `user_chip.html` - removable avatar+name chip for "selected users" lists (guests, invitees, assignees, member pickers). Params are Alpine expression fragments: `user_id_expr`, `username_expr`, optional `remove_expr` (omit for read-only) and `remove_show_expr`. Never hand-roll this chip again - every hand-rolled copy has ended up with an off-center avatar.
- `bottom_bar.html` + `bottom_bar_item.html` - the action bar a module puts under its list below `lg` (icon over a short label, `primary=True` for the module-coloured pill in the middle). `bottom_sheet.html` + `bottom_sheet_row.html` - the panel that slides up from the bottom with a few choices; a row closes it before running its `onclick`, and the page loads `ui/js/bottom_sheet.js` for the drag-to-close. Both wrap markup of the caller's, captured with `{% capture as rows %}...{% endcapture %}` from `ui_tags`. Chat and People are the worked examples. Never hand-roll either again.
- `group_selector.html` - search-as-you-type group picker dispatching a custom event on select (see the comment block at the top of the file for params). Its user counterpart is `users/ui/partials/user_selector.html`, and the `<user-avatar>` element comes from `users/ui/js/user_avatar.js` - both loaded for every page by `base.html`

## Safe areas - the page spans the screen, and keeps clear of a phone's bars itself

`base.html` asks for `viewport-fit=cover`: installed on a phone, a page is drawn under the status bar, the home indicator and the gesture bar, and `env(safe-area-inset-*)` says how far in they reach. They are 0 everywhere else, so a desktop and the whole test suite never show a mistake here. We shipped it: the bottom bar of the Chat list and the composer of a conversation sat under the gesture bar. The rules live in the *Safe areas* section of `scripts/frontend/input.css`.

- **What is in the flow of a page needs nothing.** The `body` pads itself by the four insets. Never add an inset to something the body already holds: it counts twice.
- **What is fixed to the viewport is outside that padding and steps aside itself.** A floating element (a toast, a floating button, a banner) takes `m-safe` next to its `bottom-4 right-4`. A dialog is laid out between the bars by `.modal`; a bottom sheet reaches the edge and pads its own content. A bar that runs its surface on under a system bar (the navbar, `ui/partials/bottom_bar.html`) climbs back over the body's padding and pads itself by as much.
- **`100vw` and `w-screen` are the screen, not the body.** A phone held sideways has insets on its sides, and the body is narrower by both: what has to span the body takes them off, as the Chat list does below `lg`.
- **A panel a script opens at a point is handed the point, never clamped.** Every context menu is `ui/partials/context_menu_panel.html`, whose `.floating-panel` moves back by whatever part of it would leave the screen or reach under a bar: its script sets `x` and `y` to the cursor or to the corner of a button, and measures nothing. A panel a script still has to place, because it picks a side of its trigger (a hover card, the emoji picker), asks `window.safeViewport()` (`common/static/ui/js/safe_viewport.js`) for the room the bars leave.
- **Never read `window.innerWidth` or `window.innerHeight`**: they count what the bars cover. `core/tests/test_viewport_reads.py` fails on either outside `safe_viewport.js`. Every module once clamped its own menu against them, sixteen times, half of them against a guessed height.
- A change here is checked under insets, not by eye on a desktop: `core/tests/e2e/test_safe_areas.py` sets them through the DevTools protocol (`Emulation.setSafeAreaInsetsOverride`) and asserts on computed geometry. The protocol reports the insets to any page, where a phone only does to one that asks for `viewport-fit=cover`: a "before" capture of a page that does not is taken without the override, the bars drawn over it.
