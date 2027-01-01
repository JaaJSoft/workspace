'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

// The delete confirmation tells the user whether the message goes to Trash
// or is gone for good. The server expunges only from Trash (or a folder
// merged into it) and on an account without a Trash folder.
function makeApp(folders) {
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/api_errors.js',
      'workspace/common/static/ui/js/latest_only.js',
      'workspace/common/static/ui/js/attachment_input.js',
      'workspace/mail/ui/static/mail/ui/js/mail_accounts.js',
      'workspace/mail/ui/static/mail/ui/js/mail_folders.js',
      'workspace/mail/ui/static/mail/ui/js/mail_messages.js',
      'workspace/mail/ui/static/mail/ui/js/mail_body_frame.js',
      'workspace/mail/ui/static/mail/ui/js/mail_compose.js',
      'workspace/mail/ui/static/mail/ui/js/mail_labels.js',
      'workspace/mail/ui/static/mail/ui/js/mail_ai.js',
      'workspace/mail/ui/static/mail/ui/js/mail_rules.js',
      'workspace/mail/ui/static/mail/ui/js/mail_rules_form.js',
      'workspace/mail/ui/static/mail/ui/js/mail.js',
    ],
    { document: { getElementById: () => null }, sidebarPreference: sidebarPreferenceStub() },
  );
  const app = ctx.mailApp();
  app.folders = folders;
  return app;
}

const INBOX = { uuid: 'inbox-uuid', type: 'inbox', aliases: [] };
const TRASH = {
  uuid: 'trash-uuid',
  type: 'trash',
  aliases: [{ uuid: 'corbeille-uuid', display_name: 'Corbeille' }],
};

// A message as the list gives it: its account and its folder are small objects.
const msgIn = (folderUuid) => ({
  uuid: 'm1',
  account: { uuid: 'acc1' },
  folder: { uuid: folderUuid },
});

test('a message outside Trash goes to Trash', () => {
  const app = makeApp({ acc1: [INBOX, TRASH] });
  assert.equal(app._deleteIsPermanent(msgIn('inbox-uuid')), false);
});

test('a message in Trash, or in a folder merged into it, is deleted for good', () => {
  const app = makeApp({ acc1: [INBOX, TRASH] });
  assert.equal(app._deleteIsPermanent(msgIn('trash-uuid')), true);
  assert.equal(app._deleteIsPermanent(msgIn('corbeille-uuid')), true);
});

test('an account without a Trash folder deletes for good', () => {
  const app = makeApp({ acc1: [INBOX] });
  assert.equal(app._deleteIsPermanent(msgIn('inbox-uuid')), true);
});

// Without its folders, nothing says the account has a Trash to move into:
// warning of a permanent delete is the side that can be wrong without harm.
test('an account whose folders did not load warns of a permanent delete', () => {
  const app = makeApp({});
  assert.equal(app._deleteIsPermanent(msgIn('inbox-uuid')), true);
});

// "Confirm before delete" turned off skips the dialog for a move to Trash,
// which can be undone, never for a delete that cannot. `whileAsking` runs with
// the dialog open.
function makeDeletingApp(folders, prefs, whileAsking = () => {}, confirmed = true) {
  const confirms = [];
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/api_errors.js',
      'workspace/common/static/ui/js/latest_only.js',
      'workspace/common/static/ui/js/attachment_input.js',
      'workspace/mail/ui/static/mail/ui/js/mail_accounts.js',
      'workspace/mail/ui/static/mail/ui/js/mail_folders.js',
      'workspace/mail/ui/static/mail/ui/js/mail_messages.js',
      'workspace/mail/ui/static/mail/ui/js/mail_body_frame.js',
      'workspace/mail/ui/static/mail/ui/js/mail_compose.js',
      'workspace/mail/ui/static/mail/ui/js/mail_labels.js',
      'workspace/mail/ui/static/mail/ui/js/mail_ai.js',
      'workspace/mail/ui/static/mail/ui/js/mail_rules.js',
      'workspace/mail/ui/static/mail/ui/js/mail_rules_form.js',
      'workspace/mail/ui/static/mail/ui/js/mail.js',
    ],
    {
      document: { getElementById: () => null },
      sidebarPreference: sidebarPreferenceStub(),
      _mailPrefsCache: prefs,
      gettext: (text) => text,
      AppDialog: { confirm: async (options) => { confirms.push(options); whileAsking(); return confirmed; } },
    },
  );
  const app = ctx.mailApp();
  app.folders = folders;
  // What the badges read once the messages are gone.
  app.loadFolders = async () => {};
  app.fetchLabels = async () => {};
  const deleted = [];
  app._fetch = async (url, opts = {}) => {
    deleted.push(`${opts.method} ${url}`);
    return { ok: true, status: 204 };
  };
  return { app, confirms, deleted };
}

const IN_INBOX = msgIn('inbox-uuid');
const IN_TRASH = msgIn('trash-uuid');

