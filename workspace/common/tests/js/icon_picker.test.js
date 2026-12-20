'use strict';

// The shared icon picker (icon_picker.js): which item a choice is saved on
// when the picker moves to another item before its save goes out.

const assert = require('node:assert/strict');
const { test, beforeEach, afterEach, mock } = require('node:test');
const { loadScript } = require('./loader');

function makePicker() {
  const sent = [];
  const saved = [];
  const ctx = loadScript('workspace/common/static/ui/js/icon_picker.js', {
    getCSRFToken: () => 'token',
    // Resolved at call time, so the test's mocked timers drive the script.
    setTimeout: (...args) => setTimeout(...args),
    clearTimeout: (id) => clearTimeout(id),
    fetch: async (url, init) => {
      sent.push({ url, body: JSON.parse(init.body) });
      return { ok: true };
    },
  });
  const picker = ctx.iconPicker('a', 'folder', 'text-warning', '/api/v1/files/', (icon, color, uuid) => {
    saved.push({ uuid, icon, color });
  });
  picker.updatePreviewIcon = () => {};
  return { picker, sent, saved };
}

// Lets the pending fetch continuations run.
async function settle() {
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
}

beforeEach(() => mock.timers.enable({ apis: ['setTimeout'] }));
afterEach(() => mock.timers.reset());

test('choices made in a row go out once, the last one', async () => {
  const { picker, sent } = makePicker();
  picker.selectIcon('book');
  picker.selectColor('text-info');

  mock.timers.tick(300);
  await settle();

  assert.deepEqual(sent, [{ url: '/api/v1/files/a', body: { icon: 'book', color: 'text-info' } }]);
});

test('a choice still waiting when the picker moves on is saved on its own item', async () => {
  const { picker, sent, saved } = makePicker();
  picker.selectIcon('book');

  picker.uuid = 'b';
  picker.selectedIcon = 'star';
  mock.timers.tick(300);
  await settle();

  assert.deepEqual(sent, [{ url: '/api/v1/files/a', body: { icon: 'book', color: 'text-warning' } }]);
  assert.deepEqual(saved.map((s) => s.uuid), ['a']);
});

test('a choice on the next item sends the waiting one at once instead of dropping it', async () => {
  const { picker, sent } = makePicker();
  picker.selectIcon('book');

  picker.uuid = 'b';
  picker.selectIcon('star');
  await settle();
  assert.deepEqual(sent.map((s) => [s.url, s.body.icon]), [['/api/v1/files/a', 'book']]);

  mock.timers.tick(300);
  await settle();
  assert.deepEqual(
    sent.map((s) => [s.url, s.body.icon]),
    [['/api/v1/files/a', 'book'], ['/api/v1/files/b', 'star']],
  );
});
