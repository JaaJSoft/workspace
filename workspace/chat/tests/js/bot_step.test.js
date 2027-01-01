'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript, loadScripts } = require('../../../common/tests/js/loader');

// Composes the sse + bot mixins the way chatApp() does, with controllable
// timers so the failsafe hide can be triggered synchronously.
// What the page embeds of the tools a bot can run. A call is told by the
// name of its tool, and shown from here.
const BADGES = {
  web_search: { icon: '🔍', label: 'Searched the web', running_label: 'Searching the web', detail_key: 'query' },
  send_email: {
    icon: '📤', label: 'Sent an email', running_label: 'Sending an email', asked_label: 'Asked to send an email', detail_key: 'subject',
  },
};

function buildApp() {
  const timers = { fns: [], cleared: 0, ticks: [], stopped: 0 };
  const stubs = {
    setTimeout: (fn) => { timers.fns.push(fn); return timers.fns.length; },
    clearTimeout: (id) => { if (id) timers.cleared++; },
    setInterval: (fn) => { timers.ticks.push(fn); return timers.ticks.length; },
    clearInterval: (id) => { if (id) timers.stopped++; },
    document: {
      getElementById: (id) => (id === 'ai-tool-badges-data' ? { textContent: JSON.stringify(BADGES) } : null),
    },
  };
  const sseCtx = loadScripts(
    [
      'workspace/chat/ui/static/chat/ui/js/threads.js',
      'workspace/common/static/ui/js/ai_tool_call.js',
      'workspace/common/static/ui/js/ai_work.js',
      'workspace/chat/ui/static/chat/ui/js/sse.js',
    ],
    stubs,
  );
  const botCtx = loadScript('workspace/chat/ui/static/chat/ui/js/bot.js', stubs);
  // Same order as chatApp(): sse first, bot last, so an overlapping key
  // resolves here the way it does in production.
  // The pane at its end, 1000px down. Each change below grows it by a
  // row, as the bubble does; $nextTick callbacks wait for flush().
  // A browser clamps scrollTop to the end of the content.
  let top = 1000;
  const container = {
    scrollHeight: 1500,
    clientHeight: 500,
    get scrollTop() { return top; },
    set scrollTop(value) { top = Math.min(value, this.scrollHeight - this.clientHeight); },
  };
  const ticks = [];
  const scroll = {
    container,
    nearBottom: true,
    flush() { while (ticks.length) ticks.shift()(); },
  };
  const app = Object.assign({}, sseCtx.chatThreadsMixin(), sseCtx.chatSseMixin(), sseCtx.aiWorkMixin(), botCtx.chatBotMixin(), {
    activeConversation: { uuid: 'conv-1' },
    hasNewerMessages: false,
    $refs: { messagesContainer: container },
    _isNearBottom: () => scroll.nearBottom,
    // The follow of a sent message, which keeps up with any later growth,
    // a row the reader opens included: the bubble must not arm it.
    scrollToBottom: () => { throw new Error('scrollToBottom'); },
    $nextTick: (fn) => { container.scrollHeight += 20; ticks.push(fn); },
  });
  return { app, timers, scroll };
}

test('a tool call that starts raises the typing indicator and is stored as running', () => {
  const { app } = buildApp();

  app.handleSSEToolCallStarted({
    uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{"query":"paris"}',
  });

  assert.equal(app.botTyping, true);
  // The event names the tool; how it shows comes from what the page embeds.
  assert.deepStrictEqual(
    Array.from(app.botSteps, s => ({ ...s })),
    [{
      id: 'c1',
      running: true,
      failed: false,
      icon: '🔍',
      label: 'Searched the web',
      runningLabel: 'Searching the web',
      askedLabel: 'Searched the web',
      detailKey: 'query',
      arguments: '{"query":"paris"}',
    }],
  );
  assert.equal(app.botStepsRunning(), true);
});

