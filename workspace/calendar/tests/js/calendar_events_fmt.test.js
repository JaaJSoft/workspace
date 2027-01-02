'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { frozenDate } = require('../../../common/tests/js/frozen_date');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');
const { clockGlobals } = require('../../../common/tests/js/clock');

const mixinStub = () => ({});

// In the browser localtime.js shares the window with every calendar
// script; load the real production helpers once and mirror them into
// each vm realm so the tests exercise the shared implementation.
const localtimeCtx = loadScripts([
  'workspace/common/static/ui/js/zoned_formatter.js',
  'workspace/common/static/ui/js/localtime.js',
], {
  document: {
    documentElement: { getAttribute: () => null },
    body: {},
    querySelectorAll: () => [],
  },
  MutationObserver: class { observe() {} },
});

function injectTzHelpers(ctx) {
  ctx.wallClockToIso = localtimeCtx.wallClockToIso;
  ctx.isoToWallClock = localtimeCtx.isoToWallClock;
  Object.assign(ctx, clockGlobals());
}

function makeEventsMixin(userTz, extraGlobals = {}) {
  const ctx = loadScripts([
    'workspace/common/static/ui/js/zoned_formatter.js',
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar_events.js',
  ], {
    document: { getElementById: () => null },
    ...extraGlobals,
  });
  ctx.getUserTimeZone = () => userTz;
  injectTzHelpers(ctx);
  return { ctx, mixin: ctx.calendarEventsMixin() };
}

function makeCalendarApp(userTz) {
  const ctx = loadScripts([
    'workspace/common/static/ui/js/zoned_formatter.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar.js',
  ], {
    document: { getElementById: () => null },
localStorage: { getItem: () => null, setItem: () => {} },
    sidebarPreference: sidebarPreferenceStub(),
    matchMedia: () => ({ matches: false, addEventListener: () => {}, addListener: () => {} }),
    calendarCalendarsMixin: mixinStub,
    calendarEventsMixin: mixinStub,
    calendarTasksMixin: mixinStub,
    calendarRecurrenceMixin: mixinStub,
    calendarPollsMixin: mixinStub,
  });
  ctx.getUserTimeZone = () => userTz;
  injectTzHelpers(ctx);
  return ctx.calendarApp();
}

test('agendaByDay groups all-day events on their UTC calendar day', () => {
  const { mixin } = makeEventsMixin('America/Los_Angeles');
  mixin.agenda = {
    ongoing: [],
    events: [
      { uuid: 'a', title: 'All day', start: '2026-08-01T00:00:00Z', is_all_day: true },
    ],
  };
  const groups = mixin.agendaByDay();
  assert.equal(groups.length, 1);
  assert.equal(groups[0].date, '2026-08-01');
  assert.match(groups[0].label, /August 1|1 août/);
  assert.doesNotMatch(groups[0].label, /July 31|31 juillet/);
});

test('agendaByDay groups timed events on the user-timezone day', () => {
  const { mixin } = makeEventsMixin('Asia/Tokyo');
  mixin.agenda = {
    ongoing: [],
    events: [
      { uuid: 'b', title: 'Late call', start: '2026-01-31T20:00:00Z', is_all_day: false },
    ],
  };
  const groups = mixin.agendaByDay();
  // 20:00 UTC on Jan 31 is already Feb 1 in Tokyo.
  assert.equal(groups[0].date, '2026-02-01');
  assert.match(groups[0].label, /February 1|1 février/);
});

