'use strict';

// The folder tree, the graph, the journal and the title follow what was just
// created, moved, renamed or trashed.

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { loadScripts } = require('../../../common/tests/js/loader');
const { NOTES_SCRIPTS } = require('./notes_scripts');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const ROOT = '11111111-1111-1111-1111-111111111111';
const JOURNAL = '22222222-2222-2222-2222-222222222222';
const FOLDER = '33333333-3333-3333-3333-333333333333';
const CHILD = '44444444-4444-4444-8444-444444444444';
const NOTE = '55555555-5555-5555-5555-555555555555';
const NEW = '66666666-6666-6666-6666-666666666666';
const PREFS = { defaultFolderUuid: ROOT, journalFolderUuid: JOURNAL, journalCalendar: true };

const settle = () => new Promise((resolve) => { setImmediate(resolve); });
const answer = (body, status = 200) => ({
  ok: status < 400,
  status,
  headers: { get: () => 'false' },
  json: async () => body,
});

// `respond(url, method)` answers the requests a test cares about; the others
// get an empty list.
function makePage({ respond = () => undefined, config = {}, picked = null, tags = () => {} } = {}) {
  const errors = [];
  const graph = [];
  const requests = [];
  const listeners = {};
  const dispatched = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    ...NOTES_SCRIPTS,
  ], {
    fetch: async (url, init) => {
      const method = (init && init.method) || 'GET';
      requests.push([method, url]);
      return (await ctx.respond(url, method)) || answer([]);
    },
    respond,
    sidebarPreference: sidebarPreferenceStub(),
    addEventListener: (type, listener) => { listeners[type] = listener; },
    dispatchEvent: (event) => { dispatched.push(event.type); },
    CustomEvent: class { constructor(type) { this.type = type; } },
    document: {
      getElementById: (id) => (id === 'notes-prefs-data' ? { textContent: JSON.stringify(PREFS) } : null),
      querySelector: () => null,
      activeElement: null,
    },
    tagsMixin: () => ({ allTags: [], loadTags: async () => { await tags(); } }),
    viewerPanelMixin: () => ({
      teardownViewerPanel() {},
      viewerPanelMayLeave: async () => true,
      loadViewerPanel: async () => {},
    }),
    getCSRFToken: () => '',
    userTzDayKey: () => '2026-12-31',
    URL,
    URLSearchParams,
    location: new URL('http://testserver/notes'),
    navHistory: { push: () => {}, replace: () => {}, returnTo: () => false },
    AppAlert: { error: (message) => { errors.push(message); } },
    AppDialog: {
      prompt: async () => 'New',
      confirm: async () => true,
      folderPicker: async () => picked,
    },
  });
  ctx.notesGraph = {
    open: (canvas, options) => { graph.push(['open', options]); },
    destroy: () => { graph.push(['destroy']); },
    setKind: () => {},
  };
  const app = ctx.notesApp(config);
  app.$nextTick = async (fn) => { if (fn) fn(); };
  app.$refs = { graphCanvas: {} };
  app._fetchActionsForSelected = () => {};
  app._fileOperation = async () => true;
  app.sidebarRefreshes = 0;
  app.refreshSidebar = async () => { app.sidebarRefreshes++; };
  return { ctx, app, errors, graph, requests, listeners, dispatched };
}

const isListOf = (url, parent) => url.startsWith('/api/v1/files?') && url.includes(`parent=${parent}`);

// ── Folder tree ──────────────────────────────────────────

test('a subfolder created in a folder never opened shows next to the older ones', async () => {
  const { app } = makePage({
    respond: (url, method) => {
      if (method === 'POST') return answer({ uuid: NEW, name: 'New' });
      return isListOf(url, FOLDER) ? answer([{ uuid: CHILD, name: 'Old' }, { uuid: NEW, name: 'New' }]) : undefined;
    },
  });
  const folder = { uuid: FOLDER, name: 'Work', depth: 0, has_children: true };
  app.sidebarFolders = [folder];

  await app._createSubfolder(folder);

  assert.deepEqual(Array.from(app.visibleFolderRows(app.sidebarFolders), (r) => r.uuid), [FOLDER, CHILD, NEW]);
});

