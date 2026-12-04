'use strict';

// What changes about a group reaches the page as it happens: a conversation
// this user is brought into appears, one they are taken out of goes, and the
// members and roles of the others are read again.

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const JS = 'workspace/chat/ui/static/chat/ui/js/';
const ME = 7;

// `answer(url, options)` stands in for the server when a test decides what
// each request gets, and when.
function buildApp({ fetched = null, fetchOk = true, shown = [], answer = null } = {}) {
  const calls = {
    requests: [], listRefreshes: 0, rowRefreshes: [], messageRefreshes: 0, closed: 0, said: [], errors: [],
  };
  const timers = [];
  const ctx = loadScripts([`${JS}members.js`, `${JS}sse.js`], {
    clearTimeout: (id) => { timers[id] = null; },
    setTimeout: (fn) => timers.push(fn) - 1,
    gettext: (text) => text,
    pgettext: (_context, text) => text,
    getCSRFToken: () => 'token',
    console: { error: (...args) => calls.errors.push(args) },
    document: { getElementById: (id) => (shown.includes(id) ? {} : null) },
    AppAlert: { info: (text) => calls.said.push(text) },
    // The confirmation dialog says yes.
    AppDialog: { confirm: async () => true },
    fetch: async (url, options) => {
      calls.requests.push(url);
      if (answer) return answer(url, options);
      return { ok: fetchOk, json: async () => fetched };
    },
  });
  const app = { ...ctx.chatMembersMixin(), ...ctx.chatSseMixin() };
  Object.assign(app, {
    currentUserId: ME,
    conversations: [
      { uuid: 'group', unread_count: 0, my_role: 'member', members: [{ user: { id: ME } }] },
      { uuid: 'other', unread_count: 0, members: [] },
    ],
    activeConversation: null,
    showInfoPanel: true,
    hasNewerMessages: false,
    _messageIdPrefix: () => 'msg',
    _refreshMessagesPreservingScroll: async () => { calls.messageRefreshes += 1; },
    closeConversation: () => { calls.closed += 1; },
    refreshConversationList: () => { calls.listRefreshes += 1; },
    // Copied out of the script's realm, which the assertions compare across.
    refreshConversationItems: (uuids, options) => {
      calls.rowRefreshes.push({ uuids: Array.from(uuids), options: { ...options } });
    },
  });
  // Runs what was scheduled, then lets the request it started be answered.
  const runTimers = async () => {
    for (const fn of timers.splice(0)) if (fn) fn();
    await new Promise((resolve) => setImmediate(resolve));
  };
  return { app, calls, timers, runTimers };
}

const line = (conversation) => ({
  uuid: 'line-1',
  conversation,
  message: { uuid: 'line-1', kind: 'system', author: { id: 2 }, tool_data: { type: 'member_added' } },
});

test('a system line counts as unread for nobody and leaves its conversation in place', async () => {
  const { app, calls } = buildApp();

  await app.handleSSEMessage(line('group'));

  assert.equal(app.conversations[0].unread_count, 0);
  assert.deepStrictEqual(calls.rowRefreshes, [{ uuids: ['group'], options: { bump: false } }]);
  assert.equal(calls.messageRefreshes, 0, 'the conversation is not on screen');
});

test('a system line shows in the conversation on screen', async () => {
  const { app, calls } = buildApp();
  app.activeConversation = app.conversations[0];

  await app.handleSSEMessage(line('group'));

  assert.equal(calls.messageRefreshes, 1);
});

test('a system line already on screen is not asked for again', async () => {
  const { app, calls } = buildApp({ shown: ['msg-line-1'] });
  app.activeConversation = app.conversations[0];

  await app.handleSSEMessage(line('group'));

  assert.equal(calls.messageRefreshes, 0);
});

test('a group this user is brought into joins the list', async () => {
  const { app, calls } = buildApp({ fetched: { uuid: 'new', unread_count: 0 } });

  await app.handleSSEMemberAdded({ conversation: 'new', user: { id: ME } });

  assert.deepStrictEqual(calls.requests, ['/api/v1/chat/conversations/new']);
  assert.ok(app.conversations.some((c) => c.uuid === 'new'));
  assert.equal(calls.listRefreshes, 1);
});

test('a group made with this user in it joins the list, once', async () => {
  const { app, calls } = buildApp({ fetched: { uuid: 'new', unread_count: 0 } });

  await app.handleSSEConversationCreated({ uuid: 'new' });
  await app.handleSSEConversationCreated({ uuid: 'new' });

  assert.equal(app.conversations.filter((c) => c.uuid === 'new').length, 1);
  assert.equal(calls.requests.length, 1, 'the page that made it lists it without asking');
});

