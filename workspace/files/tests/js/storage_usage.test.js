'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

// The sidebar's storage figures follow what the page does and what the stream
// tells it, one request for a burst.
function mount() {
  const listeners = {};
  const timers = new Map();
  let nextTimer = 0;
  const ctx = loadScripts(
    ['workspace/files/ui/static/files/ui/js/browser.js', 'workspace/files/ui/static/files/ui/js/storage.js'],
    {
      addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
      document: { addEventListener() {} },
      setTimeout: (fn) => { timers.set(++nextTimer, fn); return nextTimer; },
      clearTimeout: (id) => timers.delete(id),
    },
  );
  const requests = [];
  const usage = ctx.storageUsage();
  const answers = [];
  usage.$ajax = (url, options) => {
    requests.push([url, options.target]);
    return new Promise((resolve) => answers.push(resolve));
  };
  usage.init();
  return {
    requests,
    answer: async () => {
      answers.shift()();
      await new Promise(setImmediate);
    },
    fire: (type) => (listeners[type] || []).forEach((fn) => fn({ detail: {} })),
    settle: () => {
      const pending = [...timers.values()];
      timers.clear();
      pending.forEach((fn) => fn());
    },
  };
}

for (const type of [
  'sse:files.file.created',
  'sse:files.file.updated',
  'sse:files.file.moved',
  'sse:files.file.trashed',
  'sse:files.file.restored',
  'sse:files.file.deleted',
  'sse:reconnect',
  'uploaded-files-changed',
  'file-operation-finished',
]) {
  test(`${type} reads the figures again`, () => {
    const page = mount();
    page.fire(type);
    page.settle();
    assert.deepEqual(page.requests, [['/files/storage/usage', 'storage-usage']]);
  });
}

test('a burst costs one request', () => {
  const page = mount();
  for (let i = 0; i < 20; i += 1) page.fire('sse:files.file.created');
  page.fire('file-operation-finished');
  page.settle();
  assert.equal(page.requests.length, 1);
});

test('a change during a request is read by one more', async () => {
  const page = mount();
  page.fire('sse:files.file.created');
  page.settle();
  page.fire('sse:files.file.created');
  page.settle();
  page.fire('sse:files.file.trashed');
  page.settle();
  assert.equal(page.requests.length, 1);
  await page.answer();
  assert.equal(page.requests.length, 2);
  await page.answer();
  assert.equal(page.requests.length, 2);
});
