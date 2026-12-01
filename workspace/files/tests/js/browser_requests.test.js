'use strict';

// What the Files page asks of the files API for a new file and for a
// sensitive mark, and what it tells the user when the answer is a refusal.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS, reply } = require('./api');

function makeBrowser(answer, { folder = 'folder-a' } = {}) {
  const requests = [];
  const alerts = [];
  const closed = [];
  const busy = [];
  const ctx = loadScripts([
    ...API_ERROR_SCRIPTS,
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    'workspace/files/ui/static/files/ui/js/browser.js',
  ], {
    tagsMixin: () => ({ toggleFileTag: async () => {} }),
    propertiesPanelMixin: () => ({}),
    document: {
      getElementById: (id) => {
        if (id === 'folder-browser') return { dataset: { folder } };
        if (id === 'create-file-dialog') return { close: () => closed.push(id) };
        return null;
      },
      // The row of an item, dimmed while an action runs on it.
      querySelector: (selector) => ({
        toggleAttribute: (name, on) => busy.push(`${selector.match(/data-uuid="(.+)"/)[1]}:${on}`),
      }),
    },
    CSS: { escape: String },
    getCSRFToken: () => 'token',
    AppAlert: { error: (message) => alerts.push(message) },
    fetch: async (url, options) => {
      requests.push([options.method, url, options.headers['Content-Type'], JSON.parse(options.body)]);
      return answer;
    },
  });
  const browser = ctx.fileBrowser();
  let refreshed = 0;
  browser.refreshFolderBrowser = () => { refreshed += 1; };
  return { browser, requests, alerts, closed, busy, refreshes: () => refreshed };
}

test('a new file is created empty, as JSON, in the folder on screen', async () => {
  const { browser, requests, closed, refreshes } = makeBrowser(reply(201, { uuid: 'f1' }));

  await browser.createFile('notes', 'md', '');

  assert.deepEqual(requests, [[
    'POST',
    '/api/v1/files',
    'application/json',
    { name: 'notes.md', node_type: 'file', mime_type: 'text/markdown', parent: 'folder-a' },
  ]]);
  assert.deepEqual(closed, ['create-file-dialog']);
  assert.equal(refreshes(), 1);
});

test('a new file at the personal root names no parent', async () => {
  const { browser, requests } = makeBrowser(reply(201, { uuid: 'f1' }), { folder: '' });

  await browser.createFile('data', 'custom', '.bin');

  assert.deepEqual(requests[0][3], { name: 'data.bin', node_type: 'file', mime_type: 'application/octet-stream' });
});

test('a file name the server refuses says why and keeps the dialog open', async () => {
  const { browser, alerts, closed } = makeBrowser(reply(400, { name: ['A file with this name already exists.'] }));

  await browser.createFile('notes', 'md', '');

  assert.deepEqual(alerts, ['A file with this name already exists.']);
  assert.deepEqual(closed, []);
});

test('a refusal without a reason falls back to the generic message', async () => {
  const { browser, alerts } = makeBrowser({ ok: false, status: 500, json: async () => { throw new Error('no body'); } });

  await browser.createFile('notes', 'md', '');

  assert.deepEqual(alerts, ['Failed to create file']);
});

test('marking files sensitive changes the selection in one batch, then refreshes', async () => {
  const { browser, requests, alerts, busy, refreshes } = makeBrowser(reply(200, []));

  await browser.markSensitive(['a', 'b'], true);

  assert.deepEqual(busy, ['a:true', 'b:true', 'a:false', 'b:false']);

  assert.deepEqual(requests, [[
    'POST',
    '/api/v1/files/batch',
    'application/json',
    { action: 'edit', uuids: ['a', 'b'], data: { is_sensitive: true } },
  ]]);
  assert.equal(refreshes(), 1);
  assert.deepEqual(alerts, []);
});

test('a sensitive mark the server refuses says why and refreshes nothing', async () => {
  const { browser, alerts, refreshes } = makeBrowser(
    reply(403, { detail: 'One or more files cannot be marked sensitive.' }),
  );

  await browser.markSensitive(['a'], false);

  assert.deepEqual(alerts, ['One or more files cannot be marked sensitive.']);
  assert.equal(refreshes(), 0);
});

test('a sensitive mark refused without a reason says so in the page\'s own words', async () => {
  const { browser, alerts } = makeBrowser(reply(502, null));

  await browser.markSensitive(['a'], true);

  assert.deepEqual(alerts, ['Failed to update the files']);
});

test('marking nothing sends nothing', async () => {
  const { browser, requests } = makeBrowser(reply(200, []));

  await browser.markSensitive([], true);

  assert.deepEqual(requests, []);
});
