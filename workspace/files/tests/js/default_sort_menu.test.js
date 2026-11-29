'use strict';

// The Default sort preference is picked through the listing's sort menu
// (fileDefaultSortMenu, preferences.js) and saved through the update() of
// the filePreferences() panel it sits in.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

function makeMenu(prefs = {}) {
  const listeners = {};
  const ctx = loadScripts(
    [
      'workspace/files/ui/static/files/ui/js/preferences.js',
      'workspace/files/ui/static/files/ui/js/table.js',
    ],
    {
      document: { getElementById: () => null, addEventListener: () => {} },
      addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
      removeEventListener: (type, fn) => { listeners[type] = (listeners[type] || []).filter((f) => f !== fn); },
      dispatchEvent: (event) => { (listeners[event.type] || []).forEach((fn) => fn(event)); return true; },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    },
  );
  ctx._filePrefsCache = { ...ctx._filePrefsDefaults, ...prefs };
  const menu = ctx.fileDefaultSortMenu();
  const watchers = {};
  const updates = [];
  menu.$watch = (key, fn) => { watchers[key] = fn; };
  // filePreferences().update(), as the enclosing panel provides it.
  menu.update = (key, value) => {
    updates.push([key, value]);
    ctx.updateFilePrefs({ [key]: value });
  };
  menu.init();
  // What Alpine does after each change: run the watchers of the fields that moved.
  const seen = { sortField: menu.sortField, sortDir: menu.sortDir };
  const flush = () => {
    for (const key of Object.keys(seen)) {
      if (menu[key] !== seen[key]) {
        seen[key] = menu[key];
        watchers[key](menu[key]);
      }
    }
  };
  return { ctx, menu, updates, flush };
}

test('the menu opens on the saved Default sort', () => {
  const { menu } = makeMenu({ defaultSort: 'created', defaultSortDir: 'desc' });
  assert.equal(menu.sortField, 'created');
  assert.equal(menu.sortDir, 'desc');
  assert.equal(menu.sortButtonLabel(), 'Created');
});

test('the default field is labelled Default, not Sort', () => {
  const { menu } = makeMenu();
  assert.equal(menu.sortButtonLabel(), 'Default');
});

test('picking a field and a direction saves both preferences', () => {
  const { ctx, menu, updates, flush } = makeMenu();
  menu.pickSort('created');
  flush();
  menu.pickSort('created');
  flush();
  assert.deepEqual(updates, [['defaultSort', 'created'], ['defaultSortDir', 'desc']]);
  assert.equal(ctx._filePrefsCache.defaultSort, 'created');
  assert.equal(ctx._filePrefsCache.defaultSortDir, 'desc');
});

test('a Default sort saved elsewhere is shown and not saved again', () => {
  const { ctx, menu, updates, flush } = makeMenu();
  ctx.updateFilePrefs({ defaultSort: 'size', defaultSortDir: 'desc' });
  flush();
  assert.equal(menu.sortField, 'size');
  assert.equal(menu.sortDir, 'desc');
  assert.deepEqual(updates, []);
});

test('the preference offers no Favorite sort', () => {
  const { menu } = makeMenu();
  assert.ok(!Array.from(menu.sortOptions(false), (option) => option.id).includes('favorite'));
});

test('destroy stops following the preferences', () => {
  const { ctx, menu } = makeMenu();
  menu.destroy();
  ctx.updateFilePrefs({ defaultSort: 'name' });
  assert.equal(menu.sortField, 'default');
});
