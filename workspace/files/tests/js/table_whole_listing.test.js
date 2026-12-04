'use strict';

// Selecting everything while rows are left to load selects the listing
// itself, by the query the footer names it with: no page is loaded, the
// count is the footer's, and the server reads the rows (table.js).

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

const QUERY = { folder: 'f', q: 'r', include_hidden: false };
const ACTIONS = [
  { id: 'delete', category: 'danger' },
  { id: 'toggle_favorite', category: 'organize', state: { is_favorite: false } },
  { id: 'cut', category: 'edit' },
  { id: 'download', category: 'transfer' },
];

function makeItem(uuid, dataset = {}) {
  const item = {
    dataset: { uuid, ...dataset },
    selected: false,
    remove() {},
    toggleAttribute(name, on) { if (name === 'data-selected') item.selected = on; },
    hasAttribute: () => false,
    setAttribute() {},
    removeAttribute() {},
    querySelector: () => null,
  };
  return item;
}

function footer({ total = 1200, filtered = total, query = QUERY } = {}) {
  return {
    id: 'listing-footer',
    dataset: { total: String(total), filtered: String(filtered), hasTags: '0' },
    querySelector: (selector) => (
      selector === '#listing-query-data' && query ? { textContent: JSON.stringify(query) } : null
    ),
  };
}

// A listing of 1200 rows of which the page holds *uuids*.
function makeTable({ uuids = ['a', 'b', 'c'], hasMore = true, answer = { count: 1200, actions: ACTIONS } } = {}) {
  const asked = [];
  const dispatched = [];
  const pending = [];
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    document: { createDocumentFragment: () => ({ appendChild() {} }), getElementById: () => null },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    dispatchEvent: (event) => dispatched.push(event),
    fileActions: {
      fetchActions: async () => ({}),
      fetchBatchActions: (selection) => {
        asked.push(JSON.parse(JSON.stringify(selection)));
        if (typeof answer === 'function') return answer(pending);
        return Promise.resolve(answer);
      },
    },
  });
  const table = ctx.fileTableWithView();
  const items = { children: uuids.map((uuid) => makeItem(uuid)) };
  table._root = {
    dataset: { viewMode: 'list' },
    closest: () => ({ dataset: { viewUrl: '/files/f' } }),
    querySelector: () => null,
  };
  table._scroller = { scrollTop: 0 };
  table._items = items;
  table._itemsByUuid = new Map();
  table._paintedSelection = new Set();
  table._placing = new Set();
  table.applyColumnVisibility = () => {};
  table._reindex();
  table.hasMore = hasMore;
  table._readSummary(footer());
  const arrive = (...more) => {
    more.forEach((uuid) => items.children.push(makeItem(uuid)));
    table._rowsChanged();
  };
  // What the watcher on selectedUuids runs, then the answer it waits for.
  const settle = async () => {
    table._selectionChanged();
    await new Promise((resolve) => setImmediate(resolve));
  };
  return { ctx, table, items, asked, dispatched, pending, arrive, settle };
}

const selected = (table) => Array.from(table.selectedUuids);

// --- Selecting the listing ---------------------------------------------------

test('selecting all with rows left to load selects the listing, and loads nothing', () => {
  const { table } = makeTable();
  table.$ajax = () => assert.fail('no page is loaded to select them all');

  table.toggleSelectAll();

  assert.equal(table.wholeListing, true);
  assert.deepEqual(selected(table), ['a', 'b', 'c']);
  assert.equal(table.selectAllState(), 'all');
  assert.equal(table.getSelectedCount(), 1200);
  assert.equal(table.hasSelection(), true);
});

test('the count is what the filters leave of the listing', () => {
  const { table } = makeTable();
  table._readSummary(footer({ total: 1200, filtered: 340 }));

  table.toggleSelectAll();

  assert.equal(table.getSelectedCount(), 340);
});

test('the selection names the listing by its query', () => {
  const { table } = makeTable();
  table.toggleSelectAll();

  assert.deepEqual(JSON.parse(JSON.stringify(table.selection())), {
    uuids: ['a', 'b', 'c'],
    count: 1200,
    query: QUERY,
  });
});