test('a completion ends its own row, not the last one', () => {
  // A round dispatches independent tools together: the call that ends
  // first is rarely the one shown last.
  const { app } = buildApp();
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'read_a', arguments: '{}' });
  app.handleSSEToolCallStarted({ uuid: 'c2', conversation: 'conv-1', tool: 'read_b', arguments: '{}' });

  app.handleSSEToolCallFinished({ uuid: 'c1', conversation: 'conv-1' });

  assert.deepStrictEqual(
    Array.from(app.botSteps, s => [s.id, s.running]),
    [['c1', false], ['c2', true]],
  );
  assert.equal(app.botStepsRunning(), true);
});

test('a call that only asked to confirm does not read as done', () => {
  const { app } = buildApp();
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'send_email', arguments: '{}' });
  app.handleSSEToolCallStarted({ uuid: 'c2', conversation: 'conv-1', tool: 'send_email', arguments: '{}' });
  app.handleSSEToolCallStarted({ uuid: 'c3', conversation: 'conv-1', tool: 'send_email', arguments: '{}' });

  app.handleSSEToolCallFinished({ uuid: 'c1', conversation: 'conv-1', outcome: 'asked' });
  app.handleSSEToolCallFinished({ uuid: 'c2', conversation: 'conv-1', outcome: 'failed' });
  app.handleSSEToolCallFinished({ uuid: 'c3', conversation: 'conv-1', outcome: 'done' });

  assert.deepStrictEqual(
    Array.from(app.botSteps, s => [s.label, s.running, s.failed]),
    [['Asked to send an email', false, false], ['Sent an email', false, true], ['Sent an email', false, false]],
  );
});

test('the rows stay in call order whatever order the calls end in', () => {
  const { app } = buildApp();
  ['c1', 'c2', 'c3'].forEach(id =>
    app.handleSSEToolCallStarted({ uuid: id, conversation: 'conv-1', tool: id, arguments: '{}' }),
  );

  ['c3', 'c1', 'c2'].forEach(id =>
    app.handleSSEToolCallFinished({ uuid: id, conversation: 'conv-1' }),
  );

  assert.deepStrictEqual(Array.from(app.botSteps, s => s.id), ['c1', 'c2', 'c3']);
  assert.equal(app.botStepsRunning(), false);
});

test('a completion whose opening step is unknown is ignored', () => {
  // Its step can have fallen out of the capped mailbox, or been queued
  // before this connection opened.
  const { app } = buildApp();
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'read_a', arguments: '{}' });

  app.handleSSEToolCallFinished({ uuid: 'gone', conversation: 'conv-1' });

  assert.deepStrictEqual(
    Array.from(app.botSteps, s => [s.id, s.running]),
    [['c1', true]],
  );
});

test('a tool that returns after its reply was cancelled raises nothing', () => {
  // The cancel says the reply is over while the tool still runs; its end
  // comes after, and nothing would lower the indicator a second time.
  const { app } = buildApp();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'read_a', arguments: '{}' });
  app.handleSSEGenerationFinished({ conversation: 'conv-1' });
  assert.equal(app.botTyping, false);

  app.handleSSEToolCallFinished({ uuid: 'c1', conversation: 'conv-1' });

  assert.equal(app.botTyping, false);
});

test('a step delivered twice is shown once', () => {
  // A tab that joins a stream already open is given the queued steps by the
  // server, and a step queued at that very moment reaches it through the
  // stream as well.
  const { app } = buildApp();
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'read_a', arguments: '{}' });
  app.handleSSEToolCallStarted({ uuid: 'c2', conversation: 'conv-1', tool: 'read_b', arguments: '{}' });

  app.handleSSEToolCallStarted({ uuid: 'c2', conversation: 'conv-1', tool: 'read_b', arguments: '{}' });

  assert.deepStrictEqual(Array.from(app.botSteps, s => s.id), ['c1', 'c2']);
});

test('a step delivered again after it ended stays ended', () => {
  const { app } = buildApp();
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'read_a', arguments: '{}' });
  app.handleSSEToolCallFinished({ uuid: 'c1', conversation: 'conv-1' });

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'read_a', arguments: '{}' });

  assert.deepStrictEqual(Array.from(app.botSteps, s => [s.id, s.running]), [['c1', false]]);
});

