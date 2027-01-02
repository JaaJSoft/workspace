'use strict';

// What the Notes page says when the server refuses an action, or when a
// request gets no answer at all.

const assert = require('node:assert');
const { test } = require('node:test');

const { loadScripts } = require('../../../common/tests/js/loader');
const { NOTES_SCRIPTS } = require('./notes_scripts');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const FOLDER = '11111111-1111-1111-1111-111111111111';
const NOTE = '22222222-2222-2222-2222-222222222222';
const OTHER = '33333333-3333-3333-3333-333333333333';
const TAKEN = 'A file with this name already exists.';

const refused = (body, status = 400) => () => Promise.resolve({ ok: false, status, json: async () => body });
const broken = () => Promise.resolve({ ok: false, status: 500, json: async () => { throw new Error('not JSON'); } });
const offline = () => Promise.reject(new TypeError('Failed to fetch'));
const answered = (body, hasMore = false) => () => Promise.resolve({
  ok: true,
  headers: { get: () => String(hasMore) },
  json: async () => body,
});

function makePage(fetchStub) {
  const errors = [];
  const dialogs = {};
  const listeners = {};
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    ...NOTES_SCRIPTS,
  ], {
    fetch: (url, init) => ctx.respond(url, init),
    respond: fetchStub,
    sidebarPreference: sidebarPreferenceStub(),
    addEventListener: (type, listener) => { listeners[type] = listener; },
    document: { getElementById: (id) => dialogs[id] || null },
    tagsMixin: () => ({ loadTags: async () => {} }),
    viewerPanelMixin: () => ({ teardownViewerPanel() {} }),
    getCSRFToken: () => '',
    URL,
    URLSearchParams,
    location: new URL('http://testserver/notes'),
    navHistory: { push: () => {}, replace: () => {}, returnTo: () => false },
    AppAlert: { error: (message) => { errors.push(message); } },
    AppDialog: { prompt: async () => 'Plan', folderPicker: async () => { ctx.picked = true; return null; } },
  });
  const app = ctx.notesApp({});
  app.$nextTick = () => {};
  app.$refs = {};
  return { ctx, app, errors, listeners, dialogs };
}

const settle = () => new Promise((resolve) => { setImmediate(resolve); });

// ── Folders ──────────────────────────────────────────────

for (const [type, detail] of [
  ['create-folder', { name: 'Work' }],
  ['rename-item', { uuid: FOLDER, name: 'Work' }],
]) {
  test(`the ${type} dialog says why the server refused`, async () => {
    const { ctx, app, errors, listeners } = makePage(answered([]));
    await app.init();

    ctx.respond = refused({ name: [TAKEN] });
    listeners[type]({ detail });
    await settle();

    assert.deepEqual(errors, [TAKEN]);
  });
}

test('a refused subfolder is reported and not added to the tree', async () => {
  const { app, errors } = makePage(refused({ name: [TAKEN] }));
  const folder = { uuid: FOLDER, name: 'Work', children: [] };

  await app._createSubfolder(folder);

  assert.deepEqual(errors, [TAKEN]);
  assert.equal(folder.children.length, 0);
});

// ── List ─────────────────────────────────────────────────

test('a list the server refuses reads as an error, not as an empty list', async () => {
  const { app } = makePage(refused({ detail: 'Nope.' }, 403));

  await app.setView('favorites');

  assert.equal(app.notesError, 'Nope.');
  assert.equal(app.notesListFailed(), true);
  assert.equal(app.loadingNotes, false);
});

test('a list that gets no answer, or an unreadable one, falls back on our own sentence', async () => {
  const unreadable = () => Promise.resolve({ ok: true, json: async () => { throw new Error('cut off'); } });
  for (const respond of [offline, broken, unreadable]) {
    const { app } = makePage(respond);
    await app.setView('recent');
    assert.equal(app.notesError, 'The notes could not be loaded.');
  }
});

