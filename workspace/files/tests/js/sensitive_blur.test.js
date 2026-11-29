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

test('a refusal arriving after a later change of the same option leaves the later one', async () => {
  const pending = [];
  const { store, errors } = createStore({
    save: () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
  });

  const first = store.setReveal('reveal_on_hover', true);
  const second = store.setReveal('reveal_on_hover', false);
  pending[1].resolve();
  await second;
  pending[0].reject(new Error('500'));
  await first;

  assert.equal(store.reveal_on_hover, false);
  assert.equal(errors.length, 0);
});

test('the page store starts from the rendered settings and writes the core settings', async () => {
  const listeners = {};
  const stores = {};
  const requests = [];
  const root = fakeRoot();
  const initial = { value: 'high', reveal_on_hover: true, reveal_in_viewer: false, choices: CHOICES };
  loadScript('workspace/files/ui/static/files/ui/js/sensitive_blur.js', {
    document: {
      addEventListener: (type, fn) => { listeners[type] = fn; },
      getElementById: (id) => (id === 'sensitive-blur-data' ? { textContent: JSON.stringify(initial) } : null),
      documentElement: root,
    },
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