test('agendaByDay names tomorrow by the calendar, whatever the length of the day', () => {
  const labels = (now, days) => {
    const { mixin } = makeEventsMixin('Europe/Paris', {
      Date: frozenDate(now),
      getUserLocale: () => 'en-US',
    });
    mixin.agenda = {
      ongoing: [],
      events: days.map((day) => ({ uuid: day, title: 'Call', start: `${day}T10:00:00Z`, is_all_day: false })),
    };
    return Array.from(mixin.agendaByDay(), (group) => group.label);
  };
  // Saturday March 28, 23:30 in Paris: 24 hours later is already Monday.
  assert.deepStrictEqual(
    labels('2026-03-28T22:30:00Z', ['2026-03-28', '2026-03-29', '2026-03-30']),
    ['Today · Saturday, March 28', 'Tomorrow · Sunday, March 29', 'Monday, March 30'],
  );
  // Sunday October 25, 00:30 in Paris: 24 hours later is still Sunday.
  assert.deepStrictEqual(
    labels('2026-10-24T22:30:00Z', ['2026-10-25', '2026-10-26']),
    ['Today · Sunday, October 25', 'Tomorrow · Monday, October 26'],
  );
});

// Counts Intl.DateTimeFormat constructions. Shadows the context's own
// Intl: the script looks the global up on every call, so the count sees
// each constructor invocation.
function countFormatters(ctx) {
  const counter = { built: 0 };
  ctx.Intl = {
    DateTimeFormat: function (...args) {
      counter.built++;
      return new Intl.DateTimeFormat(...args);
    },
  };
  return counter;
}

function timedEvents(count) {
  return Array.from({ length: count }, (_, i) => ({
    uuid: String(i), title: 'Call', start: `2026-01-${String(i % 28 + 1).padStart(2, '0')}T20:00:00Z`, is_all_day: false,
  }));
}

test('agendaByDay builds one day-key formatter per zone, not one per event', () => {
  const { ctx, mixin } = makeEventsMixin('Asia/Tokyo');
  const counter = countFormatters(ctx);
  mixin.agenda = { ongoing: [], events: timedEvents(50) };
  mixin.agendaByDay();
  assert.equal(counter.built, 1);
  mixin.agendaByDay();
  assert.equal(counter.built, 1);
  // All-day events are keyed in UTC: another zone, another cached formatter.
  mixin.agenda = { ongoing: [], events: [{ uuid: 'x', title: 'Off', start: '2026-08-01T00:00:00Z', is_all_day: true }, ...timedEvents(10)] };
  mixin.agendaByDay();
  assert.equal(counter.built, 2);
});

test('panelDateDisplay keeps a single-day all-day event on its day', () => {
  const { mixin } = makeEventsMixin('America/Los_Angeles');
  const app = makeCalendarApp('America/Los_Angeles');
  // panelDateDisplay lives in the events mixin but formats through the
  // root app helpers, exactly like the spread composition at runtime.
  const merged = Object.assign({}, app, mixin, {
    _panelRaw: { start: '2026-08-01', end: '2026-08-02', is_all_day: true },
  });
  const label = merged.panelDateDisplay();
  assert.match(label, /August 1|1 août/);
  assert.doesNotMatch(label, /July 31|31 juillet|August 2|2 août/);
});

test('panel labels read raw instants, not the wall-clock form values', () => {
  const { mixin } = makeEventsMixin('Asia/Vladivostok');
  const app = makeCalendarApp('Asia/Vladivostok');
  const merged = Object.assign({}, app, mixin, {
    // Raw occurrence: 11:42Z = 21:42 in Vladivostok (+10).
    _panelRaw: {
      start: '2026-08-13T11:42:59+00:00',
      end: '2026-08-13T13:12:59+00:00',
      is_all_day: false,
    },
    // The form holds user-zone wall-clock strings for the inputs; feeding
    // them back through the instant formatters double-converts (the
    // regression showed 05:42 for a 21:42 event).
    form: { start: '2026-08-13T21:42', end: '2026-08-13T23:12', all_day: false },
  });
  const axis = merged.panelAxis();
  assert.match(axis.start, /21:42/);
  assert.match(axis.end, /23:12/);
  assert.doesNotMatch(`${axis.start} ${axis.end}`, /05:42|07:42/);
  // Same-day events keep the times on the axis only.
  assert.doesNotMatch(merged.panelDateDisplay(), /21:42|05:42/);
  assert.match(merged.panelDateDisplay(), /August 13|13 ao\xc3\xbbt|13 ao\u00fbt/);
});

