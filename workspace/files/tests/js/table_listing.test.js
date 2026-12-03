'use strict';

// The rows a listing holds are the server's: pages appended at the end, the
// items a change touches rendered again and put where the server says, and
// everything read before selecting it all (table.js).

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

// A node of a parent that keeps its children in order, enough of an element
// for what the table does to a row or a card.
function makeItem(uuid, dataset = {}) {
  const attributes = new Set();
  const item = {
    dataset: { uuid, ...dataset },
    parentElement: null,
    remove() {
      const parent = item.parentElement;
      if (!parent) return;
      parent.children.splice(parent.children.indexOf(item), 1);
      item.parentElement = null;
    },
    after(node) {
      node.remove();
      const siblings = item.parentElement.children;
      siblings.splice(siblings.indexOf(item) + 1, 0, node);
      node.parentElement = item.parentElement;
    },
    removeAttribute(name) {
      if (name === 'data-after') delete item.dataset.after;
      attributes.delete(name);
    },
    setAttribute(name) { attributes.add(name); },
    toggleAttribute(name, on) { if (on) attributes.add(name); else attributes.delete(name); },
    hasAttribute: (name) => attributes.has(name),
    querySelector: () => null,
  };
  return item;
}

function makeParent(items = []) {
  const parent = {
    children: [],
    prepend(node) {
      node.remove();
      parent.children.unshift(node);
      node.parentElement = parent;
    },
    append(node) {
      node.remove();
      parent.children.push(node);
      node.parentElement = parent;
    },
    replaceChildren() {
      for (const node of parent.children.slice()) node.remove();
    },
    querySelectorAll: () => parent.children.slice(),
  };
  items.forEach((item) => parent.append(item));
  return parent;
}

const uuidsOf = (parent) => parent.children.map((item) => item.dataset.uuid);

// The #listing-incoming of an answer to a request for *asked*, holding
// *items*, stamped by alpine-ajax with the URL it came from.
function answer(asked, items = []) {
  const incoming = makeParent(items);
  incoming.dataset = { source: `http://x/files/f?q=r&nodes=${asked.join(',')}` };
  return incoming;
}

function makeTable({ uuids = [], cursor = '', limit = 50, href = 'http://x/files/f?q=r' } = {}) {
  const requests = [];
  const actionsAsked = [];
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    document: { createDocumentFragment: () => ({ appendChild() {} }), getElementById: () => null },
    location: { href },
    URL,
    fileActions: {
      fetchActions: async (asked) => { actionsAsked.push(Array.from(asked)); return {}; },
    },
  });
  const table = ctx.fileTableWithView();
  const items = makeParent(uuids.map((uuid) => makeItem(uuid)));
  const more = { sentinel: cursor ? { dataset: { cursor, url: `/files/f?after=${cursor}` } } : null };
  table._root = {
    dataset: { nodesRefreshLimit: String(limit) },
    querySelector: (selector) => (selector.startsWith('#listing-more') ? more.sentinel : null),
  };
  table._items = items;
  table._itemsByUuid = new Map();
  table._placing = new Set();
  table._reindex();
  table.$ajax = (url, options) => {
    requests.push([url, JSON.parse(JSON.stringify(options))]);
    return table._answer ? table._answer() : Promise.resolve();
  };
  let reloads = 0;
  table.reloadListing = () => { reloads += 1; };
  return { ctx, table, items, more, requests, actionsAsked, reloads: () => reloads };
}

// --- A few items, rendered again in place ----------------------------------

test('a changed item is asked with the rows the page holds, the rest untouched', () => {
  const { table, requests } = makeTable({ uuids: ['a', 'b'], cursor: 'cur' });

  table.refreshItems(['b', 'new']);

  assert.deepStrictEqual(requests, [[
    '/files/f?q=r&nodes=b%2Cnew&until=cur',
    { targets: ['listing-incoming', 'listing-footer'], focus: false },
  ]]);
});

test('a changed item of a listing every page of which is in is asked unbounded', () => {
  const { table, more, requests } = makeTable({ uuids: ['a', 'b'] });
  more.sentinel = { dataset: { end: 'last' } };

  table.refreshItems(['new']);

  assert.deepStrictEqual(requests.map(([url]) => url), ['/files/f?q=r&nodes=new']);
});

test('a push names only the items the listing holds', () => {
  const { table, requests } = makeTable({ uuids: ['a', 'b'] });

  table.refreshHeldItems(['b', 'elsewhere']);
  table.refreshHeldItems(['elsewhere']);

  assert.deepStrictEqual(requests.map(([url]) => url), ['/files/f?q=r&nodes=b']);
});

