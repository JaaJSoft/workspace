'use strict';

// What the list asks the server and what it reads back: one scope (a folder,
// a label, or the Inbox of every account), the filters of the toolbar, and a
// page whose total and "another page follows" travel in the response headers.
// Opening a row reads the message again with its body: the row may be older
// than what was done to the message since the list was read.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const ACCOUNT = '11111111-1111-4111-8111-111111111111';
const FOLDER = '22222222-2222-4222-8222-222222222222';
const LABEL = '44444444-4444-4444-8444-444444444444';
const MSG_A = '55555555-5555-4555-8555-555555555555';
const MSG_B = '66666666-6666-4666-8666-666666666666';

const BODY = { text: 'Hi', html: '<p>Hi</p>', has_remote_images: false, embedded_attachments: [] };

function makeApp() {
  const errors = [];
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
      document: { getElementById: () => null },
      sidebarPreference: sidebarPreferenceStub(),
      AppAlert: { error: (message) => errors.push(message) },
    },
  );
  const app = ctx.mailApp();
  app.accounts = [];
  app.errors = errors;
  return app;
}

// A page of GET /api/v1/mail/messages: a bare array, the rest in the headers.
function page(rows, headers = {}) {
  const sent = Object.fromEntries(
    Object.entries(headers).map(([name, value]) => [name.toLowerCase(), value]),
  );
  return {
    ok: true,
    status: 200,
    headers: { get: (name) => sent[name.toLowerCase()] ?? null },
    json: async () => rows,
  };
}

const json = (body, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => body,
});

// An app whose list requests are recorded and answered by `answer(url)`.
function listingApp(answer = () => page([], { 'X-Total-Count': '0', 'X-Has-More': 'false' })) {
  const app = makeApp();
  app.requests = [];
  app._fetch = async (url) => {
    app.requests.push(url);
    return answer(url);
  };
  return app;
}

const pathOf = (url) => new URL(url, 'http://x').pathname;
const queryOf = (url) => Object.fromEntries(new URL(url, 'http://x').searchParams);
const FIRST_PAGE = { limit: '50', offset: '0', count: 'true' };

// Fifty rows from the offset asked for, of a listing that goes on.
const pagesOfFifty = (url) => {
  const offset = Number(queryOf(url).offset);
  const rows = Array.from({ length: 50 }, (_, i) => ({ uuid: `mail-${offset + i}` }));
  return page(rows, { 'X-Total-Count': '200', 'X-Has-More': 'true' });
};

const scopes = [
  ['the unified inbox', (app) => { app.unifiedInbox = true; }, { folder_type: 'inbox' }],
  ['a folder', (app) => { app.selectedFolder = { uuid: FOLDER, account: { uuid: ACCOUNT } }; }, { folder: FOLDER }],
  ['a label', (app) => { app.selectedLabel = { uuid: LABEL, account: { uuid: ACCOUNT } }; }, { label: LABEL }],
];

for (const [name, enter, scope] of scopes) {
  test(`${name} is listed by its own parameter, a page of fifty with the total`, async () => {
    const app = listingApp();
    enter(app);

    await app.loadMessages();

    assert.equal(app.requests.length, 1);
    assert.equal(pathOf(app.requests[0]), '/api/v1/mail/messages');
    assert.deepEqual(queryOf(app.requests[0]), { ...scope, ...FIRST_PAGE });
  });
}

const filters = [
  ['search', 'invoice & co', { q: 'invoice & co' }],
  ['unread', true, { read: 'false' }],
  ['starred', true, { starred: 'true' }],
  ['attachments', true, { has_attachments: 'true' }],
];

for (const [filter, value, parameter] of filters) {
  test(`the ${filter} filter adds ${Object.keys(parameter)[0]} to the scope`, async () => {
    const app = listingApp();
    app.selectedFolder = { uuid: FOLDER, account: { uuid: ACCOUNT } };
    app.filters[filter] = value;

    await app.loadMessages();

    assert.deepEqual(queryOf(app.requests[0]), { folder: FOLDER, ...parameter, ...FIRST_PAGE });
  });
}

