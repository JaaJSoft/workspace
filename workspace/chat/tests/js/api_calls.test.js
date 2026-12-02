'use strict';

// What the page sends to the API where the request is more than a path: a
// reaction is put or taken off, a notification level is written on one's own
// membership, people are added one request each, and leaving is removing
// oneself.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript, loadScripts } = require('../../../common/tests/js/loader');

const JS = 'workspace/chat/ui/static/chat/ui/js/';
const THUMBS_UP = '\u{1F44D}';

// base.html loads the reader of refused requests on every page.
const API_ERRORS = ['workspace/common/static/ui/js/uuid.js', 'workspace/common/static/ui/js/api_errors.js'];
const refused = (status, body) => ({ ok: false, status, json: async () => body });

function recorder(answer = () => ({ ok: true, json: async () => ({}) })) {
  const requests = [];
  const fetch = async (url, options = {}) => {
    requests.push({ url, method: options.method || 'GET', body: options.body });
    return answer(url, options);
  };
  return { requests, fetch };
}

function messages({ chips = [] } = {}) {
  const { requests, fetch } = recorder();
  const ctx = loadScript(`${JS}messages.js`, {
    getCSRFToken: () => 'token',
    fetch,
    console: { error: () => {} },
    document: {
      querySelectorAll: (selector) => (selector === '[data-reaction-of]' ? chips : []),
    },
  });
  const app = Object.assign(ctx.chatMessagesMixin(), {
    _refreshCurrentMessages: async () => {},
    _notifyPeerSurface: () => {},
  });
  return { app, requests };
}

const chip = (message, emoji, mine) => ({
  dataset: { reactionOf: message, emoji, mine: String(mine) },
});

test('a reaction the reader has not put is put', async () => {
  const { app, requests } = messages({ chips: [chip('m1', THUMBS_UP, false)] });

  await app.toggleReaction('m1', THUMBS_UP);

  assert.equal(requests.length, 1);
  assert.equal(requests[0].method, 'PUT');
  assert.equal(requests[0].url, `/api/v1/chat/messages/m1/reactions/${encodeURIComponent(THUMBS_UP)}`);
  assert.equal(requests[0].body, undefined);
});

test('a reaction the reader already put is taken off', async () => {
  const { app, requests } = messages({ chips: [chip('m1', THUMBS_UP, true)] });

  await app.toggleReaction('m1', THUMBS_UP);

  assert.equal(requests[0].method, 'DELETE');
});

test('the same emoji put by the reader on another message does not count', async () => {
  const { app, requests } = messages({ chips: [chip('m2', THUMBS_UP, true)] });

  await app.toggleReaction('m1', THUMBS_UP);

  assert.equal(requests[0].method, 'PUT');
});

test('the pinned messages are the message list filtered, sorted by the server', async () => {
  const { requests, fetch } = recorder(() => ({
    ok: true,
    json: async () => [{ uuid: 'new' }, { uuid: 'old' }],
  }));
  const ctx = loadScript(`${JS}messages.js`, { getCSRFToken: () => 'token', fetch });
  const app = ctx.chatMessagesMixin();

  await app.loadPinnedMessages('c1');

  assert.equal(
    requests[0].url,
    '/api/v1/chat/conversations/c1/messages?pinned=true&ordering=-pinned_at&limit=1000',
  );
  assert.deepStrictEqual(Array.from(app.pinnedMessages, (m) => m.uuid), ['new', 'old']);
});

function conversations(answer) {
  const { requests, fetch } = recorder(answer);
  const ctx = loadScripts([...API_ERRORS, `${JS}members.js`, `${JS}conversations.js`], {
    getCSRFToken: () => 'token',
    fetch,
    console: { error: () => {} },
    document: { getElementById: () => null },
  });
  const member = (id, level) => ({ role: 'member', notification_level: level, user: { id } });
  const conversation = () => ({
    uuid: 'c1',
    kind: 'group',
    my_role: 'admin',
    members: [member(1, 'all'), member(2, null)],
  });
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const app = Object.assign(ctx.chatConversationsMixin(), ctx.chatMembersMixin(), {
    currentUserId: 1,
    activeConversation: conversation(),
    conversations: [conversation()],
    refreshConversationList: () => {},
    $refs: { addMemberDialog: { close: () => { app.closed = true; } } },
  });
  return { app, requests, alerts };
}

