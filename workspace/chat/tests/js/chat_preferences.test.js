'use strict';

const { test } = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

// A thenable that returns itself satisfies any `.then(...).catch(...)` chain.
function fetchStub() {
  const p = { then: () => p, catch: () => p };
  return () => p;
}

const LEVELS = [{ value: 'none', label: 'None' }, { value: 'low', label: 'Low', is_default: true }, { value: 'high', label: 'High' }];

function makeDocument(prefsSeed) {
  return {
    getElementById(id) {
      if (id === 'chat-prefs-data' && prefsSeed) {
        return { textContent: JSON.stringify(prefsSeed) };
      }
      if (id === 'reasoning-efforts-data') return { textContent: JSON.stringify(LEVELS) };
      return null;
    },
  };
}

function load(prefsSeed) {
  return loadScripts(['workspace/core/static/core/js/user_settings.js', 'workspace/chat/ui/static/chat/ui/js/chat_preferences.js'], {
    fetch: fetchStub(),
    document: makeDocument(prefsSeed),
    getCSRFToken: () => 'csrf',
  });
}

test('the prefs cache is seeded from the chat-prefs-data json_script', () => {
  const ctx = load({ compactMessageView: true });
  assert.strictEqual(ctx._chatPrefsCache.compactMessageView, true);
  // Untouched keys keep their defaults.
  assert.strictEqual(ctx._chatPrefsCache.compactConversationList, false);
  assert.strictEqual(ctx.chatPreferences().prefs.compactMessageView, true);
});

test('a request says how long to reason: the default level until another is picked', () => {
  const ctx = load();
  assert.deepStrictEqual({ ...ctx.chatReasoningFields() }, { reasoning_effort: 'low' });

  ctx.dispatchEvent = () => {};
  ctx.CustomEvent = class {};
  ctx.updateChatPref('reasoningEffort', 'none');

  assert.deepStrictEqual({ ...ctx.chatReasoningFields() }, { reasoning_effort: 'none' });
});

test('leaving it to the model is said too, or the server would take it for no choice', () => {
  const ctx = load({ reasoningEffort: 'auto' });

  assert.deepStrictEqual({ ...ctx.chatReasoningFields() }, { reasoning_effort: 'auto' });
});

test('a stored level the server no longer knows is never sent back to it', () => {
  const ctx = load({ reasoningEffort: 'maximum' });

  assert.deepStrictEqual({ ...ctx.chatReasoningFields() }, {});
});
