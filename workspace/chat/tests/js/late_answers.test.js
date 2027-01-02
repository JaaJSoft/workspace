'use strict';

// A dialog or the server answers when it can, and another conversation may be
// open by then: what was asked about the first one never lands on the second.

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const COMMON = 'workspace/common/static/ui/js/';
const CHAT = 'workspace/chat/ui/static/chat/ui/js/';
const ME = 1;

const member = (id, role = 'member') => ({ role, user: { id, username: `user${id}` } });

const conversation = (uuid, others) => ({
  uuid,
  kind: 'group',
  title: uuid.toUpperCase(),
  description: '',
  my_role: 'admin',
  can_clear: true,
  has_avatar: false,
  unread_count: 3,
  groups: [],
  members: [member(ME, 'admin'), ...others.map((id) => member(id))],
});

const settled = () => new Promise((resolve) => { setImmediate(resolve); });

// The page on conversation a, next to b. Every request and every dialog waits
// until the test answers it, in the order it chooses.
function buildApp() {
  const requests = [];
  const dialogs = [];
  const calls = { refreshed: 0, scrolled: 0, loaded: [], read: [], pins: [] };
  const held = (list, entry) => new Promise((resolve) => { list.push({ ...entry, answer: resolve }); });
  const ctx = loadScripts([
    `${COMMON}uuid.js`, `${COMMON}api_errors.js`, `${COMMON}latest_only.js`, `${COMMON}ai_work.js`,
    `${CHAT}conversations.js`, `${CHAT}members.js`, `${CHAT}panels.js`, `${CHAT}bot.js`,
  ], {
    URLSearchParams,
    clearTimeout,
    clearInterval,
    getCSRFToken: () => 'token',
    chatReasoningFields: () => ({}),
    localStorage: { getItem: () => '', setItem() {}, removeItem() {} },
    navHistory: { push() {}, replace() {} },
    document: { getElementById: () => null, activeElement: null, body: null },
    AppAlert: { error() {}, warning() {} },
    AppDialog: {
      confirm: (options) => held(dialogs, options),
      prompt: (options) => held(dialogs, options),
    },
    avatarCropper: { crop: () => ({ x: 0, y: 0, width: 1, height: 1 }) },
    FileReader: class { readAsDataURL() {} },
    FormData: class { append() {} },
    fetch: (url, options = {}) => held(requests, { url, method: options.method || 'GET' }),
  });
  const app = {
    ...ctx.chatConversationsMixin(),
    ...ctx.chatMembersMixin(),
    ...ctx.chatPanelsMixin(),
    ...ctx.aiWorkMixin(),
    ...ctx.chatBotMixin(),
  };
  const [a, b] = [conversation('a', [2]), conversation('b', [3])];
  Object.assign(app, {
    currentUserId: ME,
    messageBody: '',
    conversations: [a, b],
    activeConversation: a,
    availableBots: [{ id: 2 }, { id: 3 }],
    isBotConversation: () => true,
    $refs: {
      addMemberDialog: { showModal() {}, close() {} },
      cropperDialog: { showModal() {}, close() {} },
    },
    $nextTick: async (fn) => { fn?.(); },
    memberDisplayName: (m) => m.user.username,
    clearAttachments() {},
    refreshConversationList() {},
    closeConversation() {},
    _messageEls: () => [],
    async loadMessages() { calls.loaded.push(this.activeConversation.uuid); return {}; },
    async markAsRead(uuid) { calls.read.push(uuid); },
    async loadPinnedMessages(uuid) { calls.pins.push(uuid); },
    async _refreshCurrentMessages() { calls.refreshed += 1; },
    _isNearBottom: () => true,
    scrollToBottom() { calls.scrolled += 1; },
    getMessageInput: () => null,
  });
  const ok = (body, headers = {}) => ({
    ok: true, json: async () => body, headers: { get: (name) => headers[name] ?? null },
  });
  return { app, a, b, requests, dialogs, calls, ok };
}

const ids = (conv) => Array.from(conv.members, (m) => m.user.id);

// ── Actions confirmed or answered late ─────────────────────

