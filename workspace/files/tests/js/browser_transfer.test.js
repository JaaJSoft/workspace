'use strict';

// Moving and copying items - the paste of a cut/copied clipboard and the
// drop of a dragged selection share one transfer routine, which hands the
// whole selection to one batch operation. These tests pin the operation it
// asks for and the summary it announces.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS } = require('./api');

const OPERATIONS = '/api/v1/files/operations';

// What the server reports once the operation is over.
function finished(kind, counts, errors = []) {
  return {
    uuid: 'op-1', kind, status: 'completed', target: null, target_name: '',
    total: 1, processed: 1, bytes_total: null, bytes_done: 0, counts, errors,
    cancel_requested: false,
  };
}

function makeBrowser({ currentFolder = '', clipboard = {}, report, refusal = null, prefs = { nameCollision: 'keep_both' }, folderView = true }) {
  const alerts = [];
  const requests = [];
  const events = [];
  const listeners = {};
  const ctx = loadScripts([
    ...API_ERROR_SCRIPTS,
    'workspace/files/ui/static/files/ui/js/file_operations.js',
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    'workspace/files/ui/static/files/ui/js/browser.js',
  ], {
    tagsMixin: () => ({ toggleFileTag: async () => {} }),
    propertiesPanelMixin: () => ({}),
    document: {
      addEventListener: () => {},
      getElementById: (id) => {
        if (id === 'folder-browser') return { dataset: { folder: currentFolder } };
        // The New menu's input, there in a view that is a folder.
        if (id === 'file-upload-input') return folderView ? {} : null;
        return null;
      },
      querySelector: () => null,
    },
    CSS: { escape: String },
    location: { pathname: '/files', search: '' },
    getCSRFToken: () => 'token',
    // Collisions are resolved without asking, so no sibling listing is fetched.
    getFilePrefs: () => prefs,
    addEventListener: (type, handler) => { listeners[type] = handler; },
    dispatchEvent: (event) => { events.push(event.type); return true; },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  });
  const store = ctx.createFileOperations({
    request: async (url, { method, body }) => {
      requests.push([method, url, body === undefined ? null : JSON.parse(JSON.stringify(body))]);
      if (method === 'POST' && refusal) return { ok: false, status: refusal.status, body: refusal.body };
      return method === 'POST' ? { ok: true, status: 202, body: report } : { ok: true, status: 204, body: null };
    },
    notify: (type) => events.push(type),
  });
  ctx.Alpine = { store: () => store };
  ctx.AppAlert = {
    info: (m) => alerts.push(['info', m]),
    success: (m) => alerts.push(['success', m]),
    warning: (m) => alerts.push(['warning', m]),
    error: (m) => alerts.push(['error', m]),
  };
  ctx.fileClipboard = {
    cut: () => {}, copy: () => {}, clear: () => { events.push('clipboard-cleared'); },
    getItems: () => [], getListing: () => null, isCopy: () => false, ...clipboard,
  };
  const browser = ctx.fileBrowser();
  const posted = () => requests.filter(([method]) => method === 'POST').map(([, url, body]) => [url, body]);
  return { ctx, browser, alerts, posted, events, listeners };
}

