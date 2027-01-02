'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript, loadScripts } = require('../../../common/tests/js/loader');

const CONV_UUID = 'conv-1';

function member(id, role) {
  return { role, user: { id, username: `user${id}` } };
}

function buildApp({ kind = 'group', myRole = 'admin', response = null } = {}) {
  const requests = [];
  const ctx = loadScript('workspace/chat/ui/static/chat/ui/js/members.js', {
    getCSRFToken: () => 'token',
    fetch: async (url, options) => {
      requests.push({ url, options });
      return { ok: true, json: async () => response };
    },
  });
  const conversation = {
    uuid: CONV_UUID,
    kind,
    my_role: myRole,
    members: [member(1, 'admin'), member(2, 'member')],
  };
  const app = Object.assign(ctx.chatMembersMixin(), {
    currentUserId: 1,
    activeConversation: conversation,
    conversations: [{ ...conversation }],
  });
  return { app, requests };
}

test('only a group admin manages the group', () => {
  assert.equal(buildApp().app.isGroupAdmin(), true);
  assert.equal(buildApp({ myRole: 'member' }).app.isGroupAdmin(), false);
  assert.equal(buildApp({ kind: 'dm', myRole: 'member' }).app.isGroupAdmin(), false);
});

test('a direct message stays editable by both people, a group by its admins', () => {
  assert.equal(buildApp({ kind: 'dm', myRole: 'member' }).app.canEditConversationDetails(), true);
  assert.equal(buildApp({ myRole: 'member' }).app.canEditConversationDetails(), false);
  assert.equal(buildApp().app.canEditConversationDetails(), true);
});

test('groupAdminCount counts the admins of the open conversation', () => {
  assert.equal(buildApp().app.groupAdminCount(), 1);
});

test('setMemberRole puts the returned member in its place, and follows the reader role', async () => {
  const { app, requests } = buildApp({ response: member(1, 'member') });

  await app.setMemberRole(1, 'member');

  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, `/api/v1/chat/conversations/${CONV_UUID}/members/1`);
  assert.equal(requests[0].options.method, 'PATCH');
  assert.deepStrictEqual(JSON.parse(requests[0].options.body), { role: 'member' });
  for (const conv of [app.activeConversation, app.conversations[0]]) {
    // Built inside the vm: compared by value, not by the realm of its arrays.
    assert.equal(JSON.stringify(conv.members.map(m => [m.user.id, m.role])), '[[1,"member"],[2,"member"]]');
    assert.equal(conv.my_role, 'member');
  }
});

test('changing someone else leaves the reader role alone', async () => {
  const { app } = buildApp({ response: member(2, 'admin') });

  await app.setMemberRole(2, 'admin');

  assert.equal(app.activeConversation.my_role, 'admin');
  assert.equal(app.activeConversation.members[1].role, 'admin');
});

test('a member the server answers that the list did not hold is added to it', () => {
  const { app } = buildApp();

  app._applyMember(CONV_UUID, member(3, 'member'));

  assert.deepStrictEqual(Array.from(app.activeConversation.members, m => m.user.id), [1, 2, 3]);
  assert.deepStrictEqual(Array.from(app.conversations[0].members, m => m.user.id), [1, 2, 3]);
});

test('setMemberRole sends nothing for a member', async () => {
  const { app, requests } = buildApp({ myRole: 'member' });

  await app.setMemberRole(2, 'admin');

  assert.equal(requests.length, 0);
});

test('the context menu of a row missing from the list never borrows the open conversation role', () => {
  const ctx = loadScripts(
    [
      'workspace/chat/ui/static/chat/ui/js/members.js',
      'workspace/chat/ui/static/chat/ui/js/conversations.js',
    ],
    { document: { getElementById: () => ({ getBoundingClientRect: () => ({ width: 0, height: 0 }) }) } },
  );
  const app = Object.assign(ctx.chatConversationsMixin(), ctx.chatMembersMixin(), {
    activeConversation: { uuid: 'open', kind: 'group', my_role: 'admin', members: [] },
    conversations: [],
    $nextTick() {},
  });

  app.openConvContextMenu({ preventDefault() {}, clientX: 0, clientY: 0 }, 'stale-row', 'group');

  assert.equal(app.ctxMenu.isAdmin, false);
});
