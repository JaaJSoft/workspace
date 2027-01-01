'use strict';

// The unread badges of the sidebar and the flags of the open message follow
// what the user does: the same message may be shown by its row and by the
// reading pane, the open folder is a row of the sidebar, and what moves a
// message changes the badge of the folder it lands in.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const ACCOUNT = '11111111-1111-4111-8111-111111111111';
const INBOX = '22222222-2222-4222-8222-222222222222';
const WORK = '33333333-3333-4333-8333-333333333333';
const LABEL = '44444444-4444-4444-8444-444444444444';
const MSG = '55555555-5555-4555-8555-555555555555';
const OTHER = '66666666-6666-4666-8666-666666666666';
const BATCH_URL = '/api/v1/mail/messages/batch';

// A page over a server holding one message, unread and labelled, in the Inbox.
// Folders are counted from it and built anew on each request, as JSON is.
function makeApp({ search = '', refuse = false, stored = {} } = {}) {
  const location = new URL(`http://testserver/mail${search}`);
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
      navHistory: {
        push() {},
        replace(url) { location.href = new URL(url, location.href).href; },
        returnTo() { return false; },
      },
      document: { getElementById: () => null, addEventListener() {} },
      addEventListener(type, fn) { listeners[type] = fn; },
      sidebarPreference: sidebarPreferenceStub(),
      AppDialog: { confirm: async () => true },
      AppAlert: { error() {}, warning() { return { isConnected: true }; } },
      _mailPrefsCache: {},
    },
  );
  const server = {
    message: {
      uuid: MSG, is_read: false, is_starred: false, labels: [{ uuid: LABEL }],
      account: { uuid: ACCOUNT }, folder: { uuid: INBOX }, ...stored,
    },
    flags: [],
    // Unread messages of the Inbox beside that one.
    others: 0,
  };
  // The next request whose URL starts with `start`, kept until release():
  // its answer, or with `before` the request itself.
  let held = null;
  const hold = (start, { before = false } = {}) => {
    let release;
    const released = new Promise((resolve) => { release = resolve; });
    held = { start, before, released };
    return { release };
  };
  const unreadIn = (folder) => Number(!server.message.is_read && server.message.folder.uuid === folder)
    + (folder === INBOX ? server.others : 0);
  const json = (body) => ({
    ok: true, status: 200, headers: { get: () => null }, json: async () => structuredClone(body),
  });
  const app = ctx.mailApp();
  Object.assign(app, {
    accounts: [{ uuid: ACCOUNT }],
    $nextTick: (fn) => fn(),
    async settleDraftCopies() {},
    async fetchLabels() {
      this.labels = [{ uuid: LABEL, unread_count: Number(!server.message.is_read) }];
    },
    async _fetch(url, options) {
      const waited = held && url.startsWith(held.start) ? held : null;
      if (waited) held = null;
      if (waited?.before) await waited.released;
      const answer = await this._answer(url, options);
      if (waited) await waited.released;
      return answer;
    },
    async _answer(url, { method = 'GET', body } = {}) {
      if (method !== 'GET' && refuse) return { ok: false, status: 400, json: async () => ({}) };
      if (url === BATCH_URL) {
        const { folder, ...flags } = body.data || {};
        if (folder) server.message.folder = { uuid: folder };
        if (body.action !== 'edit') server.message.folder = { uuid: WORK };
        Object.assign(server.message, flags);
        if (!folder) server.flags.push({ ...flags });
        return json([{ uuid: MSG }]);
      }
      if (method === 'DELETE') {
        server.message.folder = { uuid: WORK };
        return { ok: true, status: 204 };
      }
      if (url.startsWith('/api/v1/mail/folders?')) {
        return json([
          { uuid: INBOX, name: 'INBOX', type: 'inbox', unread_count: unreadIn(INBOX) },
          // Where the deletes of these tests go as well.
          { uuid: WORK, name: 'Trash', type: 'trash', unread_count: unreadIn(WORK) },
        ].map((folder) => ({ ...folder, account: { uuid: ACCOUNT }, aliases: [] })));
      }
      if (url.startsWith('/api/v1/mail/messages?')) {
        const listed = new URL(url, location).searchParams.get('folder');
        return json(!listed || listed === server.message.folder.uuid ? [server.message] : []);
      }
      if (url.endsWith('/body')) return json({ text: '', html: '' });
      return json(url.endsWith(OTHER) ? { ...server.message, uuid: OTHER } : server.message);
    },
  });
  const badge = (uuid) => app.folders[ACCOUNT].find((f) => f.uuid === uuid).unread_count;
  return { app, server, badge, location, listeners, hold };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