test('pasting cut items moves them all in one operation into the current folder', async () => {
  const items = [
    { uuid: 'a', name: 'report.pdf', nodeType: 'file', sourceFolder: 'src' },
    { uuid: 'b', name: 'Archive', nodeType: 'folder', sourceFolder: 'src' },
  ];
  const { browser, alerts, posted, events } = makeBrowser({
    currentFolder: 'target',
    clipboard: { getItems: () => items, isCopy: () => false },
    report: finished('move', { done: 2 }),
  });

  await browser.pasteFromClipboard();

  assert.deepEqual(posted(), [[OPERATIONS, {
    kind: 'move',
    items: [{ uuid: 'a', on_conflict: 'rename' }, { uuid: 'b' }],
    target: 'target',
  }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Moved 2 items']]);
  assert.ok(events.includes('clipboard-cleared'), 'a cut clipboard is spent by the paste');
  assert.ok(events.includes('file-operation-finished'), 'the listing hears about the end');
});

test('pasting copied items copies them and keeps the clipboard', async () => {
  const items = [{ uuid: 'a', name: 'report.pdf', nodeType: 'file', sourceFolder: 'target' }];
  const { browser, alerts, posted, events } = makeBrowser({
    currentFolder: 'target',
    clipboard: { getItems: () => items, isCopy: () => true },
    report: finished('copy', { done: 1 }),
  });

  await browser.pasteFromClipboard();

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'copy', items: [{ uuid: 'a' }], target: 'target' }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Copied 1 item']]);
  assert.ok(!events.includes('clipboard-cleared'), 'a copied clipboard can be pasted again');
});

test('an item the server turned down surfaces its reason', async () => {
  const items = [{ uuid: 'a', name: 'Archive', nodeType: 'folder', sourceFolder: 'src' }];
  const { browser, alerts } = makeBrowser({
    currentFolder: 'target',
    clipboard: { getItems: () => items, isCopy: () => false },
    report: finished('move', { failed: 1 }, [
      { uuid: 'a', name: 'Archive', reason: 'into_itself', message: 'A folder cannot go inside itself.' },
    ]),
  });

  await browser.pasteFromClipboard();

  assert.deepEqual(Array.from(alerts), [['warning', '1 failed - A folder cannot go inside itself.']]);
});

test('a drop moves the dragged items into the target folder and clears the selection', async () => {
  const items = [
    { uuid: 'a', name: 'report.pdf', nodeType: 'file', sourceFolder: 'src' },
    { uuid: 'b', name: 'Archive', nodeType: 'folder', sourceFolder: 'src' },
  ];
  const { browser, alerts, posted, events } = makeBrowser({
    currentFolder: 'src',
    report: finished('move', { done: 2 }),
  });

  await browser.moveItemsTo(items, 'dest');

  assert.deepEqual(posted(), [[OPERATIONS, {
    kind: 'move',
    items: [{ uuid: 'a', on_conflict: 'rename' }, { uuid: 'b' }],
    target: 'dest',
  }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Moved 2 items']]);
  assert.ok(events.includes('clear-file-selection'));
  assert.ok(!events.includes('clipboard-cleared'), 'a drop never touches the clipboard');
});

test('dropping onto the root names the root as the destination', async () => {
  const items = [{ uuid: 'b', name: 'Archive', nodeType: 'folder', sourceFolder: 'src' }];
  const { browser, posted } = makeBrowser({ currentFolder: 'src', report: finished('move', { done: 1 }) });

  await browser.moveItemsTo(items, null);

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'move', items: [{ uuid: 'b' }], target: null }]]);
});

test('a dropped file whose origin is unknown is still checked against the root', async () => {
  // Items dragged from a listing that is not a folder carry no sourceFolder:
  // the paste routine must not mistake that for "already at the root".
  const items = [{ uuid: 'a', name: 'report.pdf', nodeType: 'file' }];
  const { browser, posted } = makeBrowser({ currentFolder: '', report: finished('move', { done: 1 }) });

  await browser.moveItemsTo(items, null);

  assert.deepEqual(posted(), [[OPERATIONS, {
    kind: 'move', items: [{ uuid: 'a', on_conflict: 'rename' }], target: null,
  }]]);
});

test('a bulk trash is one operation and announces what went', async () => {
  const { browser, alerts, posted, events } = makeBrowser({ report: finished('trash', { done: 2 }) });
  browser._getItemsFromUuids = () => [];

  await browser.bulkDeleteItems(['a', 'b']);

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'trash', items: [{ uuid: 'a' }, { uuid: 'b' }] }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Deleted 2 items']]);
  assert.ok(events.includes('clear-file-selection'));
});

test('emptying the trash names no items', async () => {
  const { browser, posted } = makeBrowser({ report: finished('empty_trash', { done: 4 }) });

  await browser.emptyTrash();

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'empty_trash' }]]);
  assert.equal(browser.cleaningTrash, false);
});

// --- A whole listing, named by its query -------------------------------------

