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
    previousElementSibling: null,
    hasAttribute: (name) => name === 'data-list-item',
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
  items.forEach((item, i) => { item.previousElementSibling = items[i - 1] || null; });
  // Message uuid -> the messages quoting it.
  const quotes = {};
  const listId = prefix === 'msg' ? 'message-list' : 'thread-message-list';
  byId.set(`${listId}-items`, {
    querySelectorAll: (selector) => {
      if (selector === ':scope > [data-list-item]') return items;
      const quoted = /data-reply-uuid="([^"]+)"/.exec(selector);
      if (quoted) return (quotes[quoted[1]] || []).map((uuid) => ({ dataset: { messageUuid: uuid } }));
      return [];
    },
    replaceChildren() {},
  });
  byId.set(`${listId}-state`, { dataset: { offset: '10', end: '23', hasNewer: 'false' } });
  return {
    byId,
    items,
    removed,
    quotes,
    document: {
      getElementById: (id) => byId.get(id) || null,
      querySelectorAll: () => [],
    },
  };
}

function buildApp({ groups = [['a1', 'a2'], ['b1']], ajax, merged = true, realRefresh = false } = {}) {
  const dom = buildDom(groups);
  const ctx = loadScripts(['workspace/chat/ui/static/chat/ui/js/messages.js'], {
    document: dom.document,
  });
  const app = ctx.chatMessagesMixin();
  const calls = [];
  const reloads = [];
  const reloadOptions = [];
  Object.assign(app, {
    activeConversation: { uuid: 'c1' },
    _windowStart: 10,
    _windowEnd: 22,
    $refs: { messagesContainer: { scrollTop: 0, scrollHeight: 100, clientHeight: 100 } },
    $nextTick(fn) { if (fn) fn(); },
    $ajax: ajax || (async (url, options) => {
      calls.push({ url, options: { ...options, targets: Array.from(options.targets) } });
      return merged ? Array.from(options.targets, () => ({})) : [];
    }),
  });
  if (!realRefresh) {
    app._refreshCurrentMessages = async (options = {}) => {
      reloads.push(app.hasNewerMessages);
      reloadOptions.push(options);
      return true;
    };
  }
  return { app, dom, calls, reloads, reloadOptions };
}

// ── New messages ───────────────────────────────────────────

test('new messages are asked for from the first message of the last item', async () => {
  const { app, calls, reloads } = buildApp();

  await app._showLatestMessages();

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/chat/c1/messages?since=b1&limit=1000');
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

test('the last item opening the window says so', async () => {
  const { app, calls } = buildApp({ groups: [['a1', 'a2']] });

  await app._showLatestMessages();

  assert.equal(calls[0].url, '/chat/c1/messages?since=a1&limit=1000&top=a1');
});

test('an answer cut short of the present reloads the list from the present', async () => {
  // The last group alone filled the answer: what arrived after it is not in.
  const { app, dom, reloads } = buildApp({
    ajax: async (url, options) => {
      dom.byId.get('message-list-state').dataset.hasNewer = 'true';
      return Array.from(options.targets, () => ({}));
    },
  });

  assert.equal(await app._showLatestMessages(), true);

  assert.deepStrictEqual(reloads, [false]);
});

test('an answer that left the last item out falls back to a reload', async () => {
  // A server answering a plain page has the state element and no item.
  const { app, reloads } = buildApp({ ajax: async () => [{}, undefined] });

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
      return new Promise((resolve) => answers.push(() => resolve([{}, {}])));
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
    ajax: async () => { order.push('merged'); return [{}, {}]; },
  });
  app._removeOptimisticMessage = (id) => order.push(`removed ${id}`);

  await app._showSent('_optimistic_1');

  assert.deepStrictEqual(order, ['merged', 'removed _optimistic_1']);
});

test('a pending bubble stays when its message could not be drawn', async () => {
  // The message was saved: the bubble is the only copy on screen.
  const { app } = buildApp({ ajax: async () => { throw new Error('offline'); } });
  const removed = [];
  app._removeOptimisticMessage = (id) => removed.push(id);

  await app._showSent('_optimistic_1');

  assert.deepStrictEqual(removed, []);
});

test('a message sent from a stretch of the past takes the list back to the present', async () => {
  const { app, calls, reloads, reloadOptions } = buildApp();
  app.hasNewerMessages = true;

  await app._showSent('_optimistic_1');

  assert.deepStrictEqual(calls, []);
  assert.deepStrictEqual(reloads, [false], 'reloaded at the present');
  assert.equal(reloadOptions[0].latest, true);
});

