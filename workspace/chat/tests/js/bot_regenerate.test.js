'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

// A reply on the page: its bubble, in an item, in a group of `items` messages,
// its Regenerate button shown while it is the `last` one.
function onPage({ items = 1, usedTools = false, last = true } = {}) {
  const gone = [];
  const button = { display: last ? 'inline-flex' : 'none' };
  const group = { remove: () => gone.push('group'), querySelectorAll: () => Array(items) };
  const item = { classList: { add: (name) => gone.push(`item ${name}`) } };
  const bubble = {
    dataset: usedTools ? { usedTools: '' } : {},
    closest: (selector) => (selector === '.msg-group' ? group : item),
    parentElement: { querySelector: () => button },
  };
  return { bubble, gone, button };
}

function buildApp({ page = onPage(), confirms = true, whileAsking = () => {}, answer = async () => ({ ok: true }) } = {}) {
  const requests = [];
  const errors = [];
  const asked = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/common/static/ui/js/ai_work.js',
    'workspace/chat/ui/static/chat/ui/js/bot.js',
  ], {
    clearTimeout,
    clearInterval,
    getComputedStyle: (el) => el,
    getCSRFToken: () => 'csrf',
    gettext: (text) => text,
    chatReasoningLevels: ['none', 'low', 'high'].map((value) => ({ value, label: value.toUpperCase() })),
    chatReasoningFields: () => ({ reasoning_effort: 'high' }),
    AppAlert: { error: (message) => errors.push(message) },
    AppDialog: { confirm: async (options) => { asked.push(options); whileAsking(); return confirms; } },
    fetch: async (url, options) => {
      requests.push({ url, body: JSON.parse(options.body) });
      return answer();
    },
  });
  const saved = [];
  ctx.updateChatPref = (key, value) => saved.push([key, value]);
  const app = { ...ctx.aiWorkMixin(), ...ctx.chatBotMixin() };
  Object.assign(app, {
    activeConversation: { uuid: 'c1' },
    chatPrefs: { reasoningEffort: 'auto' },
    refreshed: 0,
    _messageEls: () => [page.bubble],
    async _refreshCurrentMessages() { this.refreshed++; },
  });
  return { app, requests, errors, asked, saved, gone: page.gone };
}

test('the reply leaves the page and is asked for again, with the level of the slider', async () => {
  const { app, requests, asked, gone } = buildApp();

  await app.regenerateReply('m1');

  assert.deepStrictEqual(requests, [
    { url: '/api/v1/chat/messages/m1/retry', body: { reasoning_effort: 'high' } },
  ]);
  assert.deepStrictEqual(gone, ['group']);
  assert.equal(app.botTyping, true);
  assert.equal(asked.length, 0);
});

test('a reply that shares its group leaves alone', async () => {
  const { app, gone } = buildApp({ page: onPage({ items: 2 }) });

  await app.regenerateReply('m1');

  assert.deepStrictEqual(gone, ['item hidden']);
});

test('a reply that used tools is only written again once that was confirmed', async () => {
  const refused = buildApp({ page: onPage({ usedTools: true }), confirms: false });
  await refused.app.regenerateReply('m1');
  assert.equal(refused.asked.length, 1);
  assert.equal(refused.requests.length, 0);
  assert.deepStrictEqual(refused.gone, []);

  const confirmed = buildApp({ page: onPage({ usedTools: true }) });
  await confirmed.app.regenerateReply('m1');
  assert.equal(confirmed.requests.length, 1);
});

test('a reply no longer the last one stays, whether the menu or the dialog was open', async () => {
  const fromMenu = buildApp({ page: onPage({ last: false }) });
  await fromMenu.app.regenerateReply('m1');

  const page = onPage({ usedTools: true });
  const fromDialog = buildApp({ page, whileAsking: () => { page.button.display = 'none'; } });
  await fromDialog.app.regenerateReply('m1');

  for (const { requests, errors, gone } of [fromMenu, fromDialog]) {
    assert.equal(requests.length, 0);
    assert.deepStrictEqual(gone, []);
    assert.deepStrictEqual(errors, ['Only the last reply can be regenerated.']);
  }
});

test('a refusal says why and brings the reply back', async () => {
  const { app, errors } = buildApp({
    answer: async () => ({ ok: false, json: async () => ({ detail: 'No assistant answers here.' }) }),
  });

  await app.regenerateReply('m1');

  assert.deepStrictEqual(errors, ['No assistant answers here.']);
  assert.equal(app.botTyping, false);
  assert.equal(app.refreshed, 1);
});

test('a request that never got there says so too', async (t) => {
  t.mock.method(console, 'error', () => {});
  const { app, errors } = buildApp({ answer: async () => { throw new TypeError('offline'); } });

  await app.regenerateReply('m1');

  assert.deepStrictEqual(errors, ['Failed to ask for another reply.']);
  assert.equal(app.refreshed, 1);
});

test('the slider reads the level, and has none while the model decides', () => {
  const { app } = buildApp();
  assert.equal(app.reasoningIndex(), -1);
  assert.equal(app.reasoningLabel(), '');

  app.chatPrefs = { reasoningEffort: 'low' };
  assert.equal(app.reasoningIndex(), 1);
  assert.equal(app.reasoningLabel(), 'LOW');
});

test('a level is saved once, however many events the slider fires for it', () => {
  const { app, saved } = buildApp();

  app.setReasoningEffort('high');
  app.chatPrefs = { reasoningEffort: 'high' };
  app.setReasoningEffort('high');

  assert.deepStrictEqual(saved, [['reasoningEffort', 'high']]);
});

test('reaching the top level is celebrated once, and nothing else is', () => {
  const { app } = buildApp();
  const pick = (value) => {
    app.setReasoningEffort(value);
    app.chatPrefs = { reasoningEffort: value };
    return app.reasoningBurst;
  };

  assert.equal(pick('low'), false);
  assert.equal(pick('high'), true);
  // A range input fires change, then click, for one gesture.
  assert.equal(pick('high'), true);

  app.reasoningBurst = false; // the animation ended
  assert.equal(pick('high'), false);
  assert.equal(pick('auto'), false);
  assert.equal(pick('high'), true);
  assert.equal(pick('low'), false);
});