const LISTING = { folder: 'src', q: 'report', include_hidden: false };
const WHOLE = { uuids: ['a', 'b'], count: 1200, query: LISTING };

test('a bulk trash of a whole listing names its query, not its rows', async () => {
  const { browser, alerts, posted, events } = makeBrowser({ report: finished('trash', { done: 1200 }) });

  await browser.bulkDeleteItems(WHOLE);

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'trash', query: LISTING }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Deleted 1200 items']]);
  assert.ok(events.includes('clear-file-selection'));
});

test('restoring and purging a whole listing name its query', async () => {
  for (const [kind, act] of [['restore', 'bulkRestoreItems'], ['purge', 'bulkPurgeItems']]) {
    const { ctx, browser, posted } = makeBrowser({ report: finished(kind, { done: 1200 }) });
    ctx.AppDialog = { confirm: async () => true };

    await browser[act]({ uuids: [], count: 1200, query: { view: 'trash', include_hidden: false } });

    assert.deepEqual(posted(), [[OPERATIONS, { kind, query: { view: 'trash', include_hidden: false } }]]);
  }
});

test('a deletion to confirm says how many items the listing counts', async () => {
  const asked = [];
  const { ctx, browser, posted } = makeBrowser({
    report: finished('trash', { done: 1200 }),
    prefs: { confirmBeforeDelete: true },
  });
  ctx.AppDialog = { confirm: async (options) => { asked.push(options.title); return false; } };

  await browser.bulkDeleteItems(WHOLE);

  assert.deepEqual(asked, ['Delete 1200 items?']);
  assert.deepEqual(posted(), []);
});

test('cutting a whole listing puts its query on the clipboard, with where it came from', () => {
  const clipped = [];
  const { browser, alerts } = makeBrowser({
    currentFolder: 'src',
    clipboard: { cut: (items, listing) => clipped.push([Array.from(items), listing]) },
  });

  browser.bulkCutToClipboard(WHOLE);

  assert.deepEqual(JSON.parse(JSON.stringify(clipped)), [[[], { query: LISTING, count: 1200, sourceFolder: 'src' }]]);
  assert.deepEqual(Array.from(alerts), [['info', '1200 items cut to clipboard']]);
});

test('a listing that is no folder says nothing of where its items come from', () => {
  const clipped = [];
  const { browser } = makeBrowser({ clipboard: { copy: (items, listing) => clipped.push(listing) } });

  browser.bulkCopyToClipboard({ uuids: [], count: 300, query: { view: 'favorites', include_hidden: false } });

  assert.equal('sourceFolder' in clipped[0], true);
  assert.equal(clipped[0].sourceFolder, undefined);
});

test('pasting a cut listing moves it in one operation, under one conflict choice', async () => {
  const { browser, alerts, posted, events } = makeBrowser({
    currentFolder: 'target',
    clipboard: { getListing: () => ({ query: LISTING, count: 1200, sourceFolder: 'src' }), isCopy: () => false },
    report: finished('move', { done: 1190, renamed: 10 }),
  });

  await browser.pasteFromClipboard();

  assert.deepEqual(posted(), [[OPERATIONS, {
    kind: 'move', query: LISTING, on_conflict: 'rename', target: 'target',
  }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Moved 1190 items, kept 10 under a new name']]);
  assert.ok(events.includes('clipboard-cleared'));
});

test('a listing copied back into its own folder asks about no conflict', async () => {
  const { ctx, browser, posted } = makeBrowser({
    currentFolder: 'src',
    clipboard: { getListing: () => ({ query: LISTING, count: 1200, sourceFolder: 'src' }), isCopy: () => true },
    report: finished('copy', { done: 1200 }),
    prefs: { nameCollision: 'ask' },
  });
  ctx.AppDialog = { select: () => assert.fail('a duplicate collides with nothing') };

  await browser.pasteFromClipboard();

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'copy', query: LISTING, target: 'src' }]]);
});

