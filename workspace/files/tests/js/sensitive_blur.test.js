const assert = require('node:assert');
const { test } = require('node:test');
const { loadScript } = require('../../../common/tests/js/loader');

const CHOICES = ['strict', 'high', 'standard', 'low', 'off'].map((value) => ({ value, label: value }));

function fakeRoot(attributes = { 'data-blur-sensitive': '3' }) {
  const map = new Map(Object.entries(attributes));
  return {
    get: (name) => (map.has(name) ? map.get(name) : null),
    setAttribute: (name, value) => map.set(name, value),
    removeAttribute: (name) => map.delete(name),
    toggleAttribute: (name, on) => (on ? map.set(name, '') : map.delete(name)),
  };
}

function createStore({ initial = {}, root = fakeRoot(), save = () => Promise.resolve() } = {}) {
  const saves = [];
  const errors = [];
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/sensitive_blur.js', {
    document: { addEventListener() {} },
  });
  const store = ctx.createSensitiveBlur({
    initial: { value: 'standard', reveal_on_hover: false, reveal_in_viewer: false, choices: CHOICES, ...initial },
    root,
    save: (key, value) => { saves.push([key, value]); return save(key, value); },
    notifyError: () => errors.push(true),
  });
  return { store, root, saves, errors };
}

test('the slider sits on the step of the stored preference', () => {
  const { store } = createStore({ initial: { value: 'low' } });

  assert.equal(store.step(), 3);
  assert.equal(store.label(), 'low');
  assert.equal(store.isOff(), false);
});

test('a step is saved as the core setting and moves the page root at once', async () => {
  const { store, root, saves } = createStore();

  const saving = store.commit(0);
  assert.equal(root.get('data-blur-sensitive'), '1');
  await saving;
  await store.commit(4);

  assert.equal(root.get('data-blur-sensitive'), null);
  assert.equal(store.isOff(), true);
  assert.deepEqual(saves.map((s) => Array.from(s)), [
    ['sensitive_blur', 'strict'],
    ['sensitive_blur', 'off'],
  ]);
});

test('dragging the slider previews each step and saves once, on release', async () => {
  const { store, root, saves } = createStore();

  store.preview(1);
  store.preview(0);

  assert.equal(root.get('data-blur-sensitive'), '1');
  assert.equal(store.label(), 'strict');
  assert.equal(store.value, 'standard');
  assert.deepEqual(saves, []);

  await store.commit(0);

  assert.equal(store.value, 'strict');
  assert.deepEqual(saves.map((s) => Array.from(s)), [['sensitive_blur', 'strict']]);
});

test('a drag released on the step it started from saves nothing and restores the page', async () => {
  const { store, root, saves } = createStore();

  store.preview(4);
  assert.equal(root.get('data-blur-sensitive'), null);
  store.preview(2);
  await store.commit(2);

  assert.deepEqual(saves, []);
  assert.equal(root.get('data-blur-sensitive'), '3');
  assert.equal(store.step(), 2);
});

test('a refused step puts the preference and the page root back', async () => {
  const { store, root, errors } = createStore({ save: () => Promise.reject(new Error('400')) });

  await store.commit(4);

  assert.equal(store.value, 'standard');
  assert.equal(root.get('data-blur-sensitive'), '3');
  assert.equal(errors.length, 1);
});

test('a reveal option is saved as its core setting and flips its page root attribute', async () => {
  const { store, root, saves } = createStore();

  await store.setReveal('reveal_on_hover', true);
  await store.setReveal('reveal_in_viewer', true);

  assert.equal(store.reveal_on_hover, true);
  assert.equal(store.reveal_in_viewer, true);
  assert.equal(root.get('data-reveal-sensitive-on-hover'), '');
  assert.equal(root.get('data-reveal-sensitive-in-viewer'), '');
  assert.deepEqual(saves.map((s) => Array.from(s)), [
    ['reveal_sensitive_on_hover', true],
    ['reveal_sensitive_in_viewer', true],
  ]);

  await store.setReveal('reveal_on_hover', false);

  assert.equal(root.get('data-reveal-sensitive-on-hover'), null);
});

test('a refused reveal option is put back', async () => {
  const { store, root, errors } = createStore({ save: () => Promise.reject(new Error('500')) });

  await store.setReveal('reveal_in_viewer', true);

  assert.equal(store.reveal_in_viewer, false);
  assert.equal(root.get('data-reveal-sensitive-in-viewer'), null);
  assert.equal(errors.length, 1);
});

// A save the test settles by hand: each call is recorded with its value.
function manualSave() {
  const calls = [];
  const save = (key, value) => new Promise((resolve, reject) => calls.push({ key, value, resolve, reject }));
  return { calls, save };
}

// Lets the store's promise chain move on after a write settled.
const settle = () => new Promise((resolve) => setImmediate(resolve));

test('a change made while a write is in flight waits for it, and only the latest one is sent', async () => {
  const { calls, save } = manualSave();
  const { store } = createStore({ save });

  const first = store.commit(0);
  await settle();
  store.commit(1);
  const last = store.commit(4);
  await settle();

  assert.deepEqual(calls.map((c) => c.value), ['strict']);

  calls[0].resolve();
  await first;
  await settle();

  assert.deepEqual(calls.map((c) => c.value), ['strict', 'off']);

  calls[1].resolve();
  await last;
  assert.equal(store.value, 'off');
});