test('a sent message the update in place could not reach is shown from the latest rows', async () => {
  // A reload keeping a reader's rows can stop short of the present too:
  // a send skips it and takes the latest rows, wherever the reader is.
  const urls = [];
  const { app, dom } = buildApp({
    realRefresh: true,
    ajax: async (url, options) => {
      urls.push(url);
      dom.byId.get('message-list-state').dataset.hasNewer = /since=|offset=/.test(url) ? 'true' : 'false';
      return Array.from(options.targets, () => ({}));
    },
  });
  app.$refs.messagesContainer = { scrollTop: 0, scrollHeight: 1000, clientHeight: 100 };

  await app._showSent('_optimistic_1');

  assert.equal(urls.length, 2);
  assert.match(urls[0], /since=b1/);
  assert.doesNotMatch(urls[1], /offset=/, 'the latest rows');
  assert.equal(app.hasNewerMessages, false);
});

test('a pending bubble stays when the latest rows fail to load after a short catch-up', async () => {
  // No reload replaced the list, bubble included, before the one that
  // fails: the bubble is still the copy on screen.
  const urls = [];
  const { app, dom } = buildApp({
    realRefresh: true,
    ajax: async (url, options) => {
      urls.push(url);
      if (!/since=/.test(url)) throw new Error('offline');
      dom.byId.get('message-list-state').dataset.hasNewer = 'true';
      return Array.from(options.targets, () => ({}));
    },
  });
  app.$refs.messagesContainer = { scrollTop: 0, scrollHeight: 1000, clientHeight: 100 };
  const removed = [];
  app._removeOptimisticMessage = (id) => removed.push(id);

  await app._showSent('_optimistic_1');

  assert.equal(urls.length, 2);
  assert.doesNotMatch(urls[1], /offset=/, 'no reload of the reader\'s rows came first');
  assert.deepStrictEqual(removed, []);
});

test('a send joining a catch-up under way has its fallback take the latest rows', async () => {
  // The pass was already out when the send joined: its fallback still
  // follows what the send asked for.
  let release = null;
  const { app, dom, reloadOptions } = buildApp({
    ajax: (url, options) => {
      const merged = Array.from(options.targets, () => ({}));
      // The pass after it, asked for by the send, reaches the present.
      if (release) {
        dom.byId.get('message-list-state').dataset.hasNewer = 'false';
        return Promise.resolve(merged);
      }
      return new Promise((resolve) => {
        release = () => {
          dom.byId.get('message-list-state').dataset.hasNewer = 'true';
          resolve(merged);
        };
      });
    },
  });

  const live = app._showLatestMessages();
  await new Promise((resolve) => setImmediate(resolve));
  const sent = app._showSent('_optimistic_1');
  release();
  await Promise.all([live, sent]);

  assert.equal(reloadOptions[0].latest, true);
});

test('an update waits for a page loading above the list', async () => {
  // The page may draw a quote of the message the update is about.
  let landed;
  const { app, calls } = buildApp({
    ajax: (url, options) => {
      calls.push({ url, options: { ...options, targets: Array.from(options.targets) } });
      if (/offset=/.test(url)) return new Promise((resolve) => { landed = () => resolve([]); });
      return Promise.resolve(Array.from(options.targets, () => ({})));
    },
  });
  app.hasMoreMessages = true;

  const paging = app.loadMoreMessages();
  const rendering = app._rerenderMessages(['b1']);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.length, 1, 'only the page is out');

  landed();
  await Promise.all([paging, rendering]);

  assert.equal(calls.length, 2);
  assert.match(calls[1].url, /item=b1/);
});

// ── Changed messages ───────────────────────────────────────

test('changed messages draw their items again, each named by the messages it shows', async () => {
  const { app, calls, reloads } = buildApp({ groups: [['a1', 'a2'], ['b1'], ['c1']] });

  await app._rerenderMessages(['a2', 'c1', 'a1']);

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/chat/c1/messages?item=a1,a2&item=c1&top=a1');
  assert.deepStrictEqual(calls[0].options.targets, ['msg-item-a1', 'msg-item-c1']);
  assert.deepStrictEqual(reloads, []);
});

test('an answer that left an item out falls back to a reload', async () => {
  const { app, reloads } = buildApp({
    groups: [['a1'], ['b1']],
    ajax: async () => [{}, undefined],
  });

  await app._rerenderMessages(['a1', 'b1']);

  assert.equal(reloads.length, 1);
});

test('the quotes of a deleted message are looked up once the loads in flight have landed', async () => {
  // A load answered before the deletion may draw a quote of it.
  const { app, dom, calls } = buildApp({ groups: [['a1'], ['b1'], ['c1']] });
  let landed;
  app._messagesRefreshing = 1;
  app._messagesIdle = () => new Promise((resolve) => { landed = resolve; });

  const rendering = app._rerenderMessages(['b1'], { quotedBy: ['b1'] });
  await new Promise((resolve) => setImmediate(resolve));
  dom.quotes.b1 = ['c1'];
  app._messagesRefreshing = 0;
  landed();
  await rendering;

  assert.deepStrictEqual(calls[0].options.targets, ['msg-item-b1', 'msg-item-c1']);
});