test('clearing empties the conversation the dialog was opened for', async () => {
  const { app, b, requests, dialogs, calls, ok } = buildApp();

  const clearing = app.clearConversation();
  app.activeConversation = b;
  dialogs[0].answer(true);
  await settled();
  requests[0].answer(ok());
  await clearing;

  assert.deepStrictEqual(requests.map((r) => [r.method, r.url]), [
    ['DELETE', '/api/v1/chat/conversations/a/messages'],
  ]);
  assert.equal(calls.refreshed, 0, 'the messages on screen are those of b');
});

test('leaving names the conversation, and leaves that one', async () => {
  const { app, b, requests, dialogs, ok } = buildApp();

  const leaving = app.leaveConversation();
  app.activeConversation = b;
  assert.match(dialogs[0].message, /"A"/);
  dialogs[0].answer(true);
  await settled();
  requests[0].answer(ok());
  await leaving;

  assert.equal(requests[0].url, '/api/v1/chat/conversations/a/members/1');
  assert.deepStrictEqual(Array.from(app.conversations, (c) => c.uuid), ['b']);
  assert.equal(app.activeConversation, b);
});

test('a new name and a new description go to the conversation they were typed for', async () => {
  for (const [action, field] of [['renameConversation', 'title'], ['editDescription', 'description']]) {
    const { app, a, b, requests, dialogs, ok } = buildApp();
    const before = b[field];

    const editing = app[action]();
    app.activeConversation = b;
    dialogs[0].answer('Typed for a');
    await settled();
    requests[0].answer(ok());
    await editing;

    assert.equal(requests[0].url, '/api/v1/chat/conversations/a');
    assert.equal(a[field], 'Typed for a');
    assert.equal(b[field], before);
  }
});

test('a role is changed in the conversation it was asked in', async () => {
  const { app, a, b, requests, ok } = buildApp();

  const changing = app.setMemberRole(ME, 'member');
  app.activeConversation = b;
  requests[0].answer(ok(member(ME, 'member')));
  await changing;

  assert.equal(a.my_role, 'member');
  assert.equal(b.my_role, 'admin');
  assert.equal(b.members[0].role, 'admin');
});

test('someone is removed from the group the dialog was opened for', async () => {
  const { app, a, b, requests, dialogs, ok } = buildApp();
  b.members.push(member(2));

  const removing = app.removeMember(2);
  app.activeConversation = b;
  dialogs[0].answer(true);
  await settled();
  requests[0].answer(ok());
  await removing;

  assert.equal(requests[0].url, '/api/v1/chat/conversations/a/members/2');
  assert.deepStrictEqual(ids(a), [1]);
  assert.deepStrictEqual(ids(b), [1, 3, 2]);
});

test('people are added to the group the dialog was opened for', async () => {
  const { app, a, b, requests, ok } = buildApp();

  await app.addMembersToConversation();
  app.addMemberSelected = [{ id: 4 }];
  app.activeConversation = b;
  const adding = app.confirmAddMembers();
  requests[0].answer(ok(member(4)));
  await adding;

  assert.equal(requests[0].url, '/api/v1/chat/conversations/a/members');
  assert.deepStrictEqual(ids(a), [1, 2, 4]);
  assert.deepStrictEqual(ids(b), [1, 3]);
});

test('a picture goes to the group it was picked for', async () => {
  const { app, a, b, requests, ok } = buildApp();

  app.uploadGroupAvatar({ files: [{ name: 'team.png' }] });
  app._cropper = { destroy() {} };
  app.activeConversation = b;
  const uploading = app.confirmAvatarCrop();
  requests[0].answer(ok());
  await uploading;

  assert.equal(requests[0].url, '/api/v1/chat/conversations/a/avatar');
  assert.equal(a.has_avatar, true);
  assert.equal(b.has_avatar, false);
});

test('the picture removed is the one of the group the dialog was opened for', async () => {
  const { app, a, b, requests, dialogs, ok } = buildApp();
  a.has_avatar = true;
  b.has_avatar = true;

  const removing = app.removeGroupAvatar();
  app.activeConversation = b;
  dialogs[0].answer(true);
  await settled();
  requests[0].answer(ok());
  await removing;

  assert.equal(requests[0].url, '/api/v1/chat/conversations/a/avatar');
  assert.equal(a.has_avatar, false);
  assert.equal(b.has_avatar, true);
});

test('another reply refused late leaves the next conversation alone', async () => {
  const { app, b, requests, calls } = buildApp();

  const retrying = app.retryBotResponse('m1');
  app.activeConversation = b;
  app.botTyping = true;
  requests[0].answer({ ok: false, json: async () => ({}) });
  await retrying;

  assert.equal(app.botTyping, true);
  assert.equal(calls.refreshed, 0);
});

