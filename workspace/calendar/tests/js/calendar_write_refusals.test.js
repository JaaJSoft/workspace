'use strict';

// A write the server refuses says why in a toast, and leaves the modal or the
// panel as it was: the event or calendar is still there to correct or retry.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const EVENT = '0190a2b4-0000-7000-8000-00000000000a';

// What base.html loads on every page, ahead of the calendar scripts.
const API_ERRORS = ['workspace/common/static/ui/js/uuid.js', 'workspace/common/static/ui/js/api_errors.js'];

const refusal = (status, body) => ({ ok: false, status, json: async () => body });

function eventsApp(reply) {
  const alerts = [];
  const requests = [];
  const mixinStub = () => ({});
  const ctx = loadScripts([
    ...API_ERRORS,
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
    AppDialog: { confirm: async () => true, error: async () => {} },
    AppAlert: { error: (message) => alerts.push(message) },
    fetch: async (url, options = {}) => {
      requests.push([options.method || 'GET', url]);
      return reply instanceof Error ? Promise.reject(reply) : reply;
    },
  });
  ctx.getUserTimeZone = () => 'UTC';
  ctx.wallClockToIso = (value) => `${value}:00Z`;
  const app = Object.assign(ctx.calendarApp(), ctx.calendarEventsMixin());
  let closed = 0;
  Object.assign(app, {
    calendar: { refetchEvents() {} },
    refetchAgenda() {},
    closePanel() { closed += 1; },
    modalMode: 'create',
    showModal: true,
    selectedMembers: [],
    selectedGuests: [],
    buildRecurrenceRule: () => '',
    _panelRaw: {},
    form: {
      uuid: EVENT,
      title: 'Standup',
      start: '2026-03-20T09:00',
      end: '2026-03-20T10:00',
      all_day: false,
      calendar_id: 'c1',
      description: '',
      location: '',
    },
  });
  return { app, ctx, alerts, requests, closed: () => closed };
}

test('an event the server refuses keeps the modal open and says why', async () => {
  const { app, alerts } = eventsApp(refusal(400, { calendar: ['This item does not exist or is out of your reach.'] }));

  await app.saveEvent();

  assert.deepEqual(alerts, ['This item does not exist or is out of your reach.']);
  assert.equal(app.showModal, true);
  assert.equal(app.saving, false);
});

test('an event save that gets no answer says it could not save', async () => {
  for (const reply of [refusal(500, null), new TypeError('Failed to fetch')]) {
    const { app, alerts } = eventsApp(reply);

    await app.saveEvent();

    assert.deepEqual(alerts, ['Could not save.']);
    assert.equal(app.showModal, true);
    assert.equal(app.saving, false);
  }
});

test('an event the server will not delete stays on the panel, and the toast says why', async () => {
  const { app, alerts, closed } = eventsApp(refusal(403, { detail: 'You do not have permission to perform this action.' }));

  await app.deleteEvent();

  assert.deepEqual(alerts, ['You do not have permission to perform this action.']);
  assert.equal(closed(), 0);
  assert.equal(app.deleting, false);
});

test('an occurrence the server will not delete stays on the panel, and the toast says why', async () => {
  const { app, alerts, requests, closed } = eventsApp(refusal(400, { original_start: ['No occurrence starts then.'] }));
  app._panelRaw = { is_recurring: true, original_start: '2026-03-20T09:00:00Z' };
  app.openScopeDialog = async () => 'this';

  await app.deleteEvent();

  assert.equal(requests[0][0], 'DELETE');
  assert.deepEqual(alerts, ['No occurrence starts then.']);
  assert.equal(closed(), 0);
  assert.equal(app.deleting, false);
});

test('an event delete that gets no answer says it could not delete', async () => {
  const { app, alerts, closed } = eventsApp(new TypeError('Failed to fetch'));

  await app.deleteEvent();

  assert.deepEqual(alerts, ['Could not delete the event.']);
  assert.equal(closed(), 0);
});

test('invitees the server will not resolve leave the list alone, and the notice says why', async () => {
  const { app } = eventsApp(refusal(400, { lists: ['This item does not exist or is out of your reach.'] }));

  await app.addInvitee({ detail: { item: { kind: 'list', list: { uuid: 'l1' } } } });

  assert.equal(app.inviteeNotice, 'This item does not exist or is out of your reach.');
  assert.deepEqual(app.selectedMembers, []);
});

