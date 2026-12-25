---
paths:
  - "workspace/**/templates/**/*sidebar*.html"
  - "workspace/*/ui/templates/*/ui/{index,base}.html"
  - "workspace/core/templates/base.html"
  - "workspace/core/templates/core/partials/module_switcher.html"
  - "workspace/common/templates/ui/partials/{drawer_item,preferences_popover}.html"
  - "workspace/core/static/core/js/sidebar_preference.js"
  - "workspace/core/tests/e2e/test_sidebar*.py"
---

# Module sidebar

## The module sidebar's width is server-rendered - never leave it to `:class` alone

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
