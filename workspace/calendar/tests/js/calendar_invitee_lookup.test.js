'use strict';

// Contacts are resolved to accounts and guests by the server. The answer
// belongs to the form that asked: never to the one opened after it, and the
// event is not saved without it.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const BOB = { users: [], guests: [{ email: 'bob@x.io', name: 'Bob' }], skipped: [] };
const settled = () => new Promise((resolve) => setImmediate(resolve));

function eventsApp() {
  const calls = [];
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
    fetch: (url) => new Promise((resolve, reject) => calls.push({ url, resolve, reject })),
  });
  ctx.getUserTimeZone = () => 'UTC';
  ctx.wallClockToIso = (value) => `${value}:00Z`;
  const app = Object.assign(ctx.calendarApp(), ctx.calendarEventsMixin(), {
    ownedCalendars: [{ uuid: 'c1' }],
    buildRecurrenceRule: () => '',
    calendar: { refetchEvents() {} },
    refetchAgenda() {},
  });
  app.openCreateModal('2026-03-20', '', false);
  app.form.title = 'Standup';
  return { app, calls };
}

const emails = (app) => Array.from(app.selectedGuests, (g) => g.email);

test('a contact resolved after its form was closed is not added to the next one', async () => {
  const { app, calls } = eventsApp();
  app._inviteFromAddressBook({ persons: ['p1'] });
  app.closeModal();
  app.openCreateModal('2026-03-21', '', false);
  calls[0].resolve({ ok: true, json: async () => BOB });
  await settled();
  assert.deepEqual(emails(app), []);
  assert.equal(app.resolvingInvitees, 0);
});

test('a lookup that fails after its form was closed says nothing on the next one', async () => {
  for (const fail of [
    (call) => call.reject(new TypeError('Failed to fetch')),
    (call) => call.resolve({ ok: false, status: 400, json: async () => ({ detail: 'No.' }) }),
  ]) {
    const { app, calls } = eventsApp();
    app._inviteFromAddressBook({ persons: ['p1'] });
    app.closeModal();
    app.openCreateModal('2026-03-21', '', false);
    fail(calls[0]);
    await settled();
    assert.equal(app.inviteeNotice, '');
  }
});

test('the event is not saved while an invitee is being looked up', async () => {
  const { app, calls } = eventsApp();
  app._inviteFromAddressBook({ persons: ['p1'] });
  app.saveEvent();
  assert.deepEqual(calls.map((c) => c.url), ['/api/v1/events/invitees']);
  calls[0].resolve({ ok: true, json: async () => BOB });
  await settled();
  assert.deepEqual(emails(app), ['bob@x.io']);
  app.saveEvent();
  assert.equal(calls[1].url, '/api/v1/events');
});

test('a lookup that fails lets the event be saved, with the reason on the form', async () => {
  const { app, calls } = eventsApp();
  app._inviteFromAddressBook({ persons: ['p1'] });
  calls[0].reject(new TypeError('Failed to fetch'));
  await settled();
  assert.equal(app.resolvingInvitees, 0);
  assert.notEqual(app.inviteeNotice, '');
});
