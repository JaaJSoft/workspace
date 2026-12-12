// The storage analysis dialog: ticking files, acting on them in one batch,
// and the one-click cleanups the server resolves (storage.js).
const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const FOLDER = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';
const A = '0190a1b2-c3d4-7e5f-8a9b-00000000000a';
const B = '0190a1b2-c3d4-7e5f-8a9b-00000000000b';

function analysis({
  confirm = true, actions = ['delete', 'cut'], report = null, folder = '', cleanup = null, batchActions = null,
} = {}) {
  const calls = { runInBatches: [], run: [], confirms: [], announced: [], batchAsked: [] };
  const swapped = { dataset: { url: `/files/storage/${FOLDER}`, folder } };
  const elements = {
    'storage-analysis': swapped,
    'storage-cleanup-data': cleanup && { textContent: JSON.stringify(cleanup) },
  };
  const ctx = loadScripts(
    ['workspace/common/static/ui/js/uuid.js', 'workspace/files/ui/static/files/ui/js/storage.js'],
    {
      URL,
      // The batch-actions fetch waits for the ticking to settle; run it now.
      setTimeout: (fn) => { fn(); return 1; },
      clearTimeout: () => {},
      location: { href: 'https://ws.test/files', origin: 'https://ws.test' },
      document: {
        getElementById: (id) => elements[id] || null,
        querySelectorAll: () => [],
        activeElement: null,
      },
      formatFileSize: (bytes) => `${bytes} B`,
      AppDialog: {
        confirm: async (options) => { calls.confirms.push(options); return confirm; },
        folderPicker: async () => ({ uuid: FOLDER, name: 'Archive' }),
      },
      AppAlert: { error: (message) => { throw new Error(message); } },
      fileActions: {
        fetchBatchActions: async (selection) => {
          calls.batchAsked.push(selection.uuids);
          if (batchActions) return batchActions();
          return { count: selection.uuids.length, actions: actions.map((id) => ({ id })) };
        },
        confirmOptimize: async () => confirm,
        optimizeSummary: () => '',
      },
      fileOperations: {
        runInBatches: async (kind, items, options) => {
          calls.runInBatches.push({ kind, items, options });
          return report || { status: 'completed', counts: { done: items.length }, errors: [], done: items };
        },
        run: async (kind, items, options) => {
          calls.run.push({ kind, items, options });
          return { status: 'completed', counts: { done: 1 }, errors: [] };
        },
        // What the toast reads: the caller's summary of the report.
        announce: (done, { summary } = {}) => calls.announced.push(summary ? summary(done) : null),
      },
      folderNav: { refreshListing: () => {} },
      dispatchEvent: () => {},
      CustomEvent: class {},
    },
  );
  const component = ctx.storageAnalysis();
  component.$ajax = () => {};
  return { component, calls };
}

// Lets the batch-actions answer land.
const settle = () => new Promise((resolve) => setImmediate(resolve));

test('ticking files adds up their sizes, ticking one again drops it', async () => {
  const { component } = analysis();
  component.toggle(A, 300);
  component.toggle(B, 700);
  assert.equal(component.selectedCount(), 2);
  assert.equal(component.selectedSize(), 1000);
  assert.equal(component.selectionLabel(), '2 files selected (1000 B)');

  component.toggle(A, 300);
  assert.deepEqual(Array.from(component.selectedUuids()), [B]);
});

test('an action is offered once the server says every ticked file takes it', async () => {
  const { component, calls } = analysis({ actions: ['delete'] });
  component.toggle(A, 300);
  assert.equal(component.offers('delete'), false, 'disabled while the answer is pending');

  await settle();
  assert.deepEqual(calls.batchAsked.map((uuids) => Array.from(uuids)), [[A]]);
  assert.equal(component.offers('delete'), true);
  assert.equal(component.offers('cut'), false);
});

