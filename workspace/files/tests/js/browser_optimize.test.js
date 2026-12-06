'use strict';

// Optimizing converts the files to a smaller format: their bytes and their
// extension change, and the originals go to the trash. These tests pin that
// the user is asked first, that the bulk bar, the menu and the browser all
// carry the action, and the operation it starts.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { loadScript, loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS } = require('./api');

const OPERATIONS = '/api/v1/files/operations';

class FakeEvent {
  constructor(type, init) { this.type = type; this.detail = init && init.detail; }
}

function finished(counts) {
  return {
    uuid: 'op-1', kind: 'optimize', status: 'completed', target: null, target_name: '',
    total: 2, processed: 2, bytes_total: null, bytes_done: 0, counts, errors: [],
    cancel_requested: false,
  };
}

const JPEG_TO_JPEG_XL = {
  id: 'jpeg_to_jpeg_xl', types: ['jpeg'], extension: 'jxl', max_size: 1,
  description: 'A JPEG becomes a JPEG XL about a sixth smaller, without any loss of quality.',
};

// *conversions* is what GET /api/v1/files/conversions answers, or null for a
// request that fails.
function makeBrowser({
  confirmed = true, report = finished({ done: 2 }), conversions = [JPEG_TO_JPEG_XL], refusal = null,
  itemLimit = null,
} = {}) {
  const fetched = [];
  const dispatched = [];
  const alerts = [];
  const requests = [];
  const confirms = [];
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
      getElementById: (id) => (id === 'file-operations-item-limit' && itemLimit ? { textContent: String(itemLimit) } : null),
      querySelector: () => null,
    },
    CSS: { escape: String },
    location: { pathname: '/files', search: '' },
    getCSRFToken: () => 'token',
    addEventListener: () => {},
    dispatchEvent: (event) => { dispatched.push(event.type); return true; },
    CustomEvent: FakeEvent,
    fetch: async (url) => {
      fetched.push(url);
      if (conversions === null) throw new TypeError('Failed to fetch');
      return { ok: true, json: async () => conversions };
    },
  });
  const store = ctx.createFileOperations({
    request: async (url, { method, body }) => {
      requests.push([method, url, body === undefined ? null : JSON.parse(JSON.stringify(body))]);
      if (method !== 'POST') return { ok: true, status: 204, body: null };
      return refusal || { ok: true, status: 202, body: report };
    },
    notify: () => {},
  });
  ctx.Alpine = { store: () => store };
  // Declared the way dialogs.js declares it: a top-level const, which never
  // becomes a property of window.
  ctx.__confirm = async (options) => { confirms.push(options); return confirmed; };
  vm.runInContext('const AppDialog = { confirm: __confirm };', ctx);
  ctx.AppAlert = {
    info: (m) => alerts.push(['info', m]),
    success: (m) => alerts.push(['success', m]),
    warning: (m) => alerts.push(['warning', m]),
    error: (m) => alerts.push(['error', m]),
  };
  const browser = ctx.fileBrowser();
  const posted = () => requests.filter(([method]) => method === 'POST').map(([, url, body]) => [url, body]);
  return { ctx, browser, alerts, confirms, posted, fetched, dispatched };
}

test('a selection is optimized in one operation once the user agrees', async () => {
  const { browser, alerts, confirms, posted } = makeBrowser();

  await browser.optimizeItems({ uuids: ['a', 'b'], count: 2 });

  assert.equal(confirms.length, 1);
  assert.equal(confirms[0].title, 'Optimize these files?');
  assert.equal(
    confirms[0].message,
    'Convert 2 files to a more compact format. '
      + 'A JPEG becomes a JPEG XL about a sixth smaller, without any loss of quality. '
      + 'Their names change to match their new format, and the originals go to the trash, '
      + 'where you can restore them; the space is freed once the trash is emptied.',
  );
  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'optimize', items: [{ uuid: 'a' }, { uuid: 'b' }] }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Optimized 2 files']]);
});

test('a whole listing is optimized by its query', async () => {
  const { browser, posted } = makeBrowser();
  const query = { folder: 'f' };

  await browser.optimizeItems({ uuids: ['a'], count: 1200, query });

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'optimize', query }]]);
});

test('the conversions are read once, then kept', async () => {
  const { browser, fetched } = makeBrowser();

  await browser.optimizeItems(['a']);
  await browser.optimizeItems(['b']);

  assert.deepEqual(fetched, ['/api/v1/files/conversions']);
});