test('when every pending write is refused, the last saved value comes back', async () => {
  const { calls, save } = manualSave();
  const { store, root, errors } = createStore({ save });

  const first = store.commit(4);
  await settle();
  const last = store.commit(3);
  calls[0].reject(new Error('500'));
  await first;
  await settle();
  calls[1].reject(new Error('500'));
  await last;

  assert.equal(store.value, 'standard');
  assert.equal(root.get('data-blur-sensitive'), '3');
  assert.equal(errors.length, 1);
});

test('a refused write superseded by a saved one leaves the saved one', async () => {
  const { calls, save } = manualSave();
  const { store, root, errors } = createStore({ save });

  const first = store.setReveal('reveal_on_hover', true);
  await settle();
  const last = store.setReveal('reveal_on_hover', false);
  calls[0].reject(new Error('500'));
  await first;
  await settle();
  calls[1].resolve();
  await last;

  assert.equal(store.reveal_on_hover, false);
  assert.equal(root.get('data-reveal-sensitive-on-hover'), null);
  assert.equal(errors.length, 0);
});

test('changes made before the first write left are sent as one', async () => {
  const { calls, save } = manualSave();
  const { store } = createStore({ save });

  store.commit(0);
  const last = store.commit(4);
  await settle();

  assert.deepEqual(calls.map((c) => c.value), ['off']);
  calls[0].resolve();
  await last;
});

test('a refusal landing during a drag puts the preference back but keeps the preview on the page', async () => {
  const { calls, save } = manualSave();
  const { store, root } = createStore({ save });

  const saving = store.commit(4);
  await settle();
  store.preview(0);
  calls[0].reject(new Error('400'));
  await saving;

  assert.equal(store.value, 'standard');
  assert.equal(store.label(), 'strict');
  assert.equal(root.get('data-blur-sensitive'), '1');

  await store.commit(2);

  assert.equal(root.get('data-blur-sensitive'), '3');
  assert.equal(calls.length, 1);
});

test('the page store starts from the rendered settings and writes the core settings', async () => {
  const listeners = {};
  const stores = {};
  const requests = [];
  const dispatched = [];
  const root = fakeRoot();
  const initial = { value: 'high', reveal_on_hover: true, reveal_in_viewer: false, choices: CHOICES };
  loadScript('workspace/files/ui/static/files/ui/js/sensitive_blur.js', {
    document: {
      addEventListener: (type, fn) => { listeners[type] = fn; },
      getElementById: (id) => (id === 'sensitive-blur-data' ? { textContent: JSON.stringify(initial) } : null),
      documentElement: root,
    },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    dispatchEvent: (event) => dispatched.push(event),
    Alpine: { store: (name, value) => { stores[name] = value; } },
    saveUserSetting: (module, key, value) => {
      requests.push([module, key, value]);
      return Promise.resolve();
    },
  });

  listeners['alpine:init']();
  const store = stores.sensitiveBlur;
  assert.equal(store.label(), 'high');
  assert.equal(store.reveal_on_hover, true);

  await store.commit(2);
  await store.setReveal('reveal_in_viewer', true);

  assert.deepEqual(requests.map((r) => Array.from(r)), [
    ['core', 'sensitive_blur', 'standard'],
    ['core', 'reveal_sensitive_in_viewer', true],
  ]);
  // Once each write is through: a page listing by the preference lists again.
  assert.deepEqual(dispatched.map((e) => [e.type, { ...e.detail }]), [
    ['sensitive-blur-settled', { key: 'sensitive_blur', value: 'standard' }],
    ['sensitive-blur-settled', { key: 'reveal_sensitive_in_viewer', value: true }],
  ]);
});

test('a refused write says which value the option is back on', async () => {
  const settled = [];
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/sensitive_blur.js', {
    document: { addEventListener() {} },
  });
  const store = ctx.createSensitiveBlur({
    initial: { value: 'high', reveal_on_hover: false, reveal_in_viewer: false, choices: CHOICES },
    root: fakeRoot(),
    save: () => Promise.reject(new Error('500')),
    notifyError: () => {},
    settled: (key, value) => settled.push([key, value]),
  });

  await store.commit(4);

  assert.equal(store.value, 'high');
  assert.deepEqual(settled, [['sensitive_blur', 'high']]);
});

test('only the latest write of an option settles it', async () => {
  const settled = [];
  const pending = [];
  const ctx = loadScript('workspace/files/ui/static/files/ui/js/sensitive_blur.js', {
    document: { addEventListener() {} },
  });
  const store = ctx.createSensitiveBlur({
    initial: { value: 'high', reveal_on_hover: false, reveal_in_viewer: false, choices: CHOICES },
    root: fakeRoot(),
    save: () => new Promise((resolve) => pending.push(resolve)),
    notifyError: () => {},
    settled: (key, value) => settled.push([key, value]),
  });
  const tick = () => new Promise((resolve) => setImmediate(resolve));

  store.commit(4);
  await tick();
  const last = store.commit(2);
  pending[0]();
  await tick();
  pending[1]();
  await last;

  assert.deepEqual(settled, [['sensitive_blur', 'standard']]);
});

test('a page without the rendered settings registers no store', () => {
  const listeners = {};
  const stores = {};
  loadScript('workspace/files/ui/static/files/ui/js/sensitive_blur.js', {
    document: {
      addEventListener: (type, fn) => { listeners[type] = fn; },
      getElementById: () => null,
    },
    Alpine: { store: (name, value) => { stores[name] = value; } },
  });

  listeners['alpine:init']();

  assert.deepEqual(Object.keys(stores), []);
});
