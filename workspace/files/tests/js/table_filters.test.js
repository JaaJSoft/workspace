'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

function makeTable() {
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    document: { createDocumentFragment: () => ({ appendChild() {} }) },
  });
  return ctx.fileTableWithView();
}

function makeCard(dataset) {
  return { dataset, style: {} };
}

// A parent that holds its children in order and counts how often they were
// attached again.
function makeGrid() {
  return {
    children: [],
    appends: 0,
    get order() { return this.children.map((node) => node.dataset.name); },
    append(...nodes) { this.appends += 1; this.children = nodes; },
  };
}

test('no tag filter keeps every row', () => {
  const table = makeTable();
  assert.equal(table.matchesTagFilter(''), true);
  assert.equal(table.matchesTagFilter('tag-a tag-b'), true);
});

test('tag filter matches any of the selected tags', () => {
  const table = makeTable();
  table.tagFilter = ['tag-a', 'tag-c'];

  assert.equal(table.matchesTagFilter('tag-a '), true);
  assert.equal(table.matchesTagFilter('tag-b tag-c '), true);
  assert.equal(table.matchesTagFilter('tag-b '), false);
  assert.equal(table.matchesTagFilter(''), false);
  assert.equal(table.matchesTagFilter(undefined), false);
});

test('toggleTagFilter adds then removes', () => {
  const table = makeTable();

  table.toggleTagFilter('tag-a');
  assert.deepStrictEqual(Array.from(table.tagFilter), ['tag-a']);
  assert.equal(table.hasTagFilter('tag-a'), true);

  table.toggleTagFilter('tag-b');
  assert.deepStrictEqual(Array.from(table.tagFilter), ['tag-a', 'tag-b']);

  table.toggleTagFilter('tag-a');
  assert.deepStrictEqual(Array.from(table.tagFilter), ['tag-b']);
});

test('rows and mosaic cards agree on every filter', () => {
  const table = makeTable();
  const tagged = makeCard({ name: 'report.txt', nodeType: 'file', tags: 'tag-a ' });
  const untagged = makeCard({ name: 'notes.txt', nodeType: 'file', tags: ' ' });
  table.tagFilter = ['tag-a'];

  assert.equal(table.shouldShowCard(tagged), table.matchesFilter(tagged, ''));
  assert.equal(table.shouldShowCard(tagged), true);
  assert.equal(table.shouldShowCard(untagged), table.matchesFilter(untagged, ''));
  assert.equal(table.shouldShowCard(untagged), false);
});

test('applyCards hides the cards that do not match', () => {
  /* Regression: mosaic cards were filtered by an `x-show` binding that only
     ever ran at mount, so search/type/tag filters silently applied to the
     list view alone. Visibility is now driven from applyCards(). */
  const table = makeTable();
  const cards = [
    makeCard({ name: 'report.txt', nodeType: 'file', tags: 'tag-a ' }),
    makeCard({ name: 'notes.txt', nodeType: 'file', tags: 'tag-b ' }),
    makeCard({ name: 'Archive', nodeType: 'folder', tags: ' ' }),
  ];
  table.originalRows = cards;

  table.tagFilter = ['tag-b'];
  table.applyCards();
  assert.deepStrictEqual(
    cards.map((c) => c.style.display),
    ['none', '', 'none']
  );

  table.tagFilter = [];
  table.typeFilter = 'folders';
  table.applyCards();
  assert.deepStrictEqual(
    cards.map((c) => c.style.display),
    ['none', 'none', '']
  );
});

