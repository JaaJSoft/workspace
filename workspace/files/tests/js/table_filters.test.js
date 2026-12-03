'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

// The toolbar's controls are the listing's address: the server filters and
// sorts, the table writes them into the query string and has the body
// rendered again.

function makeTable({ href = 'http://x/files', prefs = {}, state = null } = {}) {
  const replaced = [];
  const location = { href };
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: prefs,
    document: {
      createDocumentFragment: () => ({ appendChild() {} }),
      getElementById: (id) => (id === 'listing-state-data' && state
        ? { textContent: JSON.stringify(state) }
        : null),
    },
    location,
    URL,
    queueMicrotask,
    navHistory: {
      state: () => ({ kept: true }),
      replace: (url, entry) => {
        replaced.push([String(url), { ...entry }]);
        location.href = new URL(url, location.href).href;
      },
    },
  });
  const table = ctx.fileTableWithView();
  const requests = [];
  table.$ajax = (url, options) => {
    requests.push([url, JSON.parse(JSON.stringify(options))]);
    return Promise.resolve();
  };
  table._initializing = false;
  return { table, replaced, requests };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

test('toggleTagFilter adds then removes', () => {
  const { table } = makeTable();

  table.toggleTagFilter('tag-a');
  assert.deepStrictEqual(Array.from(table.tagFilter), ['tag-a']);
  assert.equal(table.hasTagFilter('tag-a'), true);

  table.toggleTagFilter('tag-b');
  assert.deepStrictEqual(Array.from(table.tagFilter), ['tag-a', 'tag-b']);

  table.toggleTagFilter('tag-a');
  assert.deepStrictEqual(Array.from(table.tagFilter), ['tag-b']);
});

test('reorderRowCells moves no cell of a row already in the column order', () => {
  const { table } = makeTable();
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
  const { table } = makeTable();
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
  const { table } = makeTable();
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
  const { table } = makeTable();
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
  const { table } = makeTable();
  const ids = (withFavorite) => Array.from(table.sortOptions(withFavorite), (option) => option.id);
  assert.ok(ids(true).includes('favorite'));
  assert.ok(!ids(false).includes('favorite'));
  assert.deepStrictEqual(ids(false), ['default', 'name', 'size', 'created', 'modified', 'type']);
});

test('the toolbar starts from the controls the server read off the address', () => {
  const { table } = makeTable({
    state: { q: 'rep', type: 'folders', tags: ['t1'], sort: 'size', dir: 'desc', explicit_sort: true },
  });

  table._readQuery();

  assert.equal(table.searchQuery, 'rep');
  assert.equal(table.typeFilter, 'folders');
  assert.deepStrictEqual(Array.from(table.tagFilter), ['t1']);
  assert.equal(table.sortField, 'size');
  assert.equal(table.sortDir, 'desc');
});

test('the address carries every control, and the view and the open file it had', () => {
  const { table } = makeTable({ href: 'http://x/files?tag=T&q=old&ordering=name&open=U' });
  table.searchQuery = '  rep ';
  table.typeFilter = 'folders';
  table.tagFilter = ['t1', 't2'];
  table.sortField = 'size';
  table.sortDir = 'desc';

  assert.equal(
    table._addressUrl().search,
    '?tag=T&open=U&q=rep&node_type=folder&with_tag=t1&with_tag=t2&ordering=-size',
  );

  table.typeFilter = 'favorites';
  assert.ok(table._addressUrl().searchParams.get('favorite') === 'true');
});

test('the address names the sort only where it is not the Default sort', () => {
  const { table } = makeTable({ prefs: { defaultSort: 'size', defaultSortDir: 'desc' } });
  table.sortField = 'size';
  table.sortDir = 'desc';
  assert.equal(table._addressUrl().searchParams.get('ordering'), null);

  table.sortField = 'default';
  assert.equal(table._addressUrl().searchParams.get('ordering'), 'default');
});

test('controls changed together rewrite the address and render the body once', async () => {
  const { table, replaced, requests } = makeTable({ href: 'http://x/files?favorites=1&q=rep&node_type=file' });
  table.searchQuery = 'rep';
  table.typeFilter = 'files';
  table.tagFilter = ['t1'];

  // What the watchers on the three controls do when Clear filters runs.
  table.clearFilters();
  table._queryChanged();
  table._queryChanged();
  table._queryChanged();
  await settle();

  assert.deepStrictEqual(replaced, [['/files?favorites=1', { kept: true }]]);
  assert.deepStrictEqual(requests, [
    ['/files?favorites=1', { targets: ['listing-body', 'listing-footer'], focus: false }],
  ]);
});

test('a control set back to what the address says asks nothing', async () => {
  const { table, replaced, requests } = makeTable({ href: 'http://x/files?q=rep' });
  table.searchQuery = 'rep';

  table._queryChanged();
  await settle();

  assert.deepStrictEqual(replaced, []);
  assert.deepStrictEqual(requests, []);
});

test('the controls the server set on a render ask nothing', async () => {
  const { table, requests } = makeTable();
  table._initializing = true;
  table.searchQuery = 'rep';

  table._queryChanged();
  await settle();

  assert.deepStrictEqual(requests, []);
});
