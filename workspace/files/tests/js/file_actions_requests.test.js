'use strict';

// What the shared file helpers send to the files API, and what they make of
// its answers: a list read to its last page, a selection changed whole, a
// save that names the version it was built on.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS, listPage, reply } = require('./api');

const FILE_ACTIONS = [...API_ERROR_SCRIPTS, 'workspace/files/ui/static/files/ui/js/file_actions.js'];

function load(fetchImpl) {
  const requests = [];
  const saved = [];
  const ctx = loadScripts(FILE_ACTIONS, {
    document: { getElementById: () => null },
    CustomEvent: class {
      constructor(type, options) {
        this.type = type;
        this.detail = options.detail;
      }
    },
    dispatchEvent: (event) => {
      if (event.type === 'file-content-saved') saved.push(event.detail.uuid);
    },
    getCSRFToken: () => 'token',
    URLSearchParams,
    fetch: async (url, options = {}) => {
      requests.push({ method: options.method || 'GET', url, headers: options.headers || {}, body: options.body });
      return fetchImpl(url, options, requests.length);
    },
  });
  return { actions: ctx.fileActions, requests, saved };
}

const sentJson = (request) => JSON.parse(request.body);
const uuids = (count, prefix = 'u') => Array.from({ length: count }, (_, i) => `${prefix}${i}`);

// ── listAll ─────────────────────────────────────────────

test('a list is read page after page until the server says it has no more', async () => {
  const pages = [listPage(uuids(1000).map((uuid) => ({ uuid })), true), listPage([{ uuid: 'last' }], false)];
  const { actions, requests } = load(async () => pages.shift());

  const rows = await actions.listAll({ parent: 'folder-a', node_type: 'file' });

  assert.equal(rows.length, 1001);
  assert.equal(rows.at(-1).uuid, 'last');
  assert.deepEqual(requests.map((r) => r.url), [
    '/api/v1/files?parent=folder-a&node_type=file&limit=1000&offset=0',
    '/api/v1/files?parent=folder-a&node_type=file&limit=1000&offset=1000',
  ]);
});

test('a short folder costs one request', async () => {
  const { actions, requests } = load(async () => listPage([{ uuid: 'a' }]));

  const rows = await actions.listAll({ parent: 'none', scope: 'mine' });

  assert.deepEqual(Array.from(rows, (row) => row.uuid), ['a']);
  assert.equal(requests.length, 1);
});

test('an empty page ends the list even when the header claims more', async () => {
  const { actions, requests } = load(async () => listPage([], true));

  assert.equal((await actions.listAll({})).length, 0);
  assert.equal(requests.length, 1);
});

test('a refused page rejects the whole list instead of answering half of it', async () => {
  const pages = [listPage([{ uuid: 'a' }], true), reply(503, { detail: 'Busy' })];
  const { actions } = load(async () => pages.shift());

  await assert.rejects(actions.listAll({ parent: 'folder-a' }));
});

// ── batch marks ─────────────────────────────────────────

test('favorites, pins and sensitive marks each go through one batch', async () => {
  const { actions, requests } = load(async () => reply(200, []));

  assert.deepEqual(Array.from(await actions.setFavorite(['a', 'b'], true)), ['a', 'b']);
  await actions.setFavorite(['a'], false);
  await actions.setPinned(['f'], true);
  await actions.setPinned(['f'], false);
  await actions.setSensitive(['a'], true);
  await actions.setSensitive(['a'], false);

  assert.ok(requests.every((r) => r.method === 'POST' && r.url === '/api/v1/files/batch'));
  assert.equal(requests[0].headers['X-CSRFToken'], 'token');
  assert.deepEqual(requests.map(sentJson), [
    { action: 'favorite', uuids: ['a', 'b'] },
    { action: 'unfavorite', uuids: ['a'] },
    { action: 'pin', uuids: ['f'] },
    { action: 'unpin', uuids: ['f'] },
    { action: 'edit', uuids: ['a'], data: { is_sensitive: true } },
    { action: 'edit', uuids: ['a'], data: { is_sensitive: false } },
  ]);
});

test('a refused batch rejects with the reason the server gave', async () => {
  const { actions } = load(async () => reply(403, { detail: 'One or more items cannot be marked.' }));
  await assert.rejects(actions.setFavorite(['a', 'b'], true), /One or more items cannot be marked\./);

  const pins = load(async () => reply(400, { uuids: ['Only folders can be pinned.'] }));
  await assert.rejects(pins.actions.setPinned(['a'], true), /Only folders can be pinned\./);
});

