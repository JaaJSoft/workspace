'use strict';

// The month calendar of the journal: its grid, the days it marks, and what a
// click or a key does with a day.

const assert = require('node:assert');
const { test } = require('node:test');

const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');
const { NOTES_SCRIPTS } = require('./notes_scripts');

const JOURNAL = '22222222-2222-2222-2222-222222222222';
// The folder a note sits in, as the files API answers it.
const JOURNAL_FOLDER = { uuid: JOURNAL, name: 'Journal' };

function jsonResponse(body) {
  return Promise.resolve({
    ok: true,
    headers: { get: () => null },
    json: () => Promise.resolve(body),
  });
}

// entryQueue: answers for the next journal-entries requests, in order, each a
// promise of a response; past the queue, every request answers `entries`.
function makeApp({ today = '2026-11-24', weekStart = 1, entries = [], entryQueue = [], open = true, extraGlobals = {} } = {}) {
  const requests = [];
  const saved = [];
  const ctx = loadScripts(['workspace/common/static/ui/js/uuid.js', ...NOTES_SCRIPTS], {
    ...extraGlobals,
    fetch: (url, init) => {
      const method = init && init.method ? init.method : 'GET';
      requests.push([method, url, init && init.body]);
      if (url.startsWith('/api/v1/notes/journal-entries')) {
        return entryQueue.length ? entryQueue.shift() : jsonResponse(entries);
      }
      if (method === 'POST') {
        const name = JSON.parse(init.body).name;
        return jsonResponse({ uuid: 'new-' + name, name: name, parent: JOURNAL_FOLDER });
      }
      return jsonResponse({ uuid: url.split('/').pop(), name: 'fetched.md', parent: JOURNAL_FOLDER });
    },
    sidebarPreference: sidebarPreferenceStub(),
    addEventListener: () => {},
    document: { getElementById: () => null },
    tagsMixin: () => ({}),
    viewerPanelMixin: () => ({}),
    userTzDayKey: () => today,
    getUserLocale: () => 'en-US',
    getCSRFToken: () => '',
    saveUserSetting: (module, key, value) => { saved.push([module, key, { ...value }]); return Promise.resolve(); },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    dispatchEvent: () => true,
  });
  const app = ctx.notesApp({ weekStart });
  app.notePrefs = { defaultFolderUuid: null, journalFolderUuid: JOURNAL, journalCalendar: open };
  app.activeView = 'journal';
  app.selected = [];
  app.selectNote = async (note) => { app.selected.push(note.uuid); app.selectedNote = note; };
  app.$nextTick = (fn) => { if (fn) fn(); return Promise.resolve(); };
  app.$refs = {};
  return { ctx, app, requests, saved };
}

function keydown(key, extra = {}) {
  return { key, preventDefault() {}, stopPropagation() {}, ...extra };
}

const calendarRequests = (requests) =>
  requests.filter((r) => r[1].startsWith('/api/v1/notes/journal-entries'));

// ── Grid ──────────────────────────────────────────────────

test('a month is six weeks starting on the first day of the week', () => {
  const { ctx } = makeApp();
  const grid = ctx.journalCalendar.grid('2026-11', 1);

  assert.equal(grid.length, 42);
  // 1 November 2026 is a Sunday: the Monday before it opens the grid.
  assert.equal(grid[0], '2026-10-26');
  assert.equal(grid[6], '2026-11-01');
  assert.equal(grid[41], '2026-12-06');
  assert.equal(ctx.journalCalendar.grid('2026-11', 0)[0], '2026-11-01');
});

test('the grid does not depend on the browser time zone', () => {
  const before = process.env.TZ;
  try {
    const grids = ['America/Los_Angeles', 'Pacific/Kiritimati', 'UTC'].map((zone) => {
      process.env.TZ = zone;
      const { ctx } = makeApp();
      return Array.from(ctx.journalCalendar.grid('2026-03', 1)).join(',');
    });
    assert.equal(new Set(grids).size, 1);
  } finally {
    if (before === undefined) delete process.env.TZ; else process.env.TZ = before;
  }
});

test('a month later keeps the day, or the last day of a shorter month', () => {
  const { ctx } = makeApp();

  assert.equal(ctx.journalCalendar.addMonths('2026-01-31', 1), '2026-02-28');
  assert.equal(ctx.journalCalendar.addMonths('2026-03-15', -1), '2026-02-15');
  assert.equal(ctx.journalCalendar.addMonths('2026-12-10', 1), '2027-01-10');
});