test('every filter set at once narrows the same request', async () => {
  const app = listingApp();
  app.unifiedInbox = true;
  for (const [filter, value] of filters) app.filters[filter] = value;

  await app.loadMessages();

  assert.deepEqual(queryOf(app.requests[0]), {
    folder_type: 'inbox',
    q: 'invoice & co',
    read: 'false',
    starred: 'true',
    has_attachments: 'true',
    ...FIRST_PAGE,
  });
});

test('scrolling asks for the rows after the ones held', async () => {
  const app = listingApp(pagesOfFifty);
  app.unifiedInbox = true;

  await app.loadMessages();
  await app.loadMoreMessages();

  assert.deepEqual(app.requests.map((url) => queryOf(url).offset), ['0', '50']);
});

test('only the first page asks for the total', async () => {
  // Counting runs a COUNT over the whole listing: once per listing is enough.
  const app = listingApp(pagesOfFifty);
  app.unifiedInbox = true;

  await app.loadMessages();
  await app.loadMoreMessages();
  await app.loadMoreMessages();

  assert.deepEqual(app.requests.map((url) => queryOf(url).count), ['true', undefined, undefined]);
  assert.equal(app.totalMessages, 200);
});

test('the total and whether a page follows are read from the headers', async () => {
  // Two rows only: nothing in the body says 135 more exist.
  const app = listingApp(() => page(
    [{ uuid: MSG_A }, { uuid: MSG_B }],
    { 'X-Total-Count': '137', 'X-Has-More': 'true' },
  ));
  app.unifiedInbox = true;

  await app.loadMessages();

  assert.equal(app.messages.length, 2);
  assert.equal(app.totalMessages, 137);
  assert.equal(app.hasMoreMessages, true);
});

test('a full page is the last one when its header says so', async () => {
  const rows = Array.from({ length: 50 }, (_, i) => ({ uuid: `mail-${i}` }));
  const app = listingApp(() => page(rows, { 'X-Total-Count': '50', 'X-Has-More': 'false' }));
  app.unifiedInbox = true;

  await app.loadMessages();

  assert.equal(app.totalMessages, 50);
  assert.equal(app.hasMoreMessages, false);
});

test('a page scrolled to says whether another one follows', async () => {
  let more = true;
  const app = listingApp(() => page([{ uuid: `mail-${app.requests.length}` }], {
    'X-Total-Count': '2',
    'X-Has-More': String(more),
  }));
  app.unifiedInbox = true;
  await app.loadMessages();
  assert.equal(app.hasMoreMessages, true);

  more = false;
  await app.loadMoreMessages();

  assert.equal(app.messages.length, 2);
  assert.equal(app.hasMoreMessages, false);
});

// ----- Opening a message -----

const row = (uuid, extra = {}) => ({
  uuid,
  subject: 'Numbers',
  is_read: true,
  account: { uuid: ACCOUNT },
  folder: { uuid: FOLDER, type: 'inbox' },
  attachments: [],
  labels: [],
  ...extra,
});

// The server's answers for one message: itself, then its body.
const opened = (stored) => (url) => json(url.endsWith('/body') ? BODY : stored);
const CARD = { uuid: 'card-1', kind: 'event' };

test('opening a row reads the message and its body side by side', async () => {
  const app = listingApp(opened(row(MSG_A)));
  const msg = row(MSG_A);
  app.messages = [msg];

  await app.selectMessage(msg);

  assert.deepEqual(app.requests, [
    `/api/v1/mail/messages/${MSG_A}`,
    `/api/v1/mail/messages/${MSG_A}/body`,
  ]);
  assert.equal(app.messageDetail.uuid, MSG_A);
  assert.equal(app.messageDetail.subject, 'Numbers');
  assert.equal(app.messageDetail.body.html, '<p>Hi</p>');
  assert.equal(app.loadingDetail, false);
});