test('a selection larger than a batch takes goes in slices', async () => {
  const { actions, requests } = load(async () => reply(200, []));
  const selection = uuids(2300);

  const done = await actions.setFavorite(selection, true);

  assert.deepEqual(requests.map((r) => sentJson(r).uuids.length), [1000, 1000, 300]);
  assert.deepEqual(Array.from(done), selection);
});

test('a slice refused after another went through rejects, and says how far the selection got', async () => {
  // Resolved, it would read as the whole selection to a caller that only
  // handles success.
  const { actions } = load(async (url, options, call) => (call === 1 ? reply(200, []) : reply(403, { detail: 'No.' })));
  const selection = uuids(1500);

  const error = await actions.setSensitive(selection, true).then(() => null, (refusal) => refusal);

  assert.equal(error.message, 'No.');
  assert.deepEqual(Array.from(error.done), selection.slice(0, 1000));
});

test('a batch naming rows that are gone counts them rather than naming them', async () => {
  const { actions } = load(async () => reply(400, {
    uuids: ['Item 0190a7c2-5b1e-7c3d-9e4f-0a1b2c3d4e5f does not exist or is out of your reach.'],
  }));

  await assert.rejects(actions.setFavorite(['a'], true), /^Error: 1 item no longer exists or is out of your reach\.$/);
});

test('a batch refused without a reason leaves the wording to its caller', async () => {
  const { actions } = load(async () => reply(502, null));

  const error = await actions.setFavorite(['a'], true).then(() => null, (refusal) => refusal);

  assert.equal(error.message, '');
  assert.deepEqual(Array.from(error.done), []);
});

// The browser's own words for a lost request are English: the caller's
// translated sentence says it instead.
const unreachable = async () => { throw new TypeError('Failed to fetch'); };

test('a batch that never reached the server leaves the wording to its caller', async () => {
  const { actions } = load(async (url, options, call) => (call === 1 ? reply(200, []) : unreachable()));
  const selection = uuids(1500);

  const error = await actions.setFavorite(selection, true).then(() => null, (failure) => failure);

  assert.equal(error.message, '');
  assert.deepEqual(Array.from(error.done), selection.slice(0, 1000));
});

test('a rename or a folder creation that never reached the server says the action failed', async () => {
  const { actions } = load(unreachable);

  await assert.rejects(actions.renameItem('f1', 'Docs'), /^Error: Failed to rename$/);
  await assert.rejects(actions.createFolder('Docs', null), /^Error: Failed to create folder$/);
  await assert.rejects(actions.createGroupFolder(9, 'Team'), /^Error: Failed to create group folder$/);
});

// ── saving an editor ────────────────────────────────────

test('a save replaces the content and names the version it was built on', async () => {
  const { actions, requests } = load(async () => reply(200, { content_hash: 'new' }));

  const response = await actions.saveContent('f1', '# Title', 'text/markdown', 'abc123');

  assert.equal(response.status, 200);
  assert.equal(requests[0].method, 'PUT');
  assert.equal(requests[0].url, '/api/v1/files/f1/content');
  assert.equal(requests[0].body, '# Title');
  assert.deepEqual({ ...requests[0].headers }, {
    'Content-Type': 'text/markdown',
    'If-Match': '"abc123"',
    'X-CSRFToken': 'token',
  });
});

test('a save tells the page only once it landed', async () => {
  for (const [status, told] of [[200, ['f1']], [412, []], [423, []]]) {
    const { actions, saved } = load(async () => reply(status, {}));
    await actions.saveContent('f1', 'text', 'text/plain', 'abc');
    assert.deepEqual(saved, told);
  }
});

test('a file never hashed is saved under an empty precondition, not under none', async () => {
  const { actions, requests } = load(async () => reply(200, {}));

  await actions.saveContent('f1', 'text', 'text/plain', '');

  assert.equal(requests[0].headers['If-Match'], '""');
});

test('a stale or locked save hands its status back to the editor', async () => {
  const stale = load(async () => reply(412, { detail: 'Changed.', content_hash: 'other' }));
  assert.equal((await stale.actions.saveContent('f1', 'x', 'text/plain', 'abc')).status, 412);

  const locked = load(async () => reply(423, { detail: 'Locked.', locked_by: { username: 'ann' } }));
  assert.equal((await locked.actions.saveContent('f1', 'x', 'text/plain', 'abc')).status, 423);
});

// ── refusals ────────────────────────────────────────────