test('unticking a row leaves it out of the listing', () => {
  const { table } = makeTable();
  table.toggleSelectAll();

  table.toggleRowSelection('b');

  assert.equal(table.wholeListing, true);
  assert.equal(table.selectAllState(), 'partial');
  assert.equal(table.getSelectedCount(), 1199);
  assert.deepEqual(JSON.parse(JSON.stringify(table.selection().query)), { ...QUERY, exclude: ['b'] });
});

test('ticking it again takes it back in', () => {
  const { table } = makeTable();
  table.toggleSelectAll();
  table.toggleRowSelection('b');

  table.toggleRowSelection('b');

  assert.equal(table.selectAllState(), 'all');
  assert.equal(table.selection().query.exclude, undefined);
});

test('the box selects the listing again once rows were unticked', () => {
  const { table } = makeTable();
  table.toggleSelectAll();
  table.toggleRowSelection('b');

  table.toggleSelectAll();

  assert.equal(table.selectAllState(), 'all');
  assert.equal(table.getSelectedCount(), 1200);
});

test('the box clears a listing selected whole', () => {
  const { table } = makeTable();
  table.toggleSelectAll();

  table.toggleSelectAll();

  assert.equal(table.wholeListing, false);
  assert.deepEqual(selected(table), []);
  assert.equal(table.hasSelection(), false);
});

test('a page that arrives is part of the selection, an unticked row stays out', () => {
  const { table, arrive } = makeTable();
  table.toggleSelectAll();
  table.toggleRowSelection('b');

  arrive('d', 'e');

  assert.deepEqual(selected(table), ['a', 'c', 'd', 'e']);
  assert.equal(table.getSelectedCount(), 1199);
});

test('rows that arrive join no selection made row by row', () => {
  const { table, arrive } = makeTable();
  table.toggleRowSelection('a');

  arrive('d');

  assert.deepEqual(selected(table), ['a']);
});

test('unticking every row of a listing loaded whole ends the selection', async () => {
  const { table, settle } = makeTable();
  table.toggleSelectAll();
  table.hasMore = false;
  table._readSummary(footer({ total: 3 }));
  for (const uuid of ['a', 'b', 'c']) table.toggleRowSelection(uuid);

  await settle();

  assert.equal(table.wholeListing, false);
  assert.equal(table.hasSelection(), false);
});

test('a listing no footer names is selected by its loaded rows', () => {
  const { table } = makeTable();
  table._readSummary(footer({ query: null }));

  table.toggleSelectAll();

  assert.equal(table.wholeListing, false);
  assert.deepEqual(selected(table), ['a', 'b', 'c']);
  assert.equal(table.selectAllState(), 'partial');
});

test('another query ends the selection of the listing', () => {
  const { table } = makeTable();
  table._initializing = false;
  // The render the change asks for is already on its way.
  table._queryQueued = true;
  table.toggleSelectAll();

  table._queryChanged();

  assert.equal(table.wholeListing, false);
  assert.deepEqual(selected(table), []);
});

test('a selection made row by row survives another query', () => {
  const { table } = makeTable();
  table._initializing = false;
  table._queryQueued = true;
  table.toggleRowSelection('a');

  table._queryChanged();

  assert.deepEqual(selected(table), ['a']);
});

test('right-clicking a row left out starts a selection of that row', () => {
  const { table, dispatched } = makeTable();
  table.toggleSelectAll();
  table.toggleRowSelection('b');

  table.openContextMenu({ preventDefault() {} }, { uuid: 'b' });

  assert.equal(table.wholeListing, false);
  assert.deepEqual(selected(table), ['b']);
  assert.equal(dispatched[0].detail.nodeData.selection, undefined);
});

// --- What the bar says -------------------------------------------------------

test('the bar counts the whole listing, then what is left of it', () => {
  const { table } = makeTable();
  const label = () => table.selectionLabel('%(count)s item selected', '%(count)s items selected', 'All %(count)s items selected');
  table.toggleRowSelection('a');
  assert.equal(label(), '1 item selected');

  table.toggleSelectAll();
  assert.equal(label(), 'All 1200 items selected');

  table.toggleRowSelection('b');
  assert.equal(label(), '1199 items selected');
});

test('the footer counts a listing it cannot weigh', () => {
  const { table, items } = makeTable();
  items.children[0].dataset.size = '2048';
  table.toggleSelectAll();

  assert.equal(table.selectionSummaryText(), '1200 selected');
});

// --- What the listing takes --------------------------------------------------

