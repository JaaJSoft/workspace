'use strict';

// A chat tab left open on one device must not mark incoming messages read:
// that clears their notification, and the push task skips read notifications,
// so the user's phone would never ring.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

// Whether the page is attended is page_attention.js's call, tested in core.
function buildApp({ attended = true, readSucceeds = true } = {}) {
  const page = { attended, readSucceeds };
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/sse.js', {
    clearTimeout: () => {},
    document: { getElementById: () => null },
    pageAttention: { isAttended: () => page.attended },
    chatThreadRouteTargets: () => ({ mainFlow: true, bumpRoot: null, panel: false }),
  });
  const calls = { markAsRead: [], refresh: [] };
  const app = ctx.chatSseMixin();
  Object.assign(app, {
    conversations: [{ uuid: 'conv-1', unread_count: 0 }],
    activeConversation: { uuid: 'conv-1' },
    openThreadRoot: null,
    chatPrefs: {},
    botTyping: false,
    isBotMessage: () => false,
    _messageIdPrefix: () => 'msg',
    _isNearBottom: () => false,
    _refreshCurrentMessages: async () => {},
    _showLatestMessages: async () => {},
    _animateMessageEntry: () => {},
    scrollToBottom: () => {},
    markAsRead: async (id) => { calls.markAsRead.push(id); return page.readSucceeds; },
    refreshConversationItems: (uuids, options) => { calls.refresh.push({ uuids: Array.from(uuids), options }); },
  });
  return { app, calls, page };
}

const incoming = { uuid: 'm-1', conversation: 'conv-1' };

test('a message in the open conversation is marked read while the page is watched', async () => {
  const { app, calls } = buildApp();

  await app.handleSSEMessage(incoming);

  assert.deepStrictEqual(calls.markAsRead, ['conv-1']);
  assert.equal(app.unreadWhileAway, null);
});

test('an unattended page leaves the message unread', async () => {
  const { app, calls } = buildApp({ attended: false });

  await app.handleSSEMessage(incoming);

  assert.deepStrictEqual(calls.markAsRead, []);
  assert.equal(app.unreadWhileAway, 'conv-1');
});

test('coming back to the page marks the waiting conversation read', async () => {
  const { app, calls, page } = buildApp({ attended: false });
  await app.handleSSEMessage(incoming);
  app.conversations[0].unread_count = 1;

  await app.catchUpUnreadOnReturn();
  assert.deepStrictEqual(calls.markAsRead, [], 'still away: nothing to catch up yet');

  page.attended = true;
  await app.catchUpUnreadOnReturn();

  assert.deepStrictEqual(calls.markAsRead, ['conv-1']);
  assert.equal(app.conversations[0].unread_count, 0);
  assert.equal(app.unreadWhileAway, null);
  const last = calls.refresh[calls.refresh.length - 1];
  assert.deepStrictEqual(last.uuids, ['conv-1']);
  assert.equal(last.options.bump, false);
});

test('coming back after switching conversation does not mark the old one read', async () => {
  const { app, calls, page } = buildApp({ attended: false });
  await app.handleSSEMessage(incoming);
  app.activeConversation = { uuid: 'conv-2' };

  page.attended = true;
  await app.catchUpUnreadOnReturn();

  assert.deepStrictEqual(calls.markAsRead, []);
  assert.equal(app.unreadWhileAway, null);
});

test('a failed catch-up read stays pending for the next return', async () => {
  const { app, calls, page } = buildApp({ attended: false, readSucceeds: false });
  await app.handleSSEMessage(incoming);

  page.attended = true;
  await app.catchUpUnreadOnReturn();
  assert.equal(app.unreadWhileAway, 'conv-1', 'the server did not record the read');

  page.readSucceeds = true;
  await app.catchUpUnreadOnReturn();
  assert.deepStrictEqual(calls.markAsRead, ['conv-1', 'conv-1']);
  assert.equal(app.unreadWhileAway, null);
});

test('the open conversation shows its unread badge while its read waits', async () => {
  const { app } = buildApp({ attended: false });

  await app.handleSSEMessage(incoming);
  assert.equal(app.conversations[0].unread_count, 1);

  app.handleSSEUnread({ total: 2, conversations: { 'conv-1': 2 } });
  assert.equal(app.conversations[0].unread_count, 2, 'the server count is kept, not zeroed');
});