test('a request longer than the server takes reloads the list', async () => {
  // Under the item and message caps, past the request line gunicorn reads.
  const uuid = (n) => String(n).padStart(36, '0');
  const groups = Array.from({ length: 50 }, (_, i) => [uuid(2 * i), uuid(2 * i + 1)]);
  const { app, calls, reloads } = buildApp({ groups });

  await app._rerenderMessages(groups.map(([first]) => first));

  assert.deepStrictEqual(calls, []);
  assert.equal(reloads.length, 1);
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

// ── Day separators ─────────────────────────────────────────

// The items wrapper's children in order: a day separator for each date, an
// item for each other entry.
function buildChildren(entries) {
  const children = [];
  for (const entry of entries) {
    const isDay = entry.startsWith('day:');
    const el = {
      name: entry,
      dataset: isDay ? { day: entry.slice(4) } : {},
      hasAttribute: (name) => (isDay ? name === 'data-day' : name === 'data-list-item'),
      remove() { children.splice(children.indexOf(el), 1); },
      get nextElementSibling() { return children[children.indexOf(el) + 1] || null; },
    };
    children.push(el);
  }
  return children;
}

test('a day left without messages loses its separator', async () => {
  const children = buildChildren(['day:03-09', 'a1', 'day:03-10', 'day:03-11', 'b1', 'day:03-12']);
  const { app, dom } = buildApp();
  dom.byId.set('message-list-items', {
    querySelectorAll: (selector) => (selector === ':scope > [data-day]'
      ? children.filter((el) => el.dataset.day)
      : []),
  });

  app._tidyDays();

  assert.deepStrictEqual(children.map((el) => el.name), ['day:03-09', 'a1', 'day:03-11', 'b1']);
});

test('the second separator of a day split across two pages goes', async () => {
  const children = buildChildren(['day:03-09', 'a1', 'day:03-09', 'b1']);
  const { app, dom } = buildApp();
  dom.byId.set('message-list-items', {
    querySelectorAll: (selector) => (selector === ':scope > [data-day]'
      ? children.filter((el) => el.dataset.day)
      : []),
  });

  app._tidyDays();

  assert.deepStrictEqual(children.map((el) => el.name), ['day:03-09', 'a1', 'b1']);
});

// ── Keeping the reader at the end ──────────────────────────

function buildScroller(app) {
  const listeners = [];
  const container = {
    scrollTop: 0,
    scrollHeight: 100,
    clientHeight: 100,
    addEventListener: (type, fn) => listeners.push(fn),
    removeEventListener: (type, fn) => listeners.splice(listeners.indexOf(fn), 1),
    scroll(top) { this.scrollTop = top; listeners.forEach((fn) => fn()); },
  };
  app.$refs = { messagesContainer: container };
  let scrolled = 0;
  app.scrollToBottom = () => { scrolled++; };
  return { container, scrolled: () => scrolled };
}

test('a reader at the end stays there when the list grows', async () => {
  const { app } = buildApp();
  const { container, scrolled } = buildScroller(app);

  await app._keepingBottom(async () => { container.scrollHeight = 300; });

  assert.equal(scrolled(), 1);
});

test('a reader who scrolled up while the update was out is left where they are', async () => {
  const { app } = buildApp();
  const { container, scrolled } = buildScroller(app);
  container.scrollHeight = 1000;
  container.scrollTop = 900;

  await app._keepingBottom(async () => { container.scroll(400); });

  assert.equal(scrolled(), 0);
});

test('a reader who scrolls up before the scroll to the end runs is left where they are', async () => {
  const { app } = buildApp();
  const { container, scrolled } = buildScroller(app);
  const ticks = [];
  app.$nextTick = (fn) => ticks.push(fn);
  container.scrollHeight = 1000;
  container.scrollTop = 900;

  await app._keepingBottom(async () => {});
  container.scroll(400);
  ticks.forEach((fn) => fn());

  assert.equal(scrolled(), 0);
});

test('a conversation opened before the scroll to the end runs is not scrolled', async () => {
  const { app } = buildApp();
  const { scrolled } = buildScroller(app);
  const ticks = [];
  app.$nextTick = (fn) => ticks.push(fn);

  await app._keepingBottom(async () => {});
  app.activeConversation = { uuid: 'c2' };
  ticks.forEach((fn) => fn());

  assert.equal(scrolled(), 0);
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
