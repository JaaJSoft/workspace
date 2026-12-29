'use strict';

// resync() is what mail runs when the SSE stream comes back up - a resumed
// tab, or a bfcache restore after a mobile back gesture. It has to refresh
// the unread counts in the sidebar as well as the open message list, or the
// user sees a folder tree from before the freeze.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

function makeApp() {
  const ctx = loadScript('workspace/mail/ui/static/mail/ui/js/mail.js', {
document: { getElementById: () => null },
    sidebarPreference: sidebarPreferenceStub(),
    attachmentInputMixin: () => ({}),
    mailAccountsMixin: () => ({}),
    mailFoldersMixin: () => ({}),
    mailMessagesMixin: () => ({}),
    mailBodyFrameMixin: () => ({}),
    mailComposeMixin: () => ({}),
    mailLabelsMixin: () => ({}),
    mailAiMixin: () => ({}),
    mailRulesMixin: () => ({}),
    mailRulesFormMixin: () => ({}),
  });

  const calls = { folders: [], labels: [], messages: 0, drafts: 0 };
  const app = ctx.mailApp();
  Object.assign(app, {
    accounts: [{ uuid: 'acc-1' }, { uuid: 'acc-2' }],
    async loadFolders(uuid) { calls.folders.push(uuid); },
    async fetchLabels() { calls.labels.push('labels'); },
    async loadMessages() { calls.messages++; },
    async settleDraftCopies() { calls.drafts++; },
  });
  return { app, calls };
}

test('resync refreshes the folders of every account and the labels once', async () => {
  const { app, calls } = makeApp();

  await app.resync();

  assert.deepEqual(Array.from(calls.folders), ['acc-1', 'acc-2']);
  assert.deepEqual(Array.from(calls.labels), ['labels']);
});

test('resync reloads the open message list', async () => {
  const { app, calls } = makeApp();

  await app.resync();

  assert.equal(calls.messages, 1);
});

test('resync asks what became of the draft saves', async () => {
  const { app, calls } = makeApp();

  await app.resync();

  assert.equal(calls.drafts, 1);
});

test('resync reloads messages only after the folder counts have landed', async () => {
  const { app, calls } = makeApp();
  const order = [];
  app.loadFolders = async () => {
    await Promise.resolve();
    order.push('folders');
  };
  app.loadMessages = async () => { order.push('messages'); };

  await app.resync();

  assert.deepEqual(order, ['folders', 'folders', 'messages']);
  assert.equal(calls.messages, 0);
});

test('resync is a no-op on accounts when the user has none', async () => {
  const { app, calls } = makeApp();
  app.accounts = [];

  await app.resync();

  assert.deepEqual(Array.from(calls.folders), []);
  assert.equal(calls.messages, 1, 'loadMessages self-guards, so calling it is safe');
});