test('the open conversation reads as caught up when nothing waits', () => {
  const { app } = buildApp();

  app.handleSSEUnread({ total: 2, conversations: { 'conv-1': 2 } });

  assert.equal(app.conversations[0].unread_count, 0);
});

test('a message past the end of a stretch of the past is still counted unread', async () => {
  const { app, calls } = buildApp({ attended: false });
  let refreshed = 0;
  app._refreshCurrentMessages = async () => { refreshed += 1; };
  app._showLatestMessages = async () => { refreshed += 1; };
  app.hasNewerMessages = true;

  await app.handleSSEMessage(incoming);

  assert.equal(refreshed, 0, 'the reader is not taken away from the past');
  assert.equal(app._missedLive, true, 'the newer pages fetch it later');
  assert.equal(app.unreadWhileAway, 'conv-1');
  assert.deepStrictEqual(calls.markAsRead, []);
});

test('a message past the end of a stretch of the past is marked read on a watched page', async () => {
  const { app, calls } = buildApp();
  app.hasNewerMessages = true;
  await app.handleSSEMessage(incoming);
  assert.deepStrictEqual(calls.markAsRead, ['conv-1']);
});

// A reply landing in the open thread panel: reading the thread clears the
// conversation's notification once nothing else in it is unread.
function buildThreadApp({ attended = true } = {}) {
  const page = { attended };
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/sse.js', {
    clearTimeout: () => {},
    document: { getElementById: () => null },
    pageAttention: { isAttended: () => page.attended },
    chatThreadRouteTargets: (detail, state) => ({
      mainFlow: false,
      bumpRoot: detail.thread_root,
      panel: state.openThreadRoot === detail.thread_root,
    }),
    dispatchEvent: () => {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
  });
  const calls = { markThreadRead: [], markAsRead: [] };
  const app = ctx.chatSseMixin();
  Object.assign(app, {
    conversations: [{ uuid: 'conv-1', unread_count: 0 }],
    activeConversation: { uuid: 'conv-1' },
    openThreadRoot: 'root-1',
    chatPrefs: {},
    isBotMessage: () => false,
    _bumpRenderedReplyCount: () => {},
    _listConversation: async () => {},
    markThreadRead: (root) => { calls.markThreadRead.push(root); },
    bumpThreadUnread: () => {},
    markAsRead: async (id) => { calls.markAsRead.push(id); return true; },
    refreshConversationItems: () => {},
  });
  return { app, calls, page };
}

const threadReply = { uuid: 'm-2', conversation: 'conv-1', thread_root: 'root-1' };

test('a reply in the open thread is marked read while the page is watched', async () => {
  const { app, calls } = buildThreadApp();

  await app.handleSSEMessage(threadReply);

  assert.deepStrictEqual(calls.markThreadRead, ['root-1']);
});

test('an unattended page leaves the reply in the open thread unread', async () => {
  const { app, calls } = buildThreadApp({ attended: false });

  await app.handleSSEMessage(threadReply);

  assert.deepStrictEqual(calls.markThreadRead, []);
});

test('coming back to the page marks the waiting thread read', async () => {
  const { app, calls, page } = buildThreadApp({ attended: false });
  await app.handleSSEMessage(threadReply);

  await app.catchUpUnreadOnReturn();
  assert.deepStrictEqual(calls.markThreadRead, [], 'still away: nothing to catch up yet');

  page.attended = true;
  await app.catchUpUnreadOnReturn();
  await app.catchUpUnreadOnReturn();

  assert.deepStrictEqual(calls.markThreadRead, ['root-1'], 'once');
  assert.deepStrictEqual(calls.markAsRead, [], 'the main flow had nothing waiting');
});

test('coming back after closing the thread does not mark it read', async () => {
  const { app, calls, page } = buildThreadApp({ attended: false });
  await app.handleSSEMessage(threadReply);
  app.openThreadRoot = null;

  page.attended = true;
  await app.catchUpUnreadOnReturn();

  assert.deepStrictEqual(calls.markThreadRead, []);
});
