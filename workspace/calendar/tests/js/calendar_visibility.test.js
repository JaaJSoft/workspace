'use strict';

// Which calendars the grid and the agenda show is a per-browser choice,
// kept in localStorage. An external calendar added from another device or
// the API shows up ticked, and one the user unticked stays unticked.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const CALENDARS = [
  { uuid: 'work', is_owned: true, is_external: false },
  { uuid: 'team', is_owned: false, is_external: false },
  { uuid: 'holidays', is_owned: true, is_external: true },
];

function storage(entries = {}) {
  const items = new Map(Object.entries(entries).map(([key, value]) => [key, JSON.stringify(value)]));
  return {
    getItem: (key) => (items.has(key) ? items.get(key) : null),
    setItem: (key, value) => { items.set(key, String(value)); },
    read: (key) => (items.has(key) ? JSON.parse(items.get(key)) : null),
  };
}

function openPage(localStorage, calendars = CALENDARS) {
  const ctx = loadScripts([
    'workspace/common/static/ui/js/zoned_formatter.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar.js',
  ], {
    document: {
      getElementById: (id) => (
        id === 'calendars-data' ? { textContent: JSON.stringify(calendars) } : null
      ),
    },
    localStorage,
    addEventListener: () => {},
    sidebarPreference: sidebarPreferenceStub(),
    matchMedia: () => ({ matches: false, addEventListener: () => {} }),
    calendarCalendarsMixin: () => ({}),
    calendarEventsMixin: () => ({}),
    calendarTasksMixin: () => ({}),
    calendarRecurrenceMixin: () => ({}),
    calendarPollsMixin: () => ({}),
  });
  const app = ctx.calendarApp();
  app.$watch = () => {};
  app.$nextTick = () => {};
  app.init();
  return app;
}

function ticked(app) {
  return Object.keys(app.visibleCalendars).filter((uuid) => app.visibleCalendars[uuid]).sort();
}

test('an external calendar added elsewhere shows up ticked', () => {
  // The browser saved its choice before the feed was added from a phone.
  const store = storage({ calendarVisible: ['work', 'team'], calendarExternalSeen: [] });

  const app = openPage(store);

  assert.deepEqual(ticked(app), ['holidays', 'team', 'work']);
  assert.deepEqual(store.read('calendarVisible').sort(), ['holidays', 'team', 'work']);
  assert.deepEqual(store.read('calendarExternalSeen'), ['holidays']);
});

test('an external calendar the user unticked stays unticked', () => {
  const store = storage({ calendarVisible: ['work', 'team', 'holidays'] });
  const app = openPage(store);
  app.refetchAgenda = () => {};
  app.toggleCalendarVisibility('holidays');

  const reopened = openPage(store);

  assert.deepEqual(ticked(reopened), ['team', 'work']);
});

test('a choice saved before the list of external calendars was kept ticks them once', () => {
  // Saved by an earlier version, which only kept the ticked calendars.
  const store = storage({ calendarVisible: ['work'] });

  const app = openPage(store);
  assert.deepEqual(ticked(app), ['holidays', 'work']);
  app.refetchAgenda = () => {};
  app.toggleCalendarVisibility('holidays');

  assert.deepEqual(ticked(openPage(store)), ['work']);
});

test('a calendar of someone else keeps the choice saved', () => {
  // Only external calendars are ticked on arrival: a calendar left out of
  // the saved ones was unticked here.
  const store = storage({ calendarVisible: ['work'], calendarExternalSeen: ['holidays'] });

  assert.deepEqual(ticked(openPage(store)), ['work']);
});

test('with nothing saved every calendar is ticked', () => {
  assert.deepEqual(ticked(openPage(storage())), ['holidays', 'team', 'work']);
});
