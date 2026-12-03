'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

// A re-render of the listing builds the component again; what the user was
// doing in it is handed from one instance to the next by view (#1821).
function makeContext() {
  return loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    document: { createDocumentFragment: () => ({ appendChild() {} }) },
  });
}

function makeTable(ctx, view, uuids, { viewMode = 'list', scrollTop = 0 } = {}) {
  const table = ctx.fileTableWithView();
  table._root = {
    dataset: { viewMode },
    closest: (selector) => (selector === '#folder-browser' && view !== null
      ? { dataset: { viewUrl: view } }
      : null),
  };
  table._scroller = { scrollTop };
  table._itemsByUuid = new Map(uuids.map((uuid) => [uuid, { dataset: { uuid } }]));
  return table;
}

function select(table, uuids, last) {
  table.selectedUuids = new Set(uuids);
  table.lastSelectedUuid = last;
  table._keepState();
}

test('the next instance of the same view takes the selection back', () => {
  const ctx = makeContext();
  select(makeTable(ctx, '/files', ['a', 'b', 'c']), ['a', 'c'], 'c');

  const after = makeTable(ctx, '/files', ['a', 'b', 'c']);
  after._applyKeptState(after._takeKeptState());

  assert.deepStrictEqual(Array.from(after.selectedUuids), ['a', 'c']);
  assert.equal(after.lastSelectedUuid, 'c');
});

test('an item the new listing no longer holds drops out of the selection', () => {
  const ctx = makeContext();
  select(makeTable(ctx, '/files', ['a', 'b']), ['a', 'b'], 'b');

  const after = makeTable(ctx, '/files', ['a']);
  after._applyKeptState(after._takeKeptState());

  assert.deepStrictEqual(Array.from(after.selectedUuids), ['a']);
  assert.equal(after.lastSelectedUuid, null);
});

test('the scroll comes back in the same view mode only', () => {
  const ctx = makeContext();
  const before = makeTable(ctx, '/files', ['a'], { scrollTop: 0 });
  before._keepState();
  before._scroller.scrollTop = 840;
  before._keepScroll();

  const list = makeTable(ctx, '/files', ['a']);
  list._applyKeptState(list._takeKeptState());
  const mosaic = makeTable(ctx, '/files', ['a'], { viewMode: 'mosaic' });
  mosaic._applyKeptState(mosaic._takeKeptState());

  assert.equal(list._scroller.scrollTop, 840);
  assert.equal(mosaic._scroller.scrollTop, 0);
});

test('another view takes nothing back', () => {
  const ctx = makeContext();
  select(makeTable(ctx, '/files', ['a']), ['a'], 'a');

  assert.equal(makeTable(ctx, '/files?favorites=1', ['a'])._takeKeptState(), null);
});

test('rendering another view in between starts the first one afresh', () => {
  const ctx = makeContext();
  select(makeTable(ctx, '/files', ['a']), ['a'], 'a');
  makeTable(ctx, '/files/folder', ['x'])._keepState();

  assert.equal(makeTable(ctx, '/files', ['a'])._takeKeptState(), null);
});

test('a listing outside the file browser keeps nothing', () => {
  const ctx = makeContext();
  const table = makeTable(ctx, null, ['a']);
  select(table, ['a'], 'a');

  assert.equal(ctx._fileListingKept, undefined);
  assert.equal(table._takeKeptState(), null);
});
