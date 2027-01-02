'use strict';

// What the actions on a conversation do once the server answered: a refusal is
// told in its own words, a request that got no answer in the page's, and a
// change that went through lands on the conversation it was asked for.

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const ME = 1;
const OTHER = 2;
const REASON = 'The server says why.';

const refuses = () => ({ ok: false, json: async () => ({ detail: REASON }) });
const loses = () => { throw new TypeError('Failed to fetch'); };
const accepts = () => ({ ok: true, json: async () => ({ role: 'admin', user: { id: OTHER } }) });

function buildApp(respond) {
  const errors = [];
  const requests = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/chat/ui/static/chat/ui/js/members.js',
  ], {
    console: { error() {} },
    getCSRFToken: () => 'token',
    AppDialog: { prompt: async () => 'typed', confirm: async () => true },
    AppAlert: { error: (message) => errors.push(message) },
    FormData: class { append() {} },
    FileReader: class {
      readAsDataURL() { this.read = this.onload({ target: { result: 'data:' } }); }
    },
    avatarCropper: {
      crop: () => ({ x: 0, y: 0, width: 1, height: 1 }),
      create: async () => { throw new Error('not a picture'); },
    },
    fetch: async (url, options) => {
      requests.push({ url, method: options.method, token: options.headers['X-CSRFToken'] });
      return respond();
    },
  });
  const held = () => ({
    uuid: 'conv-1',
    kind: 'group',
    my_role: 'admin',
    title: 'Team',
    description: '',
    has_avatar: true,
    can_clear: true,
    members: [
      { role: 'admin', user: { id: ME } },
      { role: 'member', user: { id: OTHER } },
    ],
  });
  const cropperDialog = { open: true, close() { this.open = false; }, showModal() { this.open = true; } };
  const app = Object.assign(ctx.chatMembersMixin(), {
    currentUserId: ME,
    activeConversation: held(),
    conversations: [held()],
    $refs: { cropperDialog, cropperImage: {} },
    memberDisplayName: () => 'Bob',
    conversationName: (conv) => conv.title,
    refreshConversationList() {},
    closeConversation() {},
    async _refreshCurrentMessages() {},
  });
  return { app, errors, requests };
}

function readyToCrop(app) {
  app._cropFile = { name: 'team.png' };
  app._cropConversation = app.activeConversation;
  app._cropper = { destroy() {} };
}

const ACTIONS = {
  'changing a role': (app) => app.setMemberRole(OTHER, 'admin'),
  'renaming': (app) => app.renameConversation(),
  'describing': (app) => app.editDescription(),
  'clearing': (app) => app.clearConversation(),
  'leaving': (app) => app.leaveConversation(),
  'removing a member': (app) => app.removeMember(OTHER),
  'removing the avatar': (app) => app.removeGroupAvatar(),
  'uploading an avatar': (app) => { readyToCrop(app); return app.confirmAvatarCrop(); },
};

for (const [name, act] of Object.entries(ACTIONS)) {
  test(`${name}: a refusal is told in the words of the server, and changes nothing`, async () => {
    const { app, errors } = buildApp(refuses);
    const before = JSON.stringify([app.activeConversation, app.conversations]);

    await act(app);

    assert.deepEqual(errors, [REASON]);
    assert.equal(JSON.stringify([app.activeConversation, app.conversations]), before);
  });

  test(`${name}: a lost connection is told too, not in the words of the browser`, async () => {
    const { app, errors } = buildApp(loses);

    await act(app);

    assert.equal(errors.length, 1);
    assert.match(errors[0], /^Could not /);
  });

  test(`${name}: nothing is told when it went through`, async () => {
    const { app, errors, requests } = buildApp(accepts);

    await act(app);

    assert.deepEqual(errors, []);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].token, 'token');
  });
}

test('a change that went through shows in the open conversation and in the list', async () => {
  const { app } = buildApp(accepts);

  await app.renameConversation();
  await app.editDescription();
  await app.removeMember(OTHER);
  await app.removeGroupAvatar();

  for (const conv of [app.activeConversation, app.conversations[0]]) {
    assert.equal(conv.title, 'typed');
    assert.equal(conv.description, 'typed');
    assert.deepEqual(Array.from(conv.members, (m) => m.user.id), [ME]);
    assert.equal(conv.has_avatar, false);
  }
});

test('a change answered once another conversation is open leaves that one alone', async () => {
  const other = { uuid: 'conv-2', kind: 'group', my_role: 'admin', title: 'Other', members: [] };
  let app;
  const built = buildApp(() => { app.activeConversation = other; return accepts(); });
  app = built.app;

  await app.renameConversation();

  assert.equal(other.title, 'Other');
  assert.equal(app.conversations[0].title, 'typed');
  assert.deepEqual(built.errors, []);
});

test('a refused picture leaves the crop dialog closed and ready for another', async () => {
  const { app } = buildApp(refuses);
  readyToCrop(app);

  await app.confirmAvatarCrop();

  assert.equal(app.$refs.cropperDialog.open, false);
  assert.equal(app._cropUploading, false);
  assert.equal(app._cropper, null);
});

test('a picture that cannot be read closes the crop dialog and says so', async () => {
  const { app, errors } = buildApp(accepts);

  app.uploadGroupAvatar({ files: [{ name: 'broken.png' }], value: 'broken.png' });
  await new Promise((resolve) => { setImmediate(resolve); });

  assert.equal(app.$refs.cropperDialog.open, false);
  assert.deepEqual(errors, ['Could not read this picture.']);
});
