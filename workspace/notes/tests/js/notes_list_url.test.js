'use strict';

// What each view of the notes list asks GET /api/v1/files for, and how the
// folder tree and a new note reach the same API.

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { loadScripts } = require('../../../common/tests/js/loader');
const { NOTES_SCRIPTS } = require('./notes_scripts');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const NOTES_ROOT = '11111111-1111-1111-1111-111111111111';
const JOURNAL = '22222222-2222-2222-2222-222222222222';
const FOLDER = '33333333-3333-3333-3333-333333333333';
const TAG = '44444444-4444-4444-4444-444444444444';
const OTHER_TAG = '55555555-5555-5555-5555-555555555555';

function makeApp({ fetch = () => Promise.resolve({ ok: false }), root = NOTES_ROOT, journal = JOURNAL } = {}) {
  const ctx = loadScripts(
    ['workspace/files/ui/static/files/ui/js/file_actions.js', ...NOTES_SCRIPTS],
    {
      fetch,
      URLSearchParams,
      sidebarPreference: sidebarPreferenceStub(),
      addEventListener: () => {},
      document: { getElementById: () => null },
      tagsMixin: () => ({}),
      viewerPanelMixin: () => ({}),
      getCSRFToken: () => 'token',
    },
  );
  const app = ctx.notesApp({});
  app.notePrefs = { defaultFolderUuid: root, journalFolderUuid: journal };
  return app;
}

// The query of a list URL, without the paging every view carries.
function query(app, view, id = null) {
  app.activeView = view;
  app.activeId = id;
  const url = app._buildNotesUrl();
  assert.ok(url.startsWith('/api/v1/files?'));
  const params = new URLSearchParams(url.slice(url.indexOf('?') + 1));
  assert.match(params.get('limit'), /^\d+$/);
  assert.equal(params.get('offset'), '0');
  params.delete('limit');
  params.delete('offset');
  return Object.fromEntries(params);
}

test('My Notes lists everything below the notes folder, the journal apart', () => {
  assert.deepEqual(query(makeApp(), 'all'), {
    type: 'markdown',
    ancestor: NOTES_ROOT,
    exclude_ancestor: JOURNAL,
    ordering: '-updated_at',
  });
  assert.deepEqual(query(makeApp({ journal: null }), 'all'), {
    type: 'markdown',
    ancestor: NOTES_ROOT,
    ordering: '-updated_at',
  });
});

test('without a notes folder, My Notes falls back to every personal note', () => {
  assert.deepEqual(query(makeApp({ root: null }), 'all'), {
    type: 'markdown',
    scope: 'mine',
    ordering: '-updated_at',
  });
});

test('the recent notes are the personal ones, at any depth', () => {
  assert.deepEqual(query(makeApp(), 'recent'), { type: 'markdown', scope: 'mine', ordering: '-updated_at' });
});

test('the recent notes stay latest first whatever the sort preference', () => {
  const app = makeApp();
  app._sortParam = () => 'name';

  assert.equal(query(app, 'recent').ordering, '-updated_at');
  assert.equal(query(app, 'all').ordering, 'name');

  // A search of the recent view ranks by the preference, as every search does.
  app.filters.search = 'plan';
  assert.equal(query(app, 'recent').ordering, 'name');
});

test('the favorites reach every starred note the user can open', () => {
  assert.deepEqual(query(makeApp(), 'favorites'), { type: 'markdown', favorite: 'true', ordering: '-updated_at' });
});

test('a tag lists the personal notes that carry it', () => {
  assert.deepEqual(query(makeApp(), 'tag', TAG), {
    type: 'markdown',
    scope: 'mine',
    tag: TAG,
    ordering: '-updated_at',
  });
});

test('a folder lists its own notes, or its whole subtree when asked', () => {
  const app = makeApp();
  assert.deepEqual(query(app, 'folder', FOLDER), { type: 'markdown', parent: FOLDER, ordering: '-updated_at' });
  assert.deepEqual(query(app, 'group_folder', FOLDER), { type: 'markdown', parent: FOLDER, ordering: '-updated_at' });

  app._descendants = true;
  assert.deepEqual(query(app, 'folder', FOLDER), { type: 'markdown', ancestor: FOLDER, ordering: '-updated_at' });
});

