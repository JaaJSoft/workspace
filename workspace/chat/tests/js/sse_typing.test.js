'use strict';

// Typing is a fact each typist emits: the page keeps who is typing where,
// and forgets them by itself, since nobody says when someone stops.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

function buildApp() {
  const timers = [];
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/sse.js', {
    setTimeout: (fn, ms) => { timers.push({ fn, ms, cleared: false }); return timers.length; },
    clearTimeout: (id) => { if (id) timers[id - 1].cleared = true; },
    document: { getElementById: () => null, querySelector: () => null },
    pageAttention: { isAttended: () => true },
    chatThreadRouteTargets: () => ({ mainFlow: false, bumpRoot: null, panel: false }),
  });
  const app = ctx.chatSseMixin();
  Object.assign(app, {
    currentUserId: 1,
    conversations: [{ uuid: 'conv-1' }, { uuid: 'conv-2' }],
    activeConversation: null,
    isBotMessage: () => false,
    refreshConversationItems: () => {},
  });
  const typing = (conversation) => Array.from(app.typingUsers[conversation] || [], u => u.id);
  const fire = () => timers.filter(t => !t.cleared).forEach(t => { t.cleared = true; t.fn(); });
  return { app, timers, typing, fire };
}

const ALICE = { id: 7, username: 'alice' };
const BOB = { id: 8, username: 'bob' };

test('someone typing shows in their conversation only', () => {
  const { app, typing } = buildApp();

  app.handleSSETypingStarted({ conversation: 'conv-1', user: ALICE });

  assert.deepStrictEqual(typing('conv-1'), [7]);
  assert.deepStrictEqual(typing('conv-2'), []);
});

test('two people typing in one conversation both show', () => {
  const { app, typing } = buildApp();

  app.handleSSETypingStarted({ conversation: 'conv-1', user: ALICE });
  app.handleSSETypingStarted({ conversation: 'conv-1', user: BOB });

  assert.deepStrictEqual(typing('conv-1'), [7, 8]);
});

test('a typist is forgotten a few seconds after their last signal', () => {
  const { app, typing, fire, timers } = buildApp();
  app.handleSSETypingStarted({ conversation: 'conv-1', user: ALICE });
  assert.equal(timers[0].ms, 5000);

  fire();

  assert.deepStrictEqual(typing('conv-1'), []);
});

test('a new signal keeps a typist shown once, with a fresh delay', () => {
  const { app, typing, timers } = buildApp();

  app.handleSSETypingStarted({ conversation: 'conv-1', user: ALICE });
  app.handleSSETypingStarted({ conversation: 'conv-1', user: ALICE });

  assert.deepStrictEqual(typing('conv-1'), [7]);
  assert.deepStrictEqual(timers.map(t => t.cleared), [true, false]);
});

test('one typist stopping leaves the other shown', () => {
  const { app, typing, timers } = buildApp();
  app.handleSSETypingStarted({ conversation: 'conv-1', user: ALICE });
  app.handleSSETypingStarted({ conversation: 'conv-1', user: BOB });

  timers[0].fn();

  assert.deepStrictEqual(typing('conv-1'), [8]);
});

test('a message arriving ends its author\'s typing at once', async () => {
  const { app, typing } = buildApp();
  app.handleSSETypingStarted({ conversation: 'conv-1', user: ALICE });
  app.handleSSETypingStarted({ conversation: 'conv-1', user: BOB });

  await app.handleSSEMessage({
    uuid: 'm-1',
    conversation: 'conv-1',
    message: { uuid: 'm-1', author: { id: 7 } },
  });

  assert.deepStrictEqual(typing('conv-1'), [8]);
});