test('a batch asks again for the items of the one it supersedes', () => {
  const { table, requests } = makeTable({ uuids: ['a', 'b'] });
  table._answer = () => new Promise(() => {});

  table.refreshItems(['a']);
  table.refreshItems(['b']);

  assert.deepStrictEqual(requests.map(([url]) => url), ['/files/f?q=r&nodes=a', '/files/f?q=r&nodes=a%2Cb']);
});

test('more items than one request may name render the listing again', () => {
  const { table, requests, reloads } = makeTable({ uuids: ['a', 'b', 'c'], limit: 2 });

  table.refreshItems(['a', 'b', 'c']);

  assert.deepStrictEqual(requests, []);
  assert.equal(reloads(), 1);
});

test('a request that fails renders the listing again', async () => {
  const { table, reloads } = makeTable({ uuids: ['a'] });
  table._answer = () => Promise.reject(new Error('offline'));

  await table.refreshItems(['a']);

  assert.equal(reloads(), 1);
  assert.equal(table._placing.size, 0);
});

test('an item comes back right after the one the server lists before it', () => {
  const { table, items } = makeTable({ uuids: ['a', 'b', 'c', 'd'] });
  const [a, , c, d] = items.children;
  table._placing = new Set(['b']);

  table._placeIncoming(answer(Array.from(table._placing), [makeItem('b', { after: 'd' })]));

  assert.deepStrictEqual(uuidsOf(items), ['a', 'c', 'd', 'b']);
  assert.ok(items.children[0] === a && items.children[1] === c && items.children[2] === d);
  assert.equal(items.children[3].dataset.after, undefined);
  assert.equal(table.loadedCount, 4);
});

test('an item listed first goes first, and one after another arrival after it', () => {
  const { table, items, actionsAsked } = makeTable({ uuids: ['b', 'c'] });
  table._placing = new Set(['a', 'aa']);

  table._placeIncoming(answer(Array.from(table._placing), [makeItem('a', { after: '' }), makeItem('aa', { after: 'a' })]));

  assert.deepStrictEqual(uuidsOf(items), ['a', 'aa', 'b', 'c']);
  assert.deepStrictEqual(actionsAsked.map((asked) => asked.slice()), [['a', 'aa']]);
});

test('an item the answer leaves out leaves the listing', () => {
  const { table, items, reloads } = makeTable({ uuids: ['a', 'b', 'c'] });
  table.selectedUuids = new Set(['b', 'c']);
  table._placing = new Set(['b']);

  table._placeIncoming(answer(Array.from(table._placing), ));

  assert.deepStrictEqual(uuidsOf(items), ['a', 'c']);
  assert.deepStrictEqual(Array.from(table.selectedUuids), ['c']);
  assert.equal(reloads(), 0);
});

test('an answer settles only the nodes its request named', () => {
  const { table, items } = makeTable({ uuids: ['a', 'b'] });
  const b = items.children[1];
  // b was asked for after the answer about a came back, before it was placed.
  table._placing = new Set(['a', 'b']);

  table._placeIncoming(answer(['a'], [makeItem('a', { after: '' })]));

  assert.deepStrictEqual(uuidsOf(items), ['a', 'b']);
  assert.ok(items.children[1] === b, 'the item of b stays until an answer about it');
  assert.deepStrictEqual(Array.from(table._placing), ['b']);
});

test('a selected item rendered again stays selected', () => {
  const { table, items } = makeTable({ uuids: ['a', 'b'] });
  table.selectedUuids = new Set(['b']);
  table._placing = new Set(['b']);

  table._placeIncoming(answer(Array.from(table._placing), [makeItem('b', { after: 'a' })]));

  assert.ok(items.children[1].hasAttribute('data-selected'));
});

test('an item placed after a row the page does not hold renders the listing again', () => {
  const { table, reloads } = makeTable({ uuids: ['a'] });
  table._placing = new Set(['b']);

  const incoming = answer(['b'], [makeItem('b', { after: 'unknown' })]);
  table._placeIncoming(incoming);

  assert.equal(reloads(), 1);
  assert.deepStrictEqual(uuidsOf(incoming), [], 'no second element of the item is left behind');
});

test('a listing left empty is rendered again for its empty state', () => {
  const { table, reloads } = makeTable({ uuids: ['a'] });
  table._placing = new Set(['a']);

  table._placeIncoming(answer(Array.from(table._placing), ));

  assert.equal(reloads(), 1);
});

