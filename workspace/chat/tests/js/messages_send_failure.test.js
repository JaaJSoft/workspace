'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const COMMON = 'workspace/common/static/ui/js/';
const CHAT = 'workspace/chat/ui/static/chat/ui/js/';

const refused = (body) => ({ ok: false, status: 400, json: async () => body });
const brokenPage = { ok: false, status: 500, json: async () => { throw new SyntaxError('not JSON'); } };
const created = { ok: true, status: 201, json: async () => ({}) };

/**
 * The chat page with a conversation open and a request that waits: the test
 * does what the user does meanwhile, then answers it. `answer` is a response,
 * or an Error for a connection that drops.
 */
function chat({ panelOn = null } = {}) {
  const drafts = new Map();
  const revoked = [];
  const alerts = [];
  const requests = [];
  const answers = [];
  const ctx = loadScripts([
    `${COMMON}uuid.js`,
    `${COMMON}api_errors.js`,
    `${CHAT}conversations.js`,
    `${CHAT}messages.js`,
    `${CHAT}threads.js`,
  ], {
    getCSRFToken: () => 'token',
    chatUiHelpersMixin: () => ({}),
    chatInputMixin: () => ({}),
    chatRecorderMixin: () => ({}),
    chatReasoningFields: () => ({}),
    CustomEvent: class {},
    dispatchEvent() {},
    console: { ...console, error() {} },
    FormData,
    URL: { revokeObjectURL: (url) => revoked.push(url) },
    location: { pathname: '/chat', search: '' },
    localStorage: {
      getItem: (key) => (drafts.has(key) ? drafts.get(key) : null),
      setItem: (key, value) => drafts.set(key, value),
      removeItem: (key) => drafts.delete(key),
    },
    fetch: (url) => {
      requests.push(url);
      return new Promise((resolve, reject) => {
        answers.push((answer) => (answer instanceof Error ? reject(answer) : resolve(answer)));
      });
    },
  });
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const refreshed = [];
  const shown = [];
  const surface = panelOn ? ctx.chatThreadPanel(panelOn) : ctx.chatMessagesMixin();
  // Not the other way round: the panel finds the drafts in the scope it sits in.
  const app = Object.assign(ctx.chatConversationsMixin(), surface, {
    activeConversation: { uuid: 'a' },
    pendingFiles: [],
    pendingPickedFiles: [],
    botTyping: false,
    isBotConversation: () => false,
    refreshConversationItems: (uuids) => refreshed.push(...uuids),
    _injectOptimisticMessage() {},
    _removeOptimisticMessage() {},
    async _showSent() { shown.push([...revoked]); },
    scrollToBottom() {},
    $nextTick() {},
  });
  // What selectConversation does to the composer.
  const open = (uuid) => {
    app._saveDraft();
    app.activeConversation = uuid ? { uuid } : null;
    app.messageBody = uuid ? app._restoreDraft(uuid) : '';
    app.replyingTo = null;
    app.pendingFiles = [];
  };
  return {
    ctx, app, open, drafts, revoked, alerts, requests, refreshed, shown,
    answer: (value) => answers.shift()(value),
  };
}

for (const [name, failure] of [['refused', brokenPage], ['cut off', new TypeError('Failed to fetch')]]) {
  test(`a message ${name} after the user moved on becomes the draft of its own conversation`, async () => {
    const { app, open, drafts, alerts, revoked, answer } = chat();
    app.messageBody = 'for a';
    app.pendingFiles = [Object.assign(new Blob(['x']), { _preview: 'blob:1' })];
    const sending = app.sendMessage();
    open('b');
    app.messageBody = 'for b';
    app.botTyping = true;

    answer(failure);
    await sending;

    assert.equal(app.messageBody, 'for b');
    assert.equal(app.pendingFiles.length, 0);
    assert.equal(app.botTyping, true, 'the assistant of the other conversation is still typing');
    assert.equal(drafts.get('chat_draft_a'), 'for a');
    assert.deepStrictEqual(alerts, ['Failed to send the message.']);
    assert.deepStrictEqual(revoked, ['blob:1']);
  });
}

test('a message that fails is kept with the draft written after it', async () => {
  const { app, open, drafts, answer } = chat();
  app.messageBody = 'first';
  const sending = app.sendMessage();
  app.messageBody = 'second';
  open(null);

  answer(brokenPage);
  await sending;

  assert.equal(drafts.get('chat_draft_a'), 'first\n\nsecond');
});