test('no step at all counts as nothing running', () => {
  const { app } = buildApp();

  assert.equal(app.botStepsRunning(), false);
});

test('a tool call of another conversation is ignored', () => {
  const { app } = buildApp();

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-2', tool: 'web_search', arguments: '{}' });

  assert.equal(app.botTyping, false);
  assert.equal(app.botSteps.length, 0);
});

test('a tool call with no active conversation is ignored', () => {
  const { app } = buildApp();
  app.activeConversation = null;

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });

  assert.equal(app.botTyping, false);
  assert.equal(app.botSteps.length, 0);
});

test('later steps accumulate in order and re-arm the failsafe', () => {
  const { app, timers } = buildApp();

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  app.handleSSEToolCallStarted({ uuid: 'c2', conversation: 'conv-1', tool: 'calendar', arguments: '{}' });

  assert.deepStrictEqual(
    Array.from(app.botSteps, s => s.label),
    ['Searched the web', 'calendar'],
  );
  assert.equal(timers.fns.length, 2, 'each step arms a fresh failsafe timer');
  assert.equal(timers.cleared, 1, 'the previous timer is cancelled');
});

test('the step list is capped', () => {
  const { app } = buildApp();

  for (let i = 0; i < 40; i++) {
    app.handleSSEToolCallStarted({ uuid: `c${i}`, conversation: 'conv-1', tool: `tool_${i}`, arguments: '{}' });
  }

  assert.equal(app.botSteps.length, 30);
  assert.equal(app.botSteps[app.botSteps.length - 1].label, 'tool_39');
});

test('the failsafe timer hides both the steps and the typing indicator', () => {
  const { app, timers } = buildApp();

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  timers.fns[timers.fns.length - 1]();

  assert.equal(app.botTyping, false);
  assert.equal(app.botSteps.length, 0);
});

test('clearBotStep cancels the timer and drops the steps', () => {
  const { app, timers } = buildApp();

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  app.clearBotStep();

  assert.equal(app.botSteps.length, 0);
  assert.equal(app._botStepTimer, null);
  assert.equal(timers.cleared, 1);
});

test('a reply that starts raises the indicator for the conversation on screen', () => {
  const { app } = buildApp();

  app.handleSSEGenerationStarted({ conversation: 'conv-1' });

  assert.equal(app.botTyping, true);
});

test('a reply that starts elsewhere leaves the conversation on screen alone', () => {
  const { app } = buildApp();

  app.handleSSEGenerationStarted({ conversation: 'conv-9' });

  assert.equal(app.botTyping, false);
  assert.ok(app.generatingConversations.has('conv-9'));
});

test('a reply that finishes lowers the indicator and drops its steps', () => {
  // A cancelled reply ends without a message to lower the bubble.
  const { app, timers } = buildApp();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });

  app.handleSSEGenerationFinished({ conversation: 'conv-1' });

  assert.equal(app.botTyping, false);
  assert.equal(app.botSteps.length, 0);
  assert.equal(app._botStepTimer, null);
  assert.ok(timers.cleared >= 1, 'the failsafe timer is cancelled');
  assert.equal(app.generatingConversations.has('conv-1'), false);
});

test('a reply that finishes elsewhere leaves the indicator on screen up', () => {
  const { app } = buildApp();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEGenerationStarted({ conversation: 'conv-9' });

  app.handleSSEGenerationFinished({ conversation: 'conv-9' });

  assert.equal(app.botTyping, true);
  assert.equal(app.generatingConversations.has('conv-9'), false);
});

test('a reply that started before a conversation is picked is not lost', () => {
  // The stream connects while the page is still booting, so the start can
  // land before activeConversation exists.
  const { app } = buildApp();
  app.activeConversation = null;

  app.handleSSEGenerationStarted({ conversation: 'conv-1' });

  assert.equal(app.botTyping, false);
  assert.ok(app.generatingConversations.has('conv-1'));
});