test('a card and a summary dismissed since the list was read stay dismissed', async () => {
  // The row still carries both: the list was read before they were dismissed.
  const stale = row(MSG_A, { extractions: [CARD], ai_summary_html: '<p>Short</p>' });
  const app = listingApp(opened(row(MSG_A, { extractions: [], ai_summary_html: '' })));
  app.messages = [stale];

  await app.selectMessage(stale);

  assert.deepEqual(Array.from(app.messageDetail.extractions), []);
  assert.equal(app.aiSummary, null);
});

test('a summary written since the list was read is shown', async () => {
  const app = listingApp(opened(row(MSG_A, { ai_summary_html: '<p>Short</p>' })));

  await app.selectMessage(row(MSG_A));

  assert.equal(app.aiSummary, '<p>Short</p>');
});

test('a card the server would not dismiss comes back', async () => {
  const app = listingApp((url) => {
    if (url.includes('/extractions/')) return json({ detail: 'Failed.' }, 500);
    return opened(row(MSG_A, { extractions: [CARD] }))(url);
  });
  await app.selectMessage(row(MSG_A));

  await app.dismissExtraction(CARD, app.messageDetail);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(Array.from(app.messageDetail.extractions, (e) => e.uuid), ['card-1']);
});

test('opening an unread row marks it read, on the row and on the open message', async () => {
  const sent = [];
  const app = makeApp();
  app._fetch = async (url, opts = {}) => {
    sent.push({ url, method: opts.method || 'GET', body: opts.body });
    if (opts.method === 'POST') return json([{ uuid: MSG_A }]);
    return opened(row(MSG_A, { is_read: false }))(url);
  };
  const msg = row(MSG_A, { is_read: false });
  app.messages = [msg];

  await app.selectMessage(msg);

  assert.deepEqual(JSON.parse(JSON.stringify(sent)), [
    { url: `/api/v1/mail/messages/${MSG_A}`, method: 'GET' },
    { url: `/api/v1/mail/messages/${MSG_A}/body`, method: 'GET' },
    {
      url: '/api/v1/mail/messages/batch',
      method: 'POST',
      body: { action: 'edit', data: { is_read: true }, uuids: [MSG_A] },
    },
  ]);
  assert.equal(msg.is_read, true);
  assert.equal(app.messageDetail.is_read, true);
});

const unreadable = [
  ['the server no longer has', () => json({ detail: 'Not found.' }, 404)],
  ['the connection is down for', () => { throw new TypeError('Failed to fetch'); }],
];

for (const [name, answer] of unreadable) {
  test(`a message ${name} closes the one open before and says so`, async () => {
    let down = false;
    const app = listingApp((url) => (down ? answer() : opened(row(MSG_A))(url)));
    await app.selectMessage(row(MSG_A));
    assert.equal(app.messageDetail.uuid, MSG_A);
    down = true;

    await app.selectMessage(row(MSG_B));

    assert.equal(app.selectedMessage, null);
    assert.equal(app.messageDetail, null);
    assert.equal(app.loadingDetail, false);
    assert.deepEqual(app.errors, ['This message could not be opened.']);
  });
}

test('a message opened twice stays open when the first request fails last', async () => {
  const app = makeApp();
  const answer = opened(row(MSG_A));
  const failFirst = [];
  let first = true;
  app._fetch = (url) => (first
    ? new Promise((resolve, reject) => { failFirst.push(() => reject(new TypeError('Failed to fetch'))); })
    : answer(url));
  const opening = app.selectMessage(row(MSG_A));
  first = false;
  await app.selectMessage(row(MSG_A));

  for (const fail of failFirst) fail();
  await opening;

  assert.equal(app.messageDetail.uuid, MSG_A);
  assert.deepEqual(app.errors, []);
});

