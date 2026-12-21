'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

// A long listing asks for its actions in slices, so the first rows get
// their context menu, favourite toggle and bulk bar before the last ones
// are answered.
function makeTable(fetchCalls, { deferred = false, failing = [], alerts = [] } = {}) {
  const ctx = loadScripts([
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    'workspace/files/ui/static/files/ui/js/table.js',
  ], {
    _filePrefsCache: {},
    document: { createDocumentFragment: () => ({ appendChild() {} }), getElementById: () => null },
    getCSRFToken: () => 'token',
    AppAlert: { error: (message) => alerts.push(message) },
    fetch: (url, options) => {
      const { uuids } = JSON.parse(options.body);
      const call = { url, uuids };
      // The wire shape: one catalogue, and per file the keys that apply.
      const response = {
        ok: true,
        json: async () => ({
          actions: { rename: { id: 'rename', bulk: false } },
          files: Object.fromEntries(uuids.map((uuid) => [uuid, ['rename']])),
        }),
      };
      let promise;
      if (failing.includes(fetchCalls.length)) {
        promise = Promise.reject(new TypeError('Failed to fetch'));
      } else if (deferred) {
        promise = new Promise((resolve) => { call.resolve = () => resolve(response); });
      } else {
        promise = Promise.resolve(response);
      }
      fetchCalls.push(call);
      return promise;
    },
  });
  return ctx.fileTableWithView();
}

// The items the listing holds, as the table indexes them by uuid.
function hold(table, uuids) {
  table._itemsByUuid = new Map(uuids.map((uuid) => [uuid, { dataset: { uuid } }]));
  return uuids;
}

function uuids(count) {
  return Array.from({ length: count }, (_, i) => `uuid-${i}`);
}

test('fetchActions asks in slices of 200 and merges the answers', async () => {
  const fetchCalls = [];
  const table = makeTable(fetchCalls);
  const held = hold(table, uuids(450));

  await table.fetchActions();

  assert.deepStrictEqual(fetchCalls.map((c) => c.uuids.length), [200, 200, 50]);
  assert.ok(fetchCalls.every((c) => c.url === '/api/v1/files/available-actions'));
  assert.deepStrictEqual(Array.from(fetchCalls.flatMap((c) => c.uuids)), held);
  assert.equal(Object.keys(table.actionsMap).length, 450);
  assert.equal(table.actionsMap['uuid-449'][0].id, 'rename');
  assert.equal(table.actionsLoading, false);
});

test('fetchActions exposes each slice as it lands, without waiting for the others', async () => {
  const fetchCalls = [];
  const table = makeTable(fetchCalls, { deferred: true });
  hold(table, uuids(450));

  const done = table.fetchActions();
  assert.equal(fetchCalls.length, 3);

  fetchCalls[1].resolve();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(Object.keys(table.actionsMap).length, 200);
  assert.ok(table.actionsMap['uuid-200']);
  assert.equal(table.actionsMap['uuid-0'], undefined);
  assert.equal(table.actionsLoading, true);

  fetchCalls[0].resolve();
  fetchCalls[2].resolve();
  await done;
  assert.equal(Object.keys(table.actionsMap).length, 450);
  assert.equal(table.actionsLoading, false);
});

test('a slice lost to the network does not cost the other slices their answers', async () => {
  const fetchCalls = [];
  const table = makeTable(fetchCalls, { failing: [1] });
  hold(table, uuids(450));

  await table.fetchActions();

  assert.equal(Object.keys(table.actionsMap).length, 250);
  assert.ok(table.actionsMap['uuid-0']);
  assert.equal(table.actionsMap['uuid-200'], undefined);
  assert.ok(table.actionsMap['uuid-449']);
  assert.equal(table.actionsLoading, false);
});

test('actions that could not be loaded are reported, once', async () => {
  const alerts = [];
  const table = makeTable([], { failing: [0, 1], alerts });
  hold(table, uuids(450));

  await table.fetchActions();

  assert.deepEqual(alerts, ['Could not load what can be done with some items. Refresh to try again.']);
});

test('actions that all came in report nothing', async () => {
  const alerts = [];
  const table = makeTable([], { alerts });
  hold(table, uuids(10));

  await table.fetchActions();

  assert.deepEqual(alerts, []);
});

test('fetchActions still sends one request for a small listing', async () => {
  const fetchCalls = [];
  const table = makeTable(fetchCalls);
  hold(table, ['a', 'b']);

  await table.fetchActions();

  assert.deepStrictEqual(fetchCalls.map((c) => Array.from(c.uuids)), [['a', 'b']]);
});

test('a page appended asks the actions of its own items only', async () => {
  const fetchCalls = [];
  const table = makeTable(fetchCalls);
  const children = ['a', 'b'].map((uuid) => ({ dataset: { uuid }, setAttribute() {}, removeAttribute() {} }));
  table._items = { children };
  table._itemsByUuid = new Map();
  table._rowsChanged();
  await new Promise((resolve) => setImmediate(resolve));

  children.push({ dataset: { uuid: 'c' }, setAttribute() {}, removeAttribute() {} });
  table._rowsChanged();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepStrictEqual(fetchCalls.map((c) => Array.from(c.uuids)), [['a', 'b'], ['c']]);
  assert.equal(table.loadedCount, 3);
});
