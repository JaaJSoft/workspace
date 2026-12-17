'use strict';

// Signing out posts to /logout. The pages the service worker kept for
// offline use are the user's: they go with the session, before the sign out
// reaches the server, while the offline page and the static files stay.

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

const ORIGIN = 'https://example.test';

function loadServiceWorker(cachedPaths, { cacheFails = false } = {}) {
  const listeners = {};
  const cached = new Set(cachedPaths.map((path) => `${ORIGIN}${path}`));
  const sent = [];
  const cache = {
    keys: async () => Array.from(cached, (url) => new Request(url)),
    delete: async (request) => cached.delete(request.url),
  };
  loadScript('workspace/core/static/sw.js', {
    URL,
    Request,
    Response,
    console: { warn() {} },
    importScripts() {},
    caches: {
      open: async () => {
        if (cacheFails) throw new Error('storage unavailable');
        return cache;
      },
    },
    fetch: async (request) => {
      // Whatever is left in the cache by the time the sign out goes out.
      sent.push({ url: request.url, cachedThen: Array.from(cached) });
      return new Response(null, { status: 302, headers: { Location: '/login' } });
    },
    self: {
      location: new URL(`${ORIGIN}/sw.js?v=1.2.3`),
      addEventListener(type, fn) { listeners[type] = fn; },
      incomingFiles: { put: async () => '' },
    },
  });
  return { listeners, cached, sent };
}

function dispatchFetch(listeners, request) {
  let responded = null;
  listeners.fetch({ request, respondWith: (response) => { responded = response; } });
  return responded;
}

test('signing out drops the pages kept offline before the server hears of it', async () => {
  const { listeners, sent } = loadServiceWorker([
    '/files/01a28308-e680-776d-bb00-1c8475929c9b',
    '/mail',
    '/offline',
    '/static/css/app.css',
  ]);

  const response = await dispatchFetch(
    listeners, new Request(`${ORIGIN}/logout`, { method: 'POST' }),
  );

  assert.equal(response.status, 302);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].url, `${ORIGIN}/logout`);
  assert.deepStrictEqual(
    sent[0].cachedThen.sort(),
    [`${ORIGIN}/offline`, `${ORIGIN}/static/css/app.css`],
  );
});

test('a sign out still goes out when the cache cannot be opened', async () => {
  // A browser that refuses the cache (storage evicted, private mode).
  const { listeners, sent } = loadServiceWorker(['/mail'], { cacheFails: true });

  const response = await dispatchFetch(
    listeners, new Request(`${ORIGIN}/logout`, { method: 'POST' }),
  );

  assert.equal(response.status, 302);
  assert.equal(sent.length, 1);
});
