'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const BOT_ID = 42;

function buildApp() {
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/bot.js', {
    document: { getElementById: () => null },
  });
  const app = { ...ctx.chatBotMixin() };
  app.availableBots = [{ id: BOT_ID }];
  return app;
}

test('a direct conversation with a bot is a bot conversation', () => {
  const app = buildApp();

  assert.equal(app.isBotConversation({ kind: 'dm', is_bot_conversation: true }), true);
  assert.equal(
    app.isBotConversation({ kind: 'dm', members: [{ user: { id: BOT_ID } }] }),
    true,
  );
});

test('a group is never a bot conversation, even with a bot among its members', () => {
  const app = buildApp();

  assert.equal(app.isBotConversation({ kind: 'group', is_bot_conversation: true }), false);
  assert.equal(
    app.isBotConversation({ kind: 'group', members: [{ user: { id: BOT_ID } }] }),
    false,
  );
});

test('an assistant is named by its full name, or its username without one', () => {
  const app = buildApp();

  assert.equal(app.botName({ username: 'helper', first_name: 'AI', last_name: 'Helper' }), 'AI Helper');
  assert.equal(app.botName({ username: 'helper', first_name: 'AI', last_name: '' }), 'AI');
  assert.equal(app.botName({ username: 'helper', first_name: '', last_name: '' }), 'helper');
});

test('the picker filters assistants on their name and their description', () => {
  const app = buildApp();
  const writer = { id: 1, username: 'writer', first_name: 'Ada', last_name: '', description: 'Drafts mail' };
  const coder = { id: 2, username: 'coder', first_name: '', last_name: '', description: 'Reviews code' };
  app.availableBots = [writer, coder];

  app.botFilter = '';
  assert.deepEqual(app.filteredBots(), [writer, coder]);
  app.botFilter = 'ADA';
  assert.deepEqual(app.filteredBots(), [writer]);
  app.botFilter = 'code';
  assert.deepEqual(app.filteredBots(), [coder]);
  app.botFilter = 'nothing';
  assert.deepEqual(Array.from(app.filteredBots()), []);
});
