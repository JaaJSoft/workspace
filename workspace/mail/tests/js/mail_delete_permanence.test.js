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
// which can be undone, never for a delete that cannot.
function makeDeletingApp(folders, prefs) {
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
      AppDialog: { confirm: async (options) => { confirms.push(options); return true; } },
    },
  );
  const app = ctx.mailApp();
  app.folders = folders;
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
  assert.deepEqual(deleted, ['DELETE /api/v1/mail/messages/m1']);
});

test('a move to Trash goes straight through when confirming is turned off', async () => {
  const { app, confirms, deleted } = makeDeletingApp(
    { acc1: [INBOX, TRASH] },
    { confirmBeforeDelete: false },
  );
  await app.deleteMessage(IN_INBOX);
  assert.equal(confirms.length, 0);
  assert.equal(deleted.length, 1);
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