test('retrying a failed list clears the error', async () => {
  const { ctx, app } = makePage(offline);
  await app.setView('recent');

  ctx.respond = answered([{ uuid: NOTE, name: 'Plan.md' }]);
  app.refreshNotes();
  await settle();

  assert.equal(app.notesError, '');
  assert.equal(app.notes.length, 1);
});

test('a failed next page keeps the rows and is not a failed list', async () => {
  const { ctx, app } = makePage(answered([{ uuid: NOTE, name: 'Plan.md' }], true));
  await app.setView('recent');

  ctx.respond = offline;
  await app.loadMoreNotes();

  assert.equal(app.notes.length, 1);
  assert.equal(app.notesError, 'The notes could not be loaded.');
  assert.equal(app.notesListFailed(), false);
  assert.equal(app.hasMoreNotes, true, 'the button that asks again stays');
});

test('the failure of a list already left is not shown on the next one', async () => {
  const { ctx, app } = makePage(answered([]));
  let fail;
  ctx.respond = () => new Promise((resolve, reject) => { fail = reject; });
  const left = app.setView('recent');

  ctx.respond = answered([]);
  await app.setView('favorites');
  fail(new TypeError('Failed to fetch'));
  await left;

  assert.equal(app.notesError, '');
});

test('a resync that goes through clears the error of the list', async () => {
  const { ctx, app } = makePage(offline);
  await app.setView('recent');
  app.refreshSidebar = () => {};

  ctx.respond = answered([{ uuid: NOTE, name: 'Plan.md' }]);
  await app.resync();

  assert.equal(app.notesError, '');
  assert.equal(app.notes.length, 1);
});

// ── Notes ────────────────────────────────────────────────

test('a refused new note is reported and not listed', async () => {
  const { app, errors } = makePage(refused({ name: [TAKEN] }));

  await app.createNote();

  assert.deepEqual(errors, [TAKEN]);
  assert.equal(app.notes.length, 0);
});

test('a new note that gets no answer is reported', async () => {
  const { app, errors } = makePage(offline);

  await app.createNote();

  assert.deepEqual(errors, ['Failed to create the note']);
});

function withOpenNote(respond, actions) {
  const page = makePage(respond);
  page.app.selectedNote = { uuid: NOTE, name: 'Draft.md', is_favorite: false };
  page.app.selectedNoteActionIds = actions;
  return page;
}

test('a refused title is reported and the old one comes back', async () => {
  const { app, errors } = withOpenNote(refused({ name: [TAKEN] }), ['rename']);
  const input = { value: 'Plan' };
  app.$refs = { noteTitle: input };

  await app.renameNote('Plan');

  assert.deepEqual(errors, [TAKEN]);
  assert.equal(app.selectedNote.name, 'Draft.md');
  assert.equal(input.value, 'Draft');
});

test('a refused title leaves the note opened meanwhile alone', async () => {
  const { app } = withOpenNote(refused({ name: [TAKEN] }), ['rename']);
  const input = { value: 'Plan' };
  app.$refs = { noteTitle: input };

  const renaming = app.renameNote('Plan');
  app.selectedNote = { uuid: OTHER, name: 'Plan.md' };
  await renaming;

  assert.equal(input.value, 'Plan');
});

test('an accepted title names the note it was typed for', async () => {
  const { app, errors } = withOpenNote(answered({}), ['rename']);
  const note = app.selectedNote;

  const renaming = app.renameNote('Plan');
  app.selectedNote = { uuid: OTHER, name: 'Other.md' };
  await renaming;

  assert.equal(note.name, 'Plan.md');
  assert.equal(app.selectedNote.name, 'Other.md');
  assert.deepEqual(errors, []);
});

test('a refused favorite is reported and the star stays as it was', async () => {
  const { app, errors } = withOpenNote(refused({ detail: 'This note is in the trash.' }), ['toggle_favorite']);

  await app.toggleFavorite(app.selectedNote);

  assert.deepEqual(errors, ['This note is in the trash.']);
  assert.equal(app.selectedNote.is_favorite, false);
  assert.equal(app.togglingFavorite, false);
});