test('the server says what a whole listing takes', async () => {
  const { table, asked, settle } = makeTable();
  table.toggleSelectAll();

  await settle();

  assert.deepEqual(asked, [{ uuids: ['a', 'b', 'c'], count: 1200, query: QUERY }]);
  assert.deepEqual(table.bulkActions.map((action) => action.id), ['download', 'toggle_favorite', 'cut', 'delete']);
  assert.equal(table.bulkActionsLoading, false);
});

test('a page that arrives does not ask again, an unticked row does', async () => {
  const { table, asked, arrive, settle } = makeTable();
  table.toggleSelectAll();
  await settle();

  arrive('d');
  await settle();
  assert.equal(asked.length, 1);

  table.toggleRowSelection('d');
  await settle();
  assert.equal(asked.length, 2);
  assert.deepEqual(asked[1].query, { ...QUERY, exclude: ['d'] });
});

test('a listing that changed under its selection is asked about again', async () => {
  const { table, asked, settle } = makeTable();
  table.toggleSelectAll();
  await settle();

  table.onListingMerged(footer({ total: 1201 }));
  await settle();

  assert.equal(asked.length, 2);
  assert.equal(table.getSelectedCount(), 1201);
});

test('the actions wait, disabled, for the answer and take nothing meanwhile', async () => {
  const { table, dispatched, pending, settle } = makeTable({
    answer: (waiting) => new Promise((resolve) => waiting.push(resolve)),
  });
  table.toggleSelectAll();
  await settle();

  assert.equal(table.bulkActionsLoading, true);
  table.executeBulkAction({ id: 'delete' });
  assert.equal(dispatched.length, 0);

  pending[0]({ count: 1200, actions: ACTIONS });
  await settle();
  table.executeBulkAction({ id: 'delete' });
  assert.equal(dispatched.length, 1);
});

test('an answer overtaken by another question is dropped', async () => {
  const { table, pending, settle } = makeTable({
    answer: (waiting) => new Promise((resolve) => waiting.push(resolve)),
  });
  table.toggleSelectAll();
  await settle();
  table.toggleRowSelection('b');
  await settle();

  pending[1]({ count: 1199, actions: [ACTIONS[0]] });
  pending[0]({ count: 1200, actions: ACTIONS });
  await settle();

  assert.deepEqual(table.bulkActions.map((action) => action.id), ['delete']);
});

test('an answer that lands after the selection ended offers nothing', async () => {
  const { table, pending, settle } = makeTable({
    answer: (waiting) => new Promise((resolve) => waiting.push(resolve)),
  });
  table.toggleSelectAll();
  await settle();
  table.clearSelection();
  await settle();

  pending[0]({ count: 1200, actions: ACTIONS });
  await settle();

  assert.deepEqual(Array.from(table.bulkActions), []);
  assert.equal(table.bulkActionsLoading, false);
});

test('a refused question leaves the listing no action', async () => {
  const { table, settle } = makeTable({ answer: null });
  table.toggleSelectAll();

  await settle();

  assert.deepEqual(Array.from(table.bulkActions), []);
  assert.equal(table.bulkActionsLoading, false);
});

// --- Acting on it ------------------------------------------------------------

test('a bulk action carries the query in place of the rows', async () => {
  const { table, dispatched, settle } = makeTable();
  table.toggleSelectAll();
  table.toggleRowSelection('b');
  await settle();

  table.executeBulkAction({ id: 'delete' });

  const detail = JSON.parse(JSON.stringify(dispatched[0].detail));
  assert.deepEqual(detail, {
    action: 'delete',
    uuids: ['a', 'c'],
    count: 1199,
    query: { ...QUERY, exclude: ['b'] },
  });
});

test('a toggle follows what the server says of the whole listing', async () => {
  const marked = ACTIONS.map((action) => (
    action.id === 'toggle_favorite' ? { ...action, state: { is_favorite: true } } : action
  ));
  for (const [actions, add] of [[ACTIONS, true], [marked, false]]) {
    const { table, dispatched, settle } = makeTable({ answer: { count: 1200, actions } });
    table.toggleSelectAll();
    await settle();

    table.executeBulkAction(table.bulkActions.find((action) => action.id === 'toggle_favorite'));

    assert.equal(dispatched[0].detail.action, 'favorite');
    assert.equal(dispatched[0].detail.add, add);
  }
});

