'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { frozenDate } = require('./frozen_date');
const { loadScripts } = require('./loader');

function docStub(tzAttr, lang = '', timeFormat = null) {
  const attrs = { 'data-timezone': tzAttr, 'data-time-format': timeFormat };
  return {
    documentElement: {
      lang,
      getAttribute: (n) => attrs[n] ?? null,
    },
    body: {},
    querySelectorAll: () => [],
  };
}

class ObserverStub {
  observe() {}
}

function load(tzAttr, timeFormat = null, extraGlobals = {}) {
  return loadScripts(['workspace/common/static/ui/js/zoned_formatter.js', 'workspace/common/static/ui/js/localtime.js'], {
    document: docStub(tzAttr, 'en', timeFormat),
    MutationObserver: ObserverStub,
    ...extraGlobals,
  });
}

test('getUserTimeZone reads the html attribute', () => {
  assert.equal(load('Asia/Tokyo').getUserTimeZone(), 'Asia/Tokyo');
});

test('getUserTimeZone is undefined without the attribute', () => {
  assert.equal(load(null).getUserTimeZone(), undefined);
});

test('userTzDayKey resolves the day in the user timezone', () => {
  const ctx = load('Asia/Tokyo');
  // 20:00 UTC on Jan 31 is already Feb 1 in Tokyo.
  assert.equal(ctx.userTzDayKey(new Date('2026-01-31T20:00:00Z')), '2026-02-01');
});

function mkEl(iso, mode) {
  return {
    attrs: { datetime: iso },
    dataset: { localtime: mode },
    getAttribute(n) { return this.attrs[n]; },
    textContent: '',
  };
}

function convert(ctx, el) {
  ctx.convertLocaltimes({ querySelectorAll: () => [el] });
  return el.textContent;
}

test('convertLocaltimes formats times in the user timezone', () => {
  const ctx = load('Asia/Tokyo');
  // 20:00Z = 05:00 in Tokyo
  assert.match(convert(ctx, mkEl('2026-01-31T20:00:00Z', 'time')), /05:00/);
});

test('times read on a 24h clock unless the user picked 12h', () => {
  // 19:23 UTC = 04:23 the next morning in Tokyo; 07:23 UTC = 16:23.
  const morning = mkEl('2026-01-31T19:23:00Z', 'time');
  const afternoon = mkEl('2026-01-31T07:23:00Z', 'time');
  const midnight = mkEl('2026-01-31T15:05:00Z', 'time');

  const ctx24 = load('Asia/Tokyo');
  assert.equal(ctx24.getUserTimeFormat(), '24h');
  assert.equal(convert(ctx24, morning), '04:23');
  assert.equal(convert(ctx24, afternoon), '16:23');
  assert.equal(convert(ctx24, midnight), '00:05');

  const ctx12 = load('Asia/Tokyo', '12h');
  assert.equal(ctx12.getUserTimeFormat(), '12h');
  assert.match(convert(ctx12, morning), /^4:23\sAM$/);
  assert.match(convert(ctx12, afternoon), /^4:23\sPM$/);
  assert.match(convert(ctx12, midnight), /^12:05\sAM$/);
});

test('the clock holds whatever the interface language', () => {
  const ctx = loadScripts(['workspace/common/static/ui/js/zoned_formatter.js', 'workspace/common/static/ui/js/localtime.js'], {
    document: docStub('UTC', 'fr', '12h'),
    MutationObserver: ObserverStub,
  });
  assert.match(convert(ctx, mkEl('2026-01-31T19:23:00Z', 'time')), /^7:23\sPM$/);
});

test('date mode crosses the day boundary in the user timezone', () => {
  const ctx = load('Asia/Tokyo');
  // 20:00 UTC on Jan 31 is already Feb 1 in Tokyo.
  assert.match(convert(ctx, mkEl('2026-01-31T20:00:00Z', 'date')), /Feb 1|1 févr/);
});

test('date mode labels the current day Today and the previous day Yesterday', () => {
  const ctx = loadAt('2026-08-05T20:00:00Z', 'Asia/Tokyo');
  // 20:00 UTC on Aug 5 is already Aug 6 in Tokyo.
  assert.equal(convert(ctx, mkEl('2026-08-05T20:00:00Z', 'date')), 'Today');
  assert.equal(convert(ctx, mkEl('2026-08-04T20:00:00Z', 'date')), 'Yesterday');
  assert.equal(convert(ctx, mkEl('2026-08-03T20:00:00Z', 'date')), 'Aug 4');
});