// ── Today and the marked days ─────────────────────────────

test("today is the user's configured day, not the browser's", async () => {
  // Late on the 30th in a browser west of the user, who is already on the 1st.
  const { app } = makeApp({ today: '2026-12-01' });

  await app.calReset();

  assert.equal(app.calMonth, '2026-12');
  const today = app.calDays().filter((d) => d.isToday).map((d) => d.key);
  assert.deepEqual(today, ['2026-12-01']);
});

test('the marked days come from one request for the weeks on screen', async () => {
  const { app, requests } = makeApp({
    entries: [{ uuid: 'n3', name: '2026-11-03.md', date: '2026-11-03' }],
  });

  await app.calReset();

  const asked = calendarRequests(requests);
  assert.equal(asked.length, 1);
  assert.match(asked[0][1], /[?&]date_after=2026-10-26(&|$)/);
  assert.match(asked[0][1], /[?&]date_before=2026-12-06(&|$)/);
  const marked = app.calDays().filter((d) => d.hasNote).map((d) => d.key);
  assert.deepEqual(marked, ['2026-11-03']);
});

test('changing month asks for that month only', async () => {
  const { app, requests } = makeApp();
  await app.calReset();

  app.calShiftMonth(1);
  await Promise.resolve();

  assert.equal(app.calMonth, '2026-12');
  const asked = calendarRequests(requests);
  assert.equal(asked.length, 2);
  assert.match(asked[1][1], /[?&]date_after=2026-11-30(&|$)/);
});

// ── Folded ────────────────────────────────────────────────

test('a folded calendar asks for nothing', async () => {
  const { app, requests } = makeApp({ open: false });

  await app.calReset();

  assert.equal(app.calIsOpen(), false);
  assert.equal(calendarRequests(requests).length, 0);
});

test('unfolding it loads the month and remembers it is open', async () => {
  const { app, requests, saved } = makeApp({ open: false });
  await app.calReset();

  app.calToggle();
  await Promise.resolve();

  assert.equal(app.calIsOpen(), true);
  assert.equal(calendarRequests(requests).length, 1);
  assert.equal(saved.length, 1);
  assert.equal(saved[0][0], 'notes');
  assert.equal(saved[0][1], 'preferences');
  assert.equal(saved[0][2].journalCalendar, true);
});

test('folding it withdraws the offered day', async () => {
  const { app, saved } = makeApp();
  await app.calReset();
  await app.calPick('2026-11-10');

  app.calToggle();

  assert.equal(app.calIsOpen(), false);
  assert.equal(app.calPending, null);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(saved[0][2].journalCalendar, false);
});

// ── Picking a day ─────────────────────────────────────────

test('a day with a note opens it, from the list when it is there', async () => {
  const { app, requests } = makeApp({
    entries: [{ uuid: 'n3', name: '2026-11-03.md', date: '2026-11-03' }],
  });
  app.notes = [{ uuid: 'n3', name: '2026-11-03.md', parent: JOURNAL }];
  await app.calReset();

  await app.calPick('2026-11-03');

  assert.deepEqual(app.selected, ['n3']);
  assert.equal(app.calPending, null);
  assert.equal(requests.filter((r) => r[0] === 'POST').length, 0);
});

test('a day whose note is past the loaded page is fetched by its uuid', async () => {
  const uuid = '33333333-3333-4333-8333-333333333333';
  const { app, requests } = makeApp({
    entries: [{ uuid, name: '2026-11-03.md', date: '2026-11-03' }],
  });
  app.notes = [];
  await app.calReset();

  await app.calPick('2026-11-03');

  assert.ok(requests.some((r) => r[1] === '/api/v1/files/' + uuid));
  assert.deepEqual(app.selected, [uuid]);
});

test('an empty day is offered, and creates nothing', async () => {
  const { app, requests } = makeApp();
  await app.calReset();

  await app.calPick('2026-11-10');

  assert.equal(app.calPending, '2026-11-10');
  assert.equal(requests.filter((r) => r[0] === 'POST').length, 0);
  assert.deepEqual(app.selected, []);
  assert.equal(app.calSelectedDay(), '2026-11-10');
});