function panelWith(fields) {
  const { ctx, mixin } = makeEventsMixin('Europe/Paris');
  const app = makeCalendarApp('Europe/Paris');
  // A vm realm holds the language built-ins only: URL is a web API.
  ctx.URL = URL;
  return Object.assign({}, app, mixin, {
    eventMembers: [], form: {}, _locale: () => 'en-US', ...fields,
  });
}

test('panelAxis names an all-day event instead of inventing midnight', () => {
  const panel = panelWith({ _panelRaw: { start: '2026-08-01', end: '2026-08-02', is_all_day: true } });
  assert.deepStrictEqual({ ...panel.panelAxis() }, { start: 'All day', end: '' });
});

test('panelDuration spans the event and stays quiet for an all-day one', () => {
  const timed = panelWith({
    _panelRaw: { start: '2026-08-13T12:00:00Z', end: '2026-08-13T13:30:00Z', is_all_day: false },
  });
  assert.match(timed.panelDuration(), /1\s*h.*30\s*m/);
  const twoDays = panelWith({
    _panelRaw: { start: '2026-08-13T12:00:00Z', end: '2026-08-15T12:00:00Z', is_all_day: false },
  });
  assert.match(twoDays.panelDuration(), /2\s*d/);
  const allDay = panelWith({ _panelRaw: { start: '2026-08-01', end: '2026-08-02', is_all_day: true } });
  assert.equal(allDay.panelDuration(), '');
});

test('panelGuestSummary counts the answers of accounts, never a guest invited by email', () => {
  const panel = panelWith({
    eventMembers: [
      { key: 'u1', user: { id: 1 }, status: 'accepted' },
      { key: 'u2', user: { id: 2 }, status: 'accepted' },
      { key: 'u3', user: { id: 3 }, status: 'declined' },
      { key: 'u4', user: { id: 4 }, status: 'pending' },
      { key: 'gx', user: null, email: 'x@example.com', status: 'pending' },
    ],
  });
  assert.equal(panel.panelGuestSummary(), '2 going, 1 declined, 1 awaiting');
  assert.equal(panel.panelGuestHeading(), '5 guests');
});

test('panelLocationUrl opens only a web address, never a script', () => {
  const at = location => panelWith({ form: { location } }).panelLocationUrl();
  assert.equal(at('https://meet.example.com/abc'), 'https://meet.example.com/abc');
  assert.equal(at('  http://example.com  '), 'http://example.com/');
  assert.equal(at('javascript:alert(1)'), null);
  assert.equal(at('Room 4B, https://example.com'), null);
  assert.equal(at(''), null);
});

test('personName prefers the full name and falls back to the username', () => {
  const panel = panelWith({});
  assert.equal(panel.personName({ username: 'ada', first_name: 'Ada', last_name: 'Lovelace' }), 'Ada Lovelace');
  assert.equal(panel.personName({ username: 'ada', first_name: '', last_name: '' }), 'ada');
});

test('openCreateModal keeps date-only clicks on their day with verbatim default times', () => {
  const { mixin } = makeEventsMixin('Asia/Vladivostok');
  const app = makeCalendarApp('Asia/Vladivostok');
  const merged = Object.assign({}, app, mixin, {
    showModal: false,
    showPanel: false,
    modalMode: '',
    ownedCalendars: [],
    selectedMembers: [],
    prefs: { defaultAllDay: false },
  });
  // A month-view click hands over a date-only string: the prefill must be
  // that day at 09:00 verbatim, not a converted (shifted) wall clock.
  merged.openCreateModal('2026-08-05', '', false);
  assert.equal(merged.form.start, '2026-08-05T09:00');
  assert.equal(merged.form.end, '2026-08-05T10:00');
});