test('someone else coming in has the members read again, one request for a burst', async () => {
  const fresh = { uuid: 'group', my_role: 'admin', members: [{ user: { id: ME } }, { user: { id: 9 } }] };
  const { app, calls, runTimers } = buildApp({ fetched: fresh });
  app.activeConversation = { uuid: 'group', my_role: 'member', members: [] };

  app.handleSSEMemberAdded({ conversation: 'group', user: { id: 9 } });
  app.handleSSEMemberUpdated({ conversation: 'group', user: { id: ME }, role: 'admin' });
  await runTimers();

  assert.deepStrictEqual(calls.requests, ['/api/v1/chat/conversations/group']);
  for (const conv of [app.conversations[0], app.activeConversation]) {
    assert.equal(conv.members.length, 2);
    assert.equal(conv.my_role, 'admin');
  }
  assert.deepStrictEqual(calls.rowRefreshes, [{ uuids: ['group'], options: { bump: false } }]);
});

test('a conversation this user is taken out of leaves the page, and says so when it was open', () => {
  const { app, calls } = buildApp();
  app.activeConversation = app.conversations[0];

  app.handleSSEMemberRemoved({ conversation: 'group', user: { id: ME } });

  assert.deepStrictEqual(app.conversations.map((c) => c.uuid), ['other']);
  assert.equal(app.activeConversation, null);
  assert.equal(app.showInfoPanel, false);
  assert.equal(calls.closed, 1);
  assert.equal(calls.listRefreshes, 1);
  assert.deepStrictEqual(calls.said, ['You are no longer in this conversation.']);
});

test('a conversation taken away while another one is open goes quietly', () => {
  const { app, calls } = buildApp();
  app.activeConversation = app.conversations[1];

  app.handleSSEMemberRemoved({ conversation: 'group', user: { id: ME } });

  assert.deepStrictEqual(app.conversations.map((c) => c.uuid), ['other']);
  assert.equal(app.activeConversation.uuid, 'other');
  assert.equal(calls.closed, 0);
  assert.deepStrictEqual(calls.said, []);
});

test('the echo of leaving finds nothing left to drop', () => {
  const { app, calls } = buildApp();
  app.conversations = [app.conversations[1]];

  app.handleSSEMemberLeft({ conversation: 'group', user: { id: ME } });

  assert.equal(calls.listRefreshes, 0);
  assert.deepStrictEqual(calls.said, []);
});

test('leaving from another page closes the conversation here without a word', () => {
  const { app, calls } = buildApp();
  app.activeConversation = app.conversations[0];

  app.handleSSEMemberLeft({ conversation: 'group', user: { id: ME } });

  assert.deepStrictEqual(app.conversations.map((c) => c.uuid), ['other']);
  assert.equal(app.activeConversation, null);
  assert.deepStrictEqual(calls.said, []);
});

test('the echo of leaving may come before the answer to the request', async () => {
  let app;
  const built = buildApp({
    answer: (_url, options) => {
      // The stream is ahead of the request that made it speak, and the
      // reader has opened another conversation by the time it is answered.
      if (options.method === 'DELETE') {
        app.handleSSEMemberLeft({ conversation: 'group', user: { id: ME } });
        app.activeConversation = app.conversations.find((c) => c.uuid === 'other');
      }
      return { ok: true, status: 204 };
    },
  });
  app = built.app;
  app.activeConversation = Object.assign(app.conversations[0], { kind: 'group', groups: [] });

  await app.leaveConversation();

  assert.deepStrictEqual(built.calls.errors, []);
  assert.deepStrictEqual(app.conversations.map((c) => c.uuid), ['other']);
  assert.equal(app.activeConversation.uuid, 'other');
  assert.deepStrictEqual(built.calls.said, []);
});

test('a group left again before it was read does not come back', async () => {
  let land;
  const { app, runTimers } = buildApp({
    answer: () => new Promise((resolve) => {
      land = () => resolve({ ok: true, json: async () => ({ uuid: 'new', unread_count: 0 }) });
    }),
  });

  const entering = app.handleSSEMemberAdded({ conversation: 'new', user: { id: ME } });
  app.handleSSEMemberRemoved({ conversation: 'new', user: { id: ME } });
  land();
  await entering;
  await runTimers();

  assert.deepStrictEqual(app.conversations.map((c) => c.uuid), ['group', 'other']);
});

