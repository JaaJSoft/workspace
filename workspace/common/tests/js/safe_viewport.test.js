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


const COVER = 'width=device-width, initial-scale=1, viewport-fit=cover';
const AUTO = 'width=device-width, initial-scale=1, viewport-fit=auto';

// An installed app on Chrome for Android whose page spans the screen, as it
// does once Chrome draws it under the system bars. `insets` are what Chrome
// has told the page so far. The load, the timers and the frames run when the
// test says; `session` is the visit's sessionStorage, shared by its pages.
function installedApp({
  insets = {}, height = 915, screenHeight = 915, platform = 'Android',
  standalone = true, viewport = COVER, session = new Map(), onWrite = () => {},
} = {}) {
  const writes = [];
  const listeners = {};
  const queues = { timers: [], frames: [] };
  const meta = {
    get content() { return viewport; },
    set content(value) { viewport = value; writes.push(value); onWrite(value, insets); },
  };
  loadScript(SAFE_VIEWPORT, {
    ...viewportGlobals({ width: 412, height, insets }),
    screen: { height: screenHeight },
    navigator: { userAgentData: platform ? { platform } : undefined },
    matchMedia: (query) => ({ matches: standalone && query === '(display-mode: standalone)' }),
    sessionStorage: {
      getItem: (key) => (session.has(key) ? session.get(key) : null),
      setItem: (key, value) => { session.set(key, String(value)); },
    },
    addEventListener: (type, handler) => { listeners[type] = handler; },
    setTimeout: (fn) => { queues.timers.push(fn); },
    requestAnimationFrame: (fn) => { queues.frames.push(fn); },
    document: {
      documentElement: {},
      querySelector: (selector) => (selector === 'meta[name="viewport"]' ? meta : null),
    },
  });

  function run(queue) {
    const due = queues[queue];
    queues[queue] = [];
    due.forEach((fn) => fn());
  }
  return {
    meta,
    writes,
    load() { listeners.load(); },
    timers() { run('timers'); },
    frame() { run('frames'); },
    // Everything queued, and what that queues, to the end.
    settle() {
      while (queues.timers.length || queues.frames.length) {
        run('timers');
        run('frames');
      }
    },
  };
}

test('an installed app Chrome told no insets takes cover away and gives it back', () => {
  // A camera cutout reports itself on the top edge, the navigation bar nowhere.
  const app = installedApp({ insets: { top: 40 } });

  app.load();
  app.settle();

  assert.deepEqual(app.writes, [AUTO, COVER]);
  assert.equal(app.meta.content, COVER);
});

test('the page waits past its load before looking, and keeps cover off for a frame', () => {
  const app = installedApp();

  app.load();
  assert.deepEqual(app.writes, []);

  app.timers();
  assert.equal(app.meta.content, AUTO);

  app.frame();
  assert.equal(app.meta.content, AUTO);

  app.frame();
  assert.equal(app.meta.content, COVER);
});

test('insets Chrome already told are left alone', () => {
  const app = installedApp({ insets: { top: 40, bottom: 24 } });

  app.load();
  app.settle();

  assert.deepEqual(app.writes, []);
});

test('a navigation bar on the side of a phone held sideways counts as told', () => {
  const app = installedApp({ insets: { right: 48 }, height: 412, screenHeight: 412 });

  app.load();
  app.settle();

  assert.deepEqual(app.writes, []);
});

test('a page laid out between the bars has no inset to miss', () => {
  const app = installedApp({ height: 842, screenHeight: 915 });

  app.load();
  app.settle();

  assert.deepEqual(app.writes, []);
});

test('a page in a browser tab is left alone', () => {
  const app = installedApp({ standalone: false });

  app.load();
  app.settle();

  assert.deepEqual(app.writes, []);
});

test('a home-screen app on another system than Android is left alone', () => {
  // An iPhone with a home button: a status bar, nothing at the bottom.
  const app = installedApp({ insets: { top: 20 }, platform: null });

  app.load();
  app.settle();

  assert.deepEqual(app.writes, []);
});

test('a page that does not ask for cover is left alone', () => {
  const app = installedApp({ viewport: 'width=device-width, initial-scale=1' });

  app.load();
  app.settle();

  assert.deepEqual(app.writes, []);
});

test('insets that arrive once asked for keep the next page of the visit checking', () => {
  const session = new Map();
  const tellOnCover = (value, insets) => {
    if (value === COVER) Object.assign(insets, { top: 40, bottom: 24 });
  };
  const first = installedApp({ session, onWrite: tellOnCover });
  first.load();
  first.settle();

  const next = installedApp({ session });
  next.load();
  next.settle();

  assert.deepEqual(first.writes, [AUTO, COVER]);
  assert.deepEqual(next.writes, [AUTO, COVER]);
});

test('zeros that stay after asking stop the asking for the rest of the visit', () => {
  const session = new Map();
  const first = installedApp({ session });
  first.load();
  first.settle();

  const next = installedApp({ session });
  next.load();
  next.settle();

  assert.deepEqual(first.writes, [AUTO, COVER]);
  assert.deepEqual(next.writes, []);
});
