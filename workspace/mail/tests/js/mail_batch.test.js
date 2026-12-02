'use strict';

// Every action on several messages goes through POST /api/v1/mail/messages/batch
// as {action, uuids, data}. The page has action names of its own (mark_read,
// move...): these tests pin the request each one becomes, and what the page
// does with the answer, the bare array of the messages that changed.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const BATCH_URL = '/api/v1/mail/messages/batch';
const ACCOUNT = 'acc-1';
const OTHER_ACCOUNT = 'acc-2';
const INBOX = 'inbox-uuid';
const TARGET = 'target-folder-uuid';
const LABEL = 'label-uuid';

// `answer(request)` builds each response; the default is every message changed.
function makeApp({ answer } = {}) {
  const calls = { requests: [], reloads: 0, folderLoads: [], labelLoads: [], errors: [], warnings: [] };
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
      URL,
      URLSearchParams,
      location: new URL('http://testserver/mail'),
      navHistory: { push() {}, replace() {}, returnTo() { return false; } },
      document: { getElementById: () => null },
      sidebarPreference: sidebarPreferenceStub(),
      AppAlert: {
        error: (message) => calls.errors.push(message),
        // The page keeps the alert to know whether it is still on screen.
        warning: (message) => { calls.warnings.push(message); return { isConnected: true }; },
      },
      console: { ...console, warn() {} },
    },
  );
  const app = ctx.mailApp();
  Object.assign(app, {
    accounts: [{ uuid: ACCOUNT }, { uuid: OTHER_ACCOUNT }],
    messages: [message('m1'), message('m2'), message('m3', { account: { uuid: OTHER_ACCOUNT } })],
    async loadMessages() { calls.reloads += 1; },
    async loadFolders(uuid) { calls.folderLoads.push(uuid); },
    async fetchLabels(uuid) { calls.labelLoads.push(uuid); },
    async _fetch(url, opts = {}) {
      // As the real helper sends it: the body is serialized on the way out.
      const request = { url, method: opts.method || 'GET', body: JSON.parse(JSON.stringify(opts.body ?? null)) };
      calls.requests.push(request);
      if (answer) return answer(request);
      return changed(request.body.uuids);
    },
  });
  return { app, calls };
}

function message(uuid, extra = {}) {
  return {
    uuid,
    is_read: false,
    is_starred: false,
    labels: [],
    account: { uuid: ACCOUNT },
    folder: { uuid: INBOX },
    ...extra,
  };
}

// The batch answers the messages it changed, as a bare array.
const changed = (uuids) => ({ ok: true, status: 200, json: async () => uuids.map((uuid) => ({ uuid })) });
const refused = (status = 400) => ({ ok: false, status, json: async () => ({ detail: 'Refused.' }) });
// The batch refuses the lot when one uuid names no message: one deleted by a
// sync since the list was read. The page counts the rows it names.
const GONE_UUID = '0190a7c2-5b1e-7c3d-9e4f-0a1b2c3d4e5f';
const unknownUuid = () => ({
  ok: false,
  status: 400,
  json: async () => ({ uuids: [`Item ${GONE_UUID} does not exist or is out of your reach.`] }),
});
const GONE = '1 item no longer exists or is out of your reach.';
// A refusal with nothing to read: a proxy's error page.
const unreadable = () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError('Unexpected token <'); } });

const actions = [
  ['mark_read', { action: 'edit', data: { is_read: true } }],
  ['mark_unread', { action: 'edit', data: { is_read: false } }],
  ['star', { action: 'edit', data: { is_starred: true } }],
  ['unstar', { action: 'edit', data: { is_starred: false } }],
  ['delete', { action: 'delete' }],
];

for (const [action, expected] of actions) {
  test(`the batch bar's ${action} is one batch request on the selection`, async () => {
    const { app, calls } = makeApp();
    app.selectedMessages = ['m1', 'm2'];

    await app.batchAction(action);

    assert.deepEqual(calls.requests, [
      { url: BATCH_URL, method: 'POST', body: { ...expected, uuids: ['m1', 'm2'] } },
    ]);
    assert.equal(app.batchInProgress, false);
  });
}

test('a batch move edits the folder of the selection', async () => {
  const { app, calls } = makeApp();
  app.selectedMessages = ['m1', 'm2'];

  await app.batchAction('move', TARGET);

  assert.deepEqual(calls.requests[0].body, {
    action: 'edit',
    data: { folder: TARGET },
    uuids: ['m1', 'm2'],
  });
  assert.deepEqual(Array.from(app.messages, (m) => m.uuid), ['m3']);
});