test('a message that fails comes back ahead of what was written meanwhile', async () => {
  const { app, answer } = chat();
  app.messageBody = 'first';
  app.pendingPickedFiles = [{ uuid: 'f1' }];
  const sending = app.sendMessage();
  app.messageBody = 'second';
  app.pendingPickedFiles = [{ uuid: 'f1' }, { uuid: 'f2' }];

  answer(brokenPage);
  await sending;

  assert.equal(app.messageBody, 'first\n\nsecond');
  assert.deepStrictEqual(Array.from(app.pendingPickedFiles, (f) => f.uuid), ['f1', 'f2']);
});

test('a message that fails does not become the text of an edit begun meanwhile', async () => {
  const { app, answer } = chat();
  app.messageBody = 'unsent';
  const sending = app.sendMessage();
  app.editingMessageUuid = 'm1';
  app.messageBody = 'edited text';

  answer(brokenPage);
  await sending;

  assert.equal(app.editingMessageUuid, null);
  assert.equal(app.messageBody, 'unsent');
});

test('a refused message says why', async () => {
  const { app, alerts, answer } = chat();
  app.messageBody = 'hello';
  const sending = app.sendMessage();

  answer(refused({ files: ['Maximum 10 files per message.'] }));
  await sending;

  assert.equal(app.messageBody, 'hello');
  assert.deepStrictEqual(alerts, ['Maximum 10 files per message.']);
});

for (const [name, failure] of [['refused', brokenPage], ['cut off', new TypeError('Failed to fetch')]]) {
  test(`a reply ${name} comes back with its quote, typed or spoken`, async () => {
    const { app, answer } = chat();
    const quote = { uuid: 'm1', author: 'Bob', body: 'hi' };
    app.messageBody = 'answer';
    app.replyingTo = quote;
    const typed = app.sendMessage();
    assert.equal(app.replyingTo, null);
    answer(failure);
    await typed;
    assert.deepStrictEqual({ ...app.replyingTo }, quote);

    const spoken = app.sendVoiceMessage(new Blob(['x']), 2);
    assert.equal(app.replyingTo, null);
    answer(failure);
    assert.equal(await spoken, false);
    assert.deepStrictEqual({ ...app.replyingTo }, quote);
  });
}

test('a voice reply that fails leaves the conversation opened meanwhile alone', async () => {
  const { app, open, answer } = chat();
  app.replyingTo = { uuid: 'm1' };
  const sending = app.sendVoiceMessage(new Blob(['x']), 2);
  open('b');

  answer(brokenPage);
  await sending;

  assert.equal(app.replyingTo, null);
});

test('the picture of a file on its way is kept until its message is shown', async () => {
  const { app, shown, revoked, answer } = chat();
  app.pendingFiles = [Object.assign(new Blob(['x']), { _preview: 'blob:1' })];
  const sending = app.sendMessage();
  assert.deepStrictEqual(revoked, []);

  answer(created);
  await sending;

  assert.deepStrictEqual(shown, [[]], 'still there when the bubble is replaced');
  assert.deepStrictEqual(revoked, ['blob:1']);
});

test('the picture of a file that failed is still there in the composer', async () => {
  const { app, revoked, answer } = chat();
  const file = Object.assign(new Blob(['x']), { _preview: 'blob:1' });
  app.pendingFiles = [file];
  const sending = app.sendMessage();

  answer(brokenPage);
  await sending;

  assert.equal(app.pendingFiles[0], file);
  assert.deepStrictEqual(revoked, []);
});

for (const next of ['b', null]) {
  test(`a message sent before ${next ? 'opening another conversation' : 'closing it'} refreshes its own row only`, async () => {
    const { app, open, refreshed, shown, alerts, requests, answer } = chat();
    app.messageBody = 'for a';
    const sending = app.sendMessage();
    open(next);

    answer(created);
    await sending;

    assert.deepStrictEqual(requests, ['/api/v1/chat/conversations/a/messages']);
    assert.deepStrictEqual(refreshed, ['a']);
    assert.deepStrictEqual(shown, [], 'the list on screen is not the one it was sent to');
    assert.deepStrictEqual(alerts, []);
    assert.equal(app.messageBody, '');
  });
}

test('a thread reply that fails once the panel is closed waits in its thread', async () => {
  const { ctx, app, drafts, answer } = chat({ panelOn: 'r1' });
  app.messageBody = 'a reply';
  const sending = app.sendMessage();
  app.destroy();

  answer(brokenPage);
  await sending;
  assert.deepStrictEqual([...drafts], [['chat_draft_thread_r1', 'a reply']]);

  const reopened = Object.assign(ctx.chatConversationsMixin(), ctx.chatThreadPanel('r1'), {
    activeConversation: { uuid: 'a' },
    loadMessages: async () => ({}),
    $nextTick() {},
  });
  ctx.document = { getElementById: () => null };
  await reopened.init();
  assert.equal(reopened.messageBody, 'a reply');
  assert.equal(drafts.size, 0);
});