function loadAt(iso, tzAttr) {
  return load(tzAttr, null, { Date: frozenDate(iso) });
}

test('Yesterday is the previous day after the 23 hours of the spring change', () => {
  // Monday March 30, 00:30 in Paris: 24 hours earlier is still Saturday.
  const ctx = loadAt('2026-03-29T22:30:00Z', 'Europe/Paris');
  assert.equal(convert(ctx, mkEl('2026-03-29T10:00:00Z', 'date')), 'Yesterday');
  assert.equal(convert(ctx, mkEl('2026-03-28T10:00:00Z', 'date')), 'Mar 28');
});

test('Yesterday is the previous day at the end of the 25 hours of the autumn change', () => {
  // Sunday October 25, 23:30 in Paris: 24 hours earlier is the same day.
  const ctx = loadAt('2026-10-25T22:30:00Z', 'Europe/Paris');
  assert.equal(convert(ctx, mkEl('2026-10-25T10:00:00Z', 'date')), 'Today');
  assert.equal(convert(ctx, mkEl('2026-10-24T10:00:00Z', 'date')), 'Yesterday');
});

test('a date of another year carries its year, one of the current year does not', () => {
  const ctx = loadAt('2026-08-05T12:00:00Z', 'Europe/Paris');
  assert.equal(convert(ctx, mkEl('2023-02-05T12:00:00Z', 'date')), 'Feb 5, 2023');
  assert.equal(convert(ctx, mkEl('2026-02-05T12:00:00Z', 'date')), 'Feb 5');
  assert.equal(convert(ctx, mkEl('2027-02-05T12:00:00Z', 'date')), 'Feb 5, 2027');
  for (const mode of ['datetime', 'smart']) {
    assert.match(convert(ctx, mkEl('2023-02-05T12:00:00Z', mode)), /^Feb 5, 2023\b.*13:00$/);
    assert.match(convert(ctx, mkEl('2026-02-05T12:00:00Z', mode)), /^Feb 5\b(?!.*2026).*13:00$/);
  }
});

