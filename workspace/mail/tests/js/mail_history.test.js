'use strict';

// Mail's history contract: opening a message adds one entry, moving to
// another message, a folder or a label rewrites it, closing steps back
// through returnTo, and landing on the page or restoring an entry never
// adds one - whatever the screen size.
//
// The accounts signed in or removed while the page is open are here too: they
// need the same whole page, and removing one may rewrite the entry.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const ACCOUNT = '11111111-1111-4111-8111-111111111111';
const INBOX = '22222222-2222-4222-8222-222222222222';
const SENT = '33333333-3333-4333-8333-333333333333';
const LABEL = '44444444-4444-4444-8444-444444444444';
const MSG_A = '55555555-5555-4555-8555-555555555555';
const MSG_B = '66666666-6666-4666-8666-666666666666';

function makeApp(search = '') {
  const location = new URL(`http://testserver/mail${search}`);
  const writes = [];
  const navHistory = {
    push(url) {
      writes.push(['push', String(url)]);
      location.href = new URL(url, location.href).href;
    },
    replace(url) {
      writes.push(['replace', String(url)]);
      location.href = new URL(url, location.href).href;
    },
    returnTo(url) {
      writes.push(['returnTo', String(url)]);
      return false;
    },
  };
  const listeners = {};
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
      location,
      navHistory,
      document: { getElementById: () => null, addEventListener() {} },
      addEventListener(type, fn) { listeners[type] = fn; },
      sidebarPreference: sidebarPreferenceStub({ narrow: true }),
      AppDialog: { confirm: async () => true },
      _mailPrefsCache: {},
    },
  );
  const app = ctx.mailApp();
  const folders = [
    { uuid: INBOX, account: { uuid: ACCOUNT }, type: 'inbox', name: 'INBOX', aliases: [] },
    { uuid: SENT, account: { uuid: ACCOUNT }, type: 'sent', name: 'Sent', aliases: [] },
  ];
  const fetched = [];
  Object.assign(app, {
    accounts: [{ uuid: ACCOUNT }],
    $nextTick: (fn) => fn(),
    async loadFolders(uuid) { this.folders[uuid] = folders; },
    async fetchLabels() { this.labels = [{ uuid: LABEL }]; },
    async loadMessages() {},
    async _fetch(url) {
      fetched.push(url);
      if (url.endsWith('/body')) {
        return {
          ok: true,
          json: async () => ({ text: '', html: '', has_remote_images: false, embedded_attachments: [] }),
        };
      }
      const uuid = url.split('/').pop();
      return {
        ok: true,
        json: async () => ({
          uuid,
          account: { uuid: ACCOUNT },
          folder: { uuid: SENT, type: 'sent' },
          is_read: true,
        }),
      };
    },
  });
  return { app, writes, location, listeners, fetched };
}

const address = (location) => location.pathname + location.search;

test('opening a message pushes, moving to another one replaces', async () => {
  const { app, writes } = makeApp();
  await app.init();
  writes.length = 0;

  await app.selectMessage({ uuid: MSG_A, is_read: true });
  await app.selectMessage({ uuid: MSG_B, is_read: true });

  assert.deepEqual(writes, [
    ['push', `/mail?message=${MSG_A}`],
    ['replace', `/mail?message=${MSG_B}`],
  ]);
});

test('switching folder, label or inbox replaces, on a phone too', async () => {
  const { app, writes } = makeApp();
  await app.init();
  writes.length = 0;

  await app.selectFolder(app.folders[ACCOUNT][1]);
  app.selectLabel(app.labels[0]);
  await app.selectUnifiedInbox();

  assert.deepEqual(writes, [
    ['replace', `/mail?folder=${SENT}`],
    ['replace', `/mail?label=${LABEL}`],
    ['replace', '/mail'],
  ]);
});

test('closing a message returns to its list', async () => {
  const { app, writes } = makeApp(`?folder=${INBOX}&message=${MSG_A}`);
  await app.init();
  writes.length = 0;

  app.closeMessage();

  assert.deepEqual(writes, [['returnTo', `/mail?folder=${INBOX}`]]);
  assert.equal(app.selectedMessage, null);
});

test('landing on /mail rewrites the entry instead of adding one', async () => {
  const { app, writes } = makeApp();
  await app.init();

  assert.deepEqual(writes, [['replace', '/mail']]);
  assert.equal(app.unifiedInbox, true);
});

test('landing on a folder and a message keeps both in the URL', async () => {
  const { app, writes, location } = makeApp(`?folder=${INBOX}&message=${MSG_A}`);
  await app.init();

  assert.ok(writes.every(([kind]) => kind === 'replace'), JSON.stringify(writes));
  assert.equal(address(location), `/mail?folder=${INBOX}&message=${MSG_A}`);
  assert.equal(app.selectedFolder.uuid, INBOX);
  assert.equal(app.messageDetail.uuid, MSG_A);
});

test('landing on a label and a message keeps the label listed', async () => {
  const { app, location } = makeApp(`?label=${LABEL}&message=${MSG_A}`);
  await app.init();

  assert.equal(address(location), `/mail?label=${LABEL}&message=${MSG_A}`);
  assert.equal(app.selectedLabel.uuid, LABEL);
  assert.equal(app.selectedFolder, null);
});

test('landing on a bare message lists its folder and records it', async () => {
  const { app, location } = makeApp(`?message=${MSG_A}`);
  await app.init();

  assert.equal(address(location), `/mail?folder=${SENT}&message=${MSG_A}`);
  assert.equal(app.selectedFolder.uuid, SENT);
});

