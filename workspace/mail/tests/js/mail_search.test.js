'use strict';

// The search box: what a search of every folder changes in the list around
// it, and how its operators are told apart from its words.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const OPERATORS = ['from', 'to', 'label', 'in', 'after', 'before', 'has', 'is'];

function makeApp() {
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/api_errors.js',
      'workspace/common/static/ui/js/html.js',
      'workspace/common/static/ui/js/highlight.js',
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
      URLSearchParams,
      gettext: (text) => text,
      document: {
        getElementById: (id) => (
          id === 'mail-search-operators-data' ? { textContent: JSON.stringify(OPERATORS) } : null
        ),
      },
      sidebarPreference: sidebarPreferenceStub(),
    },
  );
  return ctx.mailApp();
}

const marked = (html) => Array.from(html.matchAll(/<mark[^>]*>([^<]*)<\/mark>/g), (m) => m[1]);

test('the operators are left out of what is highlighted', () => {
  const app = makeApp();
  app.filters.search = 'invoice from:alice in:"Sent Items"';
  assert.deepEqual(marked(app.highlightSearch('Your invoice from alice')), ['invoice']);
});

test('a name:value the server takes for words is highlighted', () => {
  const app = makeApp();
  app.filters.search = '10:30';
  assert.deepEqual(marked(app.highlightSearch('Standup moved to 10:30')), ['10:30']);
  app.filters.search = 'tag:finance';
  assert.deepEqual(marked(app.highlightSearch('see tag:finance')), ['tag:finance']);
});

const INBOX = { uuid: 'inbox', type: 'inbox', unread_count: 4, aliases: [] };
const ARCHIVE = {
  uuid: 'archive',
  type: 'archive',
  unread_count: 2,
  aliases: [{ uuid: 'old-archive', display_name: 'Old archive' }],
};

test('reading a result of every folder counts down its own folder', () => {
  const app = makeApp();
  app.folders = { acc: [INBOX, ARCHIVE] };
  app.selectedFolder = INBOX;
  app.filters.everywhere = true;

  app._adjustUnreadCount({ account: { uuid: 'acc' }, folder: { uuid: 'old-archive' }, labels: [] }, -1);

  assert.equal(ARCHIVE.unread_count, 1);
  assert.equal(INBOX.unread_count, 4);
});

test('refreshing a search of every folder syncs every account', async () => {
  const app = makeApp();
  app.accounts = [{ uuid: 'a' }, { uuid: 'b' }];
  app.selectedFolder = { uuid: 'inbox', account: { uuid: 'a' } };
  app.filters.everywhere = true;
  const synced = [];
  app.syncAccount = async (uuid) => { synced.push(uuid); };
  app.loadMessages = async () => {};

  await app.refreshFolder();

  assert.deepEqual(synced, ['a', 'b']);
});

test('a refused search overtaken by another one leaves no warning', async () => {
  const app = makeApp();
  app.unifiedInbox = true;
  let answerRefusal;
  const refusal = {
    ok: false,
    status: 400,
    json: () => new Promise((resolve) => { answerRefusal = () => resolve({ q: ['before: takes a day.'] }); }),
  };
  const found = {
    ok: true,
    status: 200,
    headers: { get: () => null },
    json: async () => [{ uuid: 'm1' }],
  };
  const answers = [refusal, found];
  app._fetch = async () => answers.shift();

  const first = app.loadMessages();
  await new Promise((resolve) => setImmediate(resolve));
  await app.loadMessages();
  answerRefusal();
  await first;

  assert.equal(app.searchError, '');
  assert.deepEqual(Array.from(app.messages, (m) => m.uuid), ['m1']);
});

test('a refused search says why', async () => {
  const app = makeApp();
  app.unifiedInbox = true;
  app._fetch = async () => ({ ok: false, status: 400, json: async () => ({ q: ['before: takes a day.'] }) });

  await app.loadMessages();

  assert.equal(app.searchError, 'before: takes a day.');
  assert.deepEqual(Array.from(app.messages), []);
});
