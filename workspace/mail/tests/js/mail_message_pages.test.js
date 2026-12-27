'use strict';

// loadMessages() refreshes the open list: after a sync, a failed action, and
// on every stream reconnection (resync). A list scrolled past its first page
// holds several pages, and the refresh has to give back all of them, not
// replace the list with the last one loaded.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const PAGE_SIZE = 50;

function mails(from, to) {
  const rows = [];
  for (let n = from; n >= to; n--) rows.push({ uuid: `mail-${String(n).padStart(3, '0')}` });
  return rows;
}

function makeApp(server) {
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
      URLSearchParams,
      document: { getElementById: () => null },
      sidebarPreference: sidebarPreferenceStub(),
    },
  );
  const app = ctx.mailApp();
  app.accounts = [];
  app.unifiedInbox = true;
  app.requested = [];
  app._fetch = async (url) => {
    const params = new URL(url, 'http://x').searchParams;
    app.requested.push(pageOf(url));
    return server(pageOf(url), params.get('count') === 'true', params);
  };
  return app;
}

// The page a list URL asks for, from its offset.
function pageOf(url) {
  const params = new URL(url, 'http://x').searchParams;
  assert.equal(params.get('limit'), String(PAGE_SIZE));
  return Math.floor(Number(params.get('offset')) / PAGE_SIZE) + 1;
}

// Answers like GET /api/v1/mail/messages over `rows()`, read at request time:
// the total only to a request that asked for it.
function listing(rows, { failing = [] } = {}) {
  return async (page, counted, params) => {
    if (failing.includes(page)) return { ok: false, json: async () => ({}) };
    let all = rows();
    if (params.get('read') === 'false') all = all.filter((m) => !m.is_read);
    if (params.get('starred') === 'true') all = all.filter((m) => m.is_starred);
    if (params.get('q') === 'is:unread') all = all.filter((m) => !m.is_read);
    if (params.has('label')) all = all.filter((m) => m.labels.some((l) => l.uuid === params.get('label')));
    const offset = Number(params.get('offset'));
    const headers = { 'x-has-more': String(offset + PAGE_SIZE < all.length) };
    if (counted) headers['x-total-count'] = String(all.length);
    return {
      ok: true,
      headers: { get: (name) => headers[name.toLowerCase()] ?? null },
      // Copies, as an answer is: a row changed on the page leaves the server's.
      json: async () => all.slice(offset, offset + PAGE_SIZE).map((m) => ({ ...m })),
    };
  };
}

async function scrolledToPageTwo(server) {
  const app = makeApp(server);
  await app.loadMessages();
  await app.loadMoreMessages();
  assert.equal(app.messages.length, 100);
  assert.equal(app.currentPage, 2);
  return app;
}

function uuids(app) {
  return Array.from(app.messages, (m) => m.uuid);
}

test('a stream reconnection keeps every page the list had loaded', async () => {
  const app = await scrolledToPageTwo(listing(() => mails(120, 1)));

  await app.resync();

  assert.equal(app.messages.length, 100);
  assert.equal(uuids(app)[0], 'mail-120');
  assert.equal(uuids(app)[99], 'mail-021');
  assert.equal(app.currentPage, 2);
  assert.equal(app.hasMoreMessages, true);
});

test('the refreshed pages show mail that arrived since', async () => {
  let rows = mails(120, 1);
  const app = await scrolledToPageTwo(listing(() => rows));
  rows = mails(122, 1);

  await app.loadMessages();

  assert.deepEqual(uuids(app).slice(0, 3), ['mail-122', 'mail-121', 'mail-120']);
  assert.equal(app.messages.length, 100);
  assert.equal(app.totalMessages, 122);
  assert.equal(app.hasMoreMessages, true);
});

test('a message arriving between two pages is not listed twice', async () => {
  let rows = mails(120, 1);
  let armed = false;
  const base = listing(() => rows);
  const app = await scrolledToPageTwo(async (page, counted, params) => {
    const res = await base(page, counted, params);
    // Lands once page 1 is answered: page 2 starts one row earlier.
    if (armed && page === 1) rows = mails(121, 1);
    return res;
  });
  armed = true;

  await app.loadMessages();

  assert.equal(new Set(uuids(app)).size, app.messages.length);
  assert.equal(uuids(app)[0], 'mail-120');
  assert.equal(uuids(app).at(-1), 'mail-022');
  await app.loadMoreMessages();
  assert.equal(uuids(app)[app.messages.length - 21], 'mail-021');
  assert.equal(new Set(uuids(app)).size, app.messages.length);
});

test('a page that fails keeps the ones before it, and scrolling loads it again', async () => {
  const failing = [];
  const app = await scrolledToPageTwo(listing(() => mails(120, 1), { failing }));
  failing.push(2);

  await app.loadMessages();

  assert.equal(app.messages.length, 50);
  assert.equal(app.currentPage, 1);
  assert.equal(app.hasMoreMessages, true);
  failing.length = 0;
  app.requested = [];
  await app.loadMoreMessages();
  assert.deepEqual(Array.from(app.requested), [2]);
  assert.equal(app.messages.length, 100);
});

test('a first page that fails leaves the list as it was', async () => {
  const failing = [];
  const app = await scrolledToPageTwo(listing(() => mails(120, 1), { failing }));
  failing.push(1);

  await app.loadMessages();

  assert.equal(app.messages.length, 100);
  assert.equal(app.currentPage, 2);
});

test('a list that shrank below its loaded pages stops at the last one left', async () => {
  let rows = mails(120, 1);
  const app = await scrolledToPageTwo(listing(() => rows));
  rows = mails(30, 1);
  app.requested = [];

  await app.loadMessages();

  assert.equal(app.messages.length, 30);
  assert.equal(app.currentPage, 1);
  assert.equal(app.hasMoreMessages, false);
  assert.deepEqual(Array.from(app.requested), [1], 'the first page said none follows');
});