test('a favorite refused without a reason falls back on our own sentence', async () => {
  const { app, errors } = withOpenNote(offline, ['toggle_favorite']);

  await app.toggleFavorite(app.selectedNote);

  assert.deepEqual(errors, ['Failed to update favorites']);
});

// ── Move ─────────────────────────────────────────────────

test('the move button picks no folder for a note the registry does not offer to cut', async () => {
  const { ctx, app } = withOpenNote(answered([]), ['toggle_favorite']);

  await app.moveSelectedNote();
  assert.equal(ctx.picked, undefined);

  app.selectedNoteActionIds = ['cut'];
  await app.moveSelectedNote();
  assert.equal(ctx.picked, true);
});

test('the menu of a note offers the move only with the cut action, and never cut itself', async () => {
  const offering = (ids) => answered({
    actions: Object.fromEntries(ids.map((id) => [id, { id }])),
    files: { [NOTE]: ids },
  });
  const { ctx, app } = makePage(offering(['toggle_favorite']));
  const event = { preventDefault: () => {}, clientX: 0, clientY: 0 };

  app.openCtxMenu(event, 'note', { uuid: NOTE, name: 'Plan.md' });
  assert.equal(app.ctxMenu.canMove, false, 'not before the answer');
  await settle();
  assert.equal(app.ctxMenu.canMove, false);
  await app.ctxNoteAction({ id: 'move' });
  assert.equal(ctx.picked, undefined);

  ctx.respond = offering(['toggle_favorite', 'cut']);
  app.openCtxMenu(event, 'note', { uuid: NOTE, name: 'Plan.md' });
  await settle();
  assert.equal(app.ctxMenu.canMove, true);
  assert.deepEqual(Array.from(app.ctxMenu.actions, (a) => a.id), ['toggle_favorite']);
  await app.ctxNoteAction({ id: 'move' });
  assert.equal(ctx.picked, true);
});

test('the late answer of a menu already left does not reach the one on screen', async () => {
  const { ctx, app } = makePage(answered([]));
  const event = { preventDefault: () => {}, clientX: 0, clientY: 0 };
  for (const type of ['note', 'folder']) {
    const offering = (uuid, ids) => answered({
      actions: Object.fromEntries(ids.map((id) => [id, { id }])),
      files: { [uuid]: ids },
    })();
    let answerFirst;
    ctx.respond = () => new Promise((resolve) => { answerFirst = resolve; });
    app.openCtxMenu(event, type, { uuid: NOTE, name: 'Plan.md' });
    ctx.respond = () => offering(OTHER, ['rename']);
    app.openCtxMenu(event, type, { uuid: OTHER, name: 'Shared.md' });
    await settle();

    answerFirst(await offering(NOTE, ['rename', 'delete', 'cut']));
    await settle();

    assert.deepEqual(Array.from(app.ctxMenu.actions, (a) => a.id), ['rename'], type);
    assert.equal(app.ctxMenu.canMove, false, type);
  }
});

test('a title or a subfolder saved leaves the dialog opened meanwhile alone', async () => {
  const { app, dialogs, listeners } = withOpenNote(answered({ uuid: OTHER, name: 'Plan' }), ['rename']);
  const closed = [];
  for (const id of ['rename-dialog', 'create-folder-dialog']) dialogs[id] = { close: () => closed.push(id) };

  await app.renameNote('Plan');
  await app._createSubfolder({ uuid: FOLDER, name: 'Work' });
  assert.deepEqual(closed, []);

  await app.init();
  app.refreshSidebar = () => {};
  listeners['rename-item']({ detail: { uuid: OTHER, name: 'Plan' } });
  listeners['create-folder']({ detail: { name: 'Plan' } });
  await settle();
  assert.deepEqual(closed.sort(), ['create-folder-dialog', 'rename-dialog']);
});
