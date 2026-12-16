'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript, loadScripts } = require('./loader');
const { SAFE_VIEWPORT, viewportGlobals } = require('./viewport');

const POPOVER = 'workspace/common/static/ui/js/popover.js';

function load(viewport = { width: 1280, height: 800 }) {
  return loadScripts([SAFE_VIEWPORT, POPOVER], viewportGlobals(viewport));
}

const trigger = (rect) => ({ getBoundingClientRect: () => rect });

test('a trigger with room below opens the popover underneath it', () => {
  const ctx = load();
  const pos = ctx._computePopoverPosition(trigger({ left: 400, width: 40, top: 100, bottom: 140 }));
  assert.deepEqual({ ...pos }, { top: 148, left: 420, placement: 'bottom' });
});

test('a trigger near the bottom edge opens the popover above it', () => {
  const ctx = load();
  const pos = ctx._computePopoverPosition(trigger({ left: 400, width: 40, top: 700, bottom: 740 }));
  assert.equal(pos.placement, 'top');
  assert.equal(pos.top, 692);
});

test('the minimum space below is the caller\'s to choose', () => {
  const ctx = load();
  const rect = { left: 400, width: 40, top: 500, bottom: 540 };
  assert.equal(ctx._computePopoverPosition(trigger(rect)).placement, 'top');
  assert.equal(ctx._computePopoverPosition(trigger(rect), 240).placement, 'bottom');
});

test('the popover is kept inside the viewport horizontally', () => {
  const ctx = load();
  assert.equal(ctx._computePopoverPosition(trigger({ left: 0, width: 10, top: 0, bottom: 10 })).left, 136);
  assert.equal(ctx._computePopoverPosition(trigger({ left: 1270, width: 10, top: 0, bottom: 10 })).left, 1144);
});

test('the room below stops at a phone\'s gesture bar', () => {
  const rect = { left: 200, width: 40, top: 560, bottom: 600 };
  // 300px to the edge of the screen, 266px to the bar.
  assert.equal(load({ width: 412, height: 900 })._computePopoverPosition(trigger(rect)).placement, 'bottom');
  const barred = load({ width: 412, height: 900, insets: { bottom: 34 } });
  assert.equal(barred._computePopoverPosition(trigger(rect)).placement, 'top');
});

test('with little room on both sides the popover opens where there is more', () => {
  // A phone held sideways: 269px below the trigger, under the 280 a card
  // asks for, and 80px above it, where the card would leave the screen.
  const ctx = load({ width: 844, height: 390, insets: { bottom: 21 } });
  assert.equal(ctx._computePopoverPosition(trigger({ left: 400, width: 40, top: 80, bottom: 100 })).placement, 'bottom');
  assert.equal(ctx._computePopoverPosition(trigger({ left: 400, width: 40, top: 300, bottom: 320 })).placement, 'top');
});

test('the popover is kept clear of the sides a phone held sideways gives up', () => {
  const ctx = load({ width: 844, height: 390, insets: { left: 47, right: 47 } });
  assert.equal(ctx._computePopoverPosition(trigger({ left: 0, width: 10, top: 0, bottom: 10 })).left, 183);
  assert.equal(ctx._computePopoverPosition(trigger({ left: 834, width: 10, top: 0, bottom: 10 })).left, 661);
});

test('the transform slides the popover in from its anchor side', () => {
  const ctx = load();
  const popover = { style: {} };
  ctx._applyPopoverTransform(popover, 'top', false);
  assert.deepEqual({ ...popover.style }, { opacity: '0', transform: 'translateX(-50%) translateY(calc(-100% + 6px))' });
  ctx._applyPopoverTransform(popover, 'top', true);
  assert.deepEqual({ ...popover.style }, { opacity: '1', transform: 'translateX(-50%) translateY(-100%)' });
  ctx._applyPopoverTransform(popover, 'bottom', false);
  assert.deepEqual({ ...popover.style }, { opacity: '0', transform: 'translateX(-50%) translateY(-6px)' });
});

test('setting the content replaces what the popover held', () => {
  const fragment = { parsed: '' };
  const ctx = loadScript(POPOVER, {
    document: {
      createElement: () => ({
        content: fragment,
        set innerHTML(html) { fragment.parsed = html; },
      }),
    },
  });
  const appended = [];
  const el = { textContent: 'spinner', appendChild: (node) => appended.push(node) };
  ctx._setPopoverContent(el, '<p>card</p>');
  assert.equal(el.textContent, '');
  assert.equal(fragment.parsed, '<p>card</p>');
  assert.deepEqual(appended, [fragment]);
});
