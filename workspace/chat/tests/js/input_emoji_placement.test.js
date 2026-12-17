'use strict';

// Which side of its trigger the emoji picker opens on. The picker is 340px
// tall and keeps 8px from its trigger; the screen here is a phone's, 700px
// tall under a 47px status bar and over a 34px gesture bar: 47 to 666.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { SAFE_VIEWPORT, viewportGlobals } = require('../../../common/tests/js/viewport');

const ctx = loadScripts(
  [
    SAFE_VIEWPORT,
    'workspace/common/static/ui/js/attachment_input.js',
    'workspace/chat/ui/static/chat/ui/js/input.js',
  ],
  {
    ...viewportGlobals({ width: 412, height: 700, insets: { top: 47, bottom: 34 } }),
    document: { body: {}, activeElement: null },
  },
);

function openedAt(mode, rect) {
  const composer = Object.assign(ctx.chatInputMixin(), {
    $refs: { emojiPicker: {} },
    $nextTick: () => {},
  });
  composer.openEmojiPicker(mode, { currentTarget: { getBoundingClientRect: () => rect } });
  return { x: composer.emojiPickerX, y: composer.emojiPickerY };
}

test('from the composer the picker opens above its button', () => {
  assert.deepEqual(openedAt('input', { left: 20, top: 600, bottom: 630 }), { x: 20, y: 252 });
});

test('from the composer it opens below when only that side has the room', () => {
  assert.deepEqual(openedAt('input', { left: 20, top: 100, bottom: 130 }), { x: 20, y: 138 });
});

test('from a message it opens below the toolbar', () => {
  assert.deepEqual(openedAt('reaction', { left: 300, top: 100, bottom: 120 }), { x: 300, y: 128 });
});

test('from a message it opens above when the room below stops at the gesture bar', () => {
  // 528 + 340 would end at 868, past the bar at 666.
  assert.deepEqual(openedAt('reaction', { left: 300, top: 500, bottom: 520 }), { x: 300, y: 152 });
});

test('with room on neither side it stays on the side asked for', () => {
  // Above would start at -18, off the screen: the panel keeps the picker on
  // screen from the side it was handed, it is not flipped out of it.
  assert.deepEqual(openedAt('reaction', { left: 300, top: 330, bottom: 350 }), { x: 300, y: 358 });
});
