'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const A = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';

const BODY = { name: 'body' };
const ROW = { name: 'the row clicked in the list' };

// The conversations mixin with every collaborator of selectConversation
// stubbed. The opening's requests have all answered by the time its last
// step runs, so what the reader did meanwhile is the `nearBottom` it finds
// and the element that took the focus while the last of them was out.
function buildApp({ nearBottom, focusedMeanwhile = ROW }) {
  const calls = [];
  const document = { getElementById: () => null, body: BODY, activeElement: ROW };
  const ctx = loadScripts(['workspace/common/static/ui/js/uuid.js', 'workspace/chat/ui/static/chat/ui/js/conversations.js'], {
    document,
    localStorage: { getItem: () => '', setItem() {}, removeItem() {} },
    location: { pathname: '/chat' },
    getCSRFToken: () => 'token',
    navHistory: { push() {}, replace() {} },
    fetch: async () => ({ ok: true, json: async () => ({}) }),
  });
  const app = ctx.chatConversationsMixin();
  Object.assign(app, {
    refreshConversationList() {},
    messageBody: '',
    clearAttachments() {},
    $nextTick: async (fn) => {
      if (fn) fn();
    },
    async loadMessages() {},
    async markAsRead() {},
    async loadPinnedMessages() {
      document.activeElement = focusedMeanwhile;
    },
    _isNearBottom: () => nearBottom,
    scrollToBottom: () => calls.push('scroll'),
    getMessageInput: () => ({ focus: () => calls.push('focus') }),
  });
  return { ctx, app, calls };
}

test('the opening ends on the newest message for a reader still at the end', async () => {
  const { app, calls } = buildApp({ nearBottom: true });

  await app.selectConversation({ uuid: A });

  assert.deepStrictEqual(calls, ['scroll', 'focus']);
});

test('the opening leaves a reader who went up where they are', async () => {
  // Its last step runs once the read receipt and the pins have answered: by
  // then the reader may have scrolled up or loaded an older page.
  const { app, calls } = buildApp({ nearBottom: false });

  await app.selectConversation({ uuid: A });

  assert.deepStrictEqual(calls, ['focus']);
});

test('the opening leaves the focus where the reader took it while it loaded', async () => {
  // The composer of a thread, the search, a menu: typed on, the text would go
  // to the conversation instead, and a menu closes when it loses the focus.
  const { app, calls } = buildApp({
    nearBottom: true,
    focusedMeanwhile: { name: 'the composer of a thread' },
  });

  await app.selectConversation({ uuid: A });

  assert.deepStrictEqual(calls, ['scroll']);
});

test('the opening takes a focus nobody has', async () => {
  // The row clicked was redrawn, or the list holding it hidden, on a phone.
  for (const nobody of [BODY, null]) {
    const { app, calls } = buildApp({ nearBottom: true, focusedMeanwhile: nobody });

    await app.selectConversation({ uuid: A });

    assert.deepStrictEqual(calls, ['scroll', 'focus']);
  }
});

test('one left for another before it was open does not touch the other', async () => {
  const { app, calls } = buildApp({ nearBottom: true });
  const B = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c';
  let kept;
  app._keepConversation = () => new Promise((resolve) => { kept = resolve; });
  const opening = app.selectConversation({ uuid: A, is_temporary: true });
  while (!kept) await new Promise((resolve) => setImmediate(resolve));
  await app.selectConversation({ uuid: B });
  assert.deepStrictEqual(calls, ['scroll', 'focus']);

  kept();
  await opening;
  assert.deepStrictEqual(calls, ['scroll', 'focus']);
});

test('the pins that come after another conversation was opened are not its own', async () => {
  const { ctx } = buildApp({ nearBottom: true });
  loadScripts(['workspace/chat/ui/static/chat/ui/js/messages.js'], {}, ctx);
  const app = Object.assign(ctx.chatMessagesMixin(), { pinnedMessages: [], activeConversation: { uuid: A } });
  ctx.fetch = async () => ({ ok: true, json: async () => ['pin of A'] });

  await app.loadPinnedMessages(A);
  assert.deepStrictEqual(Array.from(app.pinnedMessages), ['pin of A']);
  app.activeConversation = { uuid: 'B' };
  app.pinnedMessages = ['pin of B'];
  await app.loadPinnedMessages(A);
  assert.deepStrictEqual(Array.from(app.pinnedMessages), ['pin of B']);
});

test('a temporary conversation that could not be kept says so, and is kept at the next opening', async () => {
  const { ctx, app } = buildApp({ nearBottom: true });
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  ctx.gettext = (text) => text;
  ctx.apiErrorFrom = async (response, fallback) => fallback;
  const conversation = { uuid: A, is_temporary: true };

  for (const failure of [async () => ({ ok: false, status: 502 }), async () => { throw new Error('offline'); }]) {
    ctx.fetch = failure;
    await app._keepConversation(conversation);
  }
  assert.strictEqual(alerts.length, 2);
  assert.strictEqual(conversation.is_temporary, true);

  ctx.fetch = async () => ({ ok: true });
  await app._keepConversation(conversation);
  assert.strictEqual(alerts.length, 2);
  assert.strictEqual(conversation.is_temporary, false);
});
