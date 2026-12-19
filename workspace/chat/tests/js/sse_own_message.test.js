'use strict';

// A message reaches every page of its author too, so a second tab or device
// follows what the first one sent. It is never unread, and the page that sent
// it must not load it a second time.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const ME = 4;

function buildApp({ rendered = false, sending = false, open = 'conv-1', panel = false } = {}) {
  const dispatched = [];
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/sse.js', {
    clearTimeout: () => {},
    document: {
      getElementById: () => null,
      querySelector: (selector) => (selector === 'chat-message-group[pending]' && sending ? {} : null),
    },
    dispatchEvent: (event) => dispatched.push(event),
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    pageAttention: { isAttended: () => true },
    chatThreadRouteTargets: () => (
      panel ? { mainFlow: false, bumpRoot: 'root-1', panel: true } : { mainFlow: true, bumpRoot: null, panel: false }
    ),
  });
  const calls = { markAsRead: [], shown: 0, rerendered: [], rows: [], threadUnread: [] };
  const app = ctx.chatSseMixin();
  Object.assign(app, {
    currentUserId: ME,
    conversations: [{ uuid: 'conv-1', unread_count: 0 }, { uuid: 'conv-2', unread_count: 0 }],
    activeConversation: open ? { uuid: open } : null,
    openThreadRoot: panel ? 'root-1' : null,
    chatPrefs: {},
    botTyping: false,
    isBotMessage: () => false,
    _messageEls: () => (rendered ? [{}] : []),
    _isNearBottom: () => false,
    _showLatestMessages: async () => { calls.shown++; },
    _keepingBottom: (run) => run(),
    _rerenderMessages: async (uuids) => { calls.rerendered.push(Array.from(uuids)); },
    $nextTick: () => {},
    markAsRead: async (id) => { calls.markAsRead.push(id); return true; },
    markThreadRead: () => { calls.markAsRead.push('thread'); },
    bumpThreadUnread: (root) => { calls.threadUnread.push(root); },
    _bumpRenderedReplyCount: (root) => { calls.threadUnread.push(root); },
    refreshConversationItems: (uuids) => { calls.rows.push(Array.from(uuids)); },
  });
  return { app, calls, dispatched };
}

function mine(conversation = 'conv-1') {
  return { uuid: 'm-1', conversation, author: { id: ME } };
}

test('a message sent from another page shows in the open conversation', async () => {
  const { app, calls } = buildApp();

  await app.handleSSEMessage(mine());

  assert.equal(calls.shown, 1);
  assert.deepStrictEqual(calls.rows, [['conv-1']]);
});

test('reading one\'s own message marks nothing read', async () => {
  const { app, calls } = buildApp();

  await app.handleSSEMessage(mine());

  assert.deepStrictEqual(calls.markAsRead, []);
  assert.equal(app.unreadWhileAway, null);
});

test('one\'s own message in another conversation is not unread', async () => {
  const { app, calls } = buildApp();

  await app.handleSSEMessage(mine('conv-2'));

  assert.equal(app.conversations[1].unread_count, 0);
  assert.equal(calls.shown, 0);
  assert.deepStrictEqual(calls.rows, [['conv-2']]);
});

test('the page sending a message leaves its echo to the answer of the request', async () => {
  // The event often lands before the request is answered.
  const { app, calls } = buildApp({ sending: true });

  await app.handleSSEMessage(mine());

  assert.equal(calls.shown, 0);
});

test('a message the page already shows is not loaded again', async () => {
  const { app, calls } = buildApp({ rendered: true });

  await app.handleSSEMessage(mine());

  assert.equal(calls.shown, 0);
});

test('one\'s own reply from another page reaches the open thread, uncounted', async () => {
  const { app, calls, dispatched } = buildApp({ panel: true });

  await app.handleSSEMessage(mine());

  assert.deepStrictEqual(
    dispatched.map(e => [e.type, { ...e.detail }]),
    [['thread-reply-received', { root: 'root-1', uuid: 'm-1' }]],
  );
  assert.deepStrictEqual(calls.threadUnread, []);
  assert.deepStrictEqual(calls.markAsRead, []);
  // Out of the flow: the flow only draws its root again, for its count.
  assert.equal(calls.shown, 0);
  assert.deepStrictEqual(calls.rerendered, [['root-1']]);
});

test('a message with no author is someone else\'s', async () => {
  // A system message carries no author, and a page built without its user
  // id must not take every such message for its own.
  const { app, calls } = buildApp();
  app.currentUserId = undefined;

  await app.handleSSEMessage({ uuid: 'm-1', conversation: 'conv-2' });

  assert.equal(app.conversations[1].unread_count, 1);
  assert.deepStrictEqual(calls.rows, [['conv-2']]);
});