test('a preference to ask is asked once for the whole listing', async () => {
  const asked = [];
  const { ctx, browser, posted } = makeBrowser({
    currentFolder: 'target',
    clipboard: { getListing: () => ({ query: LISTING, count: 1200, sourceFolder: 'src' }), isCopy: () => true },
    report: finished('copy', { done: 1200 }),
    prefs: { nameCollision: 'ask' },
  });
  ctx.AppDialog = { select: async (options) => { asked.push(options.options.map((o) => o.value)); return 'skip'; } };

  await browser.pasteFromClipboard();

  assert.deepEqual(JSON.parse(JSON.stringify(asked)), [['rename', 'replace', 'skip']]);
  assert.deepEqual(posted(), [[OPERATIONS, {
    kind: 'copy', query: LISTING, on_conflict: 'skip', target: 'target',
  }]]);
});

test('closing that question starts nothing and keeps the clipboard', async () => {
  const { ctx, browser, posted, events } = makeBrowser({
    currentFolder: 'target',
    clipboard: { getListing: () => ({ query: LISTING, count: 1200, sourceFolder: 'src' }), isCopy: () => false },
    report: finished('move', { done: 1200 }),
    prefs: { nameCollision: 'ask' },
  });
  ctx.AppDialog = { select: async () => null };

  await browser.pasteFromClipboard();

  assert.deepEqual(posted(), []);
  assert.ok(!events.includes('clipboard-cleared'));
});

test('a dropped listing moves by its query into the target folder', async () => {
  const { browser, posted, events } = makeBrowser({ report: finished('move', { done: 1200 }) });

  await browser.moveItemsTo([{ uuid: 'a' }], 'dest', { query: LISTING, count: 1200, sourceFolder: 'src' });

  assert.deepEqual(posted(), [[OPERATIONS, {
    kind: 'move', query: LISTING, on_conflict: 'rename', target: 'dest',
  }]]);
  assert.ok(events.includes('clear-file-selection'));
});

const TOO_MANY = { status: 429, body: { detail: 'Too many operations in progress. Wait for one to finish.' } };

test('a paste the server refuses keeps the cut listing on the clipboard', async () => {
  const { browser, alerts, events } = makeBrowser({
    currentFolder: 'target',
    clipboard: { getListing: () => ({ query: LISTING, count: 1200, sourceFolder: 'src' }), isCopy: () => false },
    refusal: TOO_MANY,
  });

  await browser.pasteFromClipboard();

  assert.deepEqual(Array.from(alerts), [['error', TOO_MANY.body.detail]]);
  assert.ok(!events.includes('clipboard-cleared'));
});

test('a drop the server refuses keeps the listing selected', async () => {
  const { browser, events } = makeBrowser({ refusal: TOO_MANY });

  await browser.moveItemsTo([], 'dest', { query: LISTING, count: 1200, sourceFolder: 'src' });

  assert.ok(!events.includes('clear-file-selection'));
});

test('pasting into a folder of the listing moves the items there, not into the folder on screen', async () => {
  const items = [{ uuid: 'a', name: 'report.pdf', nodeType: 'file', sourceFolder: 'src' }];
  const { browser, posted, listeners } = makeBrowser({
    currentFolder: 'on-screen',
    clipboard: { getItems: () => items, isCopy: () => false },
    report: finished('move', { done: 1 }),
  });
  browser._initFileActions();

  listeners['file-action']({ detail: { action: 'paste_into', uuid: 'picked', name: 'Picked', nodeType: 'folder' } });
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.deepEqual(posted(), [[OPERATIONS, {
    kind: 'move',
    items: [{ uuid: 'a', on_conflict: 'rename' }],
    target: 'picked',
  }]]);
});

test('Ctrl+V in a view that is no folder (Recent, Shared with me) pastes nothing', async () => {
  const items = [{ uuid: 'a', name: 'report.pdf', nodeType: 'file', sourceFolder: 'src' }];
  const { browser, posted } = makeBrowser({
    folderView: false,
    clipboard: { getItems: () => items, isCopy: () => false },
    report: finished('move', { done: 1 }),
  });

  await browser.pasteFromClipboard();

  assert.deepEqual(posted(), []);
});