test('creating the offered day makes its note in the journal and opens it', async () => {
  const { app, requests } = makeApp();
  app.notes = [
    { uuid: 'a', name: '2026-11-20.md' },
    { uuid: 'b', name: '2026-11-02.md' },
  ];
  await app.calReset();
  await app.calPick('2026-11-10');

  await app.calCreatePending();

  const posts = requests.filter((r) => r[0] === 'POST');
  assert.equal(posts.length, 1);
  assert.deepEqual(JSON.parse(posts[0][2]), {
    name: '2026-11-10.md',
    node_type: 'file',
    mime_type: 'text/markdown',
    parent: JOURNAL,
  });
  assert.equal(app.calPending, null);
  assert.deepEqual(app.selected, ['new-2026-11-10.md']);
  assert.ok(app.calDays().find((d) => d.key === '2026-11-10').hasNote);
  assert.deepEqual(app.notes.map((n) => n.name), ['2026-11-20.md', '2026-11-10.md', '2026-11-02.md']);
});

test('a deleted note is unmarked', async () => {
  const { app } = makeApp({
    entries: [{ uuid: 'n3', name: '2026-11-03.md', date: '2026-11-03' }],
  });
  await app.calReset();

  app.calForget('n3');

  assert.equal(app.calDays().find((d) => d.key === '2026-11-03').hasNote, false);
});

test('the open journal note is the selected day', async () => {
  const { app } = makeApp();
  await app.calReset();
  app.selectedNote = { uuid: 'x', name: '2026-11-07.md', parent: JOURNAL_FOLDER };

  assert.equal(app.calSelectedDay(), '2026-11-07');

  app.selectedNote = { uuid: 'y', name: '2026-11-07.md', parent: { uuid: 'elsewhere', name: 'Notes' } };
  assert.equal(app.calSelectedDay(), null);

  app.selectedNote = { uuid: 'z', name: '2026-11-07.md', parent: null };
  assert.equal(app.calSelectedDay(), null);
});

test('an empty day picked while a note is open is the selected day', async () => {
  const { app } = makeApp();
  await app.calReset();
  app.selectedNote = { uuid: 'x', name: '2026-11-07.md', parent: JOURNAL };

  await app.calPick('2026-11-10');

  assert.equal(app.calSelectedDay(), '2026-11-10');
});

// ── Answers that arrive late ──────────────────────────────

function held() {
  let release;
  const promise = new Promise((resolve) => { release = resolve; });
  return { promise, answer: (body) => release({ ok: true, headers: { get: () => null }, json: () => Promise.resolve(body) }) };
}

test('a day picked while its month is loading waits for it, then opens its note', async () => {
  const september = held();
  const uuid = '33333333-3333-4333-8333-333333333333';
  const { app, requests } = makeApp({ entryQueue: [jsonResponse([]), september.promise] });
  app.notes = [{ uuid, name: '2026-09-03.md', parent: JOURNAL }];
  await app.calReset();

  app.calShiftMonth(-2);
  const picking = app.calPick('2026-09-03');
  await Promise.resolve();

  // Unmarked only because September has not answered yet: nothing is offered.
  assert.equal(app.calPending, null);
  assert.deepEqual(app.selected, []);

  september.answer([{ uuid, name: '2026-09-03.md', date: '2026-09-03' }]);
  await picking;

  assert.deepEqual(app.selected, [uuid]);
  assert.equal(app.calPending, null);
  assert.equal(requests.filter((r) => r[0] === 'POST').length, 0);
});

test('a day picked in a month that failed to load offers nothing', async () => {
  const { app } = makeApp({
    entryQueue: [jsonResponse([]), Promise.resolve({ ok: false, status: 503 }), Promise.resolve({ ok: false, status: 503 })],
  });
  await app.calReset();

  app.calShiftMonth(1);
  await app.calPick('2026-12-10');

  assert.equal(app.calPending, null);
  assert.deepEqual(app.selected, []);
});

test('folding the calendar drops a pick still waiting for its month', async () => {
  const december = held();
  const { app } = makeApp({ entryQueue: [jsonResponse([]), december.promise] });
  await app.calReset();

  app.calShiftMonth(1);
  const picking = app.calPick('2026-12-10');
  app.calToggle();
  december.answer([]);
  await picking;

  assert.equal(app.calIsOpen(), false);
  assert.equal(app.calPending, null);
});

test('a month answering after the calendar folded and a note was deleted does not bring the mark back', async () => {
  const stale = held();
  const { app } = makeApp({
    entryQueue: [jsonResponse([{ uuid: 'n3', name: '2026-11-03.md', date: '2026-11-03' }]), stale.promise],
  });
  await app.calReset();

  const refreshing = app.calLoadMonth();
  app.calToggle();
  app.calForget('n3');
  stale.answer([{ uuid: 'n3', name: '2026-11-03.md', date: '2026-11-03' }]);
  await refreshing;

  assert.equal(app.calLoading, false);
  assert.equal(app.calDays().find((d) => d.key === '2026-11-03').hasNote, false);
});

