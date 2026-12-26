'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');
const { SAFE_VIEWPORT, viewportGlobals } = require('../../../common/tests/js/viewport');

const ctx = loadScripts([
  SAFE_VIEWPORT,
  'workspace/common/static/ui/js/attachment_input.js',
  'workspace/users/ui/static/users/ui/js/user_name.js',
  'workspace/chat/ui/static/chat/ui/js/input.js',
], viewportGlobals({ width: 1280, height: 900 }));

const ALICE = { id: 1, username: 'alice', first_name: 'Alice', last_name: 'Dupont' };
const BOB = { id: 2, username: 'bob', first_name: '', last_name: '' };
const CAROL = { id: 3, username: 'carol' };

function typing(...users) {
  const app = Object.assign(ctx.chatInputMixin(), {
    activeConversation: { uuid: 'c1' },
    typingUsers: { c1: users, c2: [CAROL] },
  });
  return app.typingText();
}

test('whoever is typing in the open conversation is named, two people at most', () => {
  assert.equal(typing(), '');
  assert.equal(typing(ALICE), 'Alice Dupont is typing');
  assert.equal(typing(BOB, ALICE), 'bob and Alice Dupont are typing');
  assert.equal(typing(ALICE, BOB, CAROL), 'Alice Dupont and 2 others are typing');
});