async function inboxApp(options) {
  const page = makeApp({ search: `?folder=${INBOX}`, ...options });
  await page.app.init();
  await settle();
  assert.equal(page.badge(INBOX), 1);
  return page;
}

// ----- The open folder is a row of the sidebar -----

test('the badges still go down once the folders were loaded again', async () => {
  const { app, badge } = await inboxApp();

  await app.loadFolders(ACCOUNT);
  await app.selectMessage(app.messages[0]);

  assert.equal(badge(INBOX), 0);
  assert.equal(app.getTotalInboxUnread(), 0);
  assert.equal(app.selectedFolder.unread_count, 0, 'and so does the header of the list');
});

test('a folder gone from the sidebar stays the open one', async () => {
  const { app } = await inboxApp();
  app.selectedFolder = { uuid: 'hidden', account: { uuid: ACCOUNT } };

  await app.loadFolders(ACCOUNT);

  assert.equal(app.selectedFolder.uuid, 'hidden');
});

test('a message open over the list of another folder counts on its own', async () => {
  const { app, badge } = await inboxApp();
  app.selectedFolder = app.folders[ACCOUNT].find((f) => f.uuid === WORK);
  app.messages = [];
  await app._openMessageById(MSG);

  await app.toggleRead(app.messageDetail);

  assert.equal(badge(INBOX), 0);
});

// ----- The open message and its row -----

test('marking the open message unread from its row shows on both, and counts once', async () => {
  const { app, server, badge } = await inboxApp();
  await app.selectMessage(app.messages[0]);
  assert.equal(badge(INBOX), 0);

  await app.toggleRead(app.messages[0]);

  assert.equal(app.messageDetail.is_read, false);
  assert.equal(badge(INBOX), 1);

  await app.toggleRead(app.messageDetail);

  assert.equal(app.messages[0].is_read, true);
  assert.equal(server.message.is_read, true);
  assert.equal(badge(INBOX), 0);
});

test('starring the open message from its row shows on both', async () => {
  const { app } = await inboxApp();
  await app.selectMessage(app.messages[0]);

  await app.toggleStar(app.messages[0]);

  assert.equal(app.messageDetail.is_starred, true);
});

test('a refused flag is taken back on the row and on the open message', async () => {
  const { app, badge } = await inboxApp({ refuse: true });
  await app._openMessageById(MSG);

  await app.toggleRead(app.messages[0]);
  await app.toggleStar(app.messages[0]);

  for (const shown of [app.messages[0], app.messageDetail]) {
    assert.equal(shown.is_read, false);
    assert.equal(shown.is_starred, false);
  }
  assert.equal(badge(INBOX), 1);
});

test('a row older than the badge does not count the message down twice', async () => {
  const { app, server, badge } = await inboxApp();
  // Read from another tab, which the folders were read again after.
  server.message.is_read = true;
  server.others = 1;
  await app.loadFolders(ACCOUNT);

  await app.selectMessage(app.messages[0]);
  await settle();

  assert.equal(app.messages[0].is_read, true);
  assert.equal(badge(INBOX), 1, 'the other message is still unread');
});

// ----- A message opened from a link -----