test('messages dropped on a folder, or moved from the dialog, send the same edit', async () => {
  const { app, calls } = makeApp();

  await app.moveMessages(['m1'], { uuid: TARGET });

  assert.deepEqual(calls.requests, [
    { url: BATCH_URL, method: 'POST', body: { action: 'edit', uuids: ['m1'], data: { folder: TARGET } } },
  ]);
});

test('a batch with nothing selected sends nothing', async () => {
  const { app, calls } = makeApp();

  await app.batchAction('mark_read');

  assert.deepEqual(calls.requests, []);
});

for (const action of ['delete', 'mark_read', 'star', 'move']) {
  test(`a refused ${action} says why and reloads the list instead of trusting what was shown`, async () => {
    // A message of the selection was retired by a sync: nothing was applied.
    const { app, calls } = makeApp({ answer: unknownUuid });
    app.selectedMessages = ['m1'];

    await app.batchAction(action, TARGET);

    assert.deepEqual(calls.errors, [GONE]);
    assert.equal(calls.reloads, 1);
    assert.equal(app.batchInProgress, false);
  });
}

test('a batch refused without a reason says the action was not applied', async () => {
  const { app, calls } = makeApp({ answer: unreadable });
  app.selectedMessages = ['m1'];

  await app.batchAction('mark_read');

  assert.deepEqual(calls.errors, ['The action could not be applied.']);
  assert.equal(calls.reloads, 1);
});

test('a refused move from the dialog says why and reloads the list', async () => {
  const { app, calls } = makeApp({ answer: unknownUuid });

  await app.moveMessages(['m1'], { uuid: TARGET });

  assert.deepEqual(calls.errors, [GONE]);
  assert.equal(calls.reloads, 1);
});

test('a move from the dialog refused without a reason says the action was not applied', async () => {
  const { app, calls } = makeApp({ answer: unreadable });

  await app.moveMessages(['m1'], { uuid: TARGET });

  assert.deepEqual(calls.errors, ['The action could not be applied.']);
});

test('a move that left a message where it was says so and puts the list back', async () => {
  const { app, calls } = makeApp({ answer: () => changed(['m1']) });
  app.selectedMessages = ['m1', 'm2'];

  await app.batchAction('move', TARGET);

  assert.deepEqual(calls.errors, ['Some messages could not be moved.']);
  assert.equal(calls.reloads, 1);
});

// ----- Flags a server refused -----

const REFUSED_FLAG = 'The mail server refused this change. It will be undone at the next sync.';

test('a flag the server of one message refused is warned about, the flags kept', async () => {
  // m2 is on a mailbox that refused the STORE: the answer leaves it out.
  const { app, calls } = makeApp({ answer: () => changed(['m1']) });
  app.selectedMessages = ['m1', 'm2'];

  await app.batchAction('mark_read');

  assert.deepEqual(calls.warnings, [REFUSED_FLAG]);
  assert.deepEqual(Array.from(app.messages, (m) => m.is_read), [true, true, false]);
  assert.equal(calls.reloads, 0);
});

test('a batch every server took warns of nothing', async () => {
  const { app, calls } = makeApp();
  app.selectedMessages = ['m1', 'm2'];

  await app.batchAction('star');

  assert.deepEqual(calls.warnings, []);
  assert.deepEqual(calls.errors, []);
});

test('reading or starring one message goes through the batch, which says when its server refused', async () => {
  const { app, calls } = makeApp({ answer: () => changed([]) });
  const msg = app.messages[0];

  await app.toggleStar(msg);
  await app.toggleRead(msg, true);

  assert.deepEqual(calls.requests, [
    { url: BATCH_URL, method: 'POST', body: { action: 'edit', data: { is_starred: true }, uuids: ['m1'] } },
    { url: BATCH_URL, method: 'POST', body: { action: 'edit', data: { is_read: true }, uuids: ['m1'] } },
  ]);
  // Kept here all the same, and one warning for the two: it is still on screen.
  assert.equal(msg.is_starred, true);
  assert.equal(msg.is_read, true);
  assert.deepEqual(calls.warnings, [REFUSED_FLAG]);
});

test('a flag refused as a whole is taken back', async () => {
  const { app, calls } = makeApp({ answer: () => refused() });
  const msg = app.messages[0];

  await app.toggleStar(msg);

  assert.equal(msg.is_starred, false);
  assert.deepEqual(calls.warnings, []);
});

// ----- Archive, Report spam, Not spam -----

