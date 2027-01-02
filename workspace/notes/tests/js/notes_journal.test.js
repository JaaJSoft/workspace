'use strict';

// The journal pages through its folder like every other list, and still
// finds today's note when one exists.

const assert = require('node:assert');
const { test } = require('node:test');

const { loadScripts } = require('../../../common/tests/js/loader');
const { NOTES_SCRIPTS } = require('./notes_scripts');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const JOURNAL = '22222222-2222-2222-2222-222222222222';
const TODAY = '2026-11-24';

function makeApp(responses, extraGlobals = {}) {
  const requests = [];
  // The month calendar asks for its marked days on its own (journal_calendar.test.js).
  const calendarRequests = [];
  const errors = [];
  const ctx = loadScripts(NOTES_SCRIPTS, {
    ...extraGlobals,
    fetch: (url, init) => {
      if (url.startsWith('/api/v1/notes/journal-entries')) {
        calendarRequests.push(url);
        return Promise.resolve({ ok: true, json: () => Promise.resolve([]) });
      }
      requests.push([init && init.method ? init.method : 'GET', url]);
      return responses.shift();
    },
    sidebarPreference: sidebarPreferenceStub(),
    addEventListener: () => {},
    document: { getElementById: () => null },
    tagsMixin: () => ({}),
    viewerPanelMixin: () => ({ teardownViewerPanel() {} }),
    userTzDayKey: () => TODAY,
    getCSRFToken: () => '',
    AppAlert: { error: (message) => { errors.push(message); } },
    apiErrorFrom: async (response, fallback) => fallback,
  });
  const app = ctx.notesApp({});
  app.notePrefs = { defaultFolderUuid: null, journalFolderUuid: JOURNAL, journalCalendar: true };
  app._closeDrawerOnMobile = () => {};
  app.updateUrl = () => {};
  app.selected = [];
  app.selectNote = async (note) => { app.selected.push(note.name); };
  return { app, requests, calendarRequests, errors };
}

function page(names, hasMore) {
  return Promise.resolve({
    ok: true,
    headers: { get: (h) => (h.toLowerCase() === 'x-has-more' ? String(hasMore) : null) },
    json: () => Promise.resolve(names.map((n) => ({ uuid: n, name: n + '.md' }))),
  });
}

function created(name) {
  return Promise.resolve({ ok: true, json: () => Promise.resolve({ uuid: name, name: name + '.md' }) });
}

test('the journal asks for one page, not the whole folder', async () => {
  const { app, requests } = makeApp([page([TODAY, '2026-11-23'], true)]);

  await app.openJournal();

  assert.equal(requests.length, 1);
  assert.match(requests[0][1], /[?&]parent=22222222-2222-2222-2222-222222222222/);
  assert.match(requests[0][1], /[?&]limit=\d+/);
  assert.deepEqual(app.selected, [TODAY + '.md']);
});

function failed() {
  return Promise.resolve({ ok: false, status: 503, headers: { get: () => null } });
}

test('today missing from the page is looked up by name, then created', async () => {
  const { app, requests } = makeApp([page(['2026-11-23', '2026-11-22'], true), page([], false), created(TODAY)]);

  await app.openJournal();

  assert.deepEqual(requests.map((r) => r[0]), ['GET', 'GET', 'POST']);
  assert.match(requests[1][1], /[?&]name=2026-11-24\.md(&|$)/);
  assert.match(requests[1][1], /[?&]parent=22222222-2222-2222-2222-222222222222/);
  assert.deepEqual(app.selected, [TODAY + '.md']);
});

test('a note the page does not show is found by its name, not created again', async () => {
  const { app, requests } = makeApp([page(['ideas', 'archive'], true), page([TODAY], false)]);

  await app.openJournal();

  assert.deepEqual(requests.map((r) => r[0]), ['GET', 'GET']);
  assert.deepEqual(app.selected, [TODAY + '.md']);
});