test('a subfolder created in an opened folder is added without reading it again', async () => {
  const { app, requests } = makePage({
    respond: (url, method) => (method === 'POST' ? answer({ uuid: NEW, name: 'New' }) : undefined),
  });
  const folder = { uuid: FOLDER, name: 'Work', depth: 0, children: [{ uuid: CHILD, name: 'Old', depth: 1 }] };
  app.sidebarFolders = [folder];

  await app._createSubfolder(folder);

  assert.deepEqual(Array.from(folder.children, (c) => [c.uuid, c.depth]), [[CHILD, 1], [NEW, 1]]);
  assert.deepEqual(requests.map(([method]) => method), ['POST']);
});

test('subfolders that failed to load are asked for again when the folder is reopened', async () => {
  const { ctx, app, errors } = makePage({ respond: () => answer(null, 503) });
  app.sidebarFolders = [{ uuid: FOLDER, name: 'Work', depth: 0, has_children: true }];

  await app.toggleFolderExpand(FOLDER);
  assert.deepEqual(errors, ['The subfolders could not be loaded.']);
  assert.deepEqual(Array.from(app.expandedFolders), []);

  ctx.respond = () => answer([{ uuid: CHILD, name: 'Old' }]);
  await app.toggleFolderExpand(FOLDER);
  assert.deepEqual(Array.from(app.visibleFolderRows(app.sidebarFolders), (r) => r.uuid), [FOLDER, CHILD]);
});

test('a folder of the address whose subfolders do not load is closed, and said once', async () => {
  const { ctx, app, errors } = makePage({
    respond: (url) => (isListOf(url, FOLDER) || isListOf(url, ROOT) ? answer(null, 503) : undefined),
  });
  app.sidebarFolders = [FOLDER, ROOT, NEW].map((uuid) => ({ uuid, name: uuid, has_children: true }));
  ctx.location = new URL(`http://testserver/notes?expanded=${FOLDER},${CHILD},${ROOT},${NEW}`);

  await app._restoreExpandedFolders();

  assert.deepEqual(Array.from(app.expandedFolders), [NEW]);
  assert.equal(errors.length, 1);
});

test('a group that got its folder resets the choice of the dialog', async () => {
  const { app, listeners, dispatched } = makePage({
    respond: (url, method) => (method === 'POST' ? answer({ uuid: NEW, name: 'Team' }) : undefined),
  });
  await app.init();
  app.sidebarRefreshes = 0;

  listeners['create-group-folder']({ detail: { groupId: 1, groupName: 'Team' } });
  await settle();

  assert.ok(dispatched.includes('group-folders-changed'));
  assert.equal(app.sidebarRefreshes, 1);
});

// ── Folder on screen ─────────────────────────────────────

test('a folder opened by its address is titled from the sidebar', async () => {
  const { app, requests } = makePage();
  app.sidebarGroupFolders = [{ uuid: FOLDER, name: 'Team', children: [{ uuid: CHILD, name: 'Minutes' }] }];

  await app.setView('group_folder', CHILD, null, true);

  assert.equal(app.viewTitle, 'Minutes');
  assert.ok(!requests.some(([, url]) => url === `/api/v1/files/${CHILD}`));
});

test('a folder the sidebar has not loaded is titled from the server, unless it was left', async () => {
  const { app } = makePage({
    respond: (url) => (url === `/api/v1/files/${CHILD}` ? answer({ uuid: CHILD, name: 'Minutes' }) : undefined),
  });

  await app.setView('folder', CHILD, null, true);
  await settle();
  assert.equal(app.viewTitle, 'Minutes');

  const opening = app.setView('folder', CHILD, null, true);
  await app.setView('favorites', null, null, true);
  await opening;
  await settle();
  assert.equal(app.viewTitle, 'Favorites');
});

