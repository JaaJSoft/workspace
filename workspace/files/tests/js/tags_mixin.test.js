'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS, reply } = require('./api');

function makeMixin(extra = {}) {
  const ctx = loadScripts([
    ...API_ERROR_SCRIPTS,
    'workspace/files/ui/static/files/ui/js/tags.js',
  ], {
    getCSRFToken: () => 'token',
    document: { getElementById: () => null },
    ...extra,
  });
  const mixin = ctx.tagsMixin();
  mixin.allTags = [
    { uuid: 'b', name: 'beta', is_favorite: false, file_count: 0 },
    { uuid: 'a', name: 'Alpha', is_favorite: true, file_count: 3 },
    { uuid: 'c', name: 'Gamma', is_favorite: true, file_count: 0 },
    { uuid: 'd', name: 'delta', is_favorite: false, file_count: 1 },
  ];
  return mixin;
}

test('favoriteTags keeps only the favourites, sorted by name', () => {
  const m = makeMixin();
  assert.deepStrictEqual(m.favoriteTags().map((t) => t.uuid), ['a', 'c']);
});

test('filteredManagedTags lists favourites first, then by name, case-insensitively', () => {
  const m = makeMixin();
  assert.deepStrictEqual(m.filteredManagedTags().map((t) => t.uuid), ['a', 'c', 'b', 'd']);
});

test('filteredManagedTags narrows on the query without touching the order', () => {
  const m = makeMixin();
  m.tagManager.query = '  A ';
  assert.deepStrictEqual(m.filteredManagedTags().map((t) => t.uuid), ['a', 'c', 'b', 'd']);
  m.tagManager.query = 'ELT';
  assert.deepStrictEqual(m.filteredManagedTags().map((t) => t.uuid), ['d']);
});

test('unusedTagCount counts the tags with no file', () => {
  const m = makeMixin();
  assert.equal(m.unusedTagCount(), 2);
});

test('tagMergeTargets excludes the tag being merged', () => {
  const m = makeMixin();
  m.tagManager.mergeSource = m.allTags[1];
  assert.deepStrictEqual(m.tagMergeTargets().map((t) => t.uuid), ['c', 'b', 'd']);
});

test('deleteTag drops the tag locally and announces the change', async () => {
  const calls = [];
  const events = [];
  const m = makeMixin({
    fetch: async (url, opts) => {
      calls.push([url, opts.method]);
      return { ok: true, status: 204 };
    },
    AppDialog: { confirm: async () => true },
    CustomEvent: class { constructor(type) { this.type = type; } },
    dispatchEvent: (e) => events.push(e.type),
  });
  await m.deleteTag(m.allTags[0]);
  assert.deepStrictEqual(calls, [['/api/v1/files/tags/b', 'DELETE']]);
  assert.deepStrictEqual(m.allTags.map((t) => t.uuid), ['a', 'c', 'd']);
  assert.deepStrictEqual(events, ['tags-changed']);
});

test('a tag the server refuses to delete stays listed and the manager says why', async () => {
  const m = makeMixin({
    fetch: async () => reply(403, { detail: 'Only the owner of a tag can delete it.' }),
    AppDialog: { confirm: async () => true },
  });

  await m.deleteTag(m.allTags[0]);

  assert.equal(m.tagManager.error, 'Only the owner of a tag can delete it.');
  assert.equal(m.allTags.length, 4);
});

test('a tag change refused without a reason says so in the words of the manager', async () => {
  const m = makeMixin({ fetch: async () => reply(502, null) });

  await m.toggleTagFavorite(m.allTags[0]);

  assert.equal(m.tagManager.error, 'Failed to update the tag.');
});

function taggingMixin(status) {
  const calls = [];
  const m = makeMixin({
    fetch: async (url, opts) => {
      calls.push([opts.method, url, opts.body]);
      return { ok: status < 300, status };
    },
  });
  m.selectedFile = { uuid: 'f1', tags: [{ uuid: 'a', name: 'Alpha' }] };
  return { m, calls };
}

test('toggleFileTag puts a tag the file lacks and takes off one it carries', async () => {
  const { m, calls } = taggingMixin(204);

  await m.toggleFileTag(m.allTags[0]);
  assert.deepStrictEqual(m.selectedFile.tags.map((t) => t.uuid), ['a', 'b']);

  await m.toggleFileTag(m.allTags[1]);
  assert.deepStrictEqual(m.selectedFile.tags.map((t) => t.uuid), ['b']);

  assert.deepStrictEqual(calls, [
    ['PUT', '/api/v1/files/f1/tags/b', undefined],
    ['DELETE', '/api/v1/files/f1/tags/a', undefined],
  ]);
});

test('a tag the server refused to put or take off leaves the chips as they were', async () => {
  const { m } = taggingMixin(403);

  await m.toggleFileTag(m.allTags[0]);
  await m.toggleFileTag(m.allTags[1]);

  assert.deepStrictEqual(m.selectedFile.tags.map((t) => t.uuid), ['a']);
});

test('a merge the server refuses shows the reason given for its target', async () => {
  const m = makeMixin({
    fetch: async () => ({
      ok: false,
      status: 400,
      json: async () => ({ into: ['A tag cannot be merged into itself.'] }),
    }),
  });
  m.tagManager.mergeSource = m.allTags[3];
  m.tagManager.mergeTarget = 'd';

  await m.confirmTagMerge();

  assert.equal(m.tagManager.error, 'A tag cannot be merged into itself.');
  assert.equal(m.allTags.length, 4);
});

test('purging the unused tags drops them once the server did', async () => {
  const calls = [];
  const m = makeMixin({
    fetch: async (url, opts) => { calls.push([opts.method, url]); return { ok: true, status: 204 }; },
    AppDialog: { confirm: async () => true },
    CustomEvent: class { constructor(type) { this.type = type; } },
    dispatchEvent: () => {},
  });

  await m.purgeUnusedTags();

  assert.deepStrictEqual(calls, [['POST', '/api/v1/files/tags/purge-unused']]);
  assert.deepStrictEqual(m.allTags.map((t) => t.uuid), ['a', 'd']);
});

test('the tags are read from the files API', async () => {
  const urls = [];
  const m = makeMixin({
    fetch: async (url) => { urls.push(url); return { ok: true, json: async () => [{ uuid: 'z', name: 'Zed' }] }; },
  });

  await m.loadTags();

  assert.deepStrictEqual(urls, ['/api/v1/files/tags']);
  assert.deepStrictEqual(m.allTags.map((t) => t.uuid), ['z']);
});

test('confirmTagMerge replaces both tags with the merged one the server returns', async () => {
  const bodies = [];
  const m = makeMixin({
    fetch: async (url, opts) => {
      bodies.push([url, JSON.parse(opts.body)]);
      return { ok: true, json: async () => ({ uuid: 'a', name: 'Alpha', is_favorite: true, file_count: 4 }) };
    },
    CustomEvent: class { constructor(type) { this.type = type; } },
    dispatchEvent: () => {},
  });
  m.tagManager.mergeSource = m.allTags[3];
  m.tagManager.mergeTarget = 'a';
  await m.confirmTagMerge();
  assert.deepStrictEqual(bodies, [['/api/v1/files/tags/d/merge', { into: 'a' }]]);
  assert.deepStrictEqual(m.allTags.map((t) => t.uuid), ['b', 'a', 'c']);
  assert.equal(m.allTags.find((t) => t.uuid === 'a').file_count, 4);
  assert.equal(m.tagManager.mergeSource, null);
});