// ── Menu of a row ──────────────────────────────────────────

test('an action of a row is dropped when another conversation opens before its own', async () => {
  for (const action of ['info', 'rename', 'add_members', 'leave']) {
    const { app, a, b, dialogs } = buildApp();
    const opened = [];
    app.openInfoPanel = () => opened.push('info');
    app.$refs.addMemberDialog.showModal = () => opened.push('add_members');
    app.ctxMenu.uuid = 'b';
    let land;
    app.loadMessages = () => new Promise((resolve) => { land = resolve; });

    const acting = app.ctxMenuAction(action);
    await settled();
    assert.equal(app.activeConversation, b);
    app.activeConversation = a;
    land({});
    await acting;

    assert.equal(dialogs.length, 0, action);
    assert.deepStrictEqual(opened, [], action);
  }
});

test('an action of a row that cannot be opened is not done on the open one', async () => {
  const { app, requests, dialogs } = buildApp();
  app.ctxMenu.uuid = 'gone';

  const acting = app.ctxMenuAction('leave');
  requests[0].answer({ ok: false });
  await acting;

  assert.equal(dialogs.length, 0);
});

// ── Opening a conversation ─────────────────────────────────

test('an assistant left before it loaded leaves no typing bubble on the next one', async () => {
  const { app, a, b, calls } = buildApp();
  app.activeConversation = null;
  app.generatingConversations = new Set(['a']);
  const landings = {};
  app.loadMessages = function loadMessages() {
    return new Promise((resolve) => { landings[this.activeConversation.uuid] = resolve; });
  };

  const openingA = app.selectConversation(a);
  await settled();
  const openingB = app.selectConversation(b);
  await settled();
  landings.a({});
  await openingA;

  assert.equal(app.botTyping, false);
  assert.deepStrictEqual(calls.read, [], 'nobody saw the messages of a');
  assert.equal(a.unread_count, 3);

  landings.b({});
  await openingB;
  assert.equal(app.botTyping, false);
  assert.deepStrictEqual(calls.read, ['b']);
  assert.deepStrictEqual(calls.pins, ['b']);
  assert.equal(b.unread_count, 0);
});

test('a link to a message left before it loaded says nothing of it in the next one', async () => {
  const { app, a, b } = buildApp();
  const revealed = [];
  app._revealMessage = (shown) => revealed.push(shown);
  let land;
  app.loadMessages = () => new Promise((resolve) => { land = resolve; });

  const opening = app.selectConversation(a, true, { message: 'm1' });
  await settled();
  app.activeConversation = b;
  land({ targetUuid: null });
  await opening;

  assert.equal(revealed.length, 0);
});

test('a temporary conversation left before it loaded is kept all the same', async () => {
  const { app, a, b } = buildApp();
  const kept = [];
  app._keepConversation = async (conv) => { kept.push(conv.uuid); };
  a.is_temporary = true;
  let land;
  app.loadMessages = () => new Promise((resolve) => { land = resolve; });

  const opening = app.selectConversation(a);
  await settled();
  app.activeConversation = b;
  land({});
  await opening;

  assert.deepStrictEqual(kept, ['a']);
});

test('a temporary conversation left before it was even drawn is kept too', async () => {
  const { app, a, b, calls } = buildApp();
  const kept = [];
  app._keepConversation = async (conv) => { kept.push(conv.uuid); };
  a.is_temporary = true;

  const opening = app.selectConversation(a);
  app.activeConversation = b;
  await opening;

  assert.deepStrictEqual(kept, ['a']);
  assert.deepStrictEqual(calls.loaded, []);
  assert.deepStrictEqual(calls.read, []);
});

// ── Info panel ─────────────────────────────────────────────

const SECTIONS = [
  ['loadConversationStats', 'conversationStats', 'loadingStats'],
  ['loadBotMemories', 'botMemories', 'loadingBotMemories'],
  ['loadScheduledMessages', 'scheduledMessages', 'loadingSchedules'],
  ['loadConversationMedia', 'conversationMedia', 'loadingMedia'],
];