test('renaming the folder on screen renames its title, and only its own', async () => {
  const { app, listeners } = makePage();
  await app.init();
  await app.setView('folder', FOLDER, 'Work', true);

  listeners['rename-item']({ detail: { uuid: CHILD, name: 'Other' } });
  await settle();
  assert.equal(app.viewTitle, 'Work');

  listeners['rename-item']({ detail: { uuid: FOLDER, name: 'Office' } });
  await settle();
  assert.equal(app.viewTitle, 'Office');
});

async function trash(page, uuid) {
  page.app.ctxMenu = { data: { uuid, name: 'Work' } };
  await page.app.ctxFolderAction({ id: 'delete' });
}

test('trashing a folder leaves the view of the one inside it and closes its note', async () => {
  const page = makePage({
    respond: (url) => ([CHILD, NOTE].some((uuid) => url === `/api/v1/files/${uuid}`) ? answer({}, 404) : undefined),
  });
  const { app } = page;
  await app.setView('folder', CHILD, 'Minutes', true);
  app.selectedNote = { uuid: NOTE, name: 'Plan.md' };
  app.viewerPanelMayLeave = () => assert.fail('a trashed note has nothing to save');

  await trash(page, FOLDER);

  assert.equal(app.activeView, 'all');
  assert.equal(app.selectedNote, null);
});

test('trashing another folder keeps the view, and drops its notes from the list', async () => {
  const page = makePage({
    respond: (url) => {
      if (url === `/api/v1/files/${NOTE}`) return answer({ uuid: NOTE });
      return url.startsWith('/api/v1/files?') ? answer([{ uuid: NOTE, name: 'Kept.md' }]) : undefined;
    },
  });
  const { app } = page;
  app.activeView = 'all';
  app.notes = [{ uuid: NEW, name: 'Trashed.md' }, { uuid: NOTE, name: 'Kept.md' }];
  app.selectedNote = app.notes[1];

  await trash(page, FOLDER);

  assert.equal(app.activeView, 'all');
  assert.equal(app.selectedNote.uuid, NOTE);
  assert.deepEqual(Array.from(app.notes, (n) => n.uuid), [NOTE]);
});

test('a check that gets no answer leaves the folder and the note on screen', async () => {
  const page = makePage({
    respond: (url) => {
      if (url.startsWith('/api/v1/files/')) throw new TypeError('Failed to fetch');
      return undefined;
    },
  });
  const { app } = page;
  await app.setView('folder', FOLDER, 'Work', true);
  app.selectedNote = { uuid: NOTE, name: 'Plan.md' };

  await trash(page, CHILD);

  assert.equal(app.activeView, 'folder');
  assert.equal(app.selectedNote.uuid, NOTE);
});

// ── Graph ────────────────────────────────────────────────

test('a note opened from the graph leaves the graph as it was', () => {
  const { ctx, app, graph } = makePage();
  app.activeView = 'graph';
  app.graphKind = 'favorite';
  ctx.location = {};

  app.openNoteFromGraph(NOTE);

  assert.deepEqual(graph, []);
  assert.equal(app.graphKind, 'favorite');
  assert.equal(ctx.location.href, `/notes?file=${NOTE}`);
});

test('the graph opened again keeps the filters its controls show', async () => {
  const { app, graph } = makePage();
  await app.setView('graph');
  app.graphKind = 'favorite';
  app.graphSearch = 'plan';
  app.graphTags = ['t1'];

  await app.setView('graph');

  const { kind, search, tags } = graph.at(-1)[1];
  assert.deepEqual([kind, search, Array.from(tags)], ['favorite', 'plan', ['t1']]);
});

test('leaving the graph for the journal resets both sides', async () => {
  const { app, graph } = makePage();
  await app.setView('graph');
  app.graphKind = 'favorite';

  await app.openJournal();

  assert.equal(graph.at(-1)[0], 'destroy');
  assert.equal(app.graphKind, 'all');
});