test('applyCards orders the mosaic grid by the picked sort', () => {
  /* Regression: the sort only reordered the list view's <tbody>, so the
     mosaic stayed in server order whatever the sort menu said. */
  const table = makeTable();
  const grid = makeGrid();
  const card = (name, size) => ({ ...makeCard({ name, nodeType: 'file', size: String(size) }), parentElement: grid });
  table.originalRows = [card('b.txt', 30), card('c.txt', 10), card('a.txt', 20)];
  grid.children = table.originalRows.slice();

  table.sortField = 'name';
  table.sortDir = 'asc';
  table.applyCards();
  assert.deepStrictEqual(grid.order, ['a.txt', 'b.txt', 'c.txt']);

  table.sortField = 'size';
  table.sortDir = 'desc';
  table.applyCards();
  assert.deepStrictEqual(grid.order, ['b.txt', 'a.txt', 'c.txt']);

  table.sortField = 'default';
  table.applyCards();
  assert.deepStrictEqual(grid.order, ['b.txt', 'c.txt', 'a.txt']);
});

test('applyCards attaches no card again while their order stands', () => {
  // Attaching 5,000 cards again costs the browser their style and layout: a
  // filter only hides cards, it moves none.
  const table = makeTable();
  const grid = makeGrid();
  const card = (name) => ({ ...makeCard({ name, nodeType: 'file' }), parentElement: grid });
  table.originalRows = [card('b.txt'), card('c.txt'), card('a.txt')];
  grid.children = table.originalRows.slice();

  table.applyCards();
  table.searchQuery = 'a';
  table.applyCards();

  assert.equal(grid.appends, 0);
  assert.deepStrictEqual(table.originalRows.map((c) => c.style.display), ['none', 'none', '']);

  table.sortField = 'name';
  table.applyCards();
  assert.equal(grid.appends, 1);
  assert.deepStrictEqual(grid.order, ['a.txt', 'b.txt', 'c.txt']);
});

// A <tbody> that holds its rows in order and counts how often it was rebuilt.
function makeBody(rows) {
  return {
    children: rows.slice(),
    rebuilds: 0,
    replaceChildren() { this.rebuilds += 1; this.children = []; },
    appendChild(fragment) { this.children = fragment.rows; },
    querySelector: () => null,
  };
}

function makeListTable(rows) {
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    localStorage: { setItem() {} },
    document: {
      createDocumentFragment: () => ({ rows: [], appendChild(row) { this.rows.push(row); } }),
      createElement: () => ({ dataset: {}, appendChild() {}, setAttribute() {}, querySelector() { return this; } }),
    },
  });
  const table = ctx.fileTableWithView();
  table.originalRows = rows;
  table.tbody = makeBody(rows);
  table.ready = true;
  table._initializing = true;
  return table;
}

test('applyRows rebuilds the table only when its rows change or move', () => {
  const row = (name) => makeCard({ name, nodeType: 'file' });
  const rows = [row('b.txt'), row('c.txt'), row('a.txt')];
  const table = makeListTable(rows);

  // As rendered by the server: default sort, no filter.
  table.applyRows();
  assert.equal(table.tbody.rebuilds, 0);

  table.searchQuery = 'a';
  table.applyRows();
  assert.equal(table.tbody.rebuilds, 1);
  assert.deepStrictEqual(table.tbody.children.map((r) => r.dataset.name), ['a.txt']);

  // The same filter again holds the same rows: nothing to rebuild.
  table.applyRows();
  assert.equal(table.tbody.rebuilds, 1);

  table.searchQuery = '';
  table.sortField = 'name';
  table.applyRows();
  assert.equal(table.tbody.rebuilds, 2);
  assert.deepStrictEqual(
    table.tbody.children.map((r) => r.dataset.name),
    ['a.txt', 'b.txt', 'c.txt'],
  );
});

test('reorderRowCells moves no cell of a row already in the column order', () => {
  const table = makeTable();
  const cell = (col) => ({ dataset: { col } });
  const cells = ['select', 'icon', 'name', 'size'].map(cell);
  const row = {
    children: cells.slice(),
    moves: 0,
    appendChild(moved) {
      this.moves += 1;
      this.children = [...this.children.filter((c) => c !== moved), moved];
    },
  };
  table.columnOrder = ['select', 'icon', 'name', 'size'];

  table.reorderRowCells(row);
  assert.equal(row.moves, 0);

  table.columnOrder = ['select', 'icon', 'size', 'name'];
  table.reorderRowCells(row);
  assert.deepStrictEqual(row.children.map((c) => c.dataset.col), ['select', 'icon', 'size', 'name']);
});