test('the year compared is the one of the user timezone', () => {
  // 20:00 UTC on Dec 31 is already 2026 in Tokyo, and still 2025 in New York.
  const newYear = '2025-12-31T20:00:00Z';
  assert.equal(convert(loadAt('2026-08-05T12:00:00Z', 'Asia/Tokyo'), mkEl(newYear, 'date')), 'Jan 1');
  assert.equal(convert(loadAt('2026-08-05T12:00:00Z', 'America/New_York'), mkEl(newYear, 'date')), 'Dec 31, 2025');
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

function dateEls(count) {
  return Array.from({ length: count }, (_, i) => mkEl(`2026-01-${String(i % 28 + 1).padStart(2, '0')}T20:00:00Z`, 'date'));
}

test('date labels build one day-key formatter per zone, not one per element', () => {
  let zone = 'Asia/Tokyo';
  const ctx = loadScripts(['workspace/common/static/ui/js/zoned_formatter.js', 'workspace/common/static/ui/js/localtime.js'], {
    document: { ...docStub(null), documentElement: { getAttribute: (n) => (n === 'data-timezone' ? zone : null) } },
    MutationObserver: ObserverStub,
  });
  const counter = countFormatters(ctx);

  ctx.convertLocaltimes({ querySelectorAll: () => dateEls(50) });
  assert.equal(counter.built, 1);
  assert.equal(ctx.userTzDayKey(new Date('2026-01-31T20:00:00Z')), '2026-02-01');
  assert.equal(counter.built, 1);

  // The zone is part of the key: another zone gets its own formatter, once.
  zone = 'America/New_York';
  ctx.convertLocaltimes({ querySelectorAll: () => dateEls(50) });
  assert.equal(counter.built, 2);
  // 03:00 UTC on Feb 1 is still Jan 31 in New York.
  assert.equal(ctx.userTzDayKey(new Date('2026-02-01T03:00:00Z')), '2026-01-31');
  assert.equal(counter.built, 2);
});

test('without a configured zone the day-key formatter is rebuilt every time', () => {
  // The browser zone binds at construction and can change while the page
  // is open (a laptop crossing a border), so that one must not be cached.
  const ctx = load(null);
  const counter = countFormatters(ctx);
  ctx.userTzDayKey(new Date());
  ctx.userTzDayKey(new Date());
  assert.equal(counter.built, 2);
});

test('smart mode falls back to a dated label across day boundaries', () => {
  const ctx = load('Asia/Tokyo');
  assert.match(convert(ctx, mkEl('2026-01-31T20:00:00Z', 'smart')), /Feb 1|1 févr/);
});

test('full mode renders date and time in the user timezone', () => {
  const ctx = load('Asia/Tokyo');
  const label = convert(ctx, mkEl('2026-01-31T20:00:00Z', 'full'));
  assert.match(label, /Feb 1, 2026|1 févr\. 2026/);
  assert.match(label, /05:00/);
});

test('wallClockToIso resolves wall-clock times in the given zone', () => {
  const ctx = load('Europe/Paris');
  assert.equal(ctx.wallClockToIso('2026-08-05T10:00', 'Europe/Paris'), '2026-08-05T08:00:00.000Z');
  assert.equal(ctx.wallClockToIso('2026-01-05T10:00', 'Europe/Paris'), '2026-01-05T09:00:00.000Z');
});

test('wallClockToIso resolves the DST spring-forward gap forward', () => {
  const ctx = load('Europe/Paris');
  // 02:30 local does not exist on 2026-03-29; it resolves to summer time.
  assert.equal(ctx.wallClockToIso('2026-03-29T02:30', 'Europe/Paris'), '2026-03-29T01:30:00.000Z');
});

test('wallClockToIso resolves the spring-forward gap forward west of UTC too', () => {
  const ctx = load('America/New_York');
  // 02:30 does not exist on 2026-03-08 in New York; it is 03:30 EDT.
  assert.equal(ctx.wallClockToIso('2026-03-08T02:30', 'America/New_York'), '2026-03-08T07:30:00.000Z');
});

test('wallClockToIso date-only means midnight in the zone', () => {
  const ctx = load('Europe/Paris');
  assert.equal(ctx.wallClockToIso('2026-08-05', 'Europe/Paris'), '2026-08-04T22:00:00.000Z');
});

test('isoToWallClock renders the wall clock of the given zone', () => {
  const ctx = load('Asia/Tokyo');
  assert.equal(ctx.isoToWallClock('2026-08-05T08:00:00Z', 'Europe/Paris'), '2026-08-05T10:00');
});

test('wall-clock round-trip is stable across the fall-back day', () => {
  const ctx = load('Europe/Paris');
  const iso = ctx.wallClockToIso('2026-10-25T05:30', 'Europe/Paris');
  assert.equal(ctx.isoToWallClock(iso, 'Europe/Paris'), '2026-10-25T05:30');
});

function loadLocalized(lang, extraGlobals = {}) {
  return loadScripts(['workspace/common/static/ui/js/zoned_formatter.js', 'workspace/common/static/ui/js/localtime.js'], {
    document: docStub('Europe/Paris', lang),
    MutationObserver: ObserverStub,
    ...extraGlobals,
  });
}

test('getUserLocale is the interface language', () => {
  assert.equal(loadLocalized('fr').getUserLocale(), 'fr');
});

test('getUserLocale narrows the language to the browser regional variant', () => {
  const ctx = loadLocalized('fr', { navigator: { languages: ['en-GB', 'fr-CA', 'fr'] } });
  assert.equal(ctx.getUserLocale(), 'fr-CA');
});

test('getUserLocale ignores browser languages of another language', () => {
  const ctx = loadLocalized('en', { navigator: { languages: ['fr-FR'] } });
  assert.equal(ctx.getUserLocale(), 'en');
});

test('getUserLocale falls back to the browser default without a lang attribute', () => {
  assert.equal(loadLocalized('').getUserLocale(), undefined);
});

test('dates are formatted in the interface language', () => {
  const ctx = loadLocalized('fr');
  assert.match(convert(ctx, mkEl('2025-02-01T12:00:00Z', 'date')), /^1 févr/);
});

test('Today and Yesterday go through the translation catalog', () => {
  const catalog = { Today: 'Aujourd’hui', Yesterday: 'Hier' };
  const ctx = loadLocalized('fr', {
    gettext: (msgid) => catalog[msgid] || msgid,
    Date: frozenDate('2026-08-05T12:00:00Z'),
  });
  assert.equal(convert(ctx, mkEl('2026-08-05T12:00:00Z', 'date')), 'Aujourd’hui');
  assert.equal(convert(ctx, mkEl('2026-08-04T12:00:00Z', 'date')), 'Hier');
});