test('openCreateModal converts real instants to the configured wall clock', () => {
  const { mixin, ctx } = makeEventsMixin('Asia/Vladivostok');
  const app = makeCalendarApp('Asia/Vladivostok');
  const merged = Object.assign({}, app, mixin, {
    showModal: false,
    showPanel: false,
    modalMode: '',
    ownedCalendars: [],
    selectedMembers: [],
    prefs: { defaultAllDay: false },
  });
  // 11:42Z is 21:42 in Vladivostok (+10).
  merged.openCreateModal('2026-08-05T11:42:00Z', '', false);
  assert.equal(merged.form.start, '2026-08-05T21:42');
});

test('applyDuration adds to the user-zone wall clock, not the browser parse', () => {
  const { mixin } = makeEventsMixin('Asia/Vladivostok');
  const app = makeCalendarApp('Asia/Vladivostok');
  const merged = Object.assign({}, app, mixin, {
    form: { start: '2026-08-05T09:00', end: '', all_day: false },
  });
  merged.applyDuration(60);
  assert.equal(merged.form.end, '2026-08-05T10:00');
});

test('applyDuration on all-day events does pure day-label arithmetic', () => {
  const { mixin } = makeEventsMixin('America/Los_Angeles');
  const app = makeCalendarApp('America/Los_Angeles');
  const merged = Object.assign({}, app, mixin, {
    form: { start: '2026-08-05', end: '', all_day: true },
  });
  // The end input names the last covered day: 1 day stays on the start day,
  // 3 days runs through the 7th.
  merged.applyDuration(1440);
  assert.equal(merged.form.end, '2026-08-05');
  assert.equal(merged.activeDuration(), 1440);
  merged.applyDuration(3 * 1440);
  assert.equal(merged.form.end, '2026-08-07');
  assert.equal(merged.activeDuration(), 3 * 1440);
});

test('openCreateModal keeps the last covered day of a multi-day date-only drag', () => {
  const { mixin } = makeEventsMixin('Asia/Vladivostok');
  const app = makeCalendarApp('Asia/Vladivostok');
  const merged = Object.assign({}, app, mixin, {
    showModal: false,
    showPanel: false,
    modalMode: '',
    ownedCalendars: [],
    selectedMembers: [],
    prefs: { defaultAllDay: false },
  });
  // FullCalendar select() hands over an exclusive date-only end.
  merged.openCreateModal('2026-08-05', '2026-08-08', false);
  assert.equal(merged.form.start, '2026-08-05T09:00');
  assert.equal(merged.form.end, '2026-08-07T10:00');
});

function makeModalHarness(tz, extra) {
  const { ctx, mixin } = makeEventsMixin(tz);
  // openViewPanel reads the signed-in user off the body dataset.
  ctx.document.body = { dataset: { userId: '1' } };
  const app = makeCalendarApp(tz);
  return Object.assign({}, app, mixin, {
    showModal: false,
    showPanel: false,
    modalMode: '',
    ownedCalendars: [],
    selectedMembers: [],
    eventMembers: [],
    loadingEvent: false,
    prefs: { defaultAllDay: true },
  }, extra || {});
}

test('an all-day drag prefills the last covered day, not the exclusive end', () => {
  const merged = makeModalHarness('Asia/Vladivostok');
  // FullCalendar select() over Aug 5-7 hands over Aug 8 as the exclusive end.
  merged.openCreateModal('2026-08-05', '2026-08-08', true);
  assert.equal(merged.form.start, '2026-08-05');
  assert.equal(merged.form.end, '2026-08-07');
});

test('editing an all-day event shows the last covered day in the end input', () => {
  const merged = makeModalHarness('America/Los_Angeles');
  // Stored exclusive end: Aug 5 -> Aug 7 covers three days.
  merged.openViewPanel({
    uuid: 'e1',
    calendar: { uuid: 'c1', name: 'Work', color: 'error' },
    title: 'Trip',
    start: '2026-08-05',
    end: '2026-08-08',
    is_all_day: true,
    owner: { id: 1 },
    members: [],
  });
  assert.equal(merged.form.start, '2026-08-05');
  assert.equal(merged.form.end, '2026-08-07');
});

