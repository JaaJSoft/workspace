'use strict';

// What a star or a pin asks of the listing once the server took it: its own
// rows placed again, never the whole listing, and once more when a render
// of the listing was already on its way.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS, reply } = require('./api');

// `rendering` names the part of the page alpine-ajax is rendering again: it
// marks the target of a request aria-busy for as long as the request runs.
function makeBrowser(answer, { rendering = null } = {}) {
  const alerts = [];
  const events = [];
  const listeners = { window: {}, document: {} };
  const listenOn = (where) => ({
    addEventListener: (type, handler, options) => {
      (listeners[where][type] ||= []).push({ handler, once: Boolean(options && options.once) });
    },
    removeEventListener: (type, handler) => {
      listeners[where][type] = (listeners[where][type] || []).filter((known) => known.handler !== handler);
    },
  });
  const part = (id) => ({
    id,
    dataset: {},
    getAttribute: (name) => (name === 'aria-busy' && rendering === id ? 'true' : null),
  });
  const ctx = loadScripts([
    ...API_ERROR_SCRIPTS,
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    'workspace/files/ui/static/files/ui/js/browser.js',
  ], {
    tagsMixin: () => ({}),
    propertiesPanelMixin: () => ({}),
    document: {
      ...listenOn('document'),
      getElementById: (id) => (['folder-browser', 'listing-body'].includes(id) ? part(id) : null),
      querySelector: () => ({ toggleAttribute() {} }),
    },
    ...listenOn('window'),
    CSS: { escape: String },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    // What the page announces: the type, and the uuids when it names some.
    dispatchEvent: (event) => {
      const uuids = event.detail && event.detail.uuids;
      events.push(uuids ? [event.type, Array.from(uuids)] : [event.type]);
      return true;
    },
    getCSRFToken: () => 'token',
    AppAlert: { error: (message) => alerts.push(message), warning() {}, success() {} },
    fetch: async () => answer,
  });
  const fire = (where, type, event = {}) => {
    const known = listeners[where][type] || [];
    listeners[where][type] = known.filter((listener) => !listener.once);
    known.forEach((listener) => listener.handler(event));
  };
  return { browser: ctx.fileBrowser(), alerts, events, fire };
}

const PLACED = (...uuids) => ['refresh-listing', uuids];
const SIDEBAR = ['pinned-folders-changed'];

test('a star has the listing place its own item again', async () => {
  const { browser, events } = makeBrowser(reply(200, []));

  await browser.toggleFavorite('a', false);

  assert.deepEqual(events, [SIDEBAR, PLACED('a')]);
});

test('stars on a selection name the items of that selection', async () => {
  const { browser, events } = makeBrowser(reply(200, []));

  await browser.bulkToggleFavorite(['a', 'b'], true);

  assert.deepEqual(events.slice(0, 2), [SIDEBAR, PLACED('a', 'b')]);
});

test('a pin has the listing place its own item again', async () => {
  const { browser, events } = makeBrowser(reply(200, []));

  await browser.togglePin('a', false);

  assert.deepEqual(events, [SIDEBAR, PLACED('a')]);
});

test('a star the server refuses says why and places nothing', async () => {
  const { browser, alerts, events } = makeBrowser(reply(403, { detail: 'Not yours to star.' }));

  await browser.toggleFavorite('a', false);

  assert.deepEqual(alerts, ['Not yours to star.']);
  assert.deepEqual(events, []);
});

test('rows placed while the listing is rendered again are placed once more when it lands', async () => {
  // That render read its rows before the star: it lands over the one just placed.
  const { browser, events, fire } = makeBrowser(reply(200, []), { rendering: 'listing-body' });

  await browser.toggleFavorite('a', false);
  assert.deepEqual(events, [SIDEBAR, PLACED('a')]);

  // Another part of the listing merging is not that render.
  fire('document', 'ajax:merged', { target: { id: 'listing-footer' } });
  assert.equal(events.length, 2);

  fire('document', 'ajax:merged', { target: { id: 'listing-body' } });
  assert.deepEqual(events, [SIDEBAR, PLACED('a'), PLACED('a')]);

  // Once: the next render read the rows as they are now.
  fire('document', 'ajax:merged', { target: { id: 'listing-body' } });
  assert.equal(events.length, 3);
});

test('rows placed while the whole browser is rendered again wait for the new one', async () => {
  const { browser, events, fire } = makeBrowser(reply(200, []), { rendering: 'folder-browser' });

  await browser.toggleFavorite('a', false);
  fire('window', 'folder-browser-replaced');
  fire('window', 'folder-browser-replaced');

  assert.deepEqual(events, [SIDEBAR, PLACED('a'), PLACED('a')]);
});

test('a listing at rest places a starred item once', async () => {
  const { browser, events, fire } = makeBrowser(reply(200, []));

  await browser.toggleFavorite('a', false);
  fire('document', 'ajax:merged', { target: { id: 'listing-body' } });
  fire('window', 'folder-browser-replaced');

  assert.deepEqual(events, [SIDEBAR, PLACED('a')]);
});

test('a refresh that names no row waits for nothing', () => {
  const { browser, events, fire } = makeBrowser(reply(200, []), { rendering: 'listing-body' });

  browser.refreshFolderBrowser();
  fire('document', 'ajax:merged', { target: { id: 'listing-body' } });

  assert.deepEqual(events, [['refresh-listing']]);
});

// --- A whole listing ---------------------------------------------------------

test('a star on a whole listing renders its loaded rows again, naming none', async () => {
  const { browser, events, alerts } = makeBrowser(reply(204, null));

  await browser.bulkToggleFavorite({ uuids: ['f1'], count: 1200, query: { folder: 'f' } }, true);

  assert.deepEqual(events, [SIDEBAR, ['refresh-listing'], ['clear-file-selection']]);
  assert.deepEqual(alerts, []);
});

test('a whole listing the server refuses to mark changes nothing', async () => {
  const { browser, events, alerts } = makeBrowser(reply(403, { detail: 'One or more items cannot be marked.' }));

  await browser.bulkToggleFavorite({ uuids: ['f1'], count: 1200, query: { folder: 'f' } }, true);

  assert.deepEqual(alerts, ['One or more items cannot be marked.']);
  assert.deepEqual(events, [['clear-file-selection']]);
});
