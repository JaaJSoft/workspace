'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

/**
 * Build a chatMessagesMixin() object with all of sendMessage()'s collaborators
 * stubbed, so the test exercises only the send-success control flow.
 *
 * @param {object} opts
 * @param {boolean} opts.ok - whether the simulated POST succeeds
 * @returns {{ app: object, counters: { refreshed: number, removed: number } }}
 */
function buildApp({ ok, duringPost = () => {}, withBot = false }) {
  let app;
  const bodies = [];
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/messages.js', {
    getCSRFToken: () => 'csrf-token',
    chatReasoningFields: () => ({ reasoning_effort: 'high' }),
    FormData,
    document: { getElementById: () => null },
    AppAlert: { error() {} },
    apiErrorFrom: async (response, fallback) => fallback,
    fetch: async (url, options) => {
      bodies.push(options.body);
      duringPost(app);
      return {
        ok,
        json: async () => ({ uuid: 'm1', created_at: '2026-01-01T00:00:00Z' }),
      };
    },
  });

  const counters = { refreshed: 0, removed: 0 };
  const refreshedWith = [];
  app = ctx.chatMessagesMixin();
  Object.assign(app, {
    messageBody: 'hello',
    pendingFiles: [],
    pendingPickedFiles: [],
    replyingTo: null,
    activeConversation: { uuid: 'c1' },
    botTyping: false,
    _lastTypingSent: 0,
    _clearDraft() {},
    cancelReply() {},
    _injectOptimisticMessage() {},
    _removeOptimisticMessage() { counters.removed++; },
    isBotConversation() { return withBot; },
    $nextTick() {},
    scrollToBottom() {},
    async _refreshCurrentMessages() {
      counters.refreshedAway = this.hasNewerMessages;
    },
    refreshConversationItems(uuids) {
      counters.refreshed++;
      refreshedWith.push(...uuids);
    },
  });
  return { app, counters, refreshedWith, bodies };
}

test('a successful send refreshes the conversation sidebar row so it bubbles to the top', async () => {
  const { app, counters, refreshedWith } = buildApp({ ok: true });
  await app.sendMessage();
  assert.equal(counters.refreshed, 1, 'sidebar row should refresh exactly once after a successful send');
  assert.deepStrictEqual(refreshedWith, ['c1'], 'the active conversation row should be the one refreshed');
});

test('a failed send does not refresh the conversation sidebar row', async () => {
  const { app, counters } = buildApp({ ok: false });
  await app.sendMessage();
  assert.equal(counters.refreshed, 0, 'sidebar should not refresh when the send fails');
  assert.equal(counters.removed, 1, 'the optimistic message should be rolled back on failure');
});

test('a message sent from the past is refreshed at the present', async () => {
  // A newer page landing while the POST is out sets the flag again; the
  // refresh that shows the sent message must still load the last page.
  const { app, counters } = buildApp({
    ok: true,
    duringPost: (a) => { a.hasNewerMessages = true; },
  });
  app.hasNewerMessages = true;
  await app.sendMessage();
  assert.equal(counters.refreshedAway, false);
});

test('a failed send from the past keeps the past on screen as it was', async () => {
  const { app } = buildApp({ ok: false });
  app.hasNewerMessages = true;
  await app.sendMessage();
  assert.equal(app.hasNewerMessages, true, 'the window is still cut off from the present');
});

test('a message to an assistant says how long it may reason, typed, with a file or spoken', async () => {
  const { app, bodies } = buildApp({ ok: true, withBot: true });
  app._showSent = async () => {};

  await app.sendMessage();
  app.messageBody = 'and this';
  app.pendingFiles = [new Blob(['x'])];
  await app.sendMessage();
  await app.sendVoiceMessage(new Blob(['x']), 2);

  const [typed, withFile, spoken] = bodies;
  assert.equal(JSON.parse(typed).reasoning_effort, 'high');
  assert.equal(withFile.get('reasoning_effort'), 'high');
  assert.equal(spoken.get('reasoning_effort'), 'high');
});

test('a message to a person says nothing of it', async () => {
  const { app, bodies } = buildApp({ ok: true });

  await app.sendMessage();

  assert.deepStrictEqual(JSON.parse(bodies[0]), { body: 'hello' });
});

test('an option picked for an assistant says it too', async () => {
  const bodies = [];
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/message_interaction.js', {
    getCSRFToken: () => 'csrf-token',
    chatReasoningFields: () => ({ reasoning_effort: 'low' }),
    CustomEvent: class {},
    dispatchEvent() {},
    fetch: async (url, options) => { bodies.push(JSON.parse(options.body)); return { ok: true, status: 201 }; },
  });

  await ctx.messageInteraction().answer('m1', 0, 'Formal');

  assert.deepStrictEqual(bodies, [{ option_index: 0, reasoning_effort: 'low' }]);
});

test('an option picked out of Chat is handed to the page around, and to it alone', async () => {
  const answering = ['chat:interaction-answering', { question: 'm1' }];
  for (const [status, answer, outcome] of [
    [201, { uuid: 'reply' }, ['chat:interaction-answered', { question: 'm1', answer: { uuid: 'reply' } }]],
    [409, null, ['chat:interaction-answered', { question: 'm1', answer: null }]],
    [500, null, ['chat:interaction-failed', { question: 'm1' }]],
  ]) {
    const told = [];
    const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/message_interaction.js', {
      getCSRFToken: () => 'csrf-token',
      chatAssistants: { reasoningFields: async () => ({}) },
      CustomEvent: class { constructor(type, { detail }) { Object.assign(this, { type, detail }); } },
      dispatchEvent: (event) => told.push([event.type, { ...event.detail }]),
      fetch: async () => ({ ok: status === 201, status, json: async () => answer }),
    });

    await ctx.messageInteraction({ embedded: true }).answer('m1', 0, 'Formal');

    assert.deepStrictEqual(told, [answering, outcome]);
  }
});
