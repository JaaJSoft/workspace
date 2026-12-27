'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const A = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';
const B = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c';

// The conversations mixin next to the real attachment input, as the chat page
// composes them.
function buildApp() {
  const revoked = [];
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/attachment_input.js',
      'workspace/chat/ui/static/chat/ui/js/conversations.js',
    ],
    {
      gettext: (text) => text,
      document: { getElementById: () => null },
      localStorage: { getItem: () => '', setItem() {}, removeItem() {} },
      location: { pathname: '/chat' },
      navHistory: { push() {}, replace() {} },
      URL: { createObjectURL: () => 'blob:preview', revokeObjectURL: (url) => revoked.push(url) },
    },
  );
  const app = Object.assign(ctx.attachmentInputMixin(), ctx.chatConversationsMixin(), {
    messageBody: '',
    $nextTick: async (fn) => {
      if (fn) fn();
    },
    async loadMessages() {},
    async markAsRead() {},
    async loadPinnedMessages() {},
    _isNearBottom: () => true,
    scrollToBottom() {},
    getMessageInput: () => null,
  });
  return { app, revoked };
}

test('what was attached in a conversation does not follow into the next one', async () => {
  const { app, revoked } = buildApp();
  await app.selectConversation({ uuid: A });
  app.addFiles([{ name: 'photo.png', size: 1, type: 'image/png' }]);
  app.pendingPickedFiles.push({ uuid: 'w1', name: 'report.pdf' });

  await app.selectConversation({ uuid: B });

  assert.equal(app.pendingFiles.length, 0);
  assert.equal(app.pendingPickedFiles.length, 0);
  assert.deepStrictEqual(revoked, ['blob:preview']);
});

test('nor does it when the first conversation was closed in between', async () => {
  const { app } = buildApp();
  await app.selectConversation({ uuid: A });
  app.pendingPickedFiles.push({ uuid: 'w1', name: 'report.pdf' });

  app._hideConversation();
  await app.selectConversation({ uuid: B });

  assert.equal(app.pendingPickedFiles.length, 0);
});
