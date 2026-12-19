'use strict';

// One SSE poll can carry many reactions, pins, deletions and read receipts
// for the open conversation. They share one render of the items of the
// messages they changed, where each used to refetch the whole window.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

// A receipt still waiting on readers, in the group of message *first*.
function receipt(first) {
  return { closest: (selector) => (selector === '[data-list-item]' ? { first } : null) };
}

function buildApp({ pendingReceipt = false } = {}) {
  const timers = [];
  const page = { pendingReceipt };
  const list = {
    querySelectorAll: (selector) => (
      selector === '[data-read-pending]' && page.pendingReceipt ? [receipt('m-own')] : []
    ),
  };
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/sse.js', {
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
    document: {
      getElementById: (id) => (id === 'message-list-items' ? list : null),
    },
  });
  const calls = { messages: 0, rendered: [], quotedBy: [], pins: [] };
  const app = ctx.chatSseMixin();
  Object.assign(app, {
    activeConversation: { uuid: 'conv-1' },
    _isNearBottom: () => false,
    _messageListItemsId: () => 'message-list-items',
    _itemMessages: (item) => [item.first],
    _refreshCurrentMessages: async () => { calls.messages++; },
    _rerenderPreservingScroll: async (uuids, options = {}) => {
      calls.rendered.push(Array.from(uuids).sort());
      calls.quotedBy.push(Array.from(options.quotedBy || []).sort());
    },
    _keepingBottom: (run) => run(),
    loadPinnedMessages: (uuid) => { calls.pins.push(uuid); },
  });
  const flush = async () => {
    while (timers.length) await timers.shift()();
  };
  return { app, calls, flush, page };
}

const inConv = (extra = {}) => ({ uuid: 'm-1', conversation: 'conv-1', ...extra });
const reaction = (extra = {}) => ({ message: 'm-1', conversation: 'conv-1', emoji: '👍', ...extra });
const preview = { message: 'm-3', conversation: 'conv-1' };
const read = (conversation) => ({ uuid: conversation });

test('a burst of reactions, pins, previews and deletions draws the messages they changed once', async () => {
  const { app, calls, flush } = buildApp();

  for (let i = 0; i < 5; i++) app.handleSSEReaction(reaction());
  app.handleSSEMessagePinned(inConv());
  app.handleSSELinkPreview(preview);
  app.handleSSEMessageDeleted(inConv({ thread_root: null }));
  app.handleSSEMessageDeleted(inConv({ uuid: 'm-2', thread_root: null }));
  await flush();

  assert.equal(calls.messages, 0, 'no reload of the whole list');
  assert.deepStrictEqual(calls.rendered, [['m-1', 'm-2', 'm-3']]);
  assert.deepStrictEqual(calls.pins, ['conv-1']);
});

test('a deleted message is drawn again with its thread root and the messages quoting it', async () => {
  // The quotes are looked up by the render itself, once the loads in flight
  // have landed (messages_in_place.test.js).
  const { app, calls, flush } = buildApp();

  app.handleSSEMessageDeleted(inConv({ thread_root: 'm-root' }));
  await flush();

  assert.deepStrictEqual(calls.rendered, [['m-1', 'm-root']]);
  assert.deepStrictEqual(calls.quotedBy, [['m-1']]);
});

test('a preview event that does not name its message reloads the whole list', async () => {
  // Sent by a server older than the page: nothing says what to draw again.
  const { app, calls, flush } = buildApp();

  app.handleSSELinkPreview({ conversation: 'conv-1' });
  await flush();

  assert.equal(calls.messages, 1);
  assert.deepStrictEqual(calls.rendered, []);
});

test('a deletion that does not name its thread reloads the whole list', async () => {
  // The root of the thread it was in, out of reach otherwise, shows a count.
  const { app, calls, flush } = buildApp();

  app.handleSSEMessageDeleted(inConv());
  await flush();

  assert.equal(calls.messages, 1);
  assert.deepStrictEqual(calls.rendered, []);
});

test('a cleared conversation reloads the whole list', async () => {
  const { app, calls, flush } = buildApp();

  app.refreshConversationItems = () => {};
  app.handleSSEReaction(reaction());
  app.handleSSEConversationCleared({ uuid: 'conv-1' });
  await flush();

  assert.equal(calls.messages, 1);
  assert.deepStrictEqual(calls.rendered, []);
});

test('events of another conversation refetch nothing', async () => {
  const { app, calls, flush } = buildApp({ pendingReceipt: true });

  app.handleSSEReaction(reaction({ conversation: 'conv-2' }));
  app.handleSSERead(read('conv-2'));
  await flush();

  assert.equal(calls.messages, 0);
  assert.deepStrictEqual(calls.rendered, []);
});

test('a read receipt refetches nothing when no receipt on screen is waiting on readers', async () => {
  const { app, calls, flush } = buildApp({ pendingReceipt: false });

  app.handleSSERead(read('conv-1'));
  await flush();

  assert.deepStrictEqual(calls.rendered, []);
});

test('a read arriving during a reload is judged on what that reload brings, by a request of its own', async () => {
  const { app, calls, flush, page } = buildApp();
  let landed;
  app._messagesRefreshing = 1;
  app._messagesIdle = () => new Promise((resolve) => { landed = resolve; });

  const reading = app.handleSSERead(read('conv-1'));
  await flush();
  assert.deepStrictEqual(calls.rendered, []);

  // The reload lands with a receipt the read concerns, then a fresh request goes out.
  page.pendingReceipt = true;
  app._messagesRefreshing = 0;
  landed();
  await reading;
  await flush();

  assert.deepStrictEqual(calls.rendered, [['m-own']]);
});

test('a read arriving during a reload that brings no waiting receipt refetches nothing', async () => {
  const { app, calls, flush } = buildApp();
  app._messagesRefreshing = 1;
  app._messagesIdle = () => Promise.resolve();

  await app.handleSSERead(read('conv-1'));
  await flush();

  assert.deepStrictEqual(calls.rendered, []);
});

test('a read draws again the groups whose receipt still waits on readers, once per burst', async () => {
  const { app, calls, flush } = buildApp({ pendingReceipt: true });

  app.handleSSERead(read('conv-1'));
  app.handleSSERead(read('conv-1'));
  await flush();

  assert.equal(calls.messages, 0);
  assert.deepStrictEqual(calls.rendered, [['m-own']]);
});

test('a refresh scheduled for a conversation the user has since left is dropped', async () => {
  const { app, calls, flush } = buildApp();

  app.handleSSEReaction(reaction());
  app.activeConversation = { uuid: 'conv-2' };
  await flush();

  assert.deepStrictEqual(calls.rendered, []);
});

test('an unpin reloads the pinned bar along with the message', async () => {
  const { app, calls, flush } = buildApp();

  app.handleSSEMessageUnpinned(inConv());
  await flush();

  assert.deepStrictEqual(calls.rendered, [['m-1']]);
  assert.deepStrictEqual(calls.pins, ['conv-1']);
});
