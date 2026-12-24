'use strict';

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

// The README above the listing is rendered again only when the footer, which
// comes with every refresh, names another one (listing_footer.html,
// data-readme-version).

function makeTable(shown) {
  const calls = [];
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/table.js', {
    _filePrefsCache: {},
    URL,
    location: { href: 'http://x/files/f1?q=a&until=c' },
  });
  const table = ctx.fileTableWithView();
  const readme = shown === null ? null : { dataset: { version: shown } };
  table._root = { querySelector: (selector) => (selector === '#folder-readme' ? readme : null) };
  table.$ajax = (url, options) => {
    calls.push([url, JSON.parse(JSON.stringify(options))]);
    return Promise.resolve();
  };
  return { table, calls };
}

const footer = (readmeVersion) => ({ dataset: { total: '1', readmeVersion } });

test('a refresh that names the README on screen leaves it alone', () => {
  const { table, calls } = makeTable('r1:aa');
  table._readSummary(footer('r1:aa'));
  assert.deepEqual(calls, []);
});

for (const [change, shown, named] of [
  ['edited', 'r1:aa', 'r1:bb'],
  ['added', '', 'r1:aa'],
  ['removed', 'r1:aa', ''],
]) {
  test(`a README ${change} is rendered again, and nothing else`, () => {
    const { table, calls } = makeTable(shown);
    table._readSummary(footer(named));
    assert.deepEqual(calls, [['/files/f1?q=a', { targets: ['folder-readme'], focus: false }]]);
  });
}

test('a page without the box asks for nothing', () => {
  const { table, calls } = makeTable(null);
  table._readSummary(footer('r1:aa'));
  assert.deepEqual(calls, []);
});