// Each request waits until the test lets it land, in the order it chooses.
function heldRequests() {
  const landings = [];
  const answer = () => new Promise((resolve) => {
    landings.push((fresh) => resolve({ ok: true, json: async () => fresh }));
  });
  return { landings, answer };
}

test('the line of an arrival does not bring back a group left since', async () => {
  const { landings, answer } = heldRequests();
  const { app, runTimers } = buildApp({ answer });

  // Being brought in is told twice: the arrival, and the line the group
  // keeps of it. Each one reads the group.
  const entering = app.handleSSEMemberAdded({ conversation: 'new', user: { id: ME } });
  const following = app.handleSSEMessage(line('new'));
  app.handleSSEMemberRemoved({ conversation: 'new', user: { id: ME } });
  for (const land of landings) land({ uuid: 'new', unread_count: 0 });
  await Promise.all([entering, following]);
  await runTimers();

  assert.equal(landings.length, 2);
  assert.deepStrictEqual(app.conversations.map((c) => c.uuid), ['group', 'other']);
});

test('a group left and come back to is listed from the read of the return', async () => {
  const { landings, answer } = heldRequests();
  const { app, calls } = buildApp({ answer });

  const first = app.handleSSEMemberAdded({ conversation: 'new', user: { id: ME } });
  app.handleSSEMemberRemoved({ conversation: 'new', user: { id: ME } });
  const second = app.handleSSEMemberAdded({ conversation: 'new', user: { id: ME } });
  landings[0]({ uuid: 'new', unread_count: 0, title: 'From before' });
  await first;
  assert.ok(!app.conversations.some((c) => c.uuid === 'new'), 'the read from before the departure');
  landings[1]({ uuid: 'new', unread_count: 0, title: 'From the return' });
  await second;

  assert.equal(app.conversations.find((c) => c.uuid === 'new').title, 'From the return');
  assert.equal(calls.listRefreshes, 1);
});

test('members read twice keep the later answer, whichever comes back first', async () => {
  const landings = [];
  const { app } = buildApp({
    answer: () => new Promise((resolve) => {
      landings.push((fresh) => resolve({ ok: true, json: async () => fresh }));
    }),
  });

  const first = app._reloadConversation('group');
  const second = app._reloadConversation('group');
  landings[1]({ uuid: 'group', my_role: 'admin', members: [], avatar_initial: 'G' });
  await second;
  landings[0]({ uuid: 'group', my_role: 'member', members: [], avatar_initial: 'G' });

  assert.equal(await first, false);
  assert.equal(app.conversations[0].my_role, 'admin');
});

test('someone else going has the members read again', async () => {
  const fresh = { uuid: 'group', my_role: 'member', members: [{ user: { id: ME } }] };
  const { app, calls, runTimers } = buildApp({ fetched: fresh });

  app.handleSSEMemberLeft({ conversation: 'group', user: { id: 9 } });
  await runTimers();

  assert.deepStrictEqual(calls.requests, ['/api/v1/chat/conversations/group']);
  assert.deepStrictEqual(app.conversations.map((c) => c.uuid), ['group', 'other']);
});

test('a conversation gone while its members were asked for is left alone', async () => {
  const { app, calls, runTimers } = buildApp({ fetchOk: false });

  app.handleSSEMemberUpdated({ conversation: 'group', user: { id: 9 }, role: 'admin' });
  await runTimers();

  assert.equal(app.conversations[0].my_role, 'member');
  assert.deepStrictEqual(calls.rowRefreshes, []);
});

test('a new name and description reach the open conversation and its row at once', () => {
  const { app, calls } = buildApp();
  app.activeConversation = { uuid: 'group', title: 'Old', description: '' };

  app.handleSSEConversationUpdated({ uuid: 'group', title: 'Trip', description: 'Where we plan' });

  for (const conv of [app.conversations[0], app.activeConversation]) {
    assert.equal(conv.title, 'Trip');
    assert.equal(conv.description, 'Where we plan');
  }
  assert.deepStrictEqual(calls.requests, [], 'nothing waits on a request');
});

test('the initials of a renamed conversation are read again, its row drawn once', async () => {
  const fresh = { uuid: 'group', my_role: 'member', members: [], avatar_initial: 'T' };
  const { app, calls, runTimers } = buildApp({ fetched: fresh });
  app.activeConversation = { uuid: 'group', title: 'Old', avatar_initial: 'O' };

  app.handleSSEConversationUpdated({ uuid: 'group', title: 'Trip', description: '' });
  await runTimers();

  assert.equal(app.activeConversation.avatar_initial, 'T');
  assert.equal(app.conversations[0].avatar_initial, 'T');
  assert.equal(calls.rowRefreshes.length, 1);
});
