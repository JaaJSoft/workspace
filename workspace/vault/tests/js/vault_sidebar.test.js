// The sidebar's own scope. It exists so that bindings on Lucide icons - which
// the icon library replaces at boot - always have an x-data close enough to
// have been attached first. Below `lg` its drawer is off-canvas, as in every
// module whose sidebar is navigation, and an opened drawer is the full
// sidebar whatever the desktop preference says.
const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

function sidebar({ initial = false, narrow = false } = {}) {
  const saved = [];
  const listeners = new Set();
  const media = {
    matches: narrow,
    addEventListener(type, listener) { listeners.add(listener); },
    removeEventListener(type, listener) { listeners.delete(listener); },
  };
  // Resizing across the breakpoint, as the browser reports it.
  const resize = (toNarrow) => {
    media.matches = toNarrow;
    listeners.forEach((listener) => listener({ matches: toNarrow }));
  };
  const toggle = { checked: true };
  const ctx = loadScripts([
    'workspace/core/static/core/js/sidebar_preference.js',
    'workspace/vault/ui/static/vault/ui/js/vault_sidebar.js',
  ], {
    matchMedia: () => media,
    saveUserSetting: (module, key, value) => {
      saved.push([module, key, value]);
      return Promise.resolve();
    },
    document: {
      getElementById: (id) => {
        if (id === 'sidebar-collapsed-data') return { textContent: JSON.stringify(initial) };
        if (id === 'vault-drawer') return toggle;
        return null;
      },
    },
  });
  const instance = ctx.vaultSidebar();
  instance.init();
  return { instance, saved, resize, listeners, toggle };
}

test('a wide screen opens on the preference the server painted', () => {
  assert.equal(sidebar({ initial: false }).instance.sidebarCollapsed(), false);
  assert.equal(sidebar({ initial: true }).instance.sidebarCollapsed(), true);
});

test('a toggle is written back as the vault module setting', () => {
  // The server sizes the <aside> from this setting, so it is what the next
  // page paints with.
  const { instance, saved } = sidebar();
  instance.toggleCollapse();
  assert.equal(instance.sidebarCollapsed(), true);
  instance.toggleCollapse();
  assert.equal(instance.sidebarCollapsed(), false);
  assert.deepEqual(
    saved.map((call) => Array.from(call)),
    [['vault', 'sidebar_collapsed', true], ['vault', 'sidebar_collapsed', false]],
  );
});

test('a narrow screen opens the full sidebar whatever the preference', () => {
  // A 64px icon rail is no use on a phone: the drawer slides over the
  // listing, so it has the room for the labels.
  assert.equal(sidebar({ initial: true, narrow: true }).instance.sidebarCollapsed(), false);
});

test('the control does nothing below lg, and writes no preference', () => {
  const { instance, saved } = sidebar({ initial: true, narrow: true });
  instance.toggleCollapse();
  assert.equal(instance.collapsed, true);
  assert.equal(saved.length, 0);
});

test('a resize across lg follows the screen and keeps the preference', () => {
  const { instance, resize } = sidebar({ initial: true });
  resize(true);
  assert.equal(instance.sidebarCollapsed(), false);
  resize(false);
  assert.equal(instance.sidebarCollapsed(), true);
});

test('the resize listener goes with the sidebar', () => {
  // The sidebar is built again on every unlock: a listener left behind per
  // lock would pile up for as long as the page stays open.
  const { instance, listeners } = sidebar();
  assert.equal(listeners.size, 1);
  instance.destroy();
  assert.equal(listeners.size, 0);
});

test('a lock closes the drawer it takes the sidebar out of', () => {
  // The idle timer locks without anyone touching the sidebar. The drawer's
  // checkbox outlives it, and left checked it would open the drawer over the
  // listing on the next unlock.
  const { instance, toggle } = sidebar({ narrow: true });
  instance.destroy();
  assert.equal(toggle.checked, false);
});

test('choosing something closes the drawer', () => {
  const { instance, toggle } = sidebar({ narrow: true });
  instance.closeDrawer();
  assert.equal(toggle.checked, false);
});
