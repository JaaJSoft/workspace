'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript, loadScripts } = require('../../../common/tests/js/loader');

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

function startWith(fetchImpl) {
  const requests = [];
  const ctx = loadScripts([
    'workspace/chat/ui/static/chat/ui/js/assistants.js',
    'workspace/chat/ui/static/chat/ui/js/bot.js',
  ], {
    document: { getElementById: () => null },
    localStorage: { getItem: () => null, setItem: () => {} },
    console: { error() {} },
    getCSRFToken: () => 'token',
    fetch: async (url, options) => {
      requests.push({ url, method: options.method, body: JSON.parse(options.body) });
      return fetchImpl();
    },
  });
  const selected = [];
  const app = {
    ...ctx.chatBotMixin(),
    conversations: [],
    refreshConversationList() {},
    async selectConversation(conversation) { selected.push(conversation.uuid); },
  };
  return { app, requests, selected };
}

test('picking an assistant opens a new conversation with it', async () => {
  const { app, requests, selected } = startWith(() => ({ ok: true, json: async () => ({ uuid: 'c1' }) }));
  app.showBotPicker = true;

  await app.startBotConversation({ id: BOT_ID });

  assert.deepEqual(requests, [
    { url: '/api/v1/chat/conversations', method: 'POST', body: { members: [BOT_ID] } },
  ]);
  assert.equal(app.showBotPicker, false);
  assert.deepEqual(app.conversations.map((c) => c.uuid), ['c1']);
  assert.deepEqual(selected, ['c1']);
});

test('a refused conversation opens nothing', async () => {
  const { app, selected } = startWith(() => ({ ok: false, status: 400 }));

  await app.startBotConversation({ id: BOT_ID });

  assert.deepEqual(app.conversations, []);
  assert.deepEqual(selected, []);
});
