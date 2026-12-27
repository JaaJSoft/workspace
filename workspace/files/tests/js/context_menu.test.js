const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

const ctx = loadScript('workspace/files/ui/static/files/ui/js/context_menu.js');

test('what only the viewer does is left to the viewer, out of the file menu', () => {
  const menu = ctx.contextMenu();
  menu.nodeData = {
    actions: [
      { id: 'view', category: 'open' },
      { id: 'copy', category: 'edit' },
      { id: 'edit_image', category: 'edit' },
      { id: 'ai_edit_image', category: 'edit' },
      { id: 'delete', category: 'danger' },
    ],
  };

  assert.deepStrictEqual(Array.from(menu.menuActions(), (a) => a.id), ['view', 'copy', 'delete']);
});

test('a menu with no node lists nothing', () => {
  assert.equal(ctx.contextMenu().menuActions().length, 0);
});

function menuContext() {
  const dispatched = [];
  const context = loadScript('workspace/files/ui/static/files/ui/js/context_menu.js', {
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    dispatchEvent: (event) => dispatched.push(event),
  });
  return { menu: context.contextMenu(), dispatched };
}

test('an action on a selection is sent with that selection', () => {
  const { menu, dispatched } = menuContext();
  menu.nodeData = { uuid: 'a', selection: { uuids: ['a', 'b'], count: 2 } };

  assert.equal(menu.isBulkSelection, true);
  menu.executeAction({ id: 'delete' });

  assert.equal(dispatched[0].type, 'bulk-action');
  assert.deepStrictEqual({ ...dispatched[0].detail }, { action: 'delete', uuids: ['a', 'b'], count: 2 });
});

test('a whole listing is sent by its query, however few of its rows are here', () => {
  const { menu, dispatched } = menuContext();
  const query = { folder: 'f' };
  menu.nodeData = { uuid: 'a', selection: { uuids: ['a'], count: 1200, query } };

  assert.equal(menu.isBulkSelection, true);
  menu.executeAction({ id: 'toggle_favorite', _bulkAdd: true });

  assert.deepStrictEqual({ ...dispatched[0].detail }, {
    action: 'favorite', uuids: ['a'], count: 1200, query, add: true,
  });
});

test('a single row is no bulk selection', () => {
  const { menu } = menuContext();
  menu.nodeData = { uuid: 'a' };
  assert.equal(menu.isBulkSelection, false);
});
