'use strict';

// A user who never picked a zone is listed in UTC by the server, whatever
// zone the browser runs in. The browser is pinned west of UTC, where its day
// ends hours before the UTC one. Set before any Date is built.
process.env.TZ = 'America/New_York';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

function makeApp() {
  const ctx = loadScripts([
    'workspace/common/static/ui/js/zoned_formatter.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar_events.js',
  ], {
    document: { getElementById: () => null },
    // <html> carries no data-timezone when none is stored.
    getUserTimeZone: () => undefined,
    URLSearchParams,
  });
  return ctx.calendarEventsMixin();
}

test('the browser zone is pinned to New York', () => {
  assert.equal(new Date('2026-03-04T02:00:00Z').getDate(), 3);
});

test('with no zone stored the resume point counts days as the server does, in UTC', () => {
  // 21:00 on the 3rd in New York is the 4th in UTC, where the list from
  // that instant no longer takes in the all-day event of the 3rd.
  const events = [
    { uuid: 'third', original_start: null, start: '2026-03-03', is_all_day: true },
    { uuid: 'evening', original_start: null, start: '2026-03-04T02:00:00Z', is_all_day: false },
  ];

  const resume = makeApp()._agendaResume(events, '2026-03-03T12:00:00Z');

  assert.deepEqual({ ...resume }, { start: '2026-03-04T02:00:00Z', offset: 1 });
});
