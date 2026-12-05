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

function makeBrowser({ confirmed = true, report = finished({ done: 2 }) } = {}) {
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
    document: { addEventListener: () => {}, getElementById: () => null, querySelector: () => null },
    CSS: { escape: String },
    location: { pathname: '/files', search: '' },
    getCSRFToken: () => 'token',
    addEventListener: () => {},
    dispatchEvent: () => true,
    CustomEvent: FakeEvent,
  });
  const store = ctx.createFileOperations({
    request: async (url, { method, body }) => {
      requests.push([method, url, body === undefined ? null : JSON.parse(JSON.stringify(body))]);
      return method === 'POST' ? { ok: true, status: 202, body: report } : { ok: true, status: 204, body: null };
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
  return { browser, alerts, confirms, posted };
}

test('a selection is optimized in one operation once the user agrees', async () => {
  const { browser, alerts, confirms, posted } = makeBrowser();

  await browser.optimizeItems({ uuids: ['a', 'b'], count: 2 });

  assert.equal(confirms.length, 1);
  assert.equal(confirms[0].title, 'Optimize these files?');
  assert.match(confirms[0].message, /^Convert 2 files to JPEG XL/);
  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'optimize', items: [{ uuid: 'a' }, { uuid: 'b' }] }]]);
  assert.deepEqual(Array.from(alerts), [['success', 'Optimized 2 files']]);
});

test('a whole listing is optimized by its query', async () => {
  const { browser, posted } = makeBrowser();
  const query = { folder: 'f' };

  await browser.optimizeItems({ uuids: ['a'], count: 1200, query });

  assert.deepEqual(posted(), [[OPERATIONS, { kind: 'optimize', query }]]);
});

test('nothing is sent when the user declines', async () => {
  const { browser, posted } = makeBrowser({ confirmed: false });

  await browser.optimizeItems(['a']);

  assert.deepEqual(posted(), []);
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
