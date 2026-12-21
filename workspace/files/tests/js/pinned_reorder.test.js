'use strict';

// Dropping a pinned folder on another one saves the new order of the sidebar.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS } = require('./api');

function makeSection(answer) {
  const requests = [];
  const alerts = [];
  const items = ['a', 'b', 'c'].map((uuid) => ({
    dataset: { pinnedUuid: uuid },
    after() {},
    before() {},
  }));
  const ctx = loadScripts([
    ...API_ERROR_SCRIPTS,
    'workspace/files/ui/static/files/ui/js/file_actions.js',
    'workspace/files/ui/static/files/ui/js/pinned.js',
  ], {
    document: {
      getElementById: (id) => (id === 'pinned-folders-list' ? { querySelectorAll: () => items } : null),
      addEventListener: () => {},
      querySelector: () => null,
    },
    addEventListener: () => {},
    matchMedia: () => ({ matches: false, addEventListener: () => {} }),
    sidebarPreference: { initial: () => false, save: () => {} },
    getCSRFToken: () => 'token',
    AppAlert: { error: (message) => alerts.push(message) },
    fetch: async (url, options) => {
      requests.push([options.method, url, JSON.parse(options.body)]);
      return answer;
    },
  });
  const section = ctx.pinnedFoldersSection();
  let reloaded = 0;
  section.refreshPinnedSection = () => { reloaded += 1; };
  return { section, requests, alerts, reloads: () => reloaded };
}

test('a pinned folder dropped on another sends the whole order, by uuid', async () => {
  const { section, requests, reloads } = makeSection({ ok: true, status: 204 });
  section.draggingPinned = 'c';

  await section.onPinnedDrop({}, 'a');

  assert.deepEqual(requests, [['POST', '/api/v1/files/pinned/reorder', { uuids: ['c', 'a', 'b'] }]]);
  assert.equal(reloads(), 0);
});

test('an order the server refuses puts the sidebar back as the server has it, and says so', async () => {
  const { section, reloads, alerts } = makeSection({ ok: false, status: 400, json: async () => ({}) });
  section.draggingPinned = 'a';

  await section.onPinnedDrop({}, 'c');

  assert.equal(reloads(), 1);
  assert.deepEqual(alerts, ['Failed to reorder pinned folders']);
});
