'use strict';

// Editing a whole series from one of its occurrences: the form holds the dates
// of that occurrence, so the request names it, and the panel stays on it.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const SERIES = '0190a2b4-0000-7000-8000-00000000000a';
const SLOT = '2026-07-15T09:00:00Z';
const WEEKLY = { frequency: 'weekly', interval: 1, until: null };

const occurrence = (over = {}) => ({
  uuid: SERIES,
  title: 'Standup',
  start: SLOT,
  end: '2026-07-15T10:00:00Z',
  is_all_day: false,
  is_recurring: true,
  is_exception: false,
  original_start: SLOT,
  recurrence_rule: 'RRULE:FREQ=WEEKLY',
  recurrence_simple: WEEKLY,
  owner: { id: 1 },
  members: [],
  guests: [],
  ...over,
});

// What the API answers for the series itself: its first occurrence's dates.
const series = (over = {}) => occurrence({
  start: '2026-07-01T09:00:00Z',
  end: '2026-07-01T10:00:00Z',
  original_start: null,
  ...over,
});

function makeApp({ opened, part, saved = series(), form = {}, answers = {} }) {
  const requests = [];
  const addresses = [];
  const mixinStub = () => ({});
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/common/static/ui/js/zoned_formatter.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar_events.js',
  ], {
    document: { getElementById: () => null, body: { dataset: { userId: '1' } } },
    localStorage: { getItem: () => null, setItem: () => {} },
    sidebarPreference: sidebarPreferenceStub(),
    matchMedia: () => ({ matches: false, addEventListener: () => {}, addListener: () => {} }),
    calendarCalendarsMixin: mixinStub,
    calendarTasksMixin: mixinStub,
    calendarRecurrenceMixin: mixinStub,
    calendarPollsMixin: mixinStub,
    getCSRFToken: () => 'token',
    URLSearchParams,
    AppAlert: { error: (message) => { throw new Error(message); } },
    location: { pathname: '/calendar', search: '' },
    navHistory: { replace: (url) => addresses.push(url) },
    fetch: async (url, options = {}) => {
      requests.push({ method: options.method || 'GET', url: new URL(url, 'https://workspace.test') });
      const answer = answers[options.method || 'GET'];
      if (typeof answer === 'function') return answer(new URL(url, 'https://workspace.test'));
      return answer || { ok: true, status: 200, json: async () => saved };
    },
  });
  ctx.getUserTimeZone = () => 'UTC';
  ctx.wallClockToIso = (value) => `${value}:00Z`;
  ctx.isoToWallClock = (value) => value.slice(0, 16);
  const app = Object.assign(ctx.calendarApp(), ctx.calendarEventsMixin());
  const reopened = [];
  Object.assign(app, {
    calendar: { refetchEvents() {}, getDate: () => new Date(SLOT) },
    refetchAgenda() {},
    buildRecurrenceRule: () => 'RRULE:FREQ=WEEKLY',
    openScopeDialog: async () => part,
  });
  app.openViewPanel(opened, true);
  app.loadEventById = app.openEventById;
  app.openEventById = async (...args) => {
    reopened.push(args);
    return true;
  };
  app.modalMode = 'edit';
  app.showModal = true;
  Object.assign(app.form, form);
  return { app, requests, reopened, addresses };
}

test('a whole series edited from an occurrence names that occurrence', async () => {
  const { app, requests, reopened } = makeApp({ opened: occurrence(), part: 'all', form: { title: 'Renamed' } });

  await app.saveEvent();

  assert.equal(requests[0].method, 'PATCH');
  assert.equal(requests[0].url.searchParams.get('occurrences'), 'all');
  assert.equal(requests[0].url.searchParams.get('original_start'), SLOT);
  assert.deepEqual(reopened, [[SERIES, true, '2026-07-15T09:00:00Z', true]]);
});

test('the panel follows the occurrence the edit moved', async () => {
  const moved = makeApp({
    opened: occurrence(), part: 'all', form: { start: '2026-07-15T11:00', end: '2026-07-15T12:00' },
  });
  await moved.app.saveEvent();
  assert.deepEqual(moved.reopened, [[SERIES, true, '2026-07-15T11:00:00Z', true]]);

  const allDay = makeApp({
    opened: occurrence(), part: 'all', form: { start: '2026-07-16', end: '2026-07-16', all_day: true },
  });
  await allDay.app.saveEvent();
  assert.deepEqual(allDay.reopened, [[SERIES, true, '2026-07-16T00:00:00Z', true]]);
});

test('an occurrence changed on its own is found again by its slot, not its dates', async () => {
  const { app, reopened } = makeApp({
    opened: occurrence({ is_exception: true, start: '2026-07-16T14:00:00Z', end: '2026-07-16T15:00:00Z' }),
    part: 'all',
  });

  await app.saveEvent();

  assert.deepEqual(reopened, [[SERIES, true, SLOT, true]]);
});

test('an occurrence changed on its own gives way to the series once moved', async () => {
  // Only the server knows the slot it has now: a rule that names its days or
  // hours keeps them.
  const opened = occurrence({ is_exception: true, start: '2026-07-16T14:00:00Z', end: '2026-07-16T15:00:00Z' });
  for (const form of [
    { start: '2026-07-16T15:30', end: '2026-07-16T16:30' },
    { start: '2026-07-16', end: '2026-07-16', all_day: true },
  ]) {
    const { app, reopened } = makeApp({ opened, part: 'all', form });
    await app.saveEvent();
    assert.deepEqual(reopened, []);
    assert.equal(app.form.start, '2026-07-01T09:00');
  }
});