test('a reopened stream lowers the indicator of a reply not heard of for long', () => {
  // The stream dropped mid-reply and the end went by while the page was
  // away, past what the server keeps to replay.
  const { app } = buildApp();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  app._generationHeardAt['conv-1'] = Date.now() - 10 * 60 * 1000;

  app.dropSilentGenerations();

  assert.equal(app.botTyping, false);
  assert.equal(app.botSteps.length, 0);
  assert.equal(app.generatingConversations.has('conv-1'), false);
});

test('a reopened stream keeps the indicator of a reply heard of a moment ago', () => {
  // A reply still under way is announced again every minute, to a hidden
  // page too.
  const { app } = buildApp();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });

  app.dropSilentGenerations();

  assert.equal(app.botTyping, true);
  assert.equal(app.botSteps.length, 1);
  assert.ok(app.generatingConversations.has('conv-1'));
});

test('a tool call counts as news of its reply', () => {
  const { app } = buildApp();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app._generationHeardAt['conv-1'] = Date.now() - 10 * 60 * 1000;

  app.handleSSEToolCallFinished({ uuid: 'c1', conversation: 'conv-1' });
  app.dropSilentGenerations();

  assert.equal(app.botTyping, true);
});

test('a reopened stream lowers an indicator no reply was ever announced for', () => {
  const { app } = buildApp();
  app.botTyping = true;

  app.dropSilentGenerations();

  assert.equal(app.botTyping, false);
});

// The bubble the tool calls stack in grows at the end of the conversation.
// A reader there follows it, as they would a message that arrives.
test('a reader at the end follows the reply as it starts and as its tools run', () => {
  const { app, scroll } = buildApp();
  const { container } = scroll;
  const atEnd = () => container.scrollHeight - container.scrollTop - container.clientHeight;

  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  scroll.flush();
  assert.equal(atEnd(), 0);

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  scroll.flush();
  assert.equal(atEnd(), 0);

  app.handleSSEToolCallFinished({ uuid: 'c1', conversation: 'conv-1' });
  scroll.flush();
  assert.equal(atEnd(), 0);
});

test('a reader who scrolls up before the bubble is drawn is left there', () => {
  // Whether to follow is decided before the change; the scroll lands after
  // it is drawn, by which time the reader may have moved.
  const { app, scroll } = buildApp();

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  scroll.container.scrollTop = 400;
  scroll.flush();

  assert.equal(scroll.container.scrollTop, 400);
});

test('a reader further up is left where they are while the tools run', () => {
  const { app, scroll } = buildApp();
  scroll.nearBottom = false;
  scroll.container.scrollTop = 200;

  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  app.handleSSEToolCallFinished({ uuid: 'c1', conversation: 'conv-1' });
  scroll.flush();

  assert.equal(scroll.container.scrollTop, 200);
});

test('a reader on an older page is not scrolled by the tools of a reply', () => {
  // The end of what is on screen is not the end of the conversation there:
  // the newer pages come in when the reader scrolls to them.
  const { app, scroll } = buildApp();
  app.hasNewerMessages = true;

  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-1', tool: 'web_search', arguments: '{}' });
  scroll.flush();

  assert.equal(scroll.container.scrollTop, 1000);
});

test('the tools of a reply in another conversation scroll nothing', () => {
  const { app, scroll } = buildApp();

  app.handleSSEGenerationStarted({ conversation: 'conv-9' });
  app.handleSSEToolCallStarted({ uuid: 'c1', conversation: 'conv-9', tool: 'web_search', arguments: '{}' });
  scroll.flush();

  assert.equal(scroll.container.scrollTop, 1000);
});

