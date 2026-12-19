'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

/**
 * The open conversation is updated in place: new messages are drawn after
 * the last item on screen (?since=), a change to messages draws their items
 * again (?item=). The merge itself is alpine-ajax's (x-merge="after" on each
 * item); what is pinned here is what each update asks for, the window it
 * reads back, and when it falls back to reloading the whole list.
 */

// An item of the list: a message group showing *messages*, its id from the
// first one.
function makeItem(prefix, messages) {
  const item = {
    id: `${prefix}-item-${messages[0]}`,
    querySelectorAll: (selector) => (selector === '[data-message-uuid]'
      ? messages.map((uuid) => ({ dataset: { messageUuid: uuid } }))
      : []),
  };
  const bubbles = messages.map((uuid) => [
    `${prefix}-${uuid}`,
    { closest: (selector) => (selector === '[data-list-item]' ? item : null) },
  ]);
  return { item, bubbles };
}

function buildDom(groups, prefix = 'msg') {
  const byId = new Map();
  const items = [];
  const removed = [];
  for (const messages of groups) {
    const { item, bubbles } = makeItem(prefix, messages);
    items.push(item);
    byId.set(item.id, item);
    for (const [id, bubble] of bubbles) byId.set(id, bubble);
  }
  const listId = prefix === 'msg' ? 'message-list' : 'thread-message-list';
  byId.set(`${listId}-items`, {
    querySelectorAll: (selector) => (selector === ':scope > [data-list-item]' ? items : []),
    replaceChildren() {},
  });
  byId.set(`${listId}-state`, { dataset: { offset: '10', end: '23', hasNewer: 'false' } });
  return {
    byId,
    items,
    removed,
    document: {
      getElementById: (id) => byId.get(id) || null,
      querySelectorAll: () => [],
    },
  };
}

function buildApp({ groups = [['a1', 'a2'], ['b1']], ajax, merged = true } = {}) {
  const dom = buildDom(groups);
  const ctx = loadScripts(['workspace/chat/ui/static/chat/ui/js/messages.js'], {
    document: dom.document,
  });
  const app = ctx.chatMessagesMixin();
  const calls = [];
  const reloads = [];
  Object.assign(app, {
    activeConversation: { uuid: 'c1' },
    _windowStart: 10,
    _windowEnd: 22,
    $refs: { messagesContainer: { scrollTop: 0, scrollHeight: 100, clientHeight: 100 } },
    $nextTick(fn) { if (fn) fn(); },
    $ajax: ajax || (async (url, options) => {
      calls.push({ url, options: { ...options, targets: Array.from(options.targets) } });
      return merged ? [{}] : [];
    }),
    _refreshCurrentMessages: async () => { reloads.push(app.hasNewerMessages); },
  });
  return { app, dom, calls, reloads };
}

// ── New messages ───────────────────────────────────────────

test('new messages are asked for from the first message of the last item', async () => {
  const { app, calls, reloads } = buildApp();

  await app._showLatestMessages();

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/chat/c1/messages?since=b1');
  assert.deepStrictEqual(calls[0].options.targets, ['message-list-state', 'msg-item-b1']);
  assert.equal(calls[0].options.focus, false);
  assert.deepStrictEqual(reloads, []);
});

test('the window grows at its end and keeps its start', async () => {
  const { app } = buildApp();

  await app._showLatestMessages();

  assert.equal(app._windowStart, 10);
  assert.equal(app._windowEnd, 23);
  assert.equal(app.hasNewerMessages, false);
});

test('away from the present the list is reloaded and nothing is drawn after its end', async () => {
  const { app, calls, reloads } = buildApp();
  app.hasNewerMessages = true;

  await app._showLatestMessages();

  assert.deepStrictEqual(calls, []);
  assert.equal(reloads.length, 1);
});

test('a list with no item to go on from is reloaded', async () => {
  const { app, calls, reloads } = buildApp({ groups: [] });

  await app._showLatestMessages();

  assert.deepStrictEqual(calls, []);
  assert.equal(reloads.length, 1);
});

test('an answer the list did not take falls back to a reload', async () => {
  const { app, reloads } = buildApp({ merged: false });

  await app._showLatestMessages();

  assert.equal(reloads.length, 1);
});

test('a reload for a conversation left meanwhile is not sent', async () => {
  const { app, reloads } = buildApp({
    ajax: async () => {
      app.activeConversation = { uuid: 'c2' };
      return [];
    },
  });

  await app._showLatestMessages();

  assert.deepStrictEqual(reloads, []);
});

