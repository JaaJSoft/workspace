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
  const page = new EventTarget();
  let started = 0;
  // The one timer of a follow: `elapse(ms)` lets its delay go by.
  let timer = null;
  const { chatAssistants } = loadScript('workspace/chat/ui/static/chat/ui/js/assistants.js', {
    localStorage: {
      getItem: (key) => stored.get(key) ?? null,
      setItem: (key, value) => stored.set(key, value),
    },
    getCSRFToken: () => 'token',
    AbortController,
    setTimeout: (run, delay) => { timer = { run, delay }; return timer; },
    clearTimeout: (cleared) => { if (cleared === timer) timer = null; },
    addEventListener: page.addEventListener.bind(page),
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
  const announce = (type, detail) => page.dispatchEvent(Object.assign(new Event(`sse:${type}`), { detail }));
  const elapse = (delay) => {
    if (!timer || timer.delay > delay) return;
    const { run } = timer;
    timer = null;
    run();
  };
  return { chatAssistants, requests, posted, announce, elapse };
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

test('a question is posted in a new temporary conversation, which is handed back', async () => {
  const { chatAssistants, posted } = boot();

  const { conversation } = await chatAssistants.ask(ADA, 'What is due?');

  assert.equal(conversation.uuid, 'c1');
  assert.deepEqual(posted(), [
    { url: '/api/v1/chat/conversations', body: { members: [ADA.id], is_temporary: true } },
    { url: '/api/v1/chat/conversations/c1/messages', body: { body: 'What is due?' } },
  ]);
});

test('a follow-up goes in the conversation it follows', async () => {
  const { chatAssistants, posted } = boot();
  const { conversation } = await chatAssistants.ask(ADA, 'What is due?');

  const next = await chatAssistants.ask(ADA, 'And tomorrow?', conversation);

  assert.equal(next.conversation, conversation);
  assert.deepEqual(posted().map(({ url }) => url), [
    '/api/v1/chat/conversations',
    '/api/v1/chat/conversations/c1/messages',
    '/api/v1/chat/conversations/c1/messages',
  ]);
});

test('a conversation started with nothing to ask is listed in Chat', async () => {
  const { chatAssistants, posted } = boot();
  await chatAssistants.start(ADA);
  assert.deepEqual(posted(), [{ url: '/api/v1/chat/conversations', body: { members: [ADA.id] } }]);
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

  const { conversation } = await chatAssistants.ask(ADA, 'Shorter');
  const { conversation: next } = await chatAssistants.ask(ADA, 'Another');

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

const flush = () => new Promise((resolve) => setImmediate(resolve));
const QUESTION = { uuid: 'q', author: { id: 9 } };
const ANSWER = { uuid: 'a', author: { id: ADA.id }, body_html: '<p>Two things</p>' };

async function following() {
  // Newest first, as the server lists them. The answer before the question
  // belongs to an earlier one.
  let messages = [QUESTION, { uuid: 'old', author: { id: ADA.id } }];
  let failing = false;
  const page = (url) => {
    const { searchParams } = new URL(url, 'http://test');
    const [limit, offset] = ['limit', 'offset'].map((name) => Number(searchParams.get(name)));
    return messages.slice(offset, offset + limit);
  };
  const { chatAssistants, announce, requests, elapse } = boot({
    respond: ({ url }) => (url.includes('/messages?') ? (failing ? refused(502) : ok(page(url))) : null),
  });
  const heard = [];
  const stop = chatAssistants.follow(
    { conversation: { uuid: 'c1' }, assistant: ADA, message: QUESTION },
    {
      onRound: ({ round }) => heard.push(['round', round]),
      onToolStarted: ({ uuid }) => heard.push(['tool', uuid]),
      onToolFinished: ({ uuid }) => heard.push(['tool done', uuid]),
      onAnswer: (message) => heard.push(['answer', message.uuid]),
      onEnd: () => heard.push(['end']),
    },
  );
  await flush();
  const say = async (type, detail) => { announce(type, detail); await flush(); };
  const answered = () => { messages = [ANSWER, ...messages]; };
  const goOn = (count) => {
    messages = [...Array.from({ length: count }, (_, i) => ({ uuid: `later${i}`, author: { id: 9 } })), ...messages];
  };
  const fail = (value) => { failing = value; };
  const wait = async (ms) => { elapse(ms); await flush(); };
  return { heard, stop, say, answered, goOn, requests, fail, wait };
}

test('an answer is followed from the work on it to its message', async () => {
  const { heard, say, answered } = await following();
  assert.deepEqual(heard, []);

  await say('ai.generation.progressed', { conversation: 'c1', round: 1 });
  await say('ai.generation.progressed', { conversation: 'other', round: 2 });
  await say('ai.tool_call.started', { conversation: 'c1', uuid: 't1' });
  await say('ai.tool_call.finished', { conversation: 'c1', uuid: 't1' });
  answered();
  await say('chat.message.created', { conversation: 'c1', author: { id: ADA.id } });
  // Said after the message, about a reply already shown.
  await say('ai.generation.finished', { conversation: 'c1', message: QUESTION.uuid });

  assert.deepEqual(heard, [['round', 1], ['tool', 't1'], ['tool done', 't1'], ['answer', 'a']]);
});

test('a reply that ends without a message is said to have ended', async () => {
  const { heard, say } = await following();
  await say('ai.generation.finished', { conversation: 'other' });
  await say('ai.generation.finished', { conversation: 'c1', message: QUESTION.uuid });
  assert.deepEqual(heard, [['end']]);
});

test('the end of the reply before is not the end of this one', async () => {
  const { heard, say, answered } = await following();
  // Named by nobody when it answered no question, or when its worker died.
  for (const message of ['the question before', null]) {
    await say('ai.generation.finished', { conversation: 'c1', message });
    assert.deepEqual(heard, []);
  }

  answered();
  await say('ai.generation.finished', { conversation: 'c1', message: QUESTION.uuid });
  assert.deepEqual(heard, [['answer', 'a']]);
});

test('an answer is found however far the conversation went on since', async () => {
  const { heard, say, answered, goOn } = await following();
  answered();
  goOn(45);
  await say('ai.generation.finished', { conversation: 'c1', message: QUESTION.uuid });
  assert.deepEqual(heard, [['answer', 'a']]);
});

test('an answer missed while the stream was down is read when it is back', async () => {
  const { heard, say, answered } = await following();
  answered();
  await say('reconnect');
  assert.deepEqual(heard, [['answer', 'a']]);
});

test('nothing is heard once stopped', async () => {
  const { heard, stop, say, answered, requests } = await following();
  const before = requests.length;
  stop();
  answered();
  await say('chat.message.created', { conversation: 'c1', author: { id: ADA.id } });
  assert.deepEqual(heard, []);
  assert.equal(requests.length, before);
});

test('an answer that cannot be read when the reply ends is read again', async () => {
  const { heard, say, answered, fail, wait } = await following();
  answered();
  fail(true);
  await say('ai.generation.finished', { conversation: 'c1', message: QUESTION.uuid });
  assert.deepEqual(heard, []);

  fail(false);
  await wait(5000);
  assert.deepEqual(heard, [['answer', 'a']]);
});

test('a reply whose end was missed is over once the stream stops naming it', async () => {
  const { heard, say, wait } = await following();
  await say('ai.generation.started', { conversation: 'c1' });
  await wait(60000);
  assert.deepEqual(heard, []);
  await wait(90000);
  assert.deepEqual(heard, [['end']]);
});

test('a read tried again leaves the wait for the end as it was', async () => {
  const { heard, say, fail, wait } = await following();
  fail(true);
  await say('reconnect');
  fail(false);
  await wait(5000);
  assert.deepEqual(heard, []);
  await wait(90000);
  assert.deepEqual(heard, [['end']]);
});