test('the series is shown when it has no occurrence at the slot asked for', async () => {
  const GET = (url) => (url.searchParams.has('original_start')
    ? { ok: false, status: 404 }
    : { ok: true, status: 200, json: async () => series() });
  const { app, requests } = makeApp({ opened: occurrence(), part: 'all', answers: { GET } });

  assert.equal(await app.loadEventById(SERIES, true, SLOT, true), true);

  assert.equal(requests.length, 2);
  assert.equal(app._panelRaw.original_start, null);
  assert.equal(app.showPanel, true);
});

test('opening an occurrence tells when it is not there', async () => {
  const { app } = makeApp({ opened: occurrence(), part: 'all', answers: { GET: { ok: false, status: 404 } } });

  assert.equal(await app.loadEventById(SERIES, true, SLOT), false);
  assert.equal(app.showPanel, false);
});

test('another rule shows the series: the occurrence may be gone', async () => {
  const saved = series({ recurrence_simple: { ...WEEKLY, frequency: 'monthly' } });
  const { app, reopened } = makeApp({ opened: occurrence(), part: 'all', saved });

  await app.saveEvent();

  assert.deepEqual(reopened, []);
  assert.equal(app.form.start, '2026-07-01T09:00');
});

test('a series opened by its own link names no occurrence', async () => {
  const { app, requests, reopened } = makeApp({ opened: series(), part: 'all' });

  await app.saveEvent();

  assert.equal(requests[0].url.searchParams.has('original_start'), false);
  assert.deepEqual(reopened, []);
});

test('an edit that splits the series puts the new one in the address', async () => {
  const split = '0190a2b4-0000-7000-8000-00000000000c';
  const { app, addresses } = makeApp({ opened: occurrence(), part: 'future', saved: series({ uuid: split }) });

  await app.saveEvent();

  const params = new URL(addresses.at(-1), 'https://workspace.test').searchParams;
  assert.equal(params.get('event'), split);
  assert.equal(params.has('original_start'), false);
});

test('an event saved late leaves alone the one opened meanwhile', async () => {
  const other = occurrence({ uuid: '0190a2b4-0000-7000-8000-00000000000b', title: 'Retro' });
  const answer = Promise.withResolvers();
  const { app } = makeApp({ opened: occurrence(), part: 'this', answers: { PATCH: () => answer.promise } });

  const saving = app.saveEvent();
  await new Promise((resolve) => setImmediate(resolve));
  app.closeModal();
  app.openViewPanel(other, true);
  answer.resolve({ ok: true, status: 200, json: async () => occurrence({ title: 'Renamed' }) });
  await saving;

  assert.equal(app.form.title, 'Retro');
  assert.equal(app._panelRaw.uuid, other.uuid);
});

test('cancelling an edit gives the panel its stored event back', () => {
  const { app } = makeApp({ opened: occurrence({ location: 'Room 1' }), part: 'all' });
  Object.assign(app.form, { title: 'Retro', description: 'Draft', location: 'Room 2', start: '2026-07-16', all_day: true });

  app.closeModal();

  assert.equal(app.showModal, false);
  assert.equal(app.form.title, 'Standup');
  assert.equal(app.form.description, '');
  assert.equal(app.form.location, 'Room 1');
  assert.equal(app.form.start, '2026-07-15T09:00');
  assert.equal(app.form.all_day, false);
});

test('an event saved while a back loads another one is not reported as lost', async () => {
  const other = occurrence({ uuid: '0190a2b4-0000-7000-8000-00000000000b', title: 'Retro', is_recurring: false });
  const answer = Promise.withResolvers();
  const { app } = makeApp({ opened: occurrence({ is_recurring: false }), answers: { PATCH: () => answer.promise } });
  // What openEventById() leaves on the panel until its answer comes.
  app._panelRaw = null;

  // AppAlert.error throws here, so a save reported as failed rejects.
  const saving = app.saveEvent();
  app.openViewPanel(other, true);
  answer.resolve({ ok: true, status: 200, json: async () => occurrence() });
  await saving;

  assert.equal(app.showModal, false);
  assert.equal(app.form.title, 'Retro');
});

test('a save leaves the address alone when a back opens another event before its occurrence is read', async () => {
  const other = occurrence({ uuid: '0190a2b4-0000-7000-8000-00000000000b', title: 'Retro' });
  const reads = { [SERIES]: Promise.withResolvers(), [other.uuid]: Promise.withResolvers() };
  const { app, requests, addresses } = makeApp({
    opened: occurrence(),
    part: 'all',
    answers: { GET: (url) => reads[url.pathname.split('/').at(-1)].promise },
  });
  app.openEventById = app.loadEventById;

  const saving = app.saveEvent();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests.at(-1).method, 'GET');
  const restoring = app.openEventById(other.uuid, true, SLOT, true);
  reads[SERIES].resolve({ ok: true, status: 200, json: async () => occurrence() });
  await saving;
  reads[other.uuid].resolve({ ok: true, status: 200, json: async () => other });
  await restoring;

  assert.equal(app._panelRaw.uuid, other.uuid);
  assert.deepEqual(addresses, []);
});