test('after unfolding, a day waits for its month before it counts as empty', async () => {
  const unfolded = held();
  const uuid = '44444444-4444-4444-8444-444444444444';
  const { app } = makeApp({ entryQueue: [jsonResponse([]), unfolded.promise] });
  app.notes = [{ uuid, name: '2026-11-20.md', parent: JOURNAL }];
  await app.calReset();

  // Folded while a note of the 20th is created elsewhere, then unfolded.
  app.calToggle();
  app.calToggle();
  const picking = app.calPick('2026-11-20');
  await Promise.resolve();

  assert.equal(app.calPending, null);

  unfolded.answer([{ uuid, name: '2026-11-20.md', date: '2026-11-20' }]);
  await picking;

  assert.equal(app.calPending, null);
  assert.deepEqual(app.selected, [uuid]);
});

test('a month answering after a delete does not bring the mark back', async () => {
  const stale = held();
  const { app, requests } = makeApp({
    entryQueue: [jsonResponse([{ uuid: 'n3', name: '2026-11-03.md', date: '2026-11-03' }]), stale.promise, jsonResponse([])],
  });
  await app.calReset();

  const refreshing = app.calLoadMonth();
  app.calForget('n3');
  stale.answer([{ uuid: 'n3', name: '2026-11-03.md', date: '2026-11-03' }]);
  await refreshing;
  await app._calRequest;

  assert.equal(calendarRequests(requests).length, 3);
  assert.equal(app.calDays().find((d) => d.key === '2026-11-03').hasNote, false);
});

test('a month answering after a creation does not drop the new mark', async () => {
  const stale = held();
  const { app } = makeApp({
    entryQueue: [jsonResponse([]), stale.promise, jsonResponse([{ uuid: 'new-2026-11-10.md', name: '2026-11-10.md', date: '2026-11-10' }])],
  });
  await app.calReset();
  await app.calPick('2026-11-10');

  const refreshing = app.calLoadMonth();
  await app.calCreatePending();
  stale.answer([]);
  await refreshing;
  await app._calRequest;

  assert.ok(app.calDays().find((d) => d.key === '2026-11-10').hasNote);
});

// ── Keyboard ──────────────────────────────────────────────

test('the arrows move the focus a day or a week', async () => {
  const { app } = makeApp();
  await app.calReset();

  app.calKeydown(keydown('ArrowRight'));
  assert.equal(app.calFocus, '2026-11-25');
  app.calKeydown(keydown('ArrowDown'));
  assert.equal(app.calFocus, '2026-12-02');
  // The focus left November: the grid follows it.
  assert.equal(app.calMonth, '2026-12');
  app.calKeydown(keydown('ArrowUp'));
  app.calKeydown(keydown('ArrowLeft'));
  assert.equal(app.calFocus, '2026-11-24');
  assert.equal(app.calMonth, '2026-11');
});

test('Home and End reach the ends of the week the user starts on', async () => {
  const { app } = makeApp({ weekStart: 0 });
  await app.calReset();

  app.calKeydown(keydown('Home'));
  assert.equal(app.calFocus, '2026-11-22');
  app.calKeydown(keydown('End'));
  assert.equal(app.calFocus, '2026-11-28');
});

test('Page Up and Page Down change month, with Shift a year', async () => {
  const { app } = makeApp();
  await app.calReset();

  app.calKeydown(keydown('PageDown'));
  assert.equal(app.calFocus, '2026-12-24');
  app.calKeydown(keydown('PageUp', { shiftKey: true }));
  assert.equal(app.calFocus, '2025-12-24');
  assert.equal(app.calMonth, '2025-12');
});

test('the moved focus lands on the button of its day', async () => {
  const { app } = makeApp();
  await app.calReset();
  const focused = [];
  app.$refs.journalCalendarGrid = {
    querySelector: (selector) => ({ focus: () => focused.push(selector) }),
  };

  app.calKeydown(keydown('ArrowRight'));

  assert.deepEqual(focused, ['[data-day="2026-11-25"]']);
});

test('Escape withdraws the offered day', async () => {
  const { app } = makeApp();
  await app.calReset();
  await app.calPick('2026-11-10');

  app.calKeydown(keydown('Escape'));

  assert.equal(app.calPending, null);
});