const PINNED = '/api/v1/chat/conversations?pinned=true&ordering=pin_position&limit=1000';
const REORDER = '/api/v1/chat/conversations/reorder';

async function dropPinned(app, source, target) {
  app.draggingPinned = source;
  await app.onPinnedDrop({}, target);
}

test('a new order names every pin, whatever the sidebar shows of them', async () => {
  // The sidebar search hides b: the rows on screen are a and c only.
  const { app, requests } = conversations((url) => ({
    ok: true,
    json: async () => (url === PINNED ? [{ uuid: 'a' }, { uuid: 'b' }, { uuid: 'c' }] : {}),
  }));
  app.conversationSearch = 'design';

  await dropPinned(app, 'c', 'a');

  assert.deepStrictEqual(requests.map((r) => [r.method, r.url]), [
    ['GET', PINNED],
    ['POST', REORDER],
  ]);
  assert.equal(requests[1].body, '{"uuids":["c","a","b"]}');
});

test('an order the server refuses is said, not dropped in silence', async () => {
  // b was unpinned in another tab between the listing and the new order.
  const b = '0190a7c2-5b1e-7c3d-9e4f-0a1b2c3d4e5f';
  const { app, alerts } = conversations((url) =>
    url === PINNED
      ? { ok: true, json: async () => [{ uuid: 'a' }, { uuid: b }] }
      : refused(400, { uuids: [`Item ${b} does not exist or is out of your reach.`] }),
  );

  await dropPinned(app, b, 'a');

  assert.deepStrictEqual(alerts, ['1 item no longer exists or is out of your reach.']);
});

test('an order that never reached the server says it failed', async () => {
  const { app, alerts } = conversations(() => { throw new TypeError('Failed to fetch'); });

  await dropPinned(app, 'b', 'a');

  assert.deepStrictEqual(alerts, ['Could not reorder the pinned conversations']);
});

test('the notification level is the one of the reader membership', () => {
  const { app } = conversations();

  assert.equal(app.notificationLevel(), 'all');
  app.activeConversation.members[0].notification_level = 'mentions';
  assert.equal(app.notificationLevel(), 'mentions');
  // Never someone else's, which reads null.
  assert.equal(app.notificationLevel({ members: [{ user: { id: 2 }, notification_level: null }] }), 'all');
});

test('a new level is written on the reader membership, in the list too', async () => {
  const { app, requests } = conversations();

  await app.setNotificationLevel('none');

  assert.equal(requests[0].method, 'PATCH');
  assert.equal(requests[0].url, '/api/v1/chat/conversations/c1/members/1');
  assert.equal(requests[0].body, '{"notification_level":"none"}');
  assert.equal(app.notificationLevel(), 'none');
  assert.equal(app.notificationLevel(app.conversations[0]), 'none');
});

test('a level the server refuses goes back to what it was, and says why', async () => {
  const { app, alerts } = conversations(() => refused(400, { notification_level: ['"loud" is not a valid choice.'] }));

  await app.setNotificationLevel('loud');

  assert.equal(app.notificationLevel(), 'all');
  assert.deepStrictEqual(alerts, ['"loud" is not a valid choice.']);
});

test('a level refused with nothing to read falls back to the failure', async () => {
  const notJson = { ok: false, status: 502, json: async () => { throw new SyntaxError('Unexpected token <'); } };
  const { app, alerts } = conversations(() => notJson);

  await app.setNotificationLevel('none');

  assert.equal(app.notificationLevel(), 'all');
  assert.deepStrictEqual(alerts, ['Could not change the notification level']);
});

