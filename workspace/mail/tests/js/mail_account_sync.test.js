'use strict';

// The sync endpoint only queues the work (202, no body). syncAccount() reads
// the account's updated_at before queueing, keeps the spinner up until the
// account row moves past that timestamp, and only then reloads folders and
// messages.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

const STALE_AT = '2026-09-27T09:00:00.000000Z';
const QUEUED_AT = '2026-09-27T10:00:00.000000Z';
const DONE_AT = '2026-09-27T10:00:05.123456Z';

// Without a body, reading one fails as it does in a browser.
function response(status, body) {
  return {
    status,
    ok: status >= 200 && status < 300,
    json: async () => {
      if (body === undefined) throw new SyntaxError('Unexpected end of JSON input');
      return body;
    },
  };
}

// The read before queueing answers `before`; every read after the sync was
// queued is a poll, answered from `accountSnapshots` (the last one repeats).
function makeApp(accountSnapshots, {
  syncResponse = response(202),
  before = response(200, { uuid: 'acc-1', updated_at: QUEUED_AT }),
} = {}) {
  const calls = { requests: [], polls: 0, folders: 0, labels: 0, messages: 0, spinnerDuringReload: null, dialogs: [] };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_accounts.js',
  ], {
    AppDialog: { async message(opts) { calls.dialogs.push(opts); } },
  });
  const app = ctx.mailAccountsMixin();
  let queued = false;
  Object.assign(app, {
    accounts: [{ uuid: 'acc-1', updated_at: STALE_AT, expanded: true }],
    syncingAccounts: {},
    selectedFolder: { account: { uuid: 'acc-1' } },
    _listSpansAccounts: () => false,
    async _syncPollDelay() {},
    async _fetch(url, opts = {}) {
      calls.requests.push(`${opts.method || 'GET'} ${url}`);
      if (opts.method === 'POST') {
        queued = true;
        return syncResponse;
      }
      if (!queued) return before;
      const snapshot = accountSnapshots[Math.min(calls.polls, accountSnapshots.length - 1)];
      calls.polls++;
      return snapshot instanceof Error ? Promise.reject(snapshot) : response(200, snapshot);
    },
    async loadFolders() {
      calls.folders++;
      calls.spinnerDuringReload = this.syncingAccounts['acc-1'];
    },
    async fetchLabels() { calls.labels++; },
    async loadMessages() { calls.messages++; },
  });
  return { app, calls };
}

test('syncAccount polls until updated_at moves, then reloads', async () => {
  const { app, calls } = makeApp([
    { uuid: 'acc-1', updated_at: QUEUED_AT },
    { uuid: 'acc-1', updated_at: QUEUED_AT },
    { uuid: 'acc-1', updated_at: DONE_AT, last_sync_error: '' },
  ]);

  await app.syncAccount('acc-1');

  assert.equal(calls.polls, 3);
  assert.equal(calls.folders, 1);
  assert.equal(calls.labels, 1, 'the sync may have removed labelled messages');
  assert.equal(calls.messages, 1);
  assert.equal(calls.spinnerDuringReload, true);
  assert.equal(app.syncingAccounts['acc-1'], false);
});

test('the account is read before the sync is queued, then polled', async () => {
  const { app, calls } = makeApp([{ uuid: 'acc-1', updated_at: DONE_AT }]);

  await app.syncAccount('acc-1');

  assert.deepEqual(calls.requests, [
    'GET /api/v1/mail/accounts/acc-1',
    'POST /api/v1/mail/accounts/acc-1/sync',
    'GET /api/v1/mail/accounts/acc-1',
  ]);
});

test('the wait starts from the row the server holds, not from the page copy', async () => {
  // The page's account is older than the row: a poll answering the row as it
  // was when the sync was queued is not a finished sync.
  const { app, calls } = makeApp([
    { uuid: 'acc-1', updated_at: QUEUED_AT },
    { uuid: 'acc-1', updated_at: DONE_AT },
  ]);

  await app.syncAccount('acc-1');

  assert.equal(calls.polls, 2);
  assert.equal(app.accounts[0].updated_at, DONE_AT);
});

test('the finished account replaces the stale one, keeping UI fields', async () => {
  const { app } = makeApp([{ uuid: 'acc-1', updated_at: DONE_AT, last_sync_error: 'Some folders failed to sync.' }]);

  await app.syncAccount('acc-1');

  assert.equal(app.accounts[0].last_sync_error, 'Some folders failed to sync.');
  assert.equal(app.accounts[0].expanded, true);
});

test('a network error while polling does not end the wait', async () => {
  const { app, calls } = makeApp([
    new Error('offline'),
    { uuid: 'acc-1', updated_at: DONE_AT },
  ]);

  await app.syncAccount('acc-1');

  assert.equal(calls.polls, 2);
  assert.equal(calls.folders, 1);
});

test('a sync that never lands gives up instead of spinning forever', async () => {
  const { app, calls } = makeApp([{ uuid: 'acc-1', updated_at: QUEUED_AT }]);

  await app.syncAccount('acc-1');

  assert.ok(calls.polls > 1);
  assert.equal(calls.folders, 1);
  assert.equal(app.syncingAccounts['acc-1'], false);
});

test('a sync queued for an account that could not be read reloads without waiting', async () => {
  const { app, calls } = makeApp([], { before: response(500, {}) });

  await app.syncAccount('acc-1');

  assert.equal(calls.polls, 0);
  assert.equal(calls.folders, 1);
  assert.equal(app.syncingAccounts['acc-1'], false);
});

test('a refused sync shows the server detail and reloads nothing', async () => {
  const { app, calls } = makeApp([], { syncResponse: response(409, { detail: 'Account is inactive' }) });

  await app.syncAccount('acc-1');

  assert.equal(calls.dialogs.length, 1);
  assert.equal(calls.dialogs[0].message, 'Account is inactive');
  assert.equal(calls.polls, 0);
  assert.equal(calls.folders, 0);
  assert.equal(app.syncingAccounts['acc-1'], false);
});

test('a sync that could not be queued shows the server detail', async () => {
  const { app, calls } = makeApp([], { syncResponse: response(503, { detail: 'Sync could not be queued' }) });

  await app.syncAccount('acc-1');

  assert.equal(calls.dialogs[0].message, 'Sync could not be queued');
  assert.equal(calls.folders, 0);
});

test('a refusal that carries no sentence falls back to the generic one', async () => {
  const { app, calls } = makeApp([], { syncResponse: response(502) });

  await app.syncAccount('acc-1');

  assert.equal(calls.dialogs[0].message, 'Failed to sync account');
  assert.equal(calls.folders, 0);
});

test('a sync reloads a list that spans every account', async () => {
  const { app, calls } = makeApp([{ uuid: 'acc-1', updated_at: DONE_AT }]);
  app.selectedFolder = null;
  app._listSpansAccounts = () => true;

  await app.syncAccount('acc-1');

  assert.equal(calls.messages, 1);
});

test('a sync leaves alone the folder of another account', async () => {
  const { app, calls } = makeApp([{ uuid: 'acc-1', updated_at: DONE_AT }]);
  app.selectedFolder = { account: { uuid: 'acc-2' } };

  await app.syncAccount('acc-1');

  assert.equal(calls.messages, 0);
});

test('a caller that reloads the list itself is left to it', async () => {
  const { app, calls } = makeApp([{ uuid: 'acc-1', updated_at: DONE_AT }]);

  await app.syncAccount('acc-1', { reload: false });

  assert.equal(calls.folders, 1);
  assert.equal(calls.messages, 0);
});
