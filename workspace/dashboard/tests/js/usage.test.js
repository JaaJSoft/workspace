'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

/**
 * A usagePopover() over counts and an optional storage bar, with a clock and
 * animation frames the test drives: `frame(ms)` runs the queued callbacks as
 * if `ms` had gone by since the page loaded.
 */
function buildPopover({ counts = [], quota = false } = {}) {
  let queued = [];
  const ctx = loadScript('workspace/dashboard/static/dashboard/js/usage.js', {
    getUserLocale: () => 'en-US',
    performance: { now: () => 0 },
    requestAnimationFrame: (callback) => { queued.push(callback); },
  });
  const cells = counts.map((count) => ({ dataset: { usageCount: String(count) }, textContent: '' }));
  const fills = [];
  const fill = quota ? { animate: (frames) => fills.push(Array.from(frames, (step) => step.width)) } : null;
  const popover = ctx.usagePopover();
  popover.$root = { querySelectorAll: () => cells, querySelector: () => fill };
  popover.$nextTick = (callback) => callback();
  const frame = (ms) => {
    const due = queued;
    queued = [];
    due.forEach((callback) => callback(ms));
  };
  return { popover, cells, fills, frame, pending: () => queued.length };
}

test('opening counts up to each total, in the user locale', () => {
  const { popover, cells, frame, pending } = buildPopover({ counts: [1234, 8] });
  popover.toggle();
  assert.equal(popover.open, true);

  frame(300);
  assert.equal(cells[0].textContent, '1,080');
  frame(600);
  assert.deepStrictEqual(cells.map((cell) => cell.textContent), ['1,234', '8']);
  assert.equal(pending(), 0, 'a finished count asks for no more frames');
});

test('a frame that began before the click starts the count from zero', () => {
  const { popover, cells, frame } = buildPopover({ counts: [1234] });
  popover.toggle();
  frame(-9);
  assert.equal(cells[0].textContent, '0');
});

test('a count of zero is written at once', () => {
  const { popover, cells, pending } = buildPopover({ counts: [0] });
  popover.toggle();
  assert.equal(cells[0].textContent, '0');
  assert.equal(pending(), 0);
});

test('the storage bar fills up', () => {
  const { popover, fills } = buildPopover({ quota: true });
  popover.toggle();
  assert.deepEqual(fills, [['0%', '100%']]);
});

test('unlimited storage has no bar to fill', () => {
  const { popover, fills } = buildPopover();
  popover.toggle();
  assert.deepEqual(fills, []);
});

test('only the first opening animates', () => {
  const { popover, fills, frame, pending } = buildPopover({ counts: [8], quota: true });
  popover.toggle();
  frame(600);
  popover.toggle();
  assert.equal(popover.open, false);
  popover.toggle();
  assert.equal(popover.open, true);
  assert.equal(pending(), 0);
  assert.equal(fills.length, 1);
});