test('a list on its first page is refreshed with one request', async () => {
  const app = makeApp(listing(() => mails(120, 1)));
  await app.loadMessages();
  app.requested = [];

  await app.loadMessages();

  assert.deepEqual(Array.from(app.requested), [1]);
  assert.equal(app.messages.length, 50);
});

test('a page that throws after another selection loaded applies nothing', async () => {
  const app = await scrolledToPageTwo(listing(() => mails(120, 1)));
  const server = app._fetch;
  const other = [{ uuid: 'other-folder-mail' }];
  app._fetch = async (url) => {
    if (pageOf(url) === 1) return server(url);
    // A folder switch commits its list while page 2 is in flight.
    app._messagesRequestId += 1;
    app.messages = other;
    app.currentPage = 1;
    throw new TypeError('Failed to fetch');
  };

  await app.loadMessages();

  assert.equal(app.messages, other);
  assert.equal(app.currentPage, 1);
});

test('a load superseded by another selection applies nothing', async () => {
  const app = await scrolledToPageTwo(listing(() => mails(120, 1)));
  const before = app.messages;
  const server = app._fetch;
  app._fetch = async (url) => {
    const res = await server(url);
    app._messagesRequestId += 1;
    return res;
  };

  await app.loadMessages();

  assert.equal(app.messages, before);
});

// ----- Loading more after the list or the mailbox changed -----

const everyUuid = (from, to) => mails(from, to).map((m) => m.uuid);

test('loading more after some messages left the list skips none', async () => {
  let rows = mails(120, 1);
  const app = makeApp(listing(() => rows));
  await app.loadMessages();
  const gone = everyUuid(115, 106);
  app._optimisticRemoveMessages(gone);
  rows = rows.filter((m) => !gone.includes(m.uuid));

  await app.loadMoreMessages();
  await app.loadMoreMessages();

  assert.deepEqual(uuids(app), rows.map((m) => m.uuid));
  assert.equal(app.hasMoreMessages, false);
});

test('loading more after a message arrived adds the older ones, each once', async () => {
  let rows = mails(120, 1);
  const app = makeApp(listing(() => rows));
  await app.loadMessages();
  rows = mails(121, 1);

  await app.loadMoreMessages();
  assert.deepEqual(uuids(app), everyUuid(120, 22));

  await app.loadMoreMessages();
  assert.deepEqual(uuids(app), everyUuid(120, 1));
});

test('loading more after a whole page arrived still adds older messages', async () => {
  let rows = mails(120, 1);
  const app = makeApp(listing(() => rows));
  await app.loadMessages();
  rows = mails(170, 1);

  await app.loadMoreMessages();

  assert.deepEqual(uuids(app), everyUuid(120, 21));
  assert.equal(app.hasMoreMessages, true);
});

// A row that stops matching stays on screen, and is no longer in the listing.
const LABEL = 'label-1';
const leaving = [
  ['Unread', (app) => { app.filters.unread = true; }, (m) => { m.is_read = true; }],
  ['Starred', (app) => { app.filters.starred = true; }, (m) => { m.is_starred = false; }],
  ['is:unread', (app) => { app.filters.search = 'is:unread'; }, (m) => { m.is_read = true; }],
  ['label', (app) => { app.unifiedInbox = false; app.selectedLabel = { uuid: LABEL }; }, (m) => { m.labels = []; }],
];

for (const [name, enter, change] of leaving) {
  test(`loading more skips no message once some on screen left the ${name} listing`, async () => {
    const rows = mails(120, 1).map((m) => ({
      ...m, is_read: false, is_starred: true, labels: [{ uuid: LABEL }],
    }));
    const app = makeApp(listing(() => rows));
    enter(app);
    await app.loadMessages();
    for (const shown of app.messages.slice(0, 10)) {
      change(shown);
      change(rows.find((m) => m.uuid === shown.uuid));
    }

    await app.loadMoreMessages();
    await app.loadMoreMessages();

    assert.deepEqual(uuids(app), everyUuid(120, 1));
  });
}

test('reading the messages of a label leaves the next page one request away', async () => {
  const rows = mails(220, 1).map((m) => ({ ...m, is_read: false, labels: [{ uuid: LABEL }] }));
  const app = makeApp(listing(() => rows));
  app.unifiedInbox = false;
  app.selectedLabel = { uuid: LABEL };
  await app.loadMessages();
  await app.loadMoreMessages();
  for (const shown of app.messages) shown.is_read = true;
  app.requested = [];

  await app.loadMoreMessages();

  assert.deepEqual(Array.from(app.requested), [3]);
  assert.deepEqual(uuids(app), everyUuid(220, 71));
});

test('a list loaded over a page being added leaves Load more usable', async () => {
  const app = makeApp(listing(() => mails(120, 1)));
  await app.loadMessages();
  const server = app._fetch;
  let release;
  app._fetch = async (url) => {
    await new Promise((resolve) => { release = resolve; });
    return server(url);
  };
  const adding = app.loadMoreMessages();
  assert.equal(app.loadingMoreMessages, true);
  app._fetch = server;

  await app.loadMessages();
  release();
  await adding;

  assert.equal(app.loadingMoreMessages, false);
  assert.equal(app.messages.length, 50);
});

test('a reload drops from the selection what the list no longer holds', async () => {
  let rows = mails(120, 1);
  const app = makeApp(listing(() => rows));
  await app.loadMessages();
  app.selectedMessages = ['mail-120', 'mail-071'];
  rows = mails(121, 1);

  await app.loadMessages();

  assert.deepEqual(Array.from(app.selectedMessages), ['mail-120']);
});