test('a move to Trash asks first by default', async () => {
  const { app, confirms, deleted } = makeDeletingApp({ acc1: [INBOX, TRASH] }, {});
  await app.deleteMessage(IN_INBOX);
  assert.equal(confirms.length, 1);
  assert.deepEqual(deleted, ['DELETE /api/v1/mail/messages/m1?trash_only=true']);
});

test('a delete confirmed as permanent asks the server for one', async () => {
  const { app, deleted } = makeDeletingApp({ acc1: [INBOX, TRASH] }, {});
  await app.deleteMessage(IN_TRASH);
  assert.deepEqual(deleted, ['DELETE /api/v1/mail/messages/m1']);
});

test('the request matches the question, whatever changed while the dialog was open', async () => {
  const { app, confirms, deleted } = makeDeletingApp({ acc1: [INBOX, TRASH] }, {}, () => {
    app.folders = { acc1: [INBOX] };
  });
  await app.deleteMessage(IN_INBOX);
  assert.equal(confirms[0].okLabel, 'Move to trash');
  assert.deepEqual(deleted, ['DELETE /api/v1/mail/messages/m1?trash_only=true']);
});

test('a move to Trash goes straight through when confirming is turned off', async () => {
  const { app, confirms, deleted } = makeDeletingApp(
    { acc1: [INBOX, TRASH] },
    { confirmBeforeDelete: false },
  );
  await app.deleteMessage(IN_INBOX);
  assert.equal(confirms.length, 0);
  assert.deepEqual(deleted, ['DELETE /api/v1/mail/messages/m1?trash_only=true']);
});

test('a permanent delete still asks when confirming is turned off', async () => {
  const { app, confirms } = makeDeletingApp(
    { acc1: [INBOX, TRASH] },
    { confirmBeforeDelete: false },
  );
  await app.deleteMessage(IN_TRASH);
  assert.equal(confirms.length, 1);
});

test('a delete on an account whose folders did not load still asks when confirming is turned off', async () => {
  const { app, confirms } = makeDeletingApp({}, { confirmBeforeDelete: false });
  await app.deleteMessage(IN_INBOX);
  assert.equal(confirms.length, 1);
  assert.equal(confirms[0].okLabel, 'Delete permanently');
});

// ----- The batch bar -----

async function batchDelete(folders, prefs, folderUuids, confirmed = true) {
  const { app, confirms } = makeDeletingApp(folders, prefs, undefined, confirmed);
  app.messages = folderUuids.map((folder, i) => ({ ...msgIn(folder), uuid: `m${i}`, is_read: true, labels: [] }));
  app.selectedMessages = app.messages.map((m) => m.uuid);
  const batches = [];
  app._fetch = async (url, opts) => {
    const { action, uuids, data } = JSON.parse(JSON.stringify(opts.body));
    batches.push({ action, uuids, trashOnly: data?.trash_only === true });
    return { ok: true, status: 200, json: async () => uuids.map((uuid) => ({ uuid })) };
  };
  await app.batchAction('delete');
  return { app, confirms, batches };
}

const WITH_TRASH = { acc1: [INBOX, TRASH] };

test('a batch delete from Trash asks, even when confirming is turned off', async () => {
  const { confirms, batches } = await batchDelete(
    WITH_TRASH, { confirmBeforeDelete: false }, ['trash-uuid', 'trash-uuid'],
  );
  assert.equal(confirms.length, 1);
  assert.equal(confirms[0].message, 'Permanently delete 2 messages? They cannot be recovered.');
  assert.deepEqual(batches, [{ action: 'delete', uuids: ['m0', 'm1'], trashOnly: false }]);
});

test('a batch delete turned down deletes nothing and keeps the selection', async () => {
  const { app, batches } = await batchDelete(WITH_TRASH, {}, ['trash-uuid', 'trash-uuid'], false);
  assert.deepEqual(batches, []);
  assert.equal(app.messages.length, 2);
  assert.equal(app.selectedMessages.length, 2);
  assert.equal(app.batchInProgress, false);
});

test('a batch move to Trash follows the preference', async () => {
  const asked = await batchDelete(WITH_TRASH, {}, ['inbox-uuid', 'inbox-uuid']);
  assert.equal(asked.confirms[0].message, 'Move 2 messages to trash?');
  const silent = await batchDelete(WITH_TRASH, { confirmBeforeDelete: false }, ['inbox-uuid', 'inbox-uuid']);
  assert.equal(silent.confirms.length, 0);
  assert.deepEqual(silent.batches, [{ action: 'delete', uuids: ['m0', 'm1'], trashOnly: true }]);
});

test('a batch that deletes only some for good says so, and lets the server expunge only those', async () => {
  const { confirms, batches } = await batchDelete(
    WITH_TRASH, { confirmBeforeDelete: false }, ['inbox-uuid', 'trash-uuid', 'inbox-uuid'],
  );
  assert.deepEqual(batches, [
    { action: 'delete', uuids: ['m0', 'm2'], trashOnly: true },
    { action: 'delete', uuids: ['m1'], trashOnly: false },
  ]);
  assert.match(confirms[0].message, /^Some of these messages will be deleted permanently/);
});
