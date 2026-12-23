'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

/**
 * A usagePopover() over counts and an optional storage bar, with a clock and
 * animation frames the test drives: `frame(ms)` runs the queued callbacks as
 * if `ms` had gone by since the page loaded.
 */
function buildPopover({ counts = [], percent = null } = {}) {
  let queued = [];
  const ctx = loadScript('workspace/dashboard/static/dashboard/js/usage.js', {
    getUserLocale: () => 'en-US',
    performance: { now: () => 0 },
    requestAnimationFrame: (callback) => { queued.push(callback); },
  });
  const cells = counts.map((count) => ({ dataset: { usageCount: String(count) }, textContent: '' }));
  const bar = percent === null
    ? undefined
    : { dataset: { storagePercent: String(percent) }, style: { width: '0%' } };
  const popover = ctx.usagePopover();
  popover.$root = { querySelectorAll: () => cells };
  popover.$refs = { storageBar: bar };
  popover.$nextTick = (callback) => callback();
  const frame = (ms) => {
    const due = queued;
    queued = [];
    due.forEach((callback) => callback(ms));
  };
  return { popover, cells, bar, frame, pending: () => queued.length };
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

test('a count of zero is written at once', () => {
  const { popover, cells, pending } = buildPopover({ counts: [0] });
  popover.toggle();
  assert.equal(cells[0].textContent, '0');
  assert.equal(pending(), 0);
});

test('the storage bar fills to its percentage', () => {
  const { popover, bar, frame } = buildPopover({ percent: 42 });
  popover.toggle();
  assert.equal(bar.style.width, '0%');
  frame(16);
  assert.equal(bar.style.width, '42%');
});

test('unlimited storage has no bar to fill', () => {
  const { popover, pending } = buildPopover();
  popover.toggle();
  assert.equal(pending(), 0);
});

test('only the first opening animates', () => {
  const { popover, frame, pending } = buildPopover({ counts: [8], percent: 42 });
  popover.toggle();
  frame(600);
  popover.toggle();
  assert.equal(popover.open, false);
  popover.toggle();
  assert.equal(popover.open, true);
  assert.equal(pending(), 0);
});
