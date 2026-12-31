'use strict';

// Picking another notes or journal folder in the preferences: when it is
// stored, and what the open page reloads.

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { loadScripts } = require('../../../common/tests/js/loader');
const { NOTES_SCRIPTS } = require('./notes_scripts');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const NOTES_ROOT = '11111111-1111-1111-1111-111111111111';
const JOURNAL = '22222222-2222-2222-2222-222222222222';
const PICKED = '33333333-3333-3333-3333-333333333333';
const PREFS = { defaultFolderUuid: NOTES_ROOT, journalFolderUuid: JOURNAL, sortBy: 'modified' };

const settle = () => new Promise((resolve) => setImmediate(resolve));

// The preferences panel, and a stand-in for the page that hears it.
function makePanel({ picked, refused = false, answer = () => {} }) {
  const log = [];
  const asked = [];
  const alerts = [];
  const listeners = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/core/static/core/js/user_settings.js',
    ...NOTES_SCRIPTS,
  ], {
    fetch: async (url, options = {}) => {
      if (options.method !== 'PUT') return { ok: true, json: async () => ({ path: 'Picked' }) };
      log.push(['put', JSON.parse(options.body).value]);
      await answer();
      return refused
        ? { ok: false, status: 400, json: async () => ({ defaultFolderUuid: ['Not that one.'] }) }
        : { ok: true, status: 200 };
    },
    AppDialog: { folderPicker: async (options) => { asked.push(options); return picked; } },
    AppAlert: { error: (message) => alerts.push(message) },
    addEventListener: (type, fn) => listeners.push([type, fn]),
    dispatchEvent: (event) => {
      log.push([event.type, event.detail]);
      for (const [type, fn] of listeners) if (type === event.type) fn(event);
    },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    document: {
      getElementById: (id) => (id === 'notes-prefs-data' ? { textContent: JSON.stringify(PREFS) } : null),
    },
    getCSRFToken: () => '',
    setTimeout: (fn) => { fn(); return 0; },
    clearTimeout: () => {},
  });
  return { ctx, panel: ctx.notesPreferences(), log, asked, alerts };
}

test('a picked folder is stored before the page hears of it', async () => {
  for (const [pick, key] of [
    ['pickDefaultFolder', 'defaultFolderUuid'],
    ['pickJournalFolder', 'journalFolderUuid'],
  ]) {
    const { panel, log, asked } = makePanel({ picked: { uuid: PICKED, name: 'Picked' } });
    await panel.init();
    await panel[pick]();
    await settle();

    assert.equal(asked[0].personalOnly, true);
    assert.deepEqual(log.map(([what, prefs]) => [what, prefs[key]]), [
      ['put', PICKED],
      ['notes:preferences-changed', PICKED],
    ]);
    assert.equal(panel[key === 'defaultFolderUuid' ? 'defaultFolderName' : 'journalFolderName'], 'Picked');
  }
});

test('a refused folder is told and not kept', async () => {
  const { panel, log, alerts } = makePanel({ picked: { uuid: PICKED, name: 'Picked' }, refused: true });
  await panel.init();

  await panel.pickDefaultFolder();

  assert.deepEqual(alerts, ['Not that one.']);
  assert.equal(panel.prefs.defaultFolderUuid, NOTES_ROOT);
  assert.deepEqual(log.map(([what]) => what), ['put']);
});

test('an option changed while a folder is being stored does not bring the old one back', async () => {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const { ctx, panel, log } = makePanel({ picked: { uuid: PICKED, name: 'Picked' }, answer: () => held });
  await panel.init();
  const otherPanel = ctx.notesPreferences();
  await otherPanel.init();

  const pick = panel.pickDefaultFolder();
  await settle();
  otherPanel.update('showTags', false);
  await settle();
  const sent = () => log.filter(([what]) => what === 'put').map(([, prefs]) => prefs);
  assert.equal(sent().length, 1);
  release();
  await pick;
  await settle();

  assert.deepEqual(
    sent().map((prefs) => [prefs.defaultFolderUuid, prefs.showTags]),
    [[PICKED, true], [PICKED, false]],
  );
  for (const shown of [panel, otherPanel]) {
    assert.deepEqual([shown.prefs.defaultFolderUuid, shown.prefs.showTags], [PICKED, false]);
  }
});

test('a cancelled pick, or the folder already in use, changes nothing', async () => {
  for (const picked of [null, { uuid: NOTES_ROOT, name: 'Notes' }]) {
    const { panel, log } = makePanel({ picked });
    await panel.pickDefaultFolder();
    assert.deepEqual(log, []);
  }
});

// The page itself, on one of its views, hearing of new preferences.
function hear(view, change, before = () => {}) {
  const calls = [];
  const ctx = loadScripts(NOTES_SCRIPTS, {
    sidebarPreference: sidebarPreferenceStub(),
    addEventListener: () => {},
    document: { getElementById: () => null },
    tagsMixin: () => ({}),
    viewerPanelMixin: () => ({}),
  });
  const app = ctx.notesApp({});
  app.notePrefs = { ...PREFS };
  app.activeView = view;
  app.refreshSidebar = () => calls.push('sidebar');
  app.openJournal = () => calls.push('journal');
  app.setView = (...args) => {
    if (args[0] === 'all') calls.push(app._buildNotesUrl().match(/ancestor=([^&]*)/)[1]);
    else calls.push(args[0]);
  };
  before(app);
  app._onPreferencesChanged({ ...PREFS, ...change });
  return { app, calls };
}

test('My Notes lists the new folder as soon as it is picked', () => {
  assert.deepEqual(hear('all', { defaultFolderUuid: PICKED }).calls, [PICKED]);
  assert.deepEqual(hear('graph', { defaultFolderUuid: PICKED }).calls, ['graph']);
});

test('a view that does not read the notes folder is left as it is', () => {
  for (const view of ['recent', 'favorites', 'folder', 'tag', 'journal']) {
    assert.deepEqual(hear(view, { defaultFolderUuid: PICKED }).calls, [], view);
  }
});

test('another journal folder reopens the journal and refreshes the sidebar', () => {
  assert.deepEqual(hear('journal', { journalFolderUuid: PICKED }).calls, ['sidebar', 'journal']);
  assert.deepEqual(hear('all', { journalFolderUuid: PICKED }).calls, ['sidebar', NOTES_ROOT]);
  assert.deepEqual(hear('recent', { journalFolderUuid: PICKED }).calls, ['sidebar']);
});

test('the calendar forgets the marks of the former journal folder', () => {
  const { app } = hear('recent', { journalFolderUuid: PICKED }, (page) => {
    page.calEntries = { '2026-11-24': 'a-note' };
    page._calLoaded = '2026-11';
    page.calPending = '2026-11-25';
  });

  assert.deepEqual({ ...app.calEntries }, {});
  assert.equal(app._calLoaded, null);
  assert.equal(app.calPending, null);
});

test('the sort order still reloads a list, and a mere toggle does not', () => {
  assert.deepEqual(hear('recent', { sortBy: 'name' }).calls, ['recent']);
  assert.deepEqual(hear('journal', { sortBy: 'name' }).calls, []);
  assert.deepEqual(hear('all', { showTags: false }).calls, []);
});
