'use strict';

// Removing a file from one's shares: asked first, sent once confirmed, and
// the listing only told of it when the server did it.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS, reply } = require('./api');

// The one share a recipient is listed: theirs.
const OWN = reply(200, [{ uuid: 'share-1' }]);

function makeBrowser(answer, { confirmed = true } = {}) {
  const requests = [];
  const alerts = [];
  const listeners = {};
  const ctx = loadScripts([
    ...API_ERROR_SCRIPTS,
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    'workspace/files/ui/static/files/ui/js/browser.js',
  ], {
    tagsMixin: () => ({}),
    propertiesPanelMixin: () => ({}),
    document: { getElementById: () => null, querySelector: () => null },
    addEventListener: (type, handler) => { listeners[type] = handler; },
    CSS: { escape: String },
    getCSRFToken: () => 'token',
    AppAlert: { error: (message) => alerts.push(message) },
    AppDialog: { confirm: async () => confirmed },
    fetch: async (url, options) => {
      const method = options.method || 'GET';
      requests.push(`${method} ${url}`);
      return method === 'GET' ? OWN : answer;
    },
  });
  const browser = ctx.fileBrowser();
  const refreshed = [];
  browser.refreshFolderBrowser = (uuids) => refreshed.push(...uuids);
  return { browser, requests, alerts, refreshed, listeners };
}

test('a confirmed removal deletes the share that names the user and places the row again', async () => {
  const { browser, requests, alerts, refreshed } = makeBrowser(reply(204));

  await browser.confirmRemoveOwnShare('a', 'report.pdf');

  assert.deepEqual(requests, ['GET /api/v1/files/a/shares?user=me', 'DELETE /api/v1/files/shares/share-1']);
  assert.deepEqual(refreshed, ['a']);
  assert.deepEqual(alerts, []);
});

test('a removal not confirmed asks nothing of the server', async () => {
  const { browser, requests, refreshed } = makeBrowser(reply(204), { confirmed: false });

  await browser.confirmRemoveOwnShare('a', 'report.pdf');

  assert.deepEqual(requests, []);
  assert.deepEqual(refreshed, []);
});

test('a refused removal says why and leaves the listing alone', async () => {
  const { browser, alerts, refreshed } = makeBrowser(reply(403, { detail: 'Not yours to remove.' }));

  await browser.confirmRemoveOwnShare('a', 'report.pdf');

  assert.deepEqual(alerts, ['Not yours to remove.']);
  assert.deepEqual(refreshed, []);
});

test('the menu action reaches the removal', () => {
  const { browser, listeners } = makeBrowser(reply(204));
  const asked = [];
  browser.confirmRemoveOwnShare = (uuid, name) => asked.push([uuid, name]);

  browser._initFileActions();
  listeners['file-action']({ detail: { action: 'remove_own_share', uuid: 'a', name: 'report.pdf' } });

  assert.deepEqual(asked, [['a', 'report.pdf']]);
});