// Composes the sse + conversations mixins so the restore path in
// selectConversation runs against the real implementation.
function buildAppWithConversations() {
  const timers = { fns: [], cleared: 0 };
  const stubs = {
    setTimeout: (fn) => { timers.fns.push(fn); return timers.fns.length; },
    clearTimeout: (id) => { if (id) timers.cleared++; },
    localStorage: { getItem: () => '', setItem: () => {}, removeItem: () => {} },
    setInterval: () => 1,
    clearInterval: () => {},
    // No #message-list in this harness: the server-rendered flag is absent,
    // so only the announced set can raise the indicator.
    document: { getElementById: () => null },
  };
  const sseCtx = loadScripts(
    [
      'workspace/common/static/ui/js/ai_work.js',
      'workspace/chat/ui/static/chat/ui/js/threads.js',
      'workspace/chat/ui/static/chat/ui/js/sse.js',
    ],
    stubs,
  );
  const convCtx = loadScript('workspace/chat/ui/static/chat/ui/js/conversations.js', stubs);
  const botCtx = loadScript('workspace/chat/ui/static/chat/ui/js/bot.js', stubs);
  const app = Object.assign(
    {},
    convCtx.chatConversationsMixin(),
    sseCtx.chatThreadsMixin(),
    sseCtx.chatSseMixin(),
    sseCtx.aiWorkMixin(),
    botCtx.chatBotMixin(),
    {
      activeConversation: null,
      clearAttachments() {},
      $refs: {},
      $nextTick: async () => {},
      _isNearBottom: () => true,
      loadMessages: async () => {},
      markAsRead: async () => {},
      loadPinnedMessages: async () => {},
      refreshConversationItems: () => {},
    },
  );
  return { app, timers };
}

test('a conversation selected after the start still shows the indicator', async () => {
  const { app } = buildAppWithConversations();

  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  await app.selectConversation({ uuid: 'conv-1' }, false);

  assert.equal(app.botTyping, true);
});

test('selecting a conversation with no reply under way leaves the indicator down', async () => {
  const { app } = buildAppWithConversations();

  app.handleSSEGenerationStarted({ conversation: 'conv-9' });
  await app.selectConversation({ uuid: 'conv-1' }, false);

  assert.equal(app.botTyping, false);
});

test('a reply that starts arms the failsafe so a lost end cannot strand the bubble', () => {
  const { app, timers } = buildApp();

  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  assert.equal(app.botTyping, true);
  timers.fns.forEach(fn => fn());

  assert.equal(app.botTyping, false);
});

test('a human message does not end a reply under way', async () => {
  // Only the bot's own message ends a generation.
  const { app } = buildAppWithConversations();
  Object.assign(app, {
    availableBots: [{ id: 7 }],
    conversations: [],
    _bumpConversationUnread: () => {},
  });
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });

  await app.handleSSEMessage({
    uuid: 'm1',
    conversation: 'conv-1',
    author: { id: 1 },
  });

  assert.ok(app.generatingConversations.has('conv-1'));

  await app.handleSSEMessage({
    uuid: 'm2',
    conversation: 'conv-1',
    author: { id: 7 },
  });

  assert.equal(app.generatingConversations.has('conv-1'), false);
});

// One reply for every round below unless a test says otherwise: rounds of
// the same reply share its start.
const REPLY_STARTED = new Date(Date.now() - 247 * 1000).toISOString();

function progressed(round, extra = {}) {
  return {
    conversation: 'conv-1',
    round,
    started: REPLY_STARTED,
    text: '',
    thinking: '',
    ...extra,
  };
}

test('a round raises the indicator and shows how far the reply has come', () => {
  const { app, timers } = buildApp();

  app.handleSSEGenerationProgressed(progressed(3, { text: 'Reading the changelog.' }));

  assert.equal(app.botTyping, true);
  assert.equal(app.botStatusHeading(), 'Round 3 · 4:07');
  assert.equal(app.botStatusText(), 'Reading the changelog.');
  assert.equal(timers.ticks.length, 1, 'the elapsed time keeps counting');
});

test('a round asked for in silence shows the end of its reasoning', () => {
  const { app } = buildApp();

  app.handleSSEGenerationProgressed(progressed(1, { thinking: '…then search the docs.' }));

  assert.equal(app.botStatusText(), '…then search the docs.');
});

test('a reply running for hours counts them', () => {
  const { app } = buildApp();
  const started = new Date(Date.now() - (2 * 3600 + 5 * 60 + 9) * 1000).toISOString();

  app.handleSSEGenerationProgressed(progressed(12, { started }));

  assert.equal(app.botStatusHeading(), 'Round 12 · 2:05:09');
});

