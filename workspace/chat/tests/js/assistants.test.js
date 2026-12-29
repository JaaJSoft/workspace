'use strict';

// Asking an assistant a question from any page: which one is offered first,
// and the conversation a question starts.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript } = require('../../../common/tests/js/loader');

const ADA = { id: 1, username: 'ada' };
const BOB = { id: 2, username: 'bob' };

const ok = (body) => ({ ok: true, status: 200, json: async () => body });
const refused = (status, body = {}) => ({ ok: false, status, json: async () => body });

function boot({ settings = [], respond = () => null } = {}) {
  const stored = new Map();
  const requests = [];
  let started = 0;
  const { chatAssistants } = loadScript('workspace/chat/ui/static/chat/ui/js/assistants.js', {
    localStorage: {
      getItem: (key) => stored.get(key) ?? null,
      setItem: (key, value) => stored.set(key, value),
    },
    getCSRFToken: () => 'token',
    fetch: async (url, options = {}) => {
      const request = { url, body: options.body && JSON.parse(options.body) };
      requests.push(request);
      const answer = respond(request);
      if (answer) return answer;
      if (url === '/api/v1/ai/bots') return ok([ADA, BOB]);
      if (url.startsWith('/api/v1/settings')) return ok(settings);
      if (url === '/api/v1/chat/conversations') return ok({ uuid: `c${++started}` });
      return ok({});
    },
  });
  const posted = () => requests.filter((request) => request.body);
  return { chatAssistants, requests, posted };
}

const ids = (assistants) => Array.from(assistants, (assistant) => assistant.id);

test('the assistant talked to last comes first, the others in their order', async () => {
  const { chatAssistants } = boot();
  assert.deepEqual(ids(await chatAssistants.list()), [ADA.id, BOB.id]);

  await chatAssistants.start(BOB);

  assert.deepEqual(ids(await chatAssistants.list()), [BOB.id, ADA.id]);
});

test('the list is asked for once, and again after a failure', async () => {
  let failing = true;
  const { chatAssistants, requests } = boot({
    respond: ({ url }) => (failing && url === '/api/v1/ai/bots' ? refused(500) : null),
  });
  await assert.rejects(chatAssistants.list());
  failing = false;

  await chatAssistants.list();
  await chatAssistants.list();

  assert.equal(requests.length, 2);
});

test('a question is posted in a new conversation, which is handed back', async () => {
  const { chatAssistants, posted } = boot();

  const conversation = await chatAssistants.ask(ADA, 'What is due?');

  assert.equal(conversation.uuid, 'c1');
  assert.deepEqual(posted(), [
    { url: '/api/v1/chat/conversations', body: { members: [ADA.id] } },
    { url: '/api/v1/chat/conversations/c1/messages', body: { body: 'What is due?' } },
  ]);
});

test('the question carries the reasoning effort kept from the composer, but not auto', async () => {
  const asked = async (reasoningEffort) => {
    const { chatAssistants, posted } = boot({
      settings: [
        { module: 'chat', key: 'sidebar_collapsed', value: true },
        { module: 'chat', key: 'preferences', value: { reasoningEffort } },
      ],
    });
    await chatAssistants.ask(ADA, 'Hi');
    return posted().at(-1).body;
  };

  assert.deepEqual(await asked('high'), { body: 'Hi', reasoning_effort: 'high' });
  assert.deepEqual(await asked('auto'), { body: 'Hi' });
});

test('settings that cannot be read do not hold the question back', async () => {
  const { chatAssistants, posted } = boot({
    respond: ({ url }) => (url.startsWith('/api/v1/settings') ? refused(500) : null),
  });

  await chatAssistants.ask(ADA, 'Hi');

  assert.deepEqual(posted().at(-1).body, { body: 'Hi' });
});

test('asking again after a refused question goes on in the same conversation', async () => {
  let refusing = true;
  const { chatAssistants, posted } = boot({
    respond: ({ url }) => (refusing && url.endsWith('/messages') ? refused(400) : null),
  });
  await assert.rejects(
    chatAssistants.ask(ADA, 'Too long'),
    (error) => error.response.status === 400,
  );
  refusing = false;

  const conversation = await chatAssistants.ask(ADA, 'Shorter');
  const next = await chatAssistants.ask(ADA, 'Another');

  assert.equal(conversation.uuid, 'c1');
  assert.equal(next.uuid, 'c2');
  assert.equal(posted().filter(({ url }) => url === '/api/v1/chat/conversations').length, 2);
});

test('an assistant answered at a second attempt is the one talked to last', async () => {
  let refusing = true;
  const { chatAssistants } = boot({
    respond: ({ url }) => (refusing && url.endsWith('/messages') ? refused(400) : null),
  });
  await assert.rejects(chatAssistants.ask(ADA, 'Too long'));
  await assert.rejects(chatAssistants.ask(BOB, 'Too long'));
  refusing = false;

  await chatAssistants.ask(ADA, 'Shorter');

  assert.deepEqual(ids(await chatAssistants.list()), [ADA.id, BOB.id]);
});
