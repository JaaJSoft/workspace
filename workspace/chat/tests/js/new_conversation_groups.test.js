'use strict';

// The new-conversation dialog offers every group of the instance. A group
// conversation takes its members from its groups, so it needs one the creator
// is in: nothing is sent until one of the picked groups is theirs.

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const DESIGN = { id: 1, name: 'Design', mine: true };
const SALES = { id: 2, name: 'Sales', mine: false };

function buildApp(respond = () => ({ ok: false, json: async () => ({}) })) {
  const sent = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/chat/ui/static/chat/ui/js/conversations.js',
  ], {
    console: { error() {} },
    document: { getElementById: () => null },
    localStorage: { getItem: () => '', setItem() {}, removeItem() {} },
    location: { pathname: '/chat' },
    getCSRFToken: () => 'token',
    navHistory: { push() {}, replace() {} },
    fetch: async (url, options) => {
      sent.push(JSON.parse(options.body));
      return respond();
    },
  });
  const app = ctx.chatConversationsMixin();
  app.chatGroups = ctx.markOwnChatGroups([DESIGN, SALES]);
  app.newConvMode = 'groups';
  return { app, sent };
}

const picked = (app, id) => app.chatGroups.find(g => g.id === id);

test("the user's own groups carry the hint the picker shows", () => {
  const { app } = buildApp();
  assert.equal(picked(app, DESIGN.id).hint, 'Member');
  assert.equal(picked(app, SALES.id).hint, undefined);
});

test('every group is offered, and a picked one leaves the list', () => {
  const { app } = buildApp();
  assert.deepEqual(app.selectableGroups().map(g => g.name), ['Design', 'Sales']);
  app.addSelectedGroup(picked(app, SALES.id));
  assert.deepEqual(app.selectableGroups().map(g => g.name), ['Design']);
});

test("nothing is sent while none of the picked groups is the user's", async () => {
  const { app, sent } = buildApp();
  app.addSelectedGroup(picked(app, SALES.id));

  assert.equal(app.hasOwnGroupSelected(), false);
  await app.createConversation();

  assert.deepEqual(sent, []);
});

test('one group of the user is enough to send the others with it', async () => {
  const { app, sent } = buildApp();
  app.addSelectedGroup(picked(app, SALES.id));
  app.addSelectedGroup(picked(app, DESIGN.id));

  assert.equal(app.hasOwnGroupSelected(), true);
  await app.createConversation();

  assert.deepEqual(sent, [{ groups: [SALES.id, DESIGN.id] }]);
});

test('a refused conversation says why in the dialog, until the next try', async () => {
  let respond = () => ({ ok: false, json: async () => ({ title: ['Too long.'] }) });
  const { app } = buildApp(() => respond());
  app.addSelectedGroup(picked(app, DESIGN.id));

  await app.createConversation();
  assert.equal(app.newConvError, 'Too long.');
  assert.equal(app.creatingConversation, false);

  respond = () => { throw new TypeError('Failed to fetch'); };
  await app.createConversation();
  assert.equal(app.newConvError, 'Could not start the conversation.');
  assert.equal(app.creatingConversation, false);
});

test('a created conversation closes the dialog and opens', async () => {
  const { app } = buildApp(() => ({ ok: true, json: async () => ({ uuid: 'c1' }) }));
  const opened = [];
  let closed = false;
  app.$refs = { newConvDialog: { close() { closed = true; } } };
  app.refreshConversationList = () => {};
  app.selectConversation = async (conv) => { opened.push(conv.uuid); };
  app.newConvError = 'Too long.';
  app.addSelectedGroup(picked(app, DESIGN.id));

  await app.createConversation();

  assert.equal(closed, true);
  assert.equal(app.newConvError, '');
  assert.deepEqual(opened, ['c1']);
});

test('a refusal that comes once the dialog was opened again is not about what it holds', async () => {
  let answer;
  const { app } = buildApp(() => new Promise((resolve) => { answer = resolve; }));
  app.$refs = { newConvDialog: { showModal() {} } };
  app.$nextTick = () => {};
  app.addSelectedGroup(picked(app, DESIGN.id));
  const done = app.createConversation();

  app.showNewConversationDialog();
  answer({ ok: false, json: async () => ({ title: ['Too long.'] }) });
  await done;

  assert.equal(app.newConvError, '');
  assert.equal(app.creatingConversation, false);
});