test('a degenerate all-day end never renders a backwards range', () => {
  const merged = makeModalHarness('America/Los_Angeles');
  // An import with DTEND == DTSTART would otherwise show Aug 4 -> Aug 5.
  merged.openViewPanel({
    uuid: 'e2',
    calendar: { uuid: 'c1', name: 'Work', color: 'error' },
    title: 'Legacy',
    start: '2026-08-05',
    end: '2026-08-05',
    is_all_day: true,
    owner: { id: 1 },
    members: [],
  });
  assert.equal(merged.form.end, '2026-08-05');
});

test('all-day form boundaries round-trip the exclusive API end', () => {
  const merged = makeModalHarness('Asia/Vladivostok');
  // A two-day event (Aug 5 through Aug 6) must reach the API as Aug 7 so the
  // grid paints both days instead of one.
  assert.equal(merged._allDayPayloadEnd('2026-08-06'), '2026-08-07');
  assert.equal(merged._allDayFormEnd('2026-08-05', '2026-08-07'), '2026-08-06');
  // Single-day: start and end labels match, the API gets the next day.
  assert.equal(merged._allDayPayloadEnd('2026-08-05'), '2026-08-06');
  // Month rollover stays on pure day labels.
  assert.equal(merged._allDayPayloadEnd('2026-08-31'), '2026-09-01');
  assert.equal(merged._allDayFormEnd('2026-08-30', '2026-09-01'), '2026-08-31');
});

function makeAgenda(tz, extra) {
  const { ctx, mixin } = makeEventsMixin(tz);
  ctx.document.body = { dataset: { userId: '1' } };
  return Object.assign(mixin, {
    ownedCalendars: [{ uuid: 'c1', name: 'Work', color: 'error' }],
    subscribedCalendars: [],
    externalCalendars: [],
  }, extra || {});
}

test('agendaByDay prints a month banner on the first day of each month only', () => {
  const mixin = makeAgenda('UTC');
  mixin.agenda = {
    ongoing: [],
    events: [
      { uuid: 'a', start: '2026-11-29T09:00:00Z', is_all_day: false },
      { uuid: 'b', start: '2026-11-30T09:00:00Z', is_all_day: false },
      { uuid: 'c', start: '2026-12-01T09:00:00Z', is_all_day: false },
    ],
  };
  const banners = Array.from(mixin.agendaByDay(), g => g.monthLabel);
  assert.match(banners[0], /November 2026|novembre 2026/);
  assert.equal(banners[1], null);
  assert.match(banners[2], /December 2026|décembre 2026/);
});

test('agendaEventTimes keeps the end line for a same-day event only', () => {
  const mixin = makeAgenda('Asia/Tokyo');
  const sameDay = mixin.agendaEventTimes({ start: '2026-08-05T01:00:00Z', end: '2026-08-05T02:30:00Z', is_all_day: false });
  assert.equal(sameDay.start, '10:00');
  assert.equal(sameDay.end, '11:30');
  // 14:00Z is 23:00 in Tokyo and 16:00Z is 01:00 the next day there.
  const overnight = mixin.agendaEventTimes({ start: '2026-08-05T14:00:00Z', end: '2026-08-05T16:00:00Z', is_all_day: false });
  assert.equal(overnight.start, '23:00');
  assert.equal(overnight.end, '');
});

test('agendaEventDetails names the last covered day of a multi-day all-day event', () => {
  const mixin = makeAgenda('America/Los_Angeles');
  const owner = { id: 1 };
  // Exclusive end Aug 8: the event runs through Aug 7.
  const details = mixin.agendaEventDetails({
    start: '2026-08-05', end: '2026-08-08', is_all_day: true, calendar: { uuid: 'c1', name: 'Work', color: 'error' }, location: 'Lyon', owner,
  });
  assert.equal(details.length, 3);
  assert.match(details[0], /Aug 7|7 août/);
  assert.deepEqual(details.slice(1), ['Lyon', 'Work']);
  // A single-day all-day event has no end to spell out.
  const single = mixin.agendaEventDetails({
    start: '2026-08-05', end: '2026-08-06', is_all_day: true, calendar: { uuid: 'c1', name: 'Work', color: 'error' }, location: '', owner,
  });
  assert.deepEqual(Array.from(single), ['Work']);
});

