'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

// ?storage=root|<folder> reopens the storage analysis on page load. Whoever
// made the link wrote it, and the dialog loads the path built from it.
const FOLDER = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';

function loadedFrom(search) {
  const loads = [];
  const ctx = loadScripts(
    ['workspace/common/static/ui/js/uuid.js', 'workspace/files/ui/static/files/ui/js/storage.js'],
    {
      URL,
      URLSearchParams,
      addEventListener() {},
      location: { search, origin: 'https://ws.test', href: `https://ws.test/files${search}` },
    },
  );
  const dialog = ctx.storageAnalysis();
  dialog.$refs = { dialog: { open: true } };
  dialog.$nextTick = (fn) => fn();
  dialog.$ajax = (url) => loads.push(url);
  dialog.init();
  return loads;
}

test('the scope of the URL is analyzed again', () => {
  assert.deepEqual(loadedFrom('?storage=root'), ['/files/storage']);
  assert.deepEqual(loadedFrom(`?storage=${FOLDER}&storage_q=raw`), [`/files/storage/${FOLDER}?q=raw`]);
});

test('a scope that is neither the root nor a uuid loads nothing', () => {
  for (const scope of ['../../elsewhere', '../..//elsewhere.test/', `${FOLDER}/x`, 'x']) {
    assert.deepEqual(loadedFrom(`?storage=${encodeURIComponent(scope)}`), [], scope);
  }
});