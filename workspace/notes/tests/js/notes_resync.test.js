'use strict';

// resync() is what notes runs when the SSE stream comes back up - a resumed
// tab, or a bfcache restore after a mobile back gesture. It refreshes both
// the sidebar (folder tree, tag counts) and the note list for the current
// view, so the page stops showing what it held before the freeze.

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { NOTES_SCRIPTS } = require('./notes_scripts');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

function makeApp(view) {
  const calls = { sidebar: 0, urls: [] };
  const ctx = loadScripts(NOTES_SCRIPTS, {
    fetch: (url) => {
      calls.urls.push(url);
      return Promise.resolve({
        ok: true,
        headers: { get: () => 'false' },
        json: () => Promise.resolve([]),
      });
    },
    sidebarPreference: sidebarPreferenceStub(),
    addEventListener: () => {},
    document: { getElementById: () => null },
    tagsMixin: () => ({}),
    viewerPanelMixin: () => ({}),
  });

  const app = ctx.notesApp({});
  app.activeView = view;
  app.refreshSidebar = () => { calls.sidebar++; };
  app._buildNotesUrl = () => `/api/v1/files?view=${view}`;
  return { app, calls };
}

test('resync refreshes the sidebar and reloads the current view', async () => {
  const { app, calls } = makeApp('favorites');

  await app.resync();

  assert.equal(calls.sidebar, 1);
  assert.deepStrictEqual(Array.from(calls.urls), ['/api/v1/files?view=favorites']);
});

test('resync reloads through the URL builder so filters survive', async () => {
  const { app, calls } = makeApp('folder');
  app._buildNotesUrl = () => '/api/v1/files?parent=abc&q=draft';

  await app.resync();

  assert.deepStrictEqual(
    Array.from(calls.urls),
    ['/api/v1/files?parent=abc&q=draft'],
    'the active filters must not be dropped on reconnect'
  );
});

const NOTE = { uuid: 'n1', name: 'A.md' };

function makeOpenNote({ loading = false, locked = false, holds = [] }) {
  const { app } = makeApp('all');
  const opened = [];
  const steps = [];
  Object.assign(app, {
    selectedNote: NOTE,
    viewerLoading: loading,
    viewerPanelLocked: () => locked,
    viewerPanelHolds: () => holds,
    teardownViewerPanel: () => steps.push('teardown'),
    selectNote: (note, options) => {
      steps.push('select');
      opened.push([note.uuid, options.history]);
    },
  });
  return { app, opened, steps };
}

test('a note read-only under a lock is loaded again, writing no history', () => {
  const { app, opened } = makeOpenNote({ locked: true });

  app._reloadLockedNote();

  assert.deepStrictEqual(opened, [['n1', 'none']]);
});

test('the old viewer goes before the release reaches it, or it would take the lock too', () => {
  const { app, steps } = makeOpenNote({ locked: true });

  app._reloadLockedNote();

  assert.deepStrictEqual(steps, ['teardown', 'select']);
});

test('a note still loading is loaded again: its answer may predate the release', () => {
  const { app, opened } = makeOpenNote({ loading: true });

  app._reloadLockedNote();

  assert.equal(opened.length, 1);
});

test('a note being edited, or holding unsaved words, is left alone', () => {
  const editing = makeOpenNote({});
  editing.app._reloadLockedNote();
  assert.equal(editing.opened.length, 0);

  const unsaved = makeOpenNote({ locked: true, holds: [() => true] });
  unsaved.app._reloadLockedNote();
  assert.equal(unsaved.opened.length, 0);
  assert.deepStrictEqual(unsaved.steps, []);
});

test('resync leaves the graph view alone', async () => {
  const { app, calls } = makeApp('graph');

  await app.resync();

  assert.equal(calls.sidebar, 1, 'the sidebar still refreshes');
  assert.deepStrictEqual(
    Array.from(calls.urls),
    [],
    'the graph owns its own data and is not driven by the note list'
  );
});
