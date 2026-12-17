'use strict';

// Signing out posts to /logout. The pages the service worker kept for
// offline use are the user's: they go with the session, before the sign out
// reaches the server, while the offline page and the static files stay. A
// page still on its way when the sign out happens goes too.

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

const ORIGIN = 'https://example.test';

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

// Lets every pending callback of the worker run.
async function settle() {
  for (let i = 0; i < 10; i += 1) await new Promise((done) => setTimeout(done, 0));
}

function loadServiceWorker(cachedPaths, { cacheFails = false } = {}) {
  const listeners = {};
  const cached = new Set(cachedPaths.map((path) => `${ORIGIN}${path}`));
  const sent = [];
  // A response the test hands out itself, by URL; any other is a page at once.
  const pendingFetches = new Map();
  const pendingPuts = [];
  let holdPuts = false;
  const cache = {
    keys: async () => Array.from(cached, (url) => new Request(url)),
    delete: async (request) => cached.delete(request.url),
    put: async (request) => {
      if (holdPuts) {
        const write = deferred();
        pendingPuts.push(write);
        await write.promise;
      }
      cached.add(request.url);
    },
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
      // Whatever is left in the cache by the time the request goes out.
      sent.push({ url: request.url, cachedThen: Array.from(cached) });
      if (request.method === 'POST') {
        return new Response(null, { status: 302, headers: { Location: '/login' } });
      }
      const held = pendingFetches.get(request.url);
      if (held) await held.promise;
      return new Response('<html></html>', {
        status: 200,
        headers: { 'Content-Type': 'text/html', 'Cache-Control': 'private, no-cache' },
      });
    },
    self: {
      location: new URL(`${ORIGIN}/sw.js?v=1.2.3`),
      addEventListener(type, fn) { listeners[type] = fn; },
      incomingFiles: { put: async () => '' },
    },
  });
  return {
    listeners,
    cached,
    sent,
    holdFetch(path) {
      const held = deferred();
      pendingFetches.set(`${ORIGIN}${path}`, held);
      return held;
    },
    holdPuts() { holdPuts = true; },
    pendingPuts,
  };
}

function dispatchFetch(listeners, request) {
  let responded = null;
  listeners.fetch({ request, respondWith: (response) => { responded = response; } });
  return responded;
}

function signOut(listeners) {
  return dispatchFetch(listeners, new Request(`${ORIGIN}/logout`, { method: 'POST' }));
}

// A navigation's request: a Request built here cannot have the navigate mode.
function navigate(listeners, path) {
  return dispatchFetch(listeners, {
    url: `${ORIGIN}${path}`, method: 'GET', mode: 'navigate', headers: new Headers(),
  });
}

test('signing out drops the pages kept offline before the server hears of it', async () => {
  const { listeners, sent } = loadServiceWorker([
    '/files/01a28308-e680-776d-bb00-1c8475929c9b',
    '/mail',
    '/offline',
    '/static/css/app.css',
  ]);

  const response = await signOut(listeners);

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
  const sw = loadServiceWorker(['/mail'], { cacheFails: true });

  const response = await signOut(sw.listeners);

  assert.equal(response.status, 302);
  assert.equal(sw.sent.length, 1);
});

test('a page asked for before the sign out is not kept when it lands after it', async () => {
  // Another tab still loading its page while this one signs out.
  const sw = loadServiceWorker(['/offline']);
  const late = sw.holdFetch('/mail');
  const page = navigate(sw.listeners, '/mail');

  await signOut(sw.listeners);
  late.resolve();
  await page;
  await settle();

  assert.deepStrictEqual(Array.from(sw.cached), [`${ORIGIN}/offline`]);
});

test('a page being written when the sign out starts is dropped once written', async () => {
  const sw = loadServiceWorker(['/offline']);
  sw.holdPuts();
  await navigate(sw.listeners, '/mail');
  await settle();
  assert.equal(sw.pendingPuts.length, 1);

  const signingOut = signOut(sw.listeners);
  await settle();
  sw.pendingPuts[0].resolve();
  await signingOut;
  await settle();

  assert.deepStrictEqual(Array.from(sw.cached), [`${ORIGIN}/offline`]);
});

test('the pages of the next session are kept for offline use again', async () => {
  const sw = loadServiceWorker(['/offline']);
  await signOut(sw.listeners);

  await navigate(sw.listeners, '/files');
  await settle();

  assert.ok(sw.cached.has(`${ORIGIN}/files`));
});