test('an item twice, a page crossing a refresh, keeps its first element', () => {
  const { table, items } = makeTable({ uuids: ['a', 'b'] });
  const first = items.children[1];
  items.append(makeItem('b'));
  items.append(makeItem('c'));

  table._rowsChanged();

  assert.deepStrictEqual(uuidsOf(items), ['a', 'b', 'c']);
  assert.ok(items.children[1] === first);
  assert.equal(table.loadedCount, 3);
});

// --- Pages, and selecting them all -----------------------------------------

test('the box reads partial while rows remain to load, all once none do', () => {
  const { table } = makeTable({ uuids: ['a', 'b'] });
  table.selectedUuids = new Set(['a', 'b']);

  table.hasMore = true;
  assert.equal(table.selectAllState(), 'partial');

  table.hasMore = false;
  assert.equal(table.selectAllState(), 'all');
});

test('selecting all reads every row left, then selects them', async () => {
  const { ctx, table, items, more } = makeTable({ uuids: ['a'], cursor: 'c1' });
  const pages = [['b'], ['c']];
  const loads = [];
  ctx.Alpine = {
    $data: (sentinel) => ({
      async load(all) {
        loads.push([sentinel.dataset.cursor, all]);
        pages.shift().forEach((uuid) => items.append(makeItem(uuid)));
        more.sentinel = pages.length ? { dataset: { cursor: 'c2', url: '/files/f?after=c2' } } : null;
        table._rowsChanged();
        table.hasMore = !!more.sentinel;
      },
    }),
  };
  table.hasMore = true;

  await table.toggleSelectAll();

  assert.deepStrictEqual(loads, [['c1', true], ['c2', true]]);
  assert.deepStrictEqual(Array.from(table.selectedUuids), ['a', 'b', 'c']);
  assert.equal(table.selectAllState(), 'all');
});

test('selecting all stops at a page that fails to load', async () => {
  const { ctx, table } = makeTable({ uuids: ['a'], cursor: 'c1' });
  let loads = 0;
  ctx.Alpine = { $data: () => ({ async load() { loads += 1; } }) };
  table.hasMore = true;

  await table.toggleSelectAll();

  assert.equal(loads, 1);
  assert.deepStrictEqual(Array.from(table.selectedUuids), ['a']);
  assert.equal(table.selectAllState(), 'partial');
});

test('the footer and the sentinel an answer brings update what the toolbar reads', () => {
  const { table, more } = makeTable({ uuids: ['a'] });
  table.applyColumnVisibility = () => {};

  table.onListingMerged({ id: 'listing-footer', dataset: { total: '1200', hasTags: '1' } });
  more.sentinel = { dataset: { url: '/files/f?after=x' } };
  table.onListingMerged({ id: 'listing-more' });

  assert.equal(table.listingTotal, 1200);
  assert.equal(table.listingHasTags, true);
  assert.equal(table.hasMore, true);
});

// --- The sentinel ----------------------------------------------------------

function makeSentinel(answer) {
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    document: { createDocumentFragment: () => ({ appendChild() {} }) },
  });
  const sentinel = ctx.fileListingSentinel();
  const requests = [];
  sentinel.$el = { dataset: { url: '/files/f?q=r&after=c1' } };
  sentinel.$ajax = (url, options) => {
    requests.push([url, JSON.parse(JSON.stringify(options))]);
    return answer();
  };
  sentinel.init();
  return { sentinel, requests };
}

test('the sentinel appends the next page, once however often it is asked', async () => {
  let land;
  const { sentinel, requests } = makeSentinel(() => new Promise((resolve) => { land = resolve; }));

  const first = sentinel.load();
  const second = sentinel.load(true);
  assert.ok(first === second);
  assert.equal(sentinel.loading, true);
  land();
  await first;

  assert.deepStrictEqual(requests, [[
    '/files/f?q=r&after=c1',
    { targets: ['listing-items', 'listing-more'], focus: false },
  ]]);
  assert.equal(sentinel.loading, false);
});

test('the sentinel reads every row left when asked for all', async () => {
  const { sentinel, requests } = makeSentinel(() => Promise.resolve());

  await sentinel.load(true);

  assert.equal(requests[0][0], '/files/f?q=r&after=c1&all=1');
});

test('a page that fails leaves the sentinel ready for a retry', async () => {
  let fail = true;
  const { sentinel, requests } = makeSentinel(() => (fail ? Promise.reject(new Error('offline')) : Promise.resolve()));

  await sentinel.load();
  fail = false;
  await sentinel.load();

  assert.equal(requests.length, 2);
  assert.equal(sentinel.loading, false);
});