for (const action of ['archive', 'spam', 'not_spam']) {
  test(`${action} files the messages in one batch request`, async () => {
    const { app, calls } = makeApp();

    await app.fileMessages(action, ['m1', 'm2']);

    assert.deepEqual(calls.requests, [
      { url: BATCH_URL, method: 'POST', body: { action, uuids: ['m1', 'm2'] } },
    ]);
  });
}

test('filing that moved every message leaves the list as it is shown', async () => {
  const { app, calls } = makeApp();

  await app.fileMessages('archive', ['m1', 'm2']);

  assert.deepEqual(Array.from(app.messages, (m) => m.uuid), ['m3']);
  assert.equal(calls.reloads, 0);
  assert.deepEqual(calls.errors, []);
  assert.equal(app.actionInProgress, false);
});

test('an answer shorter than what was asked says so and puts the list back', async () => {
  // m2 stayed where it was: the answer only holds the message that moved.
  const { app, calls } = makeApp({ answer: () => changed(['m1']) });

  await app.fileMessages('spam', ['m1', 'm2']);

  assert.deepEqual(calls.errors, ['Some messages could not be moved.']);
  assert.equal(calls.reloads, 1);
});

test('a refused filing says why once and puts the list back', async () => {
  const { app, calls } = makeApp({ answer: unknownUuid });

  await app.fileMessages('archive', ['m1']);

  assert.deepEqual(calls.errors, [GONE]);
  assert.equal(calls.reloads, 1);
  assert.equal(app.actionInProgress, false);
});

test('a filing refused without a reason says the messages were not moved', async () => {
  const { app, calls } = makeApp({ answer: unreadable });

  await app.fileMessages('archive', ['m1']);

  assert.deepEqual(calls.errors, ['Some messages could not be moved.']);
});

test('filing reloads the folders of every account it touched', async () => {
  const { app, calls } = makeApp();

  await app.fileMessages('archive', ['m1', 'm3']);

  assert.deepEqual([...calls.folderLoads].sort(), [ACCOUNT, OTHER_ACCOUNT]);
});

test('filing the open message reloads the folders of its account', async () => {
  const { app, calls } = makeApp();
  app.messages = [];
  app.messageDetail = message('m9', { account: { uuid: OTHER_ACCOUNT } });

  await app.fileMessages('archive', ['m9']);

  assert.deepEqual(calls.folderLoads, [OTHER_ACCOUNT]);
  assert.equal(app.messageDetail, null, 'the filed message is closed');
});

// ----- Labels -----

const label = () => ({
  uuid: LABEL, account: { uuid: ACCOUNT }, name: 'Work', color: 'info', icon: 'tag', unread_count: 0,
});
const labelUuids = (msg) => Array.from(msg.labels, (l) => l.uuid);

test('a label picked from the menu is added to every targeted message in one batch', async () => {
  const { app, calls } = makeApp();
  app.selectedMessages = ['m1', 'm2'];
  app.msgCtx.msg = app.messages[0];
  const picked = label();

  await app.toggleMsgLabel(picked);

  assert.deepEqual(calls.requests, [
    { url: BATCH_URL, method: 'POST', body: { action: 'add_label', uuids: ['m1', 'm2'], data: { label: LABEL } } },
  ]);
  assert.deepEqual(labelUuids(app.messages[0]), [LABEL]);
  assert.deepEqual(labelUuids(app.messages[1]), [LABEL]);
  assert.equal(picked.unread_count, 2);
});

test('a label every targeted message holds is removed instead', async () => {
  const { app, calls } = makeApp();
  app.messages[0].labels = [{ uuid: LABEL }];
  app.msgCtx.msg = app.messages[0];
  const picked = { ...label(), unread_count: 1 };

  await app.toggleMsgLabel(picked);

  assert.deepEqual(calls.requests[0].body, { action: 'remove_label', uuids: ['m1'], data: { label: LABEL } });
  assert.deepEqual(labelUuids(app.messages[0]), []);
  assert.equal(picked.unread_count, 0);
});

test('a label change the server refuses is rolled back', async () => {
  const { app } = makeApp({ answer: () => refused() });
  app.msgCtx.msg = app.messages[0];
  const picked = label();

  await app.toggleMsgLabel(picked);

  assert.deepEqual(labelUuids(app.messages[0]), []);
  assert.equal(picked.unread_count, 0);
});

test('messages dropped on a label get it in one batch', async () => {
  const { app, calls } = makeApp();
  const event = { dataTransfer: { getData: () => JSON.stringify(['m1', 'm2']) } };

  await app.onLabelDrop(event, label());

  assert.deepEqual(calls.requests, [
    { url: BATCH_URL, method: 'POST', body: { action: 'add_label', uuids: ['m1', 'm2'], data: { label: LABEL } } },
  ]);
  assert.deepEqual(labelUuids(app.messages[0]), [LABEL]);
  assert.deepEqual(labelUuids(app.messages[1]), [LABEL]);
});