test('people are added one request each, and whoever is refused stays selected', async () => {
  const { app, requests, alerts } = conversations((url, options) => {
    const { user } = JSON.parse(options.body);
    return user === 4
      ? refused(400, { user: ['This item does not exist or is out of your reach.'] })
      : { ok: true, json: async () => ({ role: 'member', notification_level: null, user: { id: user } }) };
  });
  app.addMemberSelected = [{ id: 3 }, { id: 4 }];

  await app.confirmAddMembers();

  assert.deepStrictEqual(requests.map((r) => [r.method, r.url, r.body]), [
    ['POST', '/api/v1/chat/conversations/c1/members', '{"user":3}'],
    ['POST', '/api/v1/chat/conversations/c1/members', '{"user":4}'],
  ]);
  assert.deepStrictEqual(Array.from(app.activeConversation.members, (m) => m.user.id), [1, 2, 3]);
  assert.deepStrictEqual(Array.from(app.addMemberSelected, (u) => u.id), [4]);
  assert.equal(app.closed, undefined);
  assert.deepStrictEqual(alerts, ['This item does not exist or is out of your reach.']);
});

test('a voice message the server refuses says why', async () => {
  // The message it answers was deleted while the reply was being recorded.
  const { requests, fetch } = recorder(() => refused(400, { reply_to: ['This item does not exist or is out of your reach.'] }));
  const ctx = loadScripts([...API_ERRORS, `${JS}messages.js`], {
    getCSRFToken: () => 'token',
    fetch,
    FormData: class { append() {} },
  });
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const app = Object.assign(ctx.chatMessagesMixin(), {
    activeConversation: { uuid: 'c1' },
    replyingTo: { uuid: 'm1' },
    isBotConversation: () => false,
    _injectOptimisticMessage: () => {},
    _removeOptimisticMessage: () => {},
    $nextTick: () => {},
  });

  const sent = await app.sendVoiceMessage({ name: 'voice.webm' }, 3);

  // The recorder keeps the recording when the send is refused.
  assert.equal(sent, false);
  assert.equal(requests[0].url, '/api/v1/chat/conversations/c1/messages');
  assert.deepStrictEqual(alerts, ['This item does not exist or is out of your reach.']);
});

test('leaving is taking oneself off the members', async () => {
  const { requests, fetch } = recorder(() => ({ ok: true, status: 204 }));
  const ctx = loadScript(`${JS}members.js`, {
    getCSRFToken: () => 'token',
    fetch,
    // The confirmation dialog says yes.
    AppDialog: { confirm: async () => true },
  });
  const app = Object.assign(ctx.chatMembersMixin(), {
    currentUserId: 7,
    activeConversation: { uuid: 'c9', kind: 'group', members: [], groups: [] },
    conversations: [{ uuid: 'c9' }],
    closeConversation: () => {},
    refreshConversationList: () => {},
  });

  await app.leaveConversation();

  assert.deepStrictEqual(requests.map((r) => [r.method, r.url]), [
    ['DELETE', '/api/v1/chat/conversations/c9/members/7'],
  ]);
  assert.equal(app.conversations.length, 0);
});

test('a call the API answers is kept as the page tracks it, participants named by user id', () => {
  const ctx = loadScripts([`${JS}ui_helpers.js`, `${JS}call.js`]);

  const call = ctx.chatCallFromApi(
    {
      is_active: true,
      uuid: 's1',
      started_by: { id: 1 },
      started_at: '2026-11-29T21:41:17Z',
      media_kind: 'audio',
      participants: [
        { user: { id: 1, username: 'alex', first_name: 'Alex', last_name: 'Martin' }, media_state: { audio: true } },
        { user: { id: 2, username: 'sam', first_name: '', last_name: '' }, media_state: { audio: false } },
      ],
    },
    'c1',
  );

  assert.equal(call.session_id, 's1');
  assert.equal(call.conversation_id, 'c1');
  assert.equal(call.started_by, 1);
  assert.equal(
    JSON.stringify(call.participants),
    JSON.stringify([
      { user_id: 1, display_name: 'Alex Martin', media_state: { audio: true } },
      { user_id: 2, display_name: 'sam', media_state: { audio: false } },
    ]),
  );
});
