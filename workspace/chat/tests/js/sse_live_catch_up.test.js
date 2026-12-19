'use strict';

// A live message is brought in by the catch-up past the end of the list
// (_showLatestMessages). One saved after a message sent later sorts before
// where that catch-up starts: drawn nowhere, it reloads the list.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

function buildApp({ drawn = [], away = false } = {}) {
  const shown = new Set();
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/sse.js', {
    document: { getElementById: (id) => (shown.has(id) ? {} : null) },
  });
  const calls = { caughtUp: 0, reloads: 0 };
  const app = ctx.chatSseMixin();
  Object.assign(app, {
    activeConversation: { uuid: 'c1' },
    hasNewerMessages: false,
    _messageIdPrefix: () => 'msg',
    _surfaceGone: () => false,
    _showLatestMessages: async () => {
      calls.caughtUp++;
      for (const uuid of drawn) shown.add(`msg-${uuid}`);
      if (away) app.hasNewerMessages = true;
    },
    _refreshCurrentMessages: async () => { calls.reloads++; return true; },
  });
  return { app, calls };
}

test('a live message the catch-up drew asks for nothing more', async () => {
  const { app, calls } = buildApp({ drawn: ['m2'] });

  await app._showLive('m2');

  assert.equal(calls.caughtUp, 1);
  assert.equal(calls.reloads, 0);
});

test('a live message the catch-up did not draw reloads the list', async () => {
  // Saved after a message sent later: it sorts before the last item.
  const { app, calls } = buildApp({ drawn: ['m3'] });

  await app._showLive('m2');

  assert.equal(calls.reloads, 1);
});

test('a catch-up that left the present leaves the message to the newer pages', async () => {
  const { app, calls } = buildApp({ away: true });

  await app._showLive('m2');

  assert.equal(calls.reloads, 0);
});

test('a conversation opened during the catch-up is not reloaded for it', async () => {
  const { app, calls } = buildApp();
  app._showLatestMessages = async () => { app.activeConversation = { uuid: 'c2' }; };

  await app._showLive('m2');

  assert.equal(calls.reloads, 0);
});
