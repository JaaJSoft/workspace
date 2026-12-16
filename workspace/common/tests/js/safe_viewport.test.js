'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript } = require('./loader');
const { SAFE_VIEWPORT, viewportGlobals } = require('./viewport');

function viewport(options) {
  return { ...loadScript(SAFE_VIEWPORT, viewportGlobals(options)).safeViewport() };
}

test('with no system bar the safe viewport is the viewport', () => {
  assert.deepEqual(viewport({ width: 412, height: 915 }), { top: 0, left: 0, right: 412, bottom: 915 });
});

test('a status bar and a gesture bar are taken off its top and bottom', () => {
  const insets = { top: 47, bottom: 34 };
  assert.deepEqual(viewport({ width: 412, height: 915, insets }), {
    top: 47, left: 0, right: 412, bottom: 881,
  });
});

test('a phone held sideways loses its sides', () => {
  const insets = { left: 47, right: 47, bottom: 21 };
  assert.deepEqual(viewport({ width: 844, height: 390, insets }), {
    top: 0, left: 47, right: 797, bottom: 369,
  });
});

test('the insets are read each time: turning the phone moves them', () => {
  const globals = viewportGlobals({ width: 412, height: 915 });
  let bottom = '34px';
  globals.getComputedStyle = () => ({
    getPropertyValue: (name) => (name === '--safe-area-bottom' ? bottom : ''),
  });
  const ctx = loadScript(SAFE_VIEWPORT, globals);

  assert.equal(ctx.safeViewport().bottom, 881);
  bottom = '21px';
  assert.equal(ctx.safeViewport().bottom, 894);
});