for (const search of [`?message=${MSG}`, `?folder=${INBOX}&message=${MSG}`, `?label=${LABEL}&message=${MSG}`]) {
  test(`landing on ${search.replaceAll(/=[^&]+/g, '')} marks the message read`, async () => {
    const { app, server, badge } = makeApp({ search });

    await app.init();
    await settle();

    assert.deepEqual(server.flags, [{ is_read: true }]);
    assert.equal(app.messageDetail.is_read, true);
    assert.equal(app.messages[0].is_read, true);
    assert.equal(badge(INBOX), 0);
    assert.equal(app.labels[0].unread_count, 0);
  });
}

test('landing on a message read already sends nothing', async () => {
  const { app, server } = makeApp({ search: `?message=${MSG}`, stored: { is_read: true } });

  await app.init();
  await settle();

  assert.deepEqual(server.flags, []);
});

test('a message opened while the landing one still loads its list is not marked read for it', async () => {
  const { app, server, location, listeners, hold } = makeApp({ search: `?folder=${INBOX}&message=${MSG}` });
  const list = hold('/api/v1/mail/messages?');
  const landed = app.init();
  await settle();
  assert.equal(app.messageDetail.uuid, MSG);

  location.href = `http://testserver/mail?folder=${INBOX}&message=${OTHER}`;
  listeners['nav:restore']({ detail: { stale: false }, preventDefault() {} });
  await settle();
  assert.equal(app.messageDetail.uuid, OTHER);
  list.release();
  await landed;
  await settle();

  assert.equal(app.messageDetail.is_read, false);
  assert.deepEqual(server.flags, []);
});

test('going back to a message marked unread leaves it unread', async () => {
  const { app, server, location, listeners } = await inboxApp();

  location.href = `http://testserver/mail?folder=${INBOX}&message=${MSG}`;
  listeners['nav:restore']({ detail: { stale: false }, preventDefault() {} });
  await settle();

  assert.equal(app.messageDetail.uuid, MSG);
  assert.deepEqual(server.flags, []);
});

// ----- Messages that change folder -----

const moves = {
  'dropped on a folder': (app) => app.moveMessages([MSG], { uuid: WORK }),
  'moved from the batch bar': (app) => app.batchAction('move', WORK),
  'deleted from the batch bar': (app) => app.batchAction('delete'),
  'deleted from its menu': (app) => app.deleteMessage(app.messages[0]),
};

for (const [how, act] of Object.entries(moves)) {
  test(`an unread message ${how} counts in the folder it lands in`, async () => {
    const { app, badge } = await inboxApp();
    app.selectedMessages = [MSG];

    await act(app);

    assert.equal(badge(INBOX), 0);
    assert.equal(badge(WORK), 1);
    assert.equal(app.labels[0].unread_count, 1, 'it keeps its labels');
  });

  test(`an unread message that could not be ${how} still counts where it is`, async () => {
    const { app, badge } = await inboxApp({ refuse: true });
    app.selectedMessages = [MSG];

    await act(app);

    assert.equal(badge(INBOX), 1);
    assert.equal(badge(WORK), 0);
  });
}

test('a recount overtaken by a flag does not put the badge back', async () => {
  const { app, badge, hold } = await inboxApp();
  const folders = hold('/api/v1/mail/folders?');
  const recount = app._reloadCounts([ACCOUNT]);
  await settle();

  await app.toggleRead(app.messages[0]);
  assert.equal(badge(INBOX), 0);
  folders.release();
  await recount;

  assert.equal(badge(INBOX), 0);
});

test('a recount waits for the flag the server has not taken yet', async () => {
  const { app, badge, hold } = await inboxApp();
  const batch = hold(BATCH_URL, { before: true });
  const read = app.toggleRead(app.messages[0]);
  const recount = app._reloadCounts([ACCOUNT]);
  await settle();
  assert.equal(badge(INBOX), 0);

  batch.release();
  await Promise.all([read, recount]);

  assert.equal(badge(INBOX), 0);
});

test('a batch of flags refused as a whole leaves the badge as the server counts it', async () => {
  const { app, badge } = await inboxApp({ refuse: true });
  app.selectedMessages = [MSG];

  await app.batchAction('mark_read');

  assert.equal(app.messages[0].is_read, false);
  assert.equal(badge(INBOX), 1);
});
