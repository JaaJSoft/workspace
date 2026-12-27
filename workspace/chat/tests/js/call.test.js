'use strict';

// What the chat page shows of the call of the open conversation, and the tab
// it opens it in.

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const ME = 7;
// The call of conversation c1, with these people in it.
const live = (...userIds) => ({
  uuid: 'call-1',
  source: { type: 'conversation', uuid: 'c1' },
  live_since: '2026-12-26T10:00:00Z',
  participants: userIds.map((id) => ({ user: { id } })),
});

// `calls` is what the server says of the call of each conversation. `tab` is
// what the browser finds under the name of the call, null when it refuses.
function build({ calls = {}, tab = null } = {}) {
  const seen = { reads: [], opened: [], warnings: [] };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/latest_only.js',
    'workspace/chat/ui/static/chat/ui/js/call.js',
  ], {
    callsApi: {
      read: async (path) => {
        seen.reads.push(path);
        const answer = calls[path.split('=')[1]];
        return typeof answer === 'function' ? answer() : answer;
      },
    },
    AppAlert: { warning: (message) => seen.warnings.push(message) },
    open: (url, name) => {
      seen.opened.push([url, name]);
      return tab;
    },
  });
  const page = Object.assign(ctx.chatCallMixin(), {
    currentUserId: ME,
    activeConversation: { uuid: 'c1' },
    isBotConversation: (conversation) => Boolean(conversation.is_bot_conversation),
  });
  return { page, seen };
}

// A tab of the browser: where it is, and whether it was sent elsewhere.
function browserTab(pathname) {
  const tab = { focused: false, address: null, focus: () => { tab.focused = true; } };
  Object.defineProperty(tab, 'location', {
    get: () => ({ pathname }),
    set: (address) => { tab.address = address; },
  });
  return tab;
}

test('a call someone is in is shown, one nobody is in is not', async () => {
  const { page, seen } = build({ calls: { c1: [live(1)], c2: [{ ...live(), live_since: null }] } });

  await page.refreshCall();
  assert.equal(page.call.uuid, 'call-1');
  assert.deepStrictEqual(seen.reads, ['?source=c1']);

  page.activeConversation = { uuid: 'c2' };
  await page.refreshCall();
  assert.equal(page.call, null);
});

test('no call is asked for with a bot, nor with no conversation open', async () => {
  const { page, seen } = build();
  for (const conversation of [{ uuid: 'c2', is_bot_conversation: true }, null]) {
    page.activeConversation = conversation;
    page.call = live(1);
    await page.refreshCall();
    assert.equal(page.call, null);
  }
  assert.deepStrictEqual(seen.reads, []);
});

test('a call that cannot be read is not shown, one already shown stays', async () => {
  let answer = null;
  const { page } = build({ calls: { c1: () => answer } });
  await page.refreshCall();
  assert.equal(page.call, null);

  answer = [live(1)];
  await page.refreshCall();
  answer = null;
  await page.refreshCall();
  assert.equal(page.call.uuid, 'call-1');
});

test('a call is not shown in the conversation opened after its own', async () => {
  const { page } = build({ calls: { c1: [live(1)], c2: null } });
  await page.refreshCall();
  page.activeConversation = { uuid: 'c2' };

  const reading = page.refreshCall();
  assert.equal(page.call, null, 'before the server says anything of this one');
  await reading;
  assert.equal(page.call, null, 'nor when it cannot say');
});

test('the answer for a conversation left meanwhile is dropped', async () => {
  let answerFirst;
  const { page } = build({
    calls: { c1: () => new Promise((resolve) => { answerFirst = () => resolve([live(1)]); }), c2: [] },
  });

  const first = page.refreshCall();
  page.activeConversation = { uuid: 'c2' };
  await page.refreshCall();
  answerFirst();
  await first;

  assert.equal(page.call, null);
});

test('what is told of the call shown reads it again, of another nothing', () => {
  const { page } = build();
  let refreshed = 0;
  page.refreshCall = () => { refreshed += 1; };

  // One begins: it names the conversation.
  page.onCallChanged({ uuid: 'call-1', source: { type: 'conversation', uuid: 'c2' } });
  assert.equal(refreshed, 0);
  page.onCallChanged({ uuid: 'call-1', source: { type: 'conversation', uuid: 'c1' } });
  assert.equal(refreshed, 1);

  // Someone comes in: it names the call.
  page.onCallChanged({ uuid: 'p1', call: 'call-1' });
  assert.equal(refreshed, 1, 'no call is shown yet');
  page.call = live(1);
  page.onCallChanged({ uuid: 'p1', call: 'call-1' });
  assert.equal(refreshed, 2);
  page.onCallChanged({ uuid: 'p1', call: 'call-9' });
  assert.equal(refreshed, 2);
});

test('the banner counts who is there, and knows its own reader', () => {
  const { page } = build();
  assert.equal(page.isInCall(), false);

  page.call = live(1);
  assert.equal(page.callLabel(), 'Call in progress - 1 participant');
  assert.equal(page.isInCall(), false);

  page.call = live(1, ME);
  assert.equal(page.callLabel(), 'Call in progress - 2 participants');
  assert.equal(page.isInCall(), true);
});

test('a call opens in a tab of its own, found by its name', () => {
  const tab = browserTab('blank');
  const { page, seen } = build({ tab });

  page.openCall();

  assert.deepStrictEqual(seen.opened, [['', 'call-c1']]);
  assert.equal(tab.address, '/calls/conversation/c1');
  assert.equal(tab.focused, true);
});

test('the tab that is in the call is shown again, not loaded again', () => {
  const tab = browserTab('/calls/conversation/c1');
  const { page } = build({ tab });
  page.call = live(1, ME);

  page.openCall();

  assert.equal(tab.address, null);
  assert.equal(tab.focused, true);
});

test('a tab left on a call that is over comes in again', () => {
  const tab = browserTab('/calls/conversation/c1');
  const { page } = build({ tab });
  page.call = live(1);

  page.openCall();

  assert.equal(tab.address, '/calls/conversation/c1');
});

test('someone in the call from elsewhere opens it here all the same', () => {
  const tab = browserTab('blank');
  const { page } = build({ tab });
  page.call = live(ME);

  page.openCall();

  assert.equal(tab.address, '/calls/conversation/c1');
});

test('a browser that refuses the tab is explained', () => {
  const { page, seen } = build({ tab: null });
  page.openCall();
  assert.deepStrictEqual(seen.warnings, ['Allow pop-ups to open the call.']);
});