// The label is of the first account: the batch skips the message of the other
// one and leaves it out of its answer.
test('a label picked for messages of two accounts stays only on those the server labelled', async () => {
  const { app, calls } = makeApp({ answer: () => changed(['m1']) });
  app.selectedMessages = ['m1', 'm3'];
  app.msgCtx.msg = app.messages[0];
  const picked = label();

  await app.toggleMsgLabel(picked);

  assert.deepEqual(labelUuids(app.messages[0]), [LABEL]);
  assert.deepEqual(labelUuids(app.messages[2]), []);
  assert.equal(picked.unread_count, 1);
  assert.deepEqual(calls.labelLoads, [ACCOUNT], 'the server counts the label again');
  assert.deepEqual(calls.errors, []);
});

// The list was read before another tab labelled m1: the batch leaves out of
// its answer the message that already held the label.
test('a label the server already held on a stale row stays shown', async () => {
  const { app } = makeApp({ answer: () => changed(['m2']) });
  app.selectedMessages = ['m1', 'm2'];
  app.msgCtx.msg = app.messages[0];
  const picked = label();

  await app.toggleMsgLabel(picked);

  assert.deepEqual(labelUuids(app.messages[0]), [LABEL]);
  assert.deepEqual(labelUuids(app.messages[1]), [LABEL]);
  assert.equal(picked.unread_count, 1, 'the server counted m1 already');
});

test('a label the server had already taken off a stale row stays off', async () => {
  const { app } = makeApp({ answer: () => changed([]) });
  app.messages[0].labels = [{ uuid: LABEL }];
  app.msgCtx.msg = app.messages[0];

  await app.toggleMsgLabel({ ...label(), unread_count: 0 });

  assert.deepEqual(labelUuids(app.messages[0]), []);
});

test('a label change refused as a whole is taken back with the reason', async () => {
  const { app, calls } = makeApp({ answer: unknownUuid });
  app.selectedMessages = ['m1', 'm2'];
  app.msgCtx.msg = app.messages[0];
  const picked = label();

  await app.toggleMsgLabel(picked);

  assert.deepEqual(labelUuids(app.messages[0]), []);
  assert.deepEqual(labelUuids(app.messages[1]), []);
  assert.equal(picked.unread_count, 0);
  assert.deepEqual(calls.errors, [GONE]);
  assert.deepEqual(calls.labelLoads, [ACCOUNT]);
});

test('messages dropped on a label keep it only where the server put it', async () => {
  const { app, calls } = makeApp({ answer: () => changed(['m1']) });
  const event = { dataTransfer: { getData: () => JSON.stringify(['m1', 'm3']) } };
  const target = label();

  await app.onLabelDrop(event, target);

  assert.deepEqual(labelUuids(app.messages[0]), [LABEL]);
  assert.deepEqual(labelUuids(app.messages[2]), []);
  assert.equal(target.unread_count, 1);
  assert.deepEqual(calls.labelLoads, [ACCOUNT]);
});

test('a drop on a label refused as a whole is taken back with the reason', async () => {
  const { app, calls } = makeApp({ answer: unknownUuid });
  const event = { dataTransfer: { getData: () => JSON.stringify(['m1', 'm2']) } };
  const target = label();

  await app.onLabelDrop(event, target);

  assert.deepEqual(labelUuids(app.messages[0]), []);
  assert.deepEqual(labelUuids(app.messages[1]), []);
  assert.equal(target.unread_count, 0);
  assert.deepEqual(calls.errors, [GONE]);
});

test('a drop on a label that never reaches the server is taken back', async () => {
  const { app, calls } = makeApp({ answer: () => { throw new TypeError('Failed to fetch'); } });
  const event = { dataTransfer: { getData: () => JSON.stringify(['m1']) } };
  const target = label();

  await app.onLabelDrop(event, target);

  assert.deepEqual(labelUuids(app.messages[0]), []);
  assert.equal(target.unread_count, 0);
  assert.equal(calls.errors.length, 1);
});

test('the labels offered on a message are those of its own account', () => {
  const { app } = makeApp();
  app.unifiedInbox = true;
  app.labels = { [ACCOUNT]: [{ uuid: 'a' }], [OTHER_ACCOUNT]: [{ uuid: 'b' }] };
  app.msgCtx.msg = app.messages[2];

  assert.deepEqual(Array.from(app._getMsgCtxAccountLabels(), (l) => l.uuid), ['b']);
});
