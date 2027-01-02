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
  const errors = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/chat/ui/static/chat/ui/js/assistants.js',
    'workspace/chat/ui/static/chat/ui/js/bot.js',
  ], {
    document: { getElementById: () => null },
    localStorage: { getItem: () => null, setItem: () => {} },
    console: { error() {} },
    AppAlert: { error: (message) => errors.push(message) },
    getCSRFToken: () => 'token',
    fetch: async (url, options) => {
      requests.push({ url, method: options.method, body: JSON.parse(options.body) });
      return fetchImpl(url);
    },
  });
  const selected = [];
  const app = {
    ...ctx.chatBotMixin(),
    conversations: [],
    refreshConversationList() {},
    async selectConversation(conversation) { selected.push(conversation.uuid); },
  };
  return { app, requests, selected, errors };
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

test('a refused conversation opens nothing, and the picker comes back with the reason', async () => {
  const { app, selected } = startWith(() => ({ ok: false, status: 400, json: async () => ({ members: ['Out of reach.'] }) }));
  app.showBotPicker = true;
  draftGoal(app);

  await app.startBotConversation({ id: BOT_ID });

  assert.deepEqual(app.conversations, []);
  assert.deepEqual(selected, []);
  assert.equal(app.showBotPicker, true);
  assert.equal(app.botPickerError, 'Out of reach.');
  assert.equal(app.botGoalDraft.goal, 'Follow the listings');
});

function draftGoal(app) {
  app.botGoalDraft = {
    enabled: true, goal: 'Follow the listings', title: 'Listings', first_check_at: '', deadline: '',
  };
}

// Conversations are created; `goal` answers for the goals.
function startWithGoal(goal) {
  let created = 0;
  const started = startWith((url) => {
    if (url.endsWith('/goals')) return goal();
    created += 1;
    const uuid = `c${created}`;
    return { ok: true, json: async () => ({ uuid }) };
  });
  draftGoal(started.app);
  return started;
}

test('a goal the server took leaves no draft behind', async () => {
  const { app, requests } = startWithGoal(() => ({ ok: true }));

  await app.startBotConversation({ id: BOT_ID });

  assert.deepEqual(requests.at(-1), {
    url: '/api/v1/chat/conversations/c1/goals',
    method: 'POST',
    body: { goal: 'Follow the listings', title: 'Listings' },
  });
  assert.equal(app.showBotPicker, false);
  assert.equal(app.botGoalDraft.goal, '');
});

test('a refused goal brings the picker back with the reason and what was typed', async () => {
  const { app, selected } = startWithGoal(() => ({ ok: false, json: async () => ({ title: ['Too long.'] }) }));

  await app.startBotConversation({ id: BOT_ID });

  assert.deepEqual(selected, ['c1']);
  assert.equal(app.showBotPicker, true);
  assert.equal(app.botPickerError, 'Too long.');
  assert.equal(app.botGoalDraft.enabled, true);
  assert.equal(app.botGoalDraft.goal, 'Follow the listings');
  assert.equal(app.botGoalDraft.title, 'Listings');
});

test('a goal lost with the connection is told too', async () => {
  const { app } = startWithGoal(() => { throw new TypeError('Failed to fetch'); });

  await app.startBotConversation({ id: BOT_ID });

  assert.equal(app.botPickerError, 'Could not create the goal.');
  assert.equal(app.botGoalDraft.goal, 'Follow the listings');
});

test('picking the same assistant after a refused goal goes on in the same conversation', async () => {
  let refused = true;
  const { app, requests } = startWithGoal(() => ({ ok: !refused, json: async () => ({}) }));
  await app.startBotConversation({ id: BOT_ID });
  refused = false;

  await app.startBotConversation({ id: BOT_ID });

  assert.deepEqual(requests.map((r) => r.url), [
    '/api/v1/chat/conversations',
    '/api/v1/chat/conversations/c1/goals',
    '/api/v1/chat/conversations/c1/goals',
  ]);
  assert.deepEqual(app.conversations.map((c) => c.uuid), ['c1']);
  assert.equal(app.showBotPicker, false);
});

test('another assistant, or the same once the picker was closed, gets a new conversation', async () => {
  const { app } = startWithGoal(() => ({ ok: false, json: async () => ({}) }));
  await app.startBotConversation({ id: BOT_ID });
  await app.startBotConversation({ id: BOT_ID + 1 });

  app.closeBotPicker();
  assert.equal(app.showBotPicker, false);
  assert.equal(app.botPickerError, '');
  assert.equal(app.botGoalDraft.goal, '');
  await app.startBotConversation({ id: BOT_ID + 1 });

  assert.deepEqual(app.conversations.map((c) => c.uuid), ['c3', 'c2', 'c1']);
});

// A goal still waiting for its answer, which `answer` gives.
async function startWithPendingGoal() {
  let answer;
  const answered = new Promise((resolve) => { answer = resolve; });
  const started = startWithGoal(() => answered);
  const done = started.app.startBotConversation({ id: BOT_ID });
  while (!started.requests.some((r) => r.url.endsWith('/goals'))) {
    await new Promise((resolve) => { setImmediate(resolve); });
  }
  return { ...started, answer: async (resp) => { answer(resp); await done; } };
}

test('a goal refused after the picker was dismissed is told without bringing it back', async () => {
  const { app, errors, answer } = await startWithPendingGoal();
  app.showBotPicker = true;
  app.closeBotPicker();

  await answer({ ok: false, json: async () => ({ title: ['Too long.'] }) });

  assert.deepEqual(errors, ['Too long.']);
  assert.equal(app.showBotPicker, false);
  assert.equal(app.botPickerError, '');
  assert.equal(app._goalRetry, null);
});

test('a goal taken after the picker was dismissed leaves the next draft alone', async () => {
  const { app, answer } = await startWithPendingGoal();
  app.showBotPicker = true;
  app.closeBotPicker();
  app.showBotPicker = true;
  draftGoal(app);

  await answer({ ok: true });

  assert.equal(app.botGoalDraft.goal, 'Follow the listings');
});
