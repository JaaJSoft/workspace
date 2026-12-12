'use strict';

// Catching up: the next conversation with unread messages, the Unread tab of
// the list, the count in the tab title and marking everything read.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const ME = 1;

function conversation(uuid, unread, level = 'all') {
  return {
    uuid,
    unread_count: unread,
    members: [{ user: { id: ME }, notification_level: level }],
  };
}

function buildApp({ rows = [], fetch = null } = {}) {
  const doc = {
    title: 'Chat - Workspace',
    getElementById: () => null,
    querySelectorAll: () => rows.map((uuid) => ({ dataset: { conversationRow: uuid } })),
  };
  const alerts = [];
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/conversations.js', {
    document: doc,
    fetch,
    getCSRFToken: () => 'token',
    AppAlert: { info: (m) => alerts.push(['info', m]), error: (m) => alerts.push(['error', m]) },
    apiErrorFrom: async (_resp, fallback) => fallback,
  });
  const app = ctx.chatConversationsMixin();
  app.currentUserId = ME;
  const opened = [];
  app.selectConversationById = async (uuid) => { opened.push(uuid); };
  return { ctx, app, doc, alerts, opened };
}

test('the next unread conversation is the first after the open one, round the end', () => {
  const { ctx } = buildApp();
  const order = ['a', 'b', 'c', 'd'];
  const unread = (uuid) => ['a', 'c'].includes(uuid);

  assert.equal(ctx.chatNextUnread(order, unread, 'b', 1), 'c');
  assert.equal(ctx.chatNextUnread(order, unread, 'c', 1), 'a');
  assert.equal(ctx.chatNextUnread(order, unread, 'c', -1), 'a');
  assert.equal(ctx.chatNextUnread(order, unread, 'a', -1), 'c');
});

test('with nothing open the walk starts from either end of the list', () => {
  const { ctx } = buildApp();
  const order = ['a', 'b', 'c'];
  const unread = (uuid) => uuid !== 'b';

  assert.equal(ctx.chatNextUnread(order, unread, null, 1), 'a');
  assert.equal(ctx.chatNextUnread(order, unread, null, -1), 'c');
});

test('the open conversation is never its own next one', () => {
  const { ctx } = buildApp();

  assert.equal(ctx.chatNextUnread(['a', 'b'], () => true, 'a', 1), 'b');
  assert.equal(ctx.chatNextUnread(['a', 'b'], (uuid) => uuid === 'a', 'a', 1), null);
});

test('the shortcut follows the order of the sidebar, then the conversations it leaves out', async () => {
  // The search shows b and a, in that order: c is unread but not on screen.
  const { app, opened } = buildApp({ rows: ['b', 'a'] });
  app.conversations = [conversation('a', 0), conversation('b', 0), conversation('c', 2)];
  app.activeConversation = app.conversations[1];

  await app.openNextUnread(1);

  assert.deepStrictEqual(opened, ['c']);
});

test('the shortcut says so when nothing is left unread', async () => {
  const { app, opened, alerts } = buildApp({ rows: ['a'] });
  app.conversations = [conversation('a', 0)];

  await app.openNextUnread(1);

  assert.deepStrictEqual(opened, []);
  assert.deepStrictEqual(alerts.map((a) => a[0]), ['info']);
});

test('the Unread tab keeps the conversations with unread messages and the open one', () => {
  const { app } = buildApp();
  app.conversations = [conversation('a', 3), conversation('b', 0), conversation('c', 0)];
  app.activeConversation = app.conversations[2];

  assert.equal(app.listsConversation('b'), true);
  app.unreadOnly = true;
  assert.equal(app.listsConversation('a'), true);
  assert.equal(app.listsConversation('b'), false);
  assert.equal(app.listsConversation('c'), true);
});

test('a section of the list shows under the Unread tab while one of its rows does', () => {
  const { app } = buildApp();
  app.conversations = [conversation('a', 0), conversation('b', 1)];
  app.unreadOnly = true;
  const section = (...uuids) => ({
    querySelectorAll: () => uuids.map((uuid) => ({ dataset: { conversationRow: uuid } })),
  });

  assert.equal(app.listsAnyRow(section('a')), false);
  assert.equal(app.listsAnyRow(section('a', 'b')), true);
  assert.equal(app.listsAnyRow(null), false);
});

test('the tab title counts the unread messages, those of a conversation set to nothing left out', () => {
  const { app, doc } = buildApp();
  app.conversations = [conversation('a', 2), conversation('b', 3, 'mentions'), conversation('c', 9, 'none')];

  app.showUnreadTotal();
  assert.equal(doc.title, '(5) Chat - Workspace');

  for (const conv of app.conversations) conv.unread_count = 0;
  app.showUnreadTotal();
  assert.equal(doc.title, 'Chat - Workspace');
});

test('marking everything read clears every badge once the server took it', async () => {
  const calls = [];
  const { app } = buildApp({
    fetch: async (url, options) => { calls.push([url, options.method]); return { ok: true }; },
  });
  app.conversations = [conversation('a', 2), conversation('b', 1)];
  app.unreadWhileAway = 'a';

  await app.markAllConversationsRead();

  assert.deepStrictEqual(calls.map((c) => Array.from(c)), [['/api/v1/chat/conversations/mark-all-read', 'POST']]);
  assert.deepStrictEqual(app.conversations.map((c) => c.unread_count), [0, 0]);
  assert.equal(app.unreadWhileAway, null);
});

test('a count that moved while the request was out is kept', async () => {
  let answer;
  const { app } = buildApp({ fetch: () => new Promise((resolve) => { answer = resolve; }) });
  app.conversations = [conversation('a', 2), conversation('b', 0)];
  app.threadUnreadCounts = { r1: 1, r2: 0 };

  const marking = app.markAllConversationsRead();
  // Told while the request is out: a message in b, a reply in r2.
  app.conversations[1].unread_count = 1;
  app.threadUnreadCounts = { ...app.threadUnreadCounts, r2: 1 };
  answer({ ok: true });
  await marking;

  assert.deepStrictEqual(app.conversations.map((c) => c.unread_count), [0, 1]);
  assert.deepStrictEqual({ ...app.threadUnreadCounts }, { r1: 0, r2: 1 });
});

test('a refused mark-all leaves the badges and says why', async () => {
  const { app, alerts } = buildApp({ fetch: async () => ({ ok: false }) });
  app.conversations = [conversation('a', 2)];

  await app.markAllConversationsRead();

  assert.equal(app.conversations[0].unread_count, 2);
  assert.deepStrictEqual(alerts.map((a) => a[0]), ['error']);
});