test('a round replayed when the stream opens does not undo a later one', () => {
  const { app, timers } = buildApp();
  app.handleSSEGenerationProgressed(progressed(4, { text: 'latest' }));

  app.handleSSEGenerationProgressed(progressed(3, { text: 'replayed' }));

  assert.equal(app.botStatusText(), 'latest');
  assert.equal(timers.ticks.length, 1, 'one clock, however many rounds');
});

test('a round of another conversation is ignored', () => {
  const { app } = buildApp();

  app.handleSSEGenerationProgressed({ ...progressed(2), conversation: 'conv-2' });

  assert.equal(app.botStatus, null);
  assert.equal(app.botTyping, false);
});

test('a reply that finishes drops its status and stops the clock', () => {
  const { app, timers } = buildApp();
  app.handleSSEGenerationProgressed(progressed(2, { text: 'busy' }));

  app.handleSSEGenerationFinished({ conversation: 'conv-1' });

  assert.equal(app.botStatus, null);
  assert.equal(app.botStatusHeading(), '');
  assert.equal(timers.stopped, 1);
});

test('the failsafe drops the status with the steps', () => {
  const { app, timers } = buildApp();
  app.handleSSEGenerationProgressed(progressed(2));

  timers.fns[timers.fns.length - 1]();

  assert.equal(app.botStatus, null);
  assert.equal(app.botTyping, false);
});

test('a reader at the end follows the status line as a round starts', () => {
  const { app, scroll } = buildApp();
  const { container } = scroll;

  app.handleSSEGenerationProgressed(progressed(1, { text: 'Reading the changelog.' }));
  scroll.flush();

  assert.equal(container.scrollHeight - container.scrollTop - container.clientHeight, 0);
});

test('a reader further up stays put when a round starts', () => {
  const { app, scroll } = buildApp();
  scroll.nearBottom = false;
  scroll.container.scrollTop = 200;

  app.handleSSEGenerationProgressed(progressed(1));
  scroll.flush();

  assert.equal(scroll.container.scrollTop, 200);
  assert.equal(app.botStatus.round, 1);
});

test('a conversation selected mid-reply shows the round it is on', async () => {
  const { app } = buildAppWithConversations();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEGenerationProgressed(progressed(2, { text: 'Comparing offers.' }));

  await app.selectConversation({ uuid: 'conv-1' }, false);

  assert.equal(app.botStatus.round, 2);
  assert.equal(app.botStatusText(), 'Comparing offers.');
});

test('coming back to a conversation brings its latest round back', async () => {
  const { app } = buildAppWithConversations();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  await app.selectConversation({ uuid: 'conv-1' }, false);
  app.handleSSEGenerationProgressed(progressed(1));
  await app.selectConversation({ uuid: 'conv-2' }, false);
  app.handleSSEGenerationProgressed(progressed(3));

  await app.selectConversation({ uuid: 'conv-1' }, false);

  assert.equal(app.botStatus.round, 3);
});

test('a reply that ended leaves no round to bring back', async () => {
  const { app } = buildAppWithConversations();
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });
  app.handleSSEGenerationProgressed(progressed(6));
  app.handleSSEGenerationFinished({ conversation: 'conv-1' });
  // The next reply has not reached its first round yet.
  app.handleSSEGenerationStarted({ conversation: 'conv-1' });

  await app.selectConversation({ uuid: 'conv-1' }, false);

  assert.equal(app.botTyping, true);
  assert.equal(app.botStatus, null);
});

test('the first round of a later reply replaces the last round of the one before', () => {
  // A reply queued behind another starts with no end announced in between.
  const { app } = buildApp();
  const earlier = new Date(Date.now() - 600 * 1000).toISOString();
  app.handleSSEGenerationProgressed(progressed(7, { started: earlier, text: 'old' }));

  app.handleSSEGenerationProgressed(progressed(1, { text: 'new' }));

  assert.equal(app.botStatus.round, 1);
  assert.equal(app.botStatusText(), 'new');
});
