'use strict';

// The view mode and the tile size are saved from the listing's toolbar
// (viewToggle, table.js), every other preference from the popover
// (filePreferences, preferences.js). Both PUT the whole preferences object,
// so a save from one must carry what the other just changed.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

function loadPage({ reply = { ok: true } } = {}) {
  const listeners = {};
  const saved = [];
  const puts = [];
  const timers = [];
  const ctx = loadScripts(
    [
      'workspace/core/static/core/js/user_settings.js',
      'workspace/files/ui/static/files/ui/js/folder_nav.js',
      'workspace/files/ui/static/files/ui/js/preferences.js',
      'workspace/files/ui/static/files/ui/js/table.js',
    ],
    {
      document: {
        getElementById: () => null,
        addEventListener: () => {},
      },
      addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
      dispatchEvent: (event) => { (listeners[event.type] || []).forEach((fn) => fn(event)); return true; },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
      matchMedia: () => ({ matches: false, addEventListener: () => {} }),
      sidebarPreference: { initial: () => false, save: () => {} },
      location: { href: 'http://x/files', pathname: '/files', search: '' },
      URL,
      getCSRFToken: () => 'token',
      // *reply* is the response, or a function returning it per request.
      fetch: async (url, options) => {
        saved.push(JSON.parse(options.body).value);
        puts.push({ url, method: options.method });
        const answer = typeof reply === 'function' ? await reply() : reply;
        if (answer instanceof Error) throw answer;
        return answer;
      },
      setTimeout: (fn) => { timers.push(fn); return timers.length; },
      clearTimeout: () => {},
    },
  );
  const flushTimers = () => { while (timers.length) timers.shift()(); };
  return { ctx, saved, puts, flushTimers };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

test('a popover change keeps the view mode and tile size the toolbar saved', async () => {
  const { ctx, saved, flushTimers } = loadPage();
  const popover = ctx.filePreferences();
  await popover.init();
  const toolbar = ctx.viewToggle();
  toolbar.init();
  toolbar.$ajax = () => {};

  await toolbar.setViewMode('mosaic');
  toolbar.setMosaicTileSize('5');
  await settle();
  popover.update('defaultSort', 'name');
  flushTimers();
  await settle();

  const last = saved.at(-1);
  assert.equal(last.defaultSort, 'name');
  assert.equal(last.defaultViewMode, 'mosaic');
  assert.equal(last.mosaicTileSize, 5);
  assert.equal(toolbar.viewMode, 'mosaic');
  assert.equal(toolbar.mosaicTileSize, 5);
});

test('saveFilePrefs puts the whole object and resolves to whether the server took it', async () => {
  const { ctx, saved, puts } = loadPage();
  ctx.updateFilePrefs({ defaultSort: 'size' });
  assert.equal(await ctx.saveFilePrefs(), true);
  assert.deepEqual(puts, [{ url: '/api/v1/settings/files/preferences', method: 'PUT' }]);
  assert.equal(saved.at(-1).defaultSort, 'size');

  assert.equal(await loadPage({ reply: { ok: false, status: 400 } }).ctx.saveFilePrefs(), false);
  assert.equal(await loadPage({ reply: new TypeError('offline') }).ctx.saveFilePrefs(), false);
});

test('a save that fails after a newer one landed leaves the newer value', async () => {
  const answers = [];
  const { ctx } = loadPage({ reply: () => new Promise((resolve) => answers.push(resolve)) });
  const popover = ctx.filePreferences();
  await popover.init();

  popover.update('breadcrumbCollapse', 5);
  popover.update('breadcrumbCollapse', 6);
  await settle();
  answers[1]({ ok: true });
  await settle();
  answers[0]({ ok: false });
  await settle();

  assert.equal(popover.prefs.breadcrumbCollapse, 6);
  assert.equal(ctx._filePrefsCache.breadcrumbCollapse, 6);
});

test('a save that fails with no newer one rolls the value back', async () => {
  const { ctx } = loadPage({ reply: { ok: false } });
  const popover = ctx.filePreferences();
  await popover.init();

  popover.update('breadcrumbCollapse', 5);
  await settle();

  assert.equal(popover.prefs.breadcrumbCollapse, 4);
});