test('the filter badge counts the type and each tag, not the name query', () => {
  const table = makeTable();
  assert.equal(table.activeFilterCount(), 0);
  assert.equal(table.hasActiveFilters(), false);

  table.searchQuery = 'report';
  assert.equal(table.activeFilterCount(), 0);
  assert.equal(table.hasActiveFilters(), true);

  table.typeFilter = 'folders';
  table.tagFilter = ['tag-a', 'tag-b'];
  assert.equal(table.activeFilterCount(), 3);
  assert.equal(table.typeFilterLabel(), 'Folders');
  assert.equal(table.typeFilterIcon(), 'folder');
});

test('clearFilters drops the query, the type and the tags but keeps the sort', () => {
  const table = makeTable();
  table.searchQuery = 'report';
  table.typeFilter = 'favorites';
  table.tagFilter = ['tag-a'];
  table.sortField = 'size';
  table.sortDir = 'desc';

  table.clearFilters();

  assert.equal(table.searchQuery, '');
  assert.equal(table.typeFilter, 'all');
  assert.deepStrictEqual(Array.from(table.tagFilter), []);
  assert.equal(table.hasActiveFilters(), false);
  assert.equal(table.sortField, 'size');
  assert.equal(table.sortDir, 'desc');
});

test('picking the sort field in use flips the direction', () => {
  const table = makeTable();
  table.sortField = 'default';
  table.sortDir = 'asc';
  assert.equal(table.sortButtonLabel(), 'Sort');

  table.pickSort('name');
  assert.equal(table.sortField, 'name');
  assert.equal(table.sortDir, 'asc');
  assert.equal(table.sortButtonLabel(), 'Name');

  table.pickSort('name');
  assert.equal(table.sortDir, 'desc');

  table.pickSort('size');
  assert.equal(table.sortField, 'size');
  assert.equal(table.sortDir, 'desc');

  table.pickSort('default');
  table.pickSort('default');
  assert.equal(table.sortField, 'default');
  assert.equal(table.sortDir, 'desc');
});

test('the trash offers no favorite sort', () => {
  const table = makeTable();
  const ids = (withFavorite) => Array.from(table.sortOptions(withFavorite), (option) => option.id);
  assert.ok(ids(true).includes('favorite'));
  assert.ok(!ids(false).includes('favorite'));
  assert.deepStrictEqual(ids(false), ['default', 'name', 'size', 'created', 'modified', 'type']);
});

function makeTableWithPrefs(prefs, saved) {
  const stored = JSON.stringify(saved);
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: prefs,
    _tableControlsCache: saved,
    localStorage: { getItem: () => stored, setItem() {} },
    document: { createDocumentFragment: () => ({ appendChild() {} }) },
  });
  return ctx.fileTableWithView();
}

test('a listing opens on the Default sort, whatever the table saved', () => {
  const table = makeTableWithPrefs(
    { defaultSort: 'name', defaultSortDir: 'desc' },
    { sortField: 'size', sortDir: 'asc', columnOrder: ['name', 'size'] },
  );
  table.loadState();
  assert.equal(table.sortField, 'name');
  assert.equal(table.sortDir, 'desc');
  assert.equal('sortField' in table._getStatePayload(), false);
});

test('a new Default sort applies to the listing on screen', () => {
  const table = makeTableWithPrefs({}, null);
  table.pickSort('size');
  table._followPreferences({ defaultSort: 'modified', defaultSortDir: 'desc' });
  assert.equal(table.sortField, 'modified');
  assert.equal(table.sortDir, 'desc');
});

test('another preference change keeps the sort picked from the listing', () => {
  const table = makeTableWithPrefs({ defaultSort: 'name' }, null);
  table.pickSort('size');
  table._followPreferences({ defaultSort: 'name', showHiddenFiles: true });
  assert.equal(table.sortField, 'size');
  assert.equal(table.showHiddenFiles, true);
});
