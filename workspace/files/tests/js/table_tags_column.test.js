'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

// The Tags column shows while a node of the listing carries one of the
// user's tags, whether the filters keep that node or not and whether its
// page is loaded or not: the footer says so with every answer
// (listing_footer.html, data-has-tags).

function makeRow(uuid) {
  const cells = ['name', 'tags'].map((col) => ({ dataset: { col }, style: {} }));
  return {
    dataset: { uuid },
    children: cells,
    tagsCell: cells[1],
    appendChild() {},
    toggleAttribute() {},
    hasAttribute: () => false,
    querySelector: () => null,
  };
}

function makeListing(rows) {
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    fileActions: { fetchActions: async () => ({}) },
  });
  const table = ctx.fileTableWithView();
  const header = makeRow(undefined);
  const body = { children: rows };
  table.columns = [{ id: 'name', required: true }, { id: 'tags' }];
  table.columnOrder = ['name', 'tags'];
  table.columnVisibility = {};
  table._items = body;
  table.tbody = body;
  table.table = { querySelectorAll: () => [header, ...body.children] };
  table._itemsByUuid = new Map();
  table.ready = true;
  return { table, header, body };
}

const footer = (hasTags) => ({ dataset: { total: '3', hasTags: hasTags ? '1' : '0' } });

test('a tag anywhere in the listing keeps the Tags column, on rows that carry none', () => {
  const row = makeRow('a');
  const { table, header } = makeListing([row]);

  table._readSummary(footer(true));
  table.applyColumnVisibility();

  assert.equal(header.tagsCell.style.display, '');
  assert.equal(row.tagsCell.style.display, '');
});

test('the first tag brings the column back, the last one takes it away', () => {
  const row = makeRow('a');
  const { table, header } = makeListing([row]);

  // As rendered: init lays the columns out once the footer is read.
  table._readSummary(footer(false));
  table.applyColumnVisibility();
  assert.equal(header.tagsCell.style.display, 'none');
  assert.equal(row.tagsCell.style.display, 'none');

  table._readSummary(footer(true));
  assert.equal(header.tagsCell.style.display, '');
  assert.equal(row.tagsCell.style.display, '');

  table._readSummary(footer(false));
  assert.equal(row.tagsCell.style.display, 'none');
});

test('a row a page appends takes the layout of the table', () => {
  const { table, body } = makeListing([makeRow('a')]);
  table._readSummary(footer(false));
  const appended = makeRow('b');
  body.children.push(appended);

  table._rowsChanged();

  assert.equal(appended.tagsCell.style.display, 'none');
});