test('the lookup ignores the filters the list is narrowed by', async () => {
  const { app, requests } = makeApp([page(['2026-11-23'], false), page([TODAY], false)]);
  app.activeView = 'journal';
  app.filters.favorites = true;

  await app.openJournal();

  assert.match(requests[0][1], /[?&]favorite=true/);
  assert.doesNotMatch(requests[1][1], /favorite/);
  assert.deepEqual(requests.map((r) => r[0]), ['GET', 'GET']);
  assert.deepEqual(app.selected, [TODAY + '.md']);
});

test('a failed lookup creates nothing and says so', async () => {
  const { app, requests, errors } = makeApp([page(['2026-11-23'], true), failed()]);

  await app.openJournal();

  assert.deepEqual(requests.map((r) => r[0]), ['GET', 'GET']);
  assert.deepEqual(app.selected, []);
  assert.deepEqual(errors, ['The notes could not be loaded.']);
});

test('a journal whose list and lookup both fail says so once, in the list', async () => {
  const { app, errors } = makeApp([failed(), failed()]);

  await app.openJournal();

  assert.equal(app.notesListFailed(), true);
  assert.deepEqual(errors, []);
});

test('a journal left during the lookup creates and selects nothing', async () => {
  let answer;
  const pending = new Promise((resolve) => { answer = resolve; });
  const { app, requests } = makeApp([page(['2026-11-23'], true), pending]);

  const opening = app.openJournal();
  await new Promise((resolve) => setImmediate(resolve));
  app.activeView = 'recent';
  answer(page([], false));
  await opening;

  assert.deepEqual(requests.map((r) => r[0]), ['GET', 'GET']);
  assert.deepEqual(app.selected, []);
});

test('a journal left while the note of the day opens leaves the address alone', async () => {
  const { app } = makeApp([page([TODAY], false)]);
  let urlWrites = 0;
  app.updateUrl = () => { urlWrites++; };
  app.selectNote = async () => { app.activeView = 'recent'; };

  await app.openJournal();

  assert.equal(urlWrites, 0);
});

test('restoring the same journal from history drops a journal open still looking up its note', async () => {
  let answer;
  const lookup = new Promise((resolve) => { answer = resolve; });
  const { app, requests } = makeApp([page(['2026-11-23'], true), lookup, created(TODAY)], {
    location: { search: '?view=journal' },
    URLSearchParams,
  });
  let urlWrites = 0;
  app.updateUrl = () => { urlWrites++; };
  app._readExpandedFromUrl = () => [];

  const opening = app.openJournal();
  await new Promise((resolve) => setImmediate(resolve));
  await app.onRestore({ detail: { stale: false }, preventDefault() {} });
  answer(page([], false));
  await opening;

  assert.deepEqual(requests.map((r) => r[0]), ['GET', 'GET']);
  assert.deepEqual(app.selected, []);
  assert.equal(urlWrites, 0);
});

test('opening the journal asks for the month calendar once, alongside the list', async () => {
  const { app, calendarRequests } = makeApp([page([TODAY], false)]);

  await app.openJournal();

  assert.equal(calendarRequests.length, 1);
  assert.match(calendarRequests[0], /[?&]date_after=2026-10-26&date_before=2026-12-06/);
  assert.equal(app.calMonth, '2026-11');
});

test("creating today's note asks the month again, so today is marked", async () => {
  const { app, calendarRequests } = makeApp([page([], false), page([], false), created(TODAY)]);

  await app.openJournal();

  assert.equal(calendarRequests.length, 2);
});

test('a folded calendar adds no request to opening the journal', async () => {
  const { app, calendarRequests } = makeApp([page([TODAY], false)]);
  app.notePrefs.journalCalendar = false;

  await app.openJournal();

  assert.equal(calendarRequests.length, 0);
  assert.deepEqual(app.selected, [TODAY + '.md']);
});

test('a note created from the journal header asks the month again, so its day is marked', async () => {
  const { app, calendarRequests } = makeApp([page([TODAY], false), created('2026-11-20')], {
    AppDialog: { prompt: () => Promise.resolve('2026-11-20') },
  });
  await app.openJournal();
  const before = calendarRequests.length;

  await app.createNote();

  assert.equal(calendarRequests.length, before + 1);
  assert.deepEqual(app.selected.slice(-1), ['2026-11-20.md']);
});
