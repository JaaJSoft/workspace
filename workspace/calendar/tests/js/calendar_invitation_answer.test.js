'use strict';

// Answering an invitation from the event panel: a refused or lost request
// is told to the invitee, who can answer again, and leaves the answer shown
// as it was.
const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

function makeApp(reply) {
  const alerts = [];
  const ctx = loadScripts([
    'workspace/core/static/core/js/user_settings.js',
    'workspace/common/static/ui/js/zoned_formatter.js',
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar_events.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar.js',
  ], {
    getCSRFToken: () => 'token',
    fetch: () => (reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply)),
    AppAlert: { error: (message) => alerts.push(message) },
    document: { getElementById: () => null, body: { dataset: { userId: '1' } } },
    localStorage: { getItem: () => null, setItem: () => {} },
    sidebarPreference: sidebarPreferenceStub(),
    matchMedia: () => ({ matches: false, addEventListener: () => {} }),
    calendarCalendarsMixin: () => ({}),
    calendarTasksMixin: () => ({}),
    calendarRecurrenceMixin: () => ({}),
    calendarPollsMixin: () => ({}),
    location: { pathname: '/calendar', search: '' },
    navHistory: { push() {}, replace() {}, returnTo() { return false; } },
    URLSearchParams,
  });
  const app = ctx.calendarApp();
  app.calendar = { refetchEvents() {} };
  app.refetchAgenda = () => {};
  app.form = { uuid: '01a22e6d-ff23-709d-9901-495569ca3e00' };
  app._panelRaw = {};
  app.eventMembers = [{ user: { id: 1 }, status: 'pending' }];
  app.myInviteStatus = 'pending';
  return { app, alerts };
}

test('an accepted answer shows on the panel and raises no alert', async () => {
  const { app, alerts } = makeApp({ ok: true, status: 204 });
  await app.respondToInvitation('accepted');
  assert.equal(app.myInviteStatus, 'accepted');
  assert.equal(app.eventMembers[0].status, 'accepted');
  assert.equal(alerts.length, 0);
});

test('a refused or lost answer is told and leaves the panel as it was', async () => {
  for (const reply of [{ ok: false, status: 500 }, new TypeError('offline')]) {
    const { app, alerts } = makeApp(reply);
    await app.respondToInvitation('accepted');
    assert.equal(app.myInviteStatus, 'pending');
    assert.equal(app.eventMembers[0].status, 'pending');
    assert.deepEqual(alerts, ['Could not send your answer. Please try again.']);
  }
});

test('an answer the server refuses says why, and leaves the panel as it was', async () => {
  const { app, alerts } = makeApp({ ok: false, status: 403, json: async () => ({ detail: 'Not invited.' }) });
  await app.respondToInvitation('accepted');
  assert.equal(app.myInviteStatus, 'pending');
  assert.equal(app.eventMembers[0].status, 'pending');
  assert.deepEqual(alerts, ['Not invited.']);
});

test('an answer that lands late leaves alone the event opened meanwhile', async () => {
  const reply = Promise.withResolvers();
  const { app } = makeApp(reply.promise);
  app._panelRaw = { uuid: 'a', original_start: null };

  const answering = app.respondToInvitation('accepted');
  app._panelRaw = { uuid: 'b', original_start: null };
  app.myInviteStatus = null;
  app.eventMembers = [{ user: { id: 1 }, status: 'declined' }];
  reply.resolve({ ok: true, status: 204 });
  await answering;

  assert.equal(app.myInviteStatus, null);
  assert.equal(app.eventMembers[0].status, 'declined');
});