test('a section of the info panel only takes the answer of the open conversation', async () => {
  for (const [load, shown, loading] of SECTIONS) {
    const { app, b, requests, ok } = buildApp();

    const first = app[load]('a');
    app.activeConversation = b;
    const second = app[load]('b');

    requests[0].answer(ok([{ uuid: 'of a' }]));
    await first;
    assert.equal(app[loading], true, `${load}: b is still loading`);

    requests[1].answer(ok([{ uuid: 'of b' }]));
    await second;
    assert.equal(app[shown][0].uuid, 'of b', load);
    assert.equal(app[loading], false, load);
  }
});

test('a section answered last for the previous conversation is dropped', async () => {
  for (const [load, shown] of SECTIONS) {
    const { app, b, requests, ok } = buildApp();

    const first = app[load]('a');
    app.activeConversation = b;
    const second = app[load]('b');
    requests[1].answer(ok([{ uuid: 'of b' }]));
    await second;
    requests[0].answer(ok([{ uuid: 'of a' }]));
    await first;

    assert.equal(app[shown][0].uuid, 'of b', load);
  }
});

test('a refusal that comes late leaves what the panel opened again shows', async () => {
  for (const [load, shown] of SECTIONS) {
    const { app, requests, ok } = buildApp();

    const first = app[load]('a');
    const second = app[load]('a');
    requests[1].answer(ok([{ uuid: 'of a' }]));
    await second;
    requests[0].answer({ ok: false });
    await first;

    assert.equal(app[shown]?.[0]?.uuid, 'of a', load);
  }
});

test('opening a conversation forgets the goals and schedules of the previous one', async () => {
  const { app, b } = buildApp();
  app.agentGoals = [{ uuid: 'goal of a' }];
  app.scheduledMessages = [{ uuid: 'schedule of a' }];

  await app.selectConversation(b);

  assert.equal(app.agentGoals.length, 0);
  assert.equal(app.scheduledMessages.length, 0);
});

test('the media listed are those of the last filter chosen', async () => {
  const { app, requests, ok } = buildApp();

  app.changeMediaFilter('files');
  app.changeMediaFilter('all');
  requests[1].answer(ok([{ uuid: 'image' }, { uuid: 'file' }], { 'X-Total-Count': '2' }));
  await settled();
  requests[0].answer(ok([{ uuid: 'file' }], { 'X-Total-Count': '1' }));
  await settled();

  assert.deepStrictEqual(Array.from(app.conversationMedia, (m) => m.uuid), ['image', 'file']);
  assert.equal(app.conversationMediaTotal, 2);
});

test('a next page of the previous filter is not added to the new one', async () => {
  const { app, requests, ok } = buildApp();
  app.conversationMedia = [{ uuid: 'image 1' }];

  app.loadMoreMedia();
  app.changeMediaFilter('files');
  assert.equal(app.loadingMoreMedia, false);
  requests[1].answer(ok([{ uuid: 'file' }]));
  await settled();
  requests[0].answer(ok([{ uuid: 'image 2' }]));
  await settled();

  assert.deepStrictEqual(Array.from(app.conversationMedia, (m) => m.uuid), ['file']);
});

// ── Search panel ───────────────────────────────────────────

function search(app, query) {
  app.searchQuery = query;
  return app.searchMessages();
}

test('the results are those of the last query', async () => {
  const { app, requests, ok } = buildApp();

  const first = search(app, 'he');
  const second = search(app, 'hello');
  requests[0].answer(ok([{ uuid: 'he' }]));
  await first;
  assert.equal(app.searchResults.length, 0);
  assert.equal(app.searchLoading, true);

  requests[1].answer(ok([{ uuid: 'hello' }]));
  await second;
  assert.deepStrictEqual(Array.from(app.searchResults, (m) => m.uuid), ['hello']);
  assert.equal(app.searchLoading, false);
});

test('an emptied, closed or left search takes no late result', async () => {
  const endings = {
    emptied: ({ app }) => search(app, ''),
    closed: ({ app }) => app.closeSearchPanel(),
    left: ({ app, b }) => app.selectConversation(b),
  };
  for (const [name, end] of Object.entries(endings)) {
    const built = buildApp();
    const { app, requests, ok } = built;

    const searching = search(app, 'hello');
    await end(built);
    requests[0].answer(ok([{ uuid: 'late' }]));
    await searching;

    assert.equal(app.searchResults.length, 0, name);
    assert.equal(app.searchLoading, false, name);
  }
});