test('agendaEventDetails spells out the end of an overnight event and an unanswered invitation', () => {
  const mixin = makeAgenda('Asia/Tokyo');
  const details = mixin.agendaEventDetails({
    start: '2026-08-05T14:00:00Z',
    end: '2026-08-05T16:00:00Z',
    is_all_day: false,
    calendar: { uuid: 'c1', name: 'Work', color: 'error' },
    location: '',
    owner: { id: 2 },
    members: [{ user: { id: 1 }, status: 'pending' }],
  });
  assert.match(details[0], /Aug 6.*01:00|6 août.*01:00/);
  assert.equal(details[1], 'Work');
  assert.equal(details[2], 'Awaiting your reply');
  assert.match(mixin.agendaEventClasses({ calendar: { uuid: 'c1', name: 'Work', color: 'error' }, owner: { id: 2 }, members: [{ user: { id: 1 }, status: 'pending' }] }), /cal-error.*event-pending/);
});

test('agendaByDay puts an event under way on the day the agenda opened', () => {
  const mixin = makeAgenda('Europe/Paris');
  const trip = { uuid: 'trip', start: '2026-08-03', end: '2026-08-06', is_all_day: true };
  const night = { uuid: 'night', start: '2026-08-04T20:00:00Z', end: '2026-08-05T16:00:00Z', is_all_day: false };
  const off = { uuid: 'off', start: '2026-08-05', end: '2026-08-06', is_all_day: true };
  const later = { uuid: 'later', start: '2026-08-05T15:00:00Z', is_all_day: false };
  const next = { uuid: 'next', start: '2026-08-07T09:00:00Z', is_all_day: false };
  mixin.agenda = {
    // 00:30 on the 5th in Paris, still the 4th in UTC.
    openedAt: '2026-08-04T22:30:00Z',
    ongoing: [trip, night],
    seenIds: new Set(['off', 'later', 'next']),
    events: [off, later, next],
  };

  const groups = Array.from(mixin.agendaByDay(), g => [g.date, Array.from(g.events, e => e.uuid)]);

  assert.deepEqual(groups, [
    ['2026-08-05', ['trip', 'off', 'night', 'later']],
    ['2026-08-07', ['next']],
  ]);
});

test('agendaByDay shows an event under way once when a later page lists it', () => {
  const mixin = makeAgenda('Europe/Paris');
  const start = '2026-08-05T07:00:00Z';
  // Two occurrences of one series: only the second was moved to the evening.
  const kept = { uuid: 's', original_start: '2026-08-04T07:00:00Z', start, is_all_day: false };
  const moved = { uuid: 's', original_start: start, start, is_all_day: false };
  mixin.agenda = {
    openedAt: '2026-08-05T08:00:00Z',
    ongoing: [kept, moved],
    events: [{ ...moved, start: '2026-08-05T18:00:00Z' }],
    seenIds: new Set([`s:${start}`]),
  };

  const [day] = mixin.agendaByDay();

  assert.deepEqual(Array.from(day.events, e => [e.original_start, e.start]), [
    ['2026-08-04T07:00:00Z', start],
    [start, '2026-08-05T18:00:00Z'],
  ]);
});

test('agendaEventTimes gives no start time under a later day than the start', () => {
  const mixin = makeAgenda('Asia/Tokyo');
  // 23:00 on the 5th to 01:00 on the 6th in Tokyo.
  const overnight = { start: '2026-08-05T14:00:00Z', end: '2026-08-05T16:00:00Z', is_all_day: false };
  assert.equal(mixin.agendaEventTimes(overnight, '2026-08-05').start, '23:00');
  assert.equal(mixin.agendaEventTimes(overnight, '2026-08-06').start, 'Ongoing');
});
