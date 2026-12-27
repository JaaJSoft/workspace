'use strict';

// The labels are the person's, shared by every account: what the page does
// with them when an account is synced, removed, or its rules opened.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

function makeApp() {
  const calls = { labelLoads: 0, messageLoads: 0, errors: [], requests: [] };
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/api_errors.js',
      'workspace/common/static/ui/js/latest_only.js',
      'workspace/common/static/ui/js/attachment_input.js',
      'workspace/mail/ui/static/mail/ui/js/mail_accounts.js',
      'workspace/mail/ui/static/mail/ui/js/mail_folders.js',
      'workspace/mail/ui/static/mail/ui/js/mail_messages.js',
      'workspace/mail/ui/static/mail/ui/js/mail_body_frame.js',
      'workspace/mail/ui/static/mail/ui/js/mail_compose.js',
      'workspace/mail/ui/static/mail/ui/js/mail_labels.js',
      'workspace/mail/ui/static/mail/ui/js/mail_ai.js',
      'workspace/mail/ui/static/mail/ui/js/mail_rules.js',
      'workspace/mail/ui/static/mail/ui/js/mail_rules_form.js',
      'workspace/mail/ui/static/mail/ui/js/mail.js',
    ],
    {
      URL,
      URLSearchParams,
      location: new URL('http://testserver/mail'),
      navHistory: { push() {}, replace() {}, returnTo() { return false; } },
      document: { getElementById: () => ({ showModal() {} }) },
      sidebarPreference: sidebarPreferenceStub(),
      AppDialog: { confirm: async () => true, message: async () => {} },
      getCSRFToken: () => 'csrf',
      AppAlert: { error: (message) => calls.errors.push(message), warning() {} },
      fetch: async (url) => { calls.requests.push(url); return { ok: true, status: 200, json: async () => [] }; },
      console: { ...console, warn() {} },
    },
  );
  const app = ctx.mailApp();
  Object.assign(app, {
    accounts: [{ uuid: 'acc-1' }, { uuid: 'acc-2' }],
    async fetchLabels() { calls.labelLoads += 1; },
    async loadMessages() { calls.messageLoads += 1; },
    async loadFolders() {},
  });
  return { app, calls };
}

test('a label refreshed while one account fails to sync still shows the others', async () => {
  const { app, calls } = makeApp();
  app.selectedLabel = { uuid: 'label-1' };
  app.syncAccount = async (uuid) => {
    if (uuid === 'acc-2') throw new TypeError('Failed to fetch');
  };

  await app.refreshFolder();

  assert.equal(calls.labelLoads, 1);
  assert.equal(calls.messageLoads, 1);
  assert.equal(calls.errors.length, 1);
});

test('refreshing a label lists its messages once, however many accounts are synced', async () => {
  const { app, calls } = makeApp();
  app.selectedLabel = { uuid: 'label-1' };
  const queued = [];
  // An account that cannot be read is synced without waiting for the end.
  app._fetch = async (url, { method = 'GET' } = {}) => {
    if (method === 'GET') return { ok: false, status: 500, json: async () => ({}) };
    queued.push(url);
    return { ok: true, status: 202 };
  };

  await app.refreshFolder();

  assert.deepEqual(queued, ['/api/v1/mail/accounts/acc-1/sync', '/api/v1/mail/accounts/acc-2/sync']);
  assert.equal(calls.messageLoads, 1);
});

test('deleting the label on screen leaves none of its rows under All Inboxes', async () => {
  const { app } = makeApp();
  app.selectedLabel = { uuid: 'label-1' };
  app.labelModal = { uuid: 'label-1', name: 'Invoices' };
  app.closeLabelModal = () => {};
  app.messages = [{ uuid: 'm1' }];

  // loadMessages() reads nothing here, as when the request fails.
  await app.deleteLabelConfirm();

  assert.equal(app.unifiedInbox, true);
  assert.equal(app.messages.length, 0);
});

test('removing an account reloads the labels it leaves behind', async () => {
  const { app, calls } = makeApp();
  app._fetch = async () => ({ ok: true, status: 204 });

  await app.removeAccount('acc-1');

  assert.deepEqual(Array.from(app.accounts, (account) => account.uuid), ['acc-2']);
  assert.equal(calls.labelLoads, 1);
});

test('opening rules loads the labels again when their first load failed', async () => {
  const { app, calls } = makeApp();
  app.folders = { 'acc-1': [] };
  app.labelsLoaded = false;

  await app.showRules({ uuid: 'acc-1' });

  assert.equal(calls.labelLoads, 1);
});

test('opening rules leaves labels already loaded alone', async () => {
  const { app, calls } = makeApp();
  app.folders = { 'acc-1': [] };
  app.labelsLoaded = true;

  await app.showRules({ uuid: 'acc-1' });

  assert.equal(calls.labelLoads, 0);
});