test('an unreadable answer offers nothing and stops the bar waiting', async () => {
  const { component } = analysis({ batchActions: () => { throw new SyntaxError('Unexpected end of JSON input'); } });
  component.toggle(A, 300);

  await settle();

  assert.equal(component.bulkActionsLoading, false);
  assert.equal(component.offers('delete'), false);
});

test('a move counts the files kept under a new name as moved', async () => {
  const report = { status: 'completed', counts: { done: 1, renamed: 1 }, errors: [], done: [] };
  const { component, calls } = analysis({ report });
  component.toggle(A, 300);
  component.toggle(B, 700);
  await settle();

  await component.moveSelection();

  assert.deepEqual(JSON.parse(JSON.stringify(calls.runInBatches[0])), {
    kind: 'move',
    items: [{ uuid: A, on_conflict: 'rename' }, { uuid: B, on_conflict: 'rename' }],
    options: { target: FOLDER },
  });
  assert.equal(calls.announced[0], 'Moved 2 items');
});

test('trashing the selection hides what went and keeps what failed ticked', async () => {
  const report = { status: 'completed', counts: { done: 1, failed: 1 }, errors: [{ uuid: B }], done: [A] };
  const { component, calls } = analysis({ report });
  component.toggle(A, 300);
  component.toggle(B, 700);
  await settle();

  await component.trashSelection();

  assert.equal(calls.confirms[0].title, 'Move 2 files to the trash?');
  assert.equal(calls.runInBatches[0].kind, 'trash');
  assert.deepEqual(Array.from(calls.runInBatches[0].items), [A, B]);
  assert.equal(component.isGone(A), true);
  assert.equal(component.isGone(B), false);
  assert.deepEqual(Array.from(component.selectedUuids()), [B]);
});

test('nothing runs when the trash is not confirmed', async () => {
  const { component, calls } = analysis({ confirm: false });
  component.toggle(A, 300);
  await settle();

  await component.trashSelection();

  assert.equal(calls.runInBatches.length, 0);
  assert.equal(component.isSelected(A), true);
});

test('a group keeps its oldest copy until another one is picked', () => {
  const { component } = analysis();
  assert.equal(component.isKept('h1', A, true), true);
  assert.equal(component.isKept('h1', B, false), false);

  component.keepCopy('h1', B);

  assert.equal(component.isKept('h1', A, true), false);
  assert.equal(component.isKept('h1', B, false), true);
});

test('trashing the extra copies names the cleanup, the folder and the picked copies', async () => {
  const cleanup = { extra_copies: { groups: 2, count: 3, size: 900 }, optimizable: { count: 0, size: 0, saving: 0 } };
  const { component, calls } = analysis({ folder: FOLDER, cleanup });
  component.keepCopy('h1', B);

  await component.trashExtraCopies();

  assert.match(calls.confirms[0].message, /^3 copies \(900 B\) go to the trash/);
  assert.equal(calls.run[0].kind, 'trash');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.run[0].options.storage)), {
    type: 'extra_copies', keep: [B], folder: FOLDER,
  });
});

test('one group is trashed by its content, keeping the copy picked in it', async () => {
  const { component, calls } = analysis();
  component.keepCopy('h2', A);

  await component.trashGroupCopies('h2', 3, 400);

  assert.match(calls.confirms[0].message, /^2 copies \(400 B\)/);
  // The personal root: no folder named.
  assert.deepEqual(JSON.parse(JSON.stringify(calls.run[0].options.storage)), {
    type: 'extra_copies', content_hash: 'h2', keep: [A],
  });
});

test('optimizing everything asks the server for every optimizable file', async () => {
  const cleanup = { extra_copies: { groups: 0, count: 0, size: 0 }, optimizable: { count: 4, size: 600, saving: 100 } };
  const { component, calls } = analysis({ cleanup });

  await component.optimizeAll();

  assert.equal(calls.run[0].kind, 'optimize');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.run[0].options.storage)), { type: 'optimizable' });
});
