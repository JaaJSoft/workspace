'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

const SCRIPT = 'workspace/calendar/ui/static/calendar/ui/js/calendar_calendars.js';

function makeApp(navigator) {
  const alerts = [];
  const ctx = loadScript(SCRIPT, { navigator });
  ctx.AppAlert = {
    success: (msg) => alerts.push(['success', msg]),
    error: (msg) => alerts.push(['error', msg]),
  };
  const app = {
    calendarFeed: { url: 'https://example.test/calendar/feeds/abc.ics' },
    ...ctx.calendarCalendarsMixin(),
  };
  return { app, alerts };
}

test('copying the feed link without a clipboard API reports the failure', () => {
  // navigator.clipboard is undefined outside a secure context (plain HTTP on a LAN address).
  const { app, alerts } = makeApp({});
  assert.doesNotThrow(() => app.copyCalendarFeed());
  assert.deepStrictEqual(alerts.map((a) => Array.from(a)), [['error', 'Failed to copy link']]);
});

test('copying the feed link writes it to the clipboard', async () => {
  const written = [];
  const { app, alerts } = makeApp({
    clipboard: { writeText: (text) => { written.push(text); return Promise.resolve(); } },
  });
  app.copyCalendarFeed();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepStrictEqual(written, ['https://example.test/calendar/feeds/abc.ics']);
  assert.deepStrictEqual(alerts.map((a) => Array.from(a)), [['success', 'Link copied!']]);
});

const LINK_A = 'https://example.test/calendar/feeds/a.ics';
const LINK_B = 'https://example.test/calendar/feeds/b.ics';

// The Edit dialog, with every request waiting for the test to answer it.
function dialogApp() {
  const { app, alerts } = makeApp({});
  const pending = [];
  const ctx = loadScript(SCRIPT, {
    getCSRFToken: () => 'token',
    AppDialog: { confirm: async () => true },
    AppAlert: { error: (msg) => alerts.push(msg) },
    apiErrorFrom: async (resp, fallback) => fallback,
    document: { getElementById: () => null },
    fetch: (url, options = {}) => {
      const request = { method: options.method || 'GET', url, ...Promise.withResolvers() };
      pending.push(request);
      return request.promise;
    },
  });
  Object.assign(app, ctx.calendarCalendarsMixin(), { $nextTick: () => {} });
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  return {
    app,
    alerts,
    open: (uuid) => app.editCalendar({ uuid, name: uuid, color: 'primary' }),
    async answer(method, uuid, reply) {
      const index = pending.findIndex((r) => r.method === method && r.url.includes(`/${uuid}/`));
      const [request] = pending.splice(index, 1);
      if (reply instanceof Error) request.reject(reply);
      else request.resolve(reply);
      await settle();
    },
    settle,
  };
}

const link = (url) => ({ ok: true, status: 200, json: async () => ({ url }) });

test('a link that cannot be read is told apart from no link, and read again on retry', async () => {
  for (const failure of [{ ok: false, status: 502 }, new TypeError('Failed to fetch')]) {
    const { app, open, answer } = dialogApp();
    open('a');
    assert.equal(app.calendarFeed.loading, true);
    await answer('GET', 'a', failure);
    assert.equal(app.calendarFeed.failed, true);
    assert.equal(app.calendarFeed.loading, false);

    app._loadCalendarFeed('a');
    assert.equal(app.calendarFeed.failed, false);
    await answer('GET', 'a', link(LINK_A));
    assert.equal(app.calendarFeed.url, LINK_A);
    assert.equal(app.calendarFeed.failed, false);
  }
});

test('a slow answer about one calendar stays out of the dialog of another', async () => {
  const { app, open, answer, settle } = dialogApp();
  open('a');
  await answer('GET', 'a', link(null));
  app.enableCalendarFeed();
  open('b');
  await answer('GET', 'b', link(null));
  await answer('POST', 'a', link(LINK_A));
  assert.equal(app.calendarFeed.url, null);

  open('a');
  await answer('GET', 'a', link(LINK_A));
  app.disableCalendarFeed();
  await settle();
  open('b');
  await answer('GET', 'b', link(LINK_B));
  await answer('DELETE', 'a', { ok: true, status: 204 });
  assert.equal(app.calendarFeed.url, LINK_B);
});

test('a link created while its dialog was reopened shows, whatever the read found', async () => {
  const { app, open, answer } = dialogApp();
  open('a');
  await answer('GET', 'a', link(null));
  app.enableCalendarFeed();
  open('a');
  await answer('POST', 'a', link(LINK_A));
  // Read before the link was created: with it, the dialog would offer to
  // create one, and revoke this one without a warning.
  await answer('GET', 'a', link(null));

  assert.equal(app.calendarFeed.url, LINK_A);
  assert.equal(app.calendarFeed.loading, false);
});