test('a message that fails to load after another was opened leaves that one', async () => {
  const app = makeApp();
  let failFirst;
  app._fetch = (url) => (url.includes(MSG_A)
    ? new Promise((resolve, reject) => { failFirst = () => reject(new TypeError('Failed to fetch')); })
    : Promise.resolve(opened(row(MSG_B))(url)));

  const first = app.selectMessage(row(MSG_A));
  await app.selectMessage(row(MSG_B));
  failFirst();
  await first;

  assert.equal(app.messageDetail.uuid, MSG_B);
  assert.deepEqual(app.errors, []);
});

test('a message arriving after another row was opened is dropped', async () => {
  const held = {};
  const app = makeApp();
  app._fetch = (url) => new Promise((resolve) => {
    const uuid = url.split('/')[5];
    const answer = url.endsWith('/body') ? { ...BODY, text: url } : row(uuid);
    held[url] = () => resolve(json(answer));
  });
  const release = (uuid) => {
    held[`/api/v1/mail/messages/${uuid}`]();
    held[`/api/v1/mail/messages/${uuid}/body`]();
  };

  const first = app.selectMessage(row(MSG_A));
  const second = app.selectMessage(row(MSG_B));
  release(MSG_B);
  await second;
  release(MSG_A);
  await first;

  assert.equal(app.messageDetail.uuid, MSG_B);
  assert.equal(app.messageDetail.body.text, `/api/v1/mail/messages/${MSG_B}/body`);
});

test('opening by uuid fetches the message and its body side by side', async () => {
  const held = [];
  const app = makeApp();
  app.requests = [];
  app._fetch = (url) => {
    app.requests.push(url);
    const body = url.endsWith('/body') ? BODY : row(MSG_A);
    return new Promise((resolve) => { held.push(() => resolve(json(body))); });
  };

  const opening = app._openMessageById(MSG_A);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(app.requests, [
    `/api/v1/mail/messages/${MSG_A}`,
    `/api/v1/mail/messages/${MSG_A}/body`,
  ], 'the body is asked for before the message has answered');
  held.forEach((release) => release());
  await opening;

  assert.equal(app.messageDetail.subject, 'Numbers');
  assert.equal(app.messageDetail.body.html, '<p>Hi</p>');
  assert.equal(app.selectedMessage.uuid, MSG_A);
});

test('opening by uuid shows nothing when either answer is refused', async () => {
  for (const refused of ['', '/body']) {
    const app = listingApp((url) => {
      if (url === `/api/v1/mail/messages/${MSG_A}${refused}`) return json({ detail: 'Not found.' }, 404);
      return json(url.endsWith('/body') ? BODY : row(MSG_A));
    });

    await app._openMessageById(MSG_A);

    assert.equal(app.messageDetail, null);
    assert.equal(app.selectedMessage, null);
  }
});

test('opening by uuid from a bare link lists the folder the message says it is in', async () => {
  const app = listingApp((url) => {
    if (pathOf(url) === '/api/v1/mail/messages') return page([], { 'X-Has-More': 'false' });
    return json(url.endsWith('/body') ? BODY : row(MSG_A));
  });
  app.loadFolders = async (uuid) => {
    app.folders[uuid] = [{ uuid: FOLDER, type: 'inbox', account: { uuid: ACCOUNT }, aliases: [] }];
  };

  await app._openMessageById(MSG_A, { adoptFolder: true });

  assert.equal(app.selectedFolder.uuid, FOLDER);
  assert.equal(app.unifiedInbox, false);
  assert.deepEqual(queryOf(app.requests.at(-1)), { folder: FOLDER, ...FIRST_PAGE });
});

test('something that is not a uuid is never asked for', async () => {
  const app = listingApp();

  await app._openMessageById('../accounts');

  assert.deepEqual(app.requests, []);
  assert.equal(app.messageDetail, null);
});