test('calls made while one is out share the one after it', async () => {
  const answers = [];
  const { app, calls } = buildApp({
    ajax: (url) => {
      calls.push({ url });
      return new Promise((resolve) => answers.push(() => resolve([{}])));
    },
  });

  const first = app._showLatestMessages();
  await new Promise((resolve) => setImmediate(resolve));
  const second = app._showLatestMessages();
  const third = app._showLatestMessages();
  assert.equal(calls.length, 1);

  answers.shift()();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.length, 2, 'one more request for both later calls');
  answers.shift()();
  await Promise.all([first, second, third]);

  assert.equal(calls.length, 2);
});

test('an update waits for a load of the whole list in flight', async () => {
  // Answered after the update, the load would put back what it changed.
  const { app, calls } = buildApp();
  let landed;
  app._messagesRefreshing = 1;
  app._messagesIdle = () => new Promise((resolve) => { landed = resolve; });

  const showing = app._showLatestMessages();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.length, 0);

  app._messagesRefreshing = 0;
  landed();
  await showing;

  assert.equal(calls.length, 1);
});

test('an update reached once another conversation is open sends nothing', async () => {
  const { app, calls } = buildApp();
  let landed;
  app._messagesRefreshing = 1;
  app._messagesIdle = () => new Promise((resolve) => { landed = resolve; });

  const showing = app._showLatestMessages();
  await new Promise((resolve) => setImmediate(resolve));
  app.activeConversation = { uuid: 'c2' };
  app._messagesRefreshing = 0;
  landed();
  await showing;

  assert.deepStrictEqual(calls, []);
});

// ── Own sends ──────────────────────────────────────────────

test('a sent message takes the place of its pending bubble', async () => {
  const order = [];
  const { app } = buildApp({
    ajax: async () => { order.push('merged'); return [{}]; },
  });
  app._removeOptimisticMessage = (id) => order.push(`removed ${id}`);

  await app._showSent('_optimistic_1');

  assert.deepStrictEqual(order, ['merged', 'removed _optimistic_1']);
});

test('a message sent from a stretch of the past takes the list back to the present', async () => {
  const { app, calls, reloads } = buildApp();
  app.hasNewerMessages = true;

  await app._showSent('_optimistic_1');

  assert.deepStrictEqual(calls, []);
  assert.deepStrictEqual(reloads, [false], 'reloaded at the present');
});

// ── Changed messages ───────────────────────────────────────

test('changed messages draw their items again, each named by the messages it shows', async () => {
  const { app, calls, reloads } = buildApp({ groups: [['a1', 'a2'], ['b1'], ['c1']] });

  await app._rerenderMessages(['a2', 'c1', 'a1']);

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/chat/c1/messages?item=a1%2Ca2&item=c1');
  assert.deepStrictEqual(calls[0].options.targets, ['msg-item-a1', 'msg-item-c1']);
  assert.deepStrictEqual(reloads, []);
});

test('a message that is not on screen asks for nothing', async () => {
  const { app, calls, reloads } = buildApp();

  await app._rerenderMessages(['elsewhere', null]);

  assert.deepStrictEqual(calls, []);
  assert.deepStrictEqual(reloads, []);
});

test('more items than one request may draw reload the list', async () => {
  const groups = Array.from({ length: 51 }, (_, i) => [`m${i}`]);
  const { app, calls, reloads } = buildApp({ groups });

  await app._rerenderMessages(groups.map(([uuid]) => uuid));

  assert.deepStrictEqual(calls, []);
  assert.equal(reloads.length, 1);
});

// ── The thread panel ───────────────────────────────────────

test('the thread panel reloads instead of drawing in place', async () => {
  const dom = buildDom([['r1'], ['t1']], 'tmsg');
  const ctx = loadScripts(
    ['workspace/chat/ui/static/chat/ui/js/messages.js', 'workspace/chat/ui/static/chat/ui/js/threads.js'],
    {
      document: dom.document,
      chatUiHelpersMixin: () => ({}),
      chatInputMixin: () => ({}),
      chatRecorderMixin: () => ({}),
      dispatchEvent: () => {},
      CustomEvent: class { constructor(type) { this.type = type; } },
    },
  );
  const panel = ctx.chatThreadPanel('r1');
  const asked = [];
  Object.assign(panel, {
    activeConversation: { uuid: 'c1' },
    $refs: {},
    $nextTick(fn) { if (fn) fn(); },
    $ajax: async (url) => { asked.push(url); return [{}]; },
  });

  await panel._rerenderMessages(['t1']);
  await panel._showLatestMessages();

  assert.deepStrictEqual(asked, ['/chat/threads/r1/messages?limit=50', '/chat/threads/r1/messages?limit=50']);
});