test('without the conversions the user is still asked, in general terms', async () => {
  const { browser, confirms, posted } = makeBrowser({ conversions: null });

  await browser.optimizeItems(['a']);

  assert.match(confirms[0].message, /^Convert 1 file to a more compact format\. Its name changes/);
  assert.equal(posted().length, 1);
});

test('the selection is cleared once the files went through', async () => {
  const { browser, dispatched } = makeBrowser();

  await browser.optimizeItems(['a']);

  assert.deepEqual(dispatched, ['clear-file-selection']);
});

test('a refused optimization keeps the selection, to try again', async () => {
  const { browser, alerts, dispatched } = makeBrowser({
    refusal: { ok: false, status: 429, body: { detail: 'Too many operations in progress.' } },
  });

  await browser.optimizeItems(['a']);

  assert.deepEqual(Array.from(alerts), [['error', 'Too many operations in progress.']]);
  assert.deepEqual(dispatched, []);
});

test('a selection past what one operation takes is sent as several', async () => {
  const { browser, posted, dispatched } = makeBrowser({ itemLimit: 1 });

  await browser.optimizeItems({ uuids: ['a', 'b'], count: 2 });

  assert.deepEqual(posted(), [
    [OPERATIONS, { kind: 'optimize', items: [{ uuid: 'a' }] }],
    [OPERATIONS, { kind: 'optimize', items: [{ uuid: 'b' }] }],
  ]);
  assert.deepEqual(dispatched, ['clear-file-selection']);
});

test('an operation stopped before the end keeps the selection', async () => {
  const cancelled = { ...finished({ done: 1 }), status: 'cancelled' };
  for (const selection of [{ uuids: ['a', 'b'], count: 2 }, { uuids: ['a'], count: 1200, query: { folder: 'f' } }]) {
    const { browser, dispatched } = makeBrowser({ report: cancelled, itemLimit: 1 });

    await browser.optimizeItems(selection);

    assert.deepEqual(dispatched, [], JSON.stringify(selection));
  }
});

test('nothing is sent when the user declines', async () => {
  const { browser, posted } = makeBrowser({ confirmed: false });

  await browser.optimizeItems(['a']);

  assert.deepEqual(posted(), []);
});

test('the toast says which files were left as they were', () => {
  const { ctx } = makeBrowser();
  const summary = (counts) => ctx.fileActions.optimizeSummary({ counts });

  assert.equal(summary({ done: 2 }), 'Optimized 2 files');
  assert.equal(summary({ done: 3, skipped: 1 }), 'Optimized 3 files. 1 file already as compact as it gets');
  assert.equal(summary({ skipped: 2 }), '2 files already as compact as they get');
});

test('a second click while the first is asked about sends nothing more', async () => {
  const { browser, confirms, posted } = makeBrowser();

  await Promise.all([browser.optimizeItems(['a']), browser.optimizeItems(['a'])]);

  assert.equal(confirms.length, 1);
  assert.equal(posted().length, 1);
});

test('the bulk bar sends optimize with the selection', () => {
  const dispatched = [];
  const ctx = loadScripts([
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    'workspace/files/ui/static/files/ui/js/table.js',
  ], {
    _filePrefsCache: {},
    document: { createDocumentFragment: () => ({ appendChild() {} }), getElementById: () => null },
    CustomEvent: FakeEvent,
    dispatchEvent: (event) => dispatched.push(event),
  });
  const table = ctx.fileTableWithView();
  table.selectedUuids = new Set(['a', 'b']);
  table.bulkActions = [{ id: 'optimize' }];

  table.executeBulkAction({ id: 'optimize' });

  assert.equal(dispatched[0].type, 'bulk-action');
  assert.equal(dispatched[0].detail.action, 'optimize');
  assert.deepEqual(Array.from(dispatched[0].detail.uuids), ['a', 'b']);
});

test('the menu of a selection sends optimize with that selection', () => {
  const dispatched = [];
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/context_menu.js', {
    CustomEvent: FakeEvent,
    dispatchEvent: (event) => dispatched.push(event),
  });
  const menu = ctx.contextMenu();
  menu.nodeData = { uuid: 'a', selection: { uuids: ['a', 'b'], count: 2 } };

  menu.executeAction({ id: 'optimize' });

  assert.equal(dispatched[0].type, 'bulk-action');
  assert.deepEqual({ ...dispatched[0].detail }, { action: 'optimize', uuids: ['a', 'b'], count: 2 });
});