test('the journal lists its folder, latest day first', () => {
  assert.deepEqual(query(makeApp(), 'journal', JOURNAL), { type: 'markdown', parent: JOURNAL, ordering: '-name' });
});

test('the filters narrow whatever the view lists', () => {
  const app = makeApp();
  app.filters = { search: '  road map ', favorites: true, tags: [TAG, OTHER_TAG] };

  assert.deepEqual(query(app, 'all'), {
    type: 'markdown',
    ancestor: NOTES_ROOT,
    exclude_ancestor: JOURNAL,
    ordering: '-updated_at',
    q: 'road map',
    favorite: 'true',
    tag: `${TAG},${OTHER_TAG}`,
  });
});

test('the tag of a tag view is not asked twice, and joins the tag filter', () => {
  const app = makeApp();
  app.filters = { search: '', favorites: false, tags: [TAG, OTHER_TAG] };

  assert.equal(query(app, 'tag', TAG).tag, `${TAG},${OTHER_TAG}`);
});

test('the favorites view does not repeat its own filter', () => {
  const app = makeApp();
  app.filters = { search: '', favorites: true, tags: [] };
  app.activeView = 'favorites';

  assert.equal(app._buildNotesUrl().match(/favorite=/g).length, 1);
});

function listPage(rows, hasMore) {
  return Promise.resolve({
    ok: true,
    headers: { get: (name) => (name.toLowerCase() === 'x-has-more' ? String(hasMore) : null) },
    json: () => Promise.resolve(rows),
  });
}

test('a folder of the tree loads every subfolder, however many pages that is', async () => {
  const urls = [];
  const pages = [
    listPage(Array.from({ length: 1000 }, (_, i) => ({ uuid: `c${i}`, name: `c${i}` })), true),
    listPage([{ uuid: 'last', name: 'last' }], false),
  ];
  const app = makeApp({ fetch: (url) => { urls.push(url); return pages.shift(); } });
  const folder = { uuid: FOLDER, name: 'Work', depth: 1 };

  await app._loadChildren(folder);

  assert.deepEqual(urls, [
    `/api/v1/files?parent=${FOLDER}&node_type=folder&ordering=name&limit=1000&offset=0`,
    `/api/v1/files?parent=${FOLDER}&node_type=folder&ordering=name&limit=1000&offset=1000`,
  ]);
  assert.equal(folder.children.length, 1001);
  assert.equal(folder.children.at(-1).depth, 2);
  assert.deepEqual(Array.from(app.loadingChildren), []);
});

test('a folder whose subfolders cannot be read is not taken for an empty one', async () => {
  const app = makeApp({ fetch: () => Promise.resolve({ ok: false, status: 503 }) });
  const folder = { uuid: FOLDER, name: 'Work' };

  assert.equal(await app._loadChildren(folder), false);

  assert.equal(folder.children, undefined);
  assert.deepEqual(Array.from(app.loadingChildren), []);
});

test('a new note is created empty, without sending bytes', async () => {
  const requests = [];
  const app = makeApp({
    fetch: (url, init) => {
      requests.push([init.method, url, init.headers['Content-Type'], JSON.parse(init.body)]);
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({ uuid: 'n1', name: 'Idea.md', parent: { uuid: FOLDER, name: 'Work' }, tags: [] }),
      });
    },
  });

  const note = await app._createMdFile('Idea.md', FOLDER);

  assert.deepEqual(requests, [[
    'POST',
    '/api/v1/files',
    'application/json',
    { name: 'Idea.md', node_type: 'file', mime_type: 'text/markdown', parent: FOLDER },
  ]]);
  assert.equal(note.uuid, 'n1');
});

test('Open in Files lands in the folder the note sits in', () => {
  const app = makeApp();

  assert.equal(app.openInFilesHref({ uuid: 'n1', parent: { uuid: FOLDER, name: 'Work' } }), `/files/${FOLDER}?open=n1`);
  assert.equal(app.openInFilesHref({ uuid: 'n1', parent: null }), '/files?open=n1');
  assert.equal(app.openInFilesHref(null), '/files');
});