test('a refused rename or folder creation rejects with the field message', async () => {
  const { actions } = load(async () => reply(400, { name: ['A folder with this name already exists.'] }));

  await assert.rejects(actions.renameItem('f1', 'Docs'), /A folder with this name already exists\./);
  await assert.rejects(actions.createFolder('Docs', null), /A folder with this name already exists\./);
});

test('a group folder refused for its group says why', async () => {
  const { actions } = load(async () => reply(400, { group: ['This item does not exist or is out of your reach.'] }));

  await assert.rejects(actions.createGroupFolder(9, 'Team'), /out of your reach/);
});

test('a refusal without a body falls back to the action wording', async () => {
  const { actions } = load(async () => ({ ok: false, status: 500, json: async () => { throw new Error('no body'); } }));

  await assert.rejects(actions.renameItem('f1', 'Docs'), /Failed to rename/);
});

test('an archive of a selection is asked from the download route', async () => {
  const alerts = [];
  const ctx = loadScripts(FILE_ACTIONS, {
    document: { getElementById: () => null },
    getCSRFToken: () => 'token',
    setTimeout: () => 1,
    clearTimeout: () => {},
    AppAlert: { error: (message) => alerts.push(message) },
    fetch: async (url, options) => {
      alerts.push(`${options.method} ${url} ${options.body}`);
      return reply(400, { uuids: ['Unknown file.'] });
    },
  });

  await ctx.fileActions.downloadArchive(['a', 'b']);

  assert.deepEqual(alerts, ['POST /api/v1/files/download {"uuids":["a","b"]}', 'Unknown file.']);
});

// ── a whole listing, named by its query ─────────────────

const LISTING = { folder: 'f', q: 'report', exclude: ['x'] };

test('a mark on a whole listing is one batch naming its query', async () => {
  const { actions, requests } = load(async () => reply(204, null));

  const done = await actions.setFavorite({ query: LISTING, count: 31250 }, true);
  await actions.setSensitive({ query: LISTING }, false);

  assert.deepEqual(Array.from(done), []);
  assert.ok(requests.every((r) => r.method === 'POST' && r.url === '/api/v1/files/batch'));
  assert.deepEqual(requests.map(sentJson), [
    { action: 'favorite', query: LISTING },
    { action: 'edit', query: LISTING, data: { is_sensitive: false } },
  ]);
});

test('a refused batch on a listing rejects with the reason, and nothing done', async () => {
  const { actions } = load(async () => reply(400, { query: ['Only folders can be pinned.'] }));

  const error = await actions.setPinned({ query: LISTING }, true).then(() => null, (refusal) => refusal);

  assert.equal(error.message, 'Only folders can be pinned.');
  assert.deepEqual(Array.from(error.done), []);
});

test('what a batch may do is asked for a listing or for rows', async () => {
  const answer = { count: 31250, actions: [{ id: 'delete' }] };
  const { actions, requests } = load(async () => reply(200, answer));

  assert.deepEqual(await actions.fetchBatchActions({ uuids: ['a'], count: 31250, query: LISTING }), answer);
  await actions.fetchBatchActions({ uuids: ['a', 'b'], count: 2 });

  assert.ok(requests.every((r) => r.method === 'POST' && r.url === '/api/v1/files/batch/available-actions'));
  assert.deepEqual(requests.map(sentJson), [{ query: LISTING }, { uuids: ['a', 'b'] }]);
});

test('a refused or lost question about a batch answers nothing', async () => {
  const refused = load(async () => reply(400, { query: { folder: ['Out of reach.'] } }));
  assert.equal(await refused.actions.fetchBatchActions({ query: LISTING }), null);

  const offline = load(async () => { throw new TypeError('Failed to fetch'); });
  assert.equal(await offline.actions.fetchBatchActions({ query: LISTING }), null);
});

test('an archive of a whole listing names its query', async () => {
  const sent = [];
  const ctx = loadScripts(FILE_ACTIONS, {
    document: { getElementById: () => null },
    getCSRFToken: () => 'token',
    setTimeout: () => 1,
    clearTimeout: () => {},
    AppAlert: { error: (message) => sent.push(message) },
    fetch: async (url, options) => {
      sent.push(`${options.method} ${url} ${options.body}`);
      return reply(400, { query: { folder: ['Out of reach.'] } });
    },
  });

  await ctx.fileActions.downloadArchive({ query: { folder: 'f' }, count: 1200 });
  await ctx.fileActions.downloadArchive({ query: { folder: 'f' }, count: 0 });

  assert.deepEqual(sent, ['POST /api/v1/files/download {"query":{"folder":"f"}}', 'Out of reach.']);
});