test('a toggle on rows follows the actions of those rows', () => {
  const { table, dispatched } = makeTable();
  const toggle = (starred) => [{ id: 'toggle_favorite', bulk: true, category: 'organize', state: { is_favorite: starred } }];
  table.actionsMap = { a: toggle(true), b: toggle(false) };
  table.selectedUuids = new Set(['a', 'b']);
  table._computeBulkActions();

  table.executeBulkAction(table.bulkActions[0]);

  assert.equal(dispatched[0].detail.add, true);
  assert.equal(dispatched[0].detail.query, undefined);
});

test('the context menu of a selected row acts on the whole listing', async () => {
  const { table, dispatched, settle } = makeTable();
  table.toggleSelectAll();
  await settle();

  table.openContextMenu({ preventDefault() {} }, { uuid: 'a' });

  const { nodeData } = dispatched[0].detail;
  assert.equal(nodeData.selection.count, 1200);
  assert.deepEqual(JSON.parse(JSON.stringify(nodeData.selection.query)), QUERY);
  const favorite = nodeData.actions.find((action) => action.id === 'toggle_favorite');
  assert.equal(favorite._bulkAdd, true);
});

test('the Delete key trashes the whole listing once the server offers it', async () => {
  const { ctx, table, dispatched, pending, settle } = makeTable({
    answer: (waiting) => new Promise((resolve) => waiting.push(resolve)),
  });
  ctx.document.activeElement = null;
  const press = () => table._handleKeyboardShortcut({
    key: 'Delete', target: { closest: () => null }, preventDefault() {},
  });
  table.toggleSelectAll();
  await settle();

  press();
  assert.equal(dispatched.length, 0);

  pending[0]({ count: 1200, actions: ACTIONS });
  await settle();
  press();
  assert.equal(dispatched[0].detail.action, 'delete');
  assert.equal(dispatched[0].detail.count, 1200);
  assert.deepEqual(JSON.parse(JSON.stringify(dispatched[0].detail.query)), QUERY);
});

test('dragging a row of a whole listing drags the listing', async () => {
  const { ctx, table, settle } = makeTable();
  const started = [];
  ctx.fileDragMove = { start: (dt, items, options) => started.push([items.map((item) => item.uuid), options]) };
  ctx.document.getElementById = (id) => (id === 'folder-browser' ? { dataset: { folderListing: '1', folder: 'f' } } : null);
  table.toggleSelectAll();
  await settle();
  const event = { dataTransfer: { setData() {} }, preventDefault() { assert.fail('the drag is refused'); } };

  table.onNodeDragStart(event, 'a', 'a.txt', 'file');

  assert.equal(event.dataTransfer.effectAllowed, 'copyMove');
  const [uuids, options] = started[0];
  assert.deepEqual(Array.from(uuids), ['a', 'b', 'c']);
  assert.equal(options.sourceFolder, 'f');
  assert.equal(options.count, 1200);
  assert.deepEqual(JSON.parse(JSON.stringify(options.query)), QUERY);
});

test('a listing the server does not let move is not dragged', async () => {
  const { ctx, table, settle } = makeTable({ answer: { count: 1200, actions: [ACTIONS[3]] } });
  ctx.fileDragMove = { start: () => assert.fail('nothing to move') };
  let refused = false;
  table.toggleSelectAll();
  await settle();

  table.onNodeDragStart({ dataTransfer: { setData() {} }, preventDefault() { refused = true; } }, 'a', 'a.txt', 'file');

  assert.equal(refused, true);
});

// --- Kept across a re-render -------------------------------------------------

test('a re-render of the same view keeps the listing selected, and its unticked rows', () => {
  const { ctx, table } = makeTable();
  table.toggleSelectAll();
  table.toggleRowSelection('b');
  table._keepState();

  const next = ctx.fileTableWithView();
  next._root = table._root;
  next._scroller = { scrollTop: 0 };
  next._items = { children: ['a', 'b', 'c', 'd'].map((uuid) => makeItem(uuid)) };
  next._itemsByUuid = new Map();
  next.applyColumnVisibility = () => {};
  next._reindex();
  next._readSummary(footer());
  next._applyKeptState(next._takeKeptState());

  assert.equal(next.wholeListing, true);
  assert.deepEqual(selected(next), ['a', 'c', 'd']);
  assert.equal(next.getSelectedCount(), 1199);
});