test('landing on ?compose= drops it from the URL', async () => {
  const { app, location } = makeApp('?compose=bob%40example.com');
  let composed = null;
  app.showCompose = (opts) => { composed = opts; };
  await app.init();

  assert.equal(address(location), '/mail');
  assert.deepEqual({ ...composed }, { to: 'bob@example.com' });
});

test('a restore follows the URL and writes nothing', async () => {
  const { app, writes, location, listeners } = makeApp(`?folder=${INBOX}`);
  await app.init();
  writes.length = 0;

  location.href = `http://testserver/mail?folder=${INBOX}&message=${MSG_B}`;
  let prevented = false;
  listeners['nav:restore']({
    detail: { stale: false },
    preventDefault() { prevented = true; },
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(app.messageDetail.uuid, MSG_B);

  location.href = `http://testserver/mail?folder=${INBOX}`;
  listeners['nav:restore']({ detail: { stale: false }, preventDefault() {} });
  assert.equal(app.selectedMessage, null);

  assert.deepEqual(writes, []);
  assert.equal(prevented, false);
});

test('a restore onto an earlier page load is rebuilt, not reloaded', async () => {
  const { app, location, listeners, fetched } = makeApp(`?folder=${INBOX}&message=${MSG_A}`);
  await app.init();
  fetched.length = 0;

  location.href = `http://testserver/mail?folder=${INBOX}&message=${MSG_A}`;
  let prevented = false;
  listeners['nav:restore']({ detail: { stale: true }, preventDefault() { prevented = true; } });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(prevented, true);
  assert.deepEqual(fetched, [
    `/api/v1/mail/messages/${MSG_A}`,
    `/api/v1/mail/messages/${MSG_A}/body`,
  ]);
});

test('a restore onto a message of the unified inbox stays in the unified inbox', async () => {
  const { app, writes, location, listeners } = makeApp();
  await app.init();
  writes.length = 0;

  location.href = `http://testserver/mail?message=${MSG_A}`;
  listeners['nav:restore']({ detail: { stale: false }, preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(app.unifiedInbox, true);
  assert.equal(app.selectedFolder, null);
  assert.equal(app.messageDetail.uuid, MSG_A);
  assert.deepEqual(writes, []);
});

// ----- An account signed in again, or removed -----

const OTHER_ACCOUNT = '77777777-7777-4777-8777-777777777777';
const NEW_ACCOUNT = '88888888-8888-4888-8888-888888888888';
const settle = () => new Promise((resolve) => setImmediate(resolve));

test('signing in again to a listed account replaces it in place', async () => {
  const { app, listeners } = makeApp();
  await app.init();
  app.accounts = [{ uuid: ACCOUNT, display_name: 'Old' }, { uuid: OTHER_ACCOUNT }];
  const synced = [];
  app.syncAccount = async (uuid) => { synced.push(uuid); };
  app.closeAddAccount = () => {};
  const signIn = (account) => listeners.message({
    origin: 'http://testserver',
    data: { type: 'oauth2-success', account },
  });

  signIn({ uuid: ACCOUNT, display_name: 'New' });
  await settle();
  signIn({ uuid: NEW_ACCOUNT, display_name: 'Third' });
  await settle();

  assert.deepEqual(Array.from(app.accounts, (a) => a.uuid), [ACCOUNT, OTHER_ACCOUNT, NEW_ACCOUNT]);
  assert.equal(app.accounts[0].display_name, 'New');
  assert.deepEqual(synced, [ACCOUNT, NEW_ACCOUNT]);
});

async function removing({ search = '', open, rows = [] } = {}) {
  const { app, writes } = makeApp(search);
  await app.init();
  app.accounts = [{ uuid: ACCOUNT }, { uuid: OTHER_ACCOUNT }];
  app.messages = rows;
  app.selectedMessages = rows.map((m) => m.uuid);
  if (open) {
    app.selectedMessage = { uuid: MSG_A, account: { uuid: open } };
    app.messageDetail = app.selectedMessage;
  }
  let reloads = 0;
  app.loadMessages = async () => { reloads += 1; };
  writes.length = 0;
  await app.removeAccount(ACCOUNT);
  return { app, writes, reloads };
}

test('removing an account reloads a list of every inbox and closes its message', async () => {
  const { app, reloads } = await removing({ open: ACCOUNT });

  assert.equal(reloads, 1);
  assert.equal(app.unifiedInbox, true);
  assert.equal(app.selectedMessage, null);
  assert.equal(app.messageDetail, null);
});

test('removing an account keeps the open message of another one', async () => {
  const { app, reloads } = await removing({ open: OTHER_ACCOUNT });

  assert.equal(reloads, 1);
  assert.equal(app.selectedMessage.uuid, MSG_A);
});

// The list to come is never read here, as when its request fails.
test('removing an account takes its rows off a list of every inbox', async () => {
  const { app } = await removing({
    rows: [{ uuid: MSG_A, account: { uuid: ACCOUNT } }, { uuid: MSG_B, account: { uuid: OTHER_ACCOUNT } }],
  });

  assert.deepEqual(Array.from(app.messages, (m) => m.uuid), [MSG_B]);
  assert.deepEqual(Array.from(app.selectedMessages), [MSG_B]);
});

test('removing the account of the open folder leaves none of its rows', async () => {
  const { app } = await removing({
    search: `?folder=${SENT}`,
    rows: [{ uuid: MSG_A, account: { uuid: ACCOUNT } }],
  });

  assert.equal(app.messages.length, 0);
});

test('removing the account of the open folder lists every inbox', async () => {
  const { app, writes, reloads } = await removing({ search: `?folder=${SENT}` });

  assert.equal(reloads, 1);
  assert.equal(app.selectedFolder, null);
  assert.equal(app.unifiedInbox, true);
  assert.deepEqual(writes, [['replace', '/mail']]);
});