test('J and K select nothing behind the graph', async () => {
  const { app } = makePage();
  app.activeView = 'graph';
  app.notes = [{ uuid: NOTE, name: 'Plan.md' }];

  for (const key of ['j', 'k']) app._handleShortcut({ key, preventDefault() {} });
  await settle();

  assert.equal(app.selectedNote, null);
});

// ── New note ─────────────────────────────────────────────

for (const view of ['graph', 'favorites', 'tag']) {
  test(`a note created from the ${view} view opens in My Notes`, async () => {
    const { app } = makePage({
      respond: (url, method) => {
        if (method === 'POST') return answer({ uuid: NEW, name: 'New.md' });
        return url.includes(`ancestor=${ROOT}`) ? answer([{ uuid: NEW, name: 'New.md' }]) : undefined;
      },
    });
    await app.setView(view, view === 'tag' ? 't1' : null, null, true);

    await app.createNote();

    assert.equal(app.activeView, 'all');
    assert.deepEqual(Array.from(app.notes, (n) => n.uuid), [NEW]);
    assert.equal(app.selectedNote, app.notes[0], 'the row and the open note are one object');
  });
}

test('a note created in a folder stays in it', async () => {
  const { app } = makePage({
    respond: (url, method) => (method === 'POST' ? answer({ uuid: NEW, name: 'New.md' }) : undefined),
  });
  await app.setView('folder', FOLDER, 'Work', true);

  await app.createNote();

  assert.equal(app.activeView, 'folder');
  assert.deepEqual(Array.from(app.notes, (n) => n.uuid), [NEW]);
});

// ── Move ─────────────────────────────────────────────────

function withNote(view, id, picked) {
  const page = makePage({ picked });
  page.app.activeView = view;
  page.app.activeId = id;
  page.app.notes = [{ uuid: NOTE, name: '2026-12-30.md', parent: { uuid: id || ROOT, name: 'Before' } }];
  // Opened by its address: another object than its row.
  page.app.selectedNote = { ...page.app.notes[0] };
  page.app.calEntries = { '2026-12-30': NOTE };
  return page.app;
}

test('a note moved out of the journal leaves its list and closes', async () => {
  const app = withNote('journal', JOURNAL, { uuid: FOLDER, name: 'Work' });

  await app.moveNote(NOTE, '2026-12-30.md');
  await settle();

  assert.equal(app.notes.length, 0);
  assert.equal(app.selectedNote, null);
  assert.deepEqual({ ...app.calEntries }, {});
});

test('a note moved to the folder it is already in stays listed, marked and open', async () => {
  const app = withNote('journal', JOURNAL, { uuid: JOURNAL, name: 'Journal' });

  await app.moveNote(NOTE, '2026-12-30.md');
  await settle();

  assert.equal(app.notes.length, 1);
  assert.equal(app.selectedNote.uuid, NOTE);
  assert.deepEqual({ ...app.calEntries }, { '2026-12-30': NOTE });
});

test('a note that stays open after a move leads to its new folder', async () => {
  for (const [picked, href] of [
    [{ uuid: FOLDER, name: 'Work' }, `/files/${FOLDER}?open=${NOTE}`],
    [{ uuid: null, name: 'My files' }, `/files?open=${NOTE}`],
  ]) {
    const app = withNote('recent', null, picked);

    await app.moveNote(NOTE, 'Plan.md');

    assert.equal(app.openInFilesHref(app.selectedNote), href);
    assert.equal(app.openInFilesHref(app.notes[0]), href);
  }
});

// ── Journal calendar ─────────────────────────────────────

test('the month changes while the page still loads, and is kept once the journal opens', async () => {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const { app } = makePage({ config: { view: 'journal' }, tags: () => held });

  const starting = app.init();
  assert.equal(app.calMonth, '2026-12');
  app.calShiftMonth(1);
  assert.equal(app.calMonth, '2027-01');
  release();
  await starting;

  assert.equal(app.calMonth, '2027-01');
});