function calendarsApp(reply) {
  const alerts = [];
  const ctx = loadScripts([...API_ERRORS, 'workspace/calendar/ui/static/calendar/ui/js/calendar_calendars.js'], {
    getCSRFToken: () => 'token',
    AppDialog: { confirm: async () => true },
    AppAlert: { error: (message) => alerts.push(message) },
    fetch: async () => (reply instanceof Error ? Promise.reject(reply) : reply),
    setTimeout: () => {},
  });
  const app = {
    ...ctx.calendarCalendarsMixin(),
    ownedCalendars: [{ uuid: 'c1', name: 'Work', color: 'primary' }],
    externalCalendars: [{ uuid: 'x1', name: 'Holidays', color: 'info' }],
    visibleCalendars: { c1: true, x1: true },
    calendarColors: ['primary'],
    calendarModalMode: 'create',
    calendarForm: { uuid: null, name: 'Home', color: 'primary' },
    showCalendarModal: true,
    externalForm: { name: '', url: 'https://example.org/feed.ics', color: 'primary' },
    showExternalModal: true,
    savingCalendar: false,
    savingExternal: false,
    syncingExternal: {},
    calendar: null,
    refetchAgenda() {},
    _saveVisibility() {},
  };
  return { app, alerts };
}

test('an external calendar the remote refuses stays in the form, and says why', async () => {
  const { app, alerts } = calendarsApp(refusal(400, { detail: 'This address does not answer with a calendar.' }));

  await app.saveExternalCalendar();

  assert.deepEqual(alerts, ['This address does not answer with a calendar.']);
  assert.equal(app.showExternalModal, true);
  assert.deepEqual(app.externalCalendars.map((c) => c.uuid), ['x1']);
  assert.equal(app.savingExternal, false);
});

test('a calendar the server refuses keeps the modal open and says why', async () => {
  const { app, alerts } = calendarsApp(refusal(400, { name: ['Ensure this field has no more than 100 characters.'] }));

  await app.saveCalendar();

  assert.deepEqual(alerts, ['Ensure this field has no more than 100 characters.']);
  assert.equal(app.showCalendarModal, true);
  assert.equal(app.savingCalendar, false);
});

test('a calendar the server will not delete stays in the list, and the toast says why', async () => {
  const { app, alerts } = calendarsApp(refusal(409, { detail: 'Your last calendar cannot be deleted.' }));

  await app.deleteCalendar(app.ownedCalendars[0]);

  assert.deepEqual(alerts, ['Your last calendar cannot be deleted.']);
  assert.deepEqual(app.ownedCalendars.map((c) => c.uuid), ['c1']);
});

test('an external calendar the server will not remove stays in the list, and the toast says why', async () => {
  const { app, alerts } = calendarsApp(refusal(404, { detail: 'Not found.' }));

  await app.deleteExternalCalendar(app.externalCalendars[0]);

  assert.deepEqual(alerts, ['Not found.']);
  assert.deepEqual(app.externalCalendars.map((c) => c.uuid), ['x1']);
});

test('what gets deleted is the event the confirmation named', async () => {
  for (const recurring of [false, true]) {
    const { app, ctx, requests, closed } = eventsApp({ ok: true, status: 204 });
    const slot = '2026-03-20T09:00:00Z';
    app._panelRaw = { uuid: EVENT, is_recurring: recurring, original_start: recurring ? slot : null };
    // Another event takes the panel over while the dialog is open.
    const moveOn = () => {
      app._panelRaw = { uuid: 'other', is_recurring: recurring, original_start: '2026-04-01T09:00:00Z' };
      app.form = { ...app.form, uuid: 'other' };
    };
    app.openScopeDialog = async () => { moveOn(); return 'this'; };
    ctx.AppDialog.confirm = async () => { moveOn(); return true; };

    await app.deleteEvent();

    const url = new URL(requests[0][1], 'http://x');
    assert.equal(url.pathname, `/api/v1/events/${EVENT}`);
    assert.equal(url.searchParams.get('original_start'), recurring ? slot : null);
    assert.equal(closed(), 0, 'the other event stays on the panel');
  }
});

test('deleting the event on the panel closes it', async () => {
  const { app, closed } = eventsApp({ ok: true, status: 204 });
  app._panelRaw = { uuid: EVENT, is_recurring: false, original_start: null };

  await app.deleteEvent();

  assert.equal(closed(), 1);
});

test('a calendar action that gets no answer says it failed', async () => {
  const actions = {
    'Could not delete the calendar.': (app) => app.deleteCalendar(app.ownedCalendars[0]),
    'Could not remove the calendar.': (app) => app.deleteExternalCalendar(app.externalCalendars[0]),
    'Could not sync the calendar.': (app) => app.syncExternalCalendar(app.externalCalendars[0]),
    'Could not create the link': (app) => app.enableCalendarFeed(),
    'Could not turn off the link': (app) => app.disableCalendarFeed(),
  };
  for (const [message, act] of Object.entries(actions)) {
    const { app, alerts } = calendarsApp(new TypeError('Failed to fetch'));
    app.calendarForm = { uuid: 'c1', name: 'Work', color: 'primary' };
    app.calendarFeed = { loading: false, busy: false, failed: false, url: 'https://example.test/feed.ics' };

    await act(app);

    assert.deepEqual(alerts, [message]);
    assert.equal(app.ownedCalendars.length, 1);
    assert.equal(app.externalCalendars.length, 1);
    assert.equal(app.calendarFeed.busy, false);
    assert.equal(app.calendarFeed.url, 'https://example.test/feed.ics');
  }
});
