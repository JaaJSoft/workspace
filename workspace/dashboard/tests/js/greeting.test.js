'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const SENTENCES = {
  night: 'Night %(name)s',
  morning: 'Morning %(name)s',
  afternoon: 'Afternoon %(name)s',
  evening: 'Evening %(name)s',
};

/** The greeting read at `instant` by a user whose zone is `zone`. */
function greet(instant, zone, name = 'Alice') {
  const ctx = loadScript('workspace/dashboard/static/dashboard/js/greeting.js', {
    getUserTimeZone: () => zone,
    Date: class extends Date {
      constructor() { super(instant); }
    },
  });
  return ctx.dashboardGreeting(SENTENCES, name);
}

test('each part of the day starts on its hour', () => {
  const expected = {
    '00:00': 'Night Alice',
    '04:59': 'Night Alice',
    '05:00': 'Morning Alice',
    '11:59': 'Morning Alice',
    '12:00': 'Afternoon Alice',
    '17:59': 'Afternoon Alice',
    '18:00': 'Evening Alice',
    '23:59': 'Evening Alice',
  };
  for (const [time, greeting] of Object.entries(expected)) {
    assert.equal(greet(`2026-11-28T${time}:00Z`, 'UTC'), greeting, time);
  }
});

test('the hour is the one of the configured zone', () => {
  const instant = '2026-11-28T21:00:00Z';
  assert.equal(greet(instant, 'UTC'), 'Evening Alice');
  assert.equal(greet(instant, 'Asia/Tokyo'), 'Morning Alice');
  assert.equal(greet(instant, 'America/New_York'), 'Afternoon Alice');
});

test('the name lands in the sentence as it is', () => {
  assert.equal(greet('2026-11-28T09:00:00Z', 'UTC', "Zoé <O'Neil>"), "Morning Zoé <O'Neil>");
});
