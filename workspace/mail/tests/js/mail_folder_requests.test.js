'use strict';

// What the folder menu sends. A folder is one resource: creating it names its
// account and its parent, and moving, merging and unmerging are a PATCH of one
// of its fields (`parent`, `alias_of`), never an action of their own.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

const ACCOUNT = 'acc-1';

const folder = (uuid, name, extra = {}) => ({
  uuid,
  name,
  display_name: name.split('/').pop(),
  type: 'other',
  account: { uuid: ACCOUNT },
  parent: null,
  alias_of: null,
  aliases: [],
  is_hidden: false,
  is_ai_classified: true,
  unread_count: 0,
  ...extra,
});

const INBOX = folder('inbox-uuid', 'INBOX', { type: 'inbox' });
const WORK = folder('work-uuid', 'Work');
const PROJECTS = folder('projects-uuid', 'Work/Projects', { parent: { uuid: 'work-uuid', name: 'Work' } });
const ARCHIVE_2024 = folder('old-uuid', 'Archive 2024');

const json = (body, status = 200) => ({ ok: status < 300, status, json: async () => body });
// A 204 has no body: reading one fails as it does in a browser.
const noContent = () => ({
  ok: true,
  status: 204,
  json: async () => { throw new SyntaxError('Unexpected end of JSON input'); },
});

// `dialog` holds what each AppDialog call answers; `answer(request)` builds
// the responses (200 with an empty object by default).
function makeApp({ dialog = {}, answer = () => json({}) } = {}) {
  const calls = {
    requests: [], dialogs: [], folderLoads: [], labelLoads: [], reloads: 0, closed: [], replaced: [], warnings: [],
    cleared: 0,
  };
  const ask = (kind) => async (options) => {
    calls.dialogs.push({ kind, options });
    return dialog[kind];
  };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_folders.js',
  ], {
    AppDialog: { prompt: ask('prompt'), select: ask('select'), confirm: ask('confirm'), error: ask('error') },
    AppAlert: { warning: (message) => calls.warnings.push(message) },
    document: {
      getElementById: (id) => ({ showModal() {}, close() { calls.closed.push(id); } }),
    },
    navHistory: { replace: (url) => calls.replaced.push(url) },
  });
  const app = ctx.mailFoldersMixin();
  Object.assign(app, {
    folders: { [ACCOUNT]: [INBOX, WORK, PROJECTS, ARCHIVE_2024].map((f) => ({ ...f })) },
    expandedFolders: {},
    messages: [],
    messageDetail: null,
    _clearMessage() { calls.cleared += 1; },
    _resetFilters() {},
    _closeDrawerOnMobile() {},
    selectedMessages: [],
    selectedFolder: null,
    hiddenFolders: [],
    hiddenFoldersSearch: '',
    mergedGroups: [],
    mergedGroupsAccount: null,
    _trackWrite: (request) => request,
    async _fetch(url, opts = {}) {
      const request = { url, method: opts.method || 'GET' };
      if (opts.body !== undefined) request.body = JSON.parse(JSON.stringify(opts.body));
      calls.requests.push(request);
      return answer(request);
    },
    async loadFolders(uuid) { calls.folderLoads.push(uuid); },
    async fetchLabels() { calls.labelLoads.push('labels'); },
    async loadMessages() { calls.reloads += 1; },
    _mailUrl: () => '/mail',
  });
  return { app, calls };
}

const errors = (calls) => calls.dialogs.filter((d) => d.kind === 'error').map((d) => d.options.message);

// ----- Create -----

test('a new folder names its account and what it is called', async () => {
  const { app, calls } = makeApp({ dialog: { prompt: 'Invoices' }, answer: () => json({}, 201) });

  await app._createFolder(ACCOUNT);

  assert.deepEqual(calls.requests, [
    { url: '/api/v1/mail/folders', method: 'POST', body: { account: ACCOUNT, display_name: 'Invoices' } },
  ]);
  assert.deepEqual(calls.folderLoads, [ACCOUNT]);
});

test('a subfolder names its parent, which is then shown open', async () => {
  const { app, calls } = makeApp({ dialog: { prompt: 'Clients' }, answer: () => json({}, 201) });

  await app._createFolder(ACCOUNT, WORK);

  assert.deepEqual(calls.requests[0].body, { account: ACCOUNT, display_name: 'Clients', parent: 'work-uuid' });
  assert.equal(app.expandedFolders.Work, true);
});

test('a folder created from Inbox or another special folder goes to the root', async () => {
  const { app, calls } = makeApp({ dialog: { prompt: 'Invoices' }, answer: () => json({}, 201) });

  await app._createFolder(ACCOUNT, INBOX);

  assert.deepEqual(calls.requests[0].body, { account: ACCOUNT, display_name: 'Invoices' });
});

test('a folder the server refuses shows its detail', async () => {
  const { app, calls } = makeApp({
    dialog: { prompt: 'Work' },
    answer: () => json({ detail: 'A folder with this name already exists.' }, 400),
  });

  await app._createFolder(ACCOUNT);

  assert.deepEqual(errors(calls), ['A folder with this name already exists.']);
  assert.deepEqual(calls.folderLoads, []);
});

// ----- Move -----

test('moving a folder sends the parent picked', async () => {
  const { app, calls } = makeApp({ dialog: { select: 'work-uuid' } });

  await app._moveFolder(ARCHIVE_2024);

  assert.deepEqual(calls.requests, [
    { url: '/api/v1/mail/folders/old-uuid', method: 'PATCH', body: { parent: 'work-uuid' } },
  ]);
  assert.deepEqual(calls.folderLoads, [ACCOUNT]);
});

test('moving a folder to the root sends a null parent', async () => {
  const { app, calls } = makeApp({ dialog: { select: '' } });

  await app._moveFolder(PROJECTS);

  assert.deepEqual(calls.requests[0].body, { parent: null });
});

test('the move dialog opens on the parent the folder has now', async () => {
  const { app, calls } = makeApp({ dialog: { select: null } });

  await app._moveFolder(PROJECTS);
  await app._moveFolder(ARCHIVE_2024);

  assert.deepEqual(calls.dialogs.map((d) => d.options.value), ['work-uuid', '']);
  assert.deepEqual(calls.requests, [], 'a cancelled move sends nothing');
});

test('a folder cannot be moved into itself or into what it holds', async () => {
  const { app, calls } = makeApp({ dialog: { select: null } });

  await app._moveFolder(WORK);

  const offered = Array.from(calls.dialogs[0].options.options, (o) => o.value);
  assert.deepEqual(offered, ['', 'inbox-uuid', 'old-uuid']);
});

test('a move refused for its parent shows the sentence of that field', async () => {
  // The parent picked was deleted by a sync since the sidebar was read.
  const refusal = 'This item does not exist or is out of your reach.';
  const { app, calls } = makeApp({
    dialog: { select: 'work-uuid' },
    answer: () => json({ parent: [refusal] }, 400),
  });

  await app._moveFolder(ARCHIVE_2024);

  assert.deepEqual(errors(calls), [refusal]);
  assert.deepEqual(calls.folderLoads, []);
});

test('a move refused with nothing to read falls back to the generic sentence', async () => {
  const { app, calls } = makeApp({
    dialog: { select: 'work-uuid' },
    answer: () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError('Unexpected token <'); } }),
  });

  await app._moveFolder(ARCHIVE_2024);

  assert.deepEqual(errors(calls), ['Failed to move folder']);
});

// ----- Rename and delete -----

test('renaming the open folder keeps it the row of the sidebar', async () => {
  const { app } = makeApp({
    dialog: { prompt: 'Clients' },
    answer: () => json({ name: 'Clients', display_name: 'Clients' }),
  });
  app.selectedFolder = app.folders[ACCOUNT][1];

  await app._renameFolder(app.selectedFolder);

  assert.equal(app.folders[ACCOUNT][1].display_name, 'Clients');
  assert.equal(app.folders[ACCOUNT][1], app.selectedFolder, 'one object, so one unread count');
});

test('deleting a folder counts again the labels its messages had', async () => {
  const { app, calls } = makeApp({ dialog: { confirm: true }, answer: noContent });

  await app._deleteFolder(ARCHIVE_2024);

  assert.deepEqual(calls.labelLoads, ['labels']);
});

// ----- Merge and unmerge -----

test('merging a folder sets alias_of on the folder itself', async () => {
  const { app, calls } = makeApp({ dialog: { select: 'work-uuid' } });

  await app._mergeFolder(ARCHIVE_2024);

  assert.deepEqual(calls.requests, [
    { url: '/api/v1/mail/folders/old-uuid', method: 'PATCH', body: { alias_of: 'work-uuid' } },
  ]);
  assert.deepEqual(calls.folderLoads, [ACCOUNT]);
});

test('merging the folder on screen follows its mail to the target', async () => {
  const { app, calls } = makeApp({ dialog: { select: 'work-uuid' } });
  app.selectedFolder = app.folders[ACCOUNT][3];

  await app._mergeFolder(app.selectedFolder);

  assert.equal(app.selectedFolder.uuid, 'work-uuid');
  assert.equal(calls.reloads, 1);
});

test('a refused merge shows the sentence of its field', async () => {
  const { app, calls } = makeApp({
    dialog: { select: 'work-uuid' },
    answer: () => json({ alias_of: ['A folder that holds merged folders cannot be merged.'] }, 400),
  });

  await app._mergeFolder(ARCHIVE_2024);

  assert.deepEqual(errors(calls), ['A folder that holds merged folders cannot be merged.']);
  assert.deepEqual(calls.folderLoads, []);
});

test('unmerging clears alias_of on the merged folder', async () => {
  const { app, calls } = makeApp();
  app.mergedGroupsAccount = ACCOUNT;
  app.mergedGroups = [{ canonical: WORK, aliases: [{ uuid: 'alias-1' }, { uuid: 'alias-2' }] }];

  await app.unmergeFolder('alias-1');

  assert.deepEqual(calls.requests, [
    { url: '/api/v1/mail/folders/alias-1', method: 'PATCH', body: { alias_of: null } },
  ]);
  assert.deepEqual(Array.from(app.mergedGroups[0].aliases, (a) => a.uuid), ['alias-2']);
  assert.deepEqual(calls.folderLoads, [ACCOUNT]);
  assert.deepEqual(calls.closed, []);
});

test('unmerging the last one closes the dialog', async () => {
  const { app, calls } = makeApp();
  app.mergedGroupsAccount = ACCOUNT;
  app.mergedGroups = [{ canonical: WORK, aliases: [{ uuid: 'alias-1' }] }];

  await app.unmergeFolder('alias-1');

  assert.equal(app.mergedGroups.length, 0);
  assert.deepEqual(calls.closed, ['mail-merged-folders-dialog']);
});

// ----- Hidden and merged folders dialogs -----

const queryOf = (url) => Object.fromEntries(new URL(url, 'http://x').searchParams);

test('the hidden folders dialog asks for hidden folders too, and lists only those', async () => {
  const hidden = folder('hidden-uuid', 'Junk drawer', { is_hidden: true });
  const { app, calls } = makeApp({ answer: () => json([INBOX, hidden]) });

  await app._showHiddenFolders({ uuid: ACCOUNT });

  assert.equal(new URL(calls.requests[0].url, 'http://x').pathname, '/api/v1/mail/folders');
  assert.deepEqual(queryOf(calls.requests[0].url), { account: ACCOUNT, include_hidden: 'true' });
  assert.deepEqual(Array.from(app.hiddenFolders, (f) => f.uuid), ['hidden-uuid']);
});

test('the merged folders dialog asks for aliases and hidden folders, grouped under their folder', async () => {
  const alias = folder('alias-1', 'Corbeille', { alias_of: { uuid: 'work-uuid', name: 'Work' } });
  const canonical = { ...WORK, aliases: [{ uuid: 'alias-1', name: 'Corbeille', display_name: 'Corbeille' }] };
  const { app, calls } = makeApp({ answer: () => json([INBOX, canonical, alias]) });

  await app._showMergedFolders({ uuid: ACCOUNT });

  assert.deepEqual(queryOf(calls.requests[0].url), {
    account: ACCOUNT,
    include_aliases: 'true',
    include_hidden: 'true',
  });
  assert.equal(app.mergedGroups.length, 1, 'the alias is listed under its folder, not as a group of its own');
  assert.equal(app.mergedGroups[0].canonical.uuid, 'work-uuid');
  assert.deepEqual(Array.from(app.mergedGroups[0].aliases, (a) => a.uuid), ['alias-1']);
});

test('restoring a hidden folder reloads the folders of its account', async () => {
  const hidden = folder('hidden-uuid', 'Junk drawer', { is_hidden: true });
  const { app, calls } = makeApp();
  app.hiddenFolders = [hidden];

  await app.restoreFolder(hidden);

  assert.deepEqual(calls.requests, [
    { url: '/api/v1/mail/folders/hidden-uuid', method: 'PATCH', body: { is_hidden: false } },
  ]);
  assert.deepEqual(calls.folderLoads, [ACCOUNT]);
  assert.deepEqual(calls.closed, ['mail-hidden-folders-dialog']);
});

// ----- Mark all read, auto-labeling -----

// The rows of the inbox, and one of another folder a label view lists.
const inboxRow = (uuid) => ({ uuid, is_read: false, folder: { uuid: 'inbox-uuid' } });

test('marking a folder read is answered without a body', async () => {
  const { app, calls } = makeApp({ answer: noContent });
  const target = { ...INBOX, unread_count: 4 };
  app.messages = [inboxRow('m1')];
  app.messageDetail = inboxRow('m1');

  await app._markFolderAllRead(target);

  assert.deepEqual(calls.requests, [{ url: '/api/v1/mail/folders/inbox-uuid/mark-read', method: 'POST' }]);
  assert.equal(target.unread_count, 0);
  assert.equal(app.messages[0].is_read, true);
  assert.equal(app.messageDetail.is_read, true);
  assert.deepEqual(calls.labelLoads, ['labels'], 'the labels are counted again');
  assert.deepEqual(calls.warnings, []);
});

test('marking another folder read from the sidebar leaves the open list alone', async () => {
  const { app } = makeApp({ answer: noContent });
  const other = { uuid: 'm2', is_read: false, folder: { uuid: 'work-uuid' } };
  app.messages = [other];
  app.messageDetail = { ...other };

  await app._markFolderAllRead({ ...INBOX, unread_count: 4 });

  assert.equal(app.messages[0].is_read, false);
  assert.equal(app.messageDetail.is_read, false);
});

test('marking a folder read reaches the rows of the folders merged into it', async () => {
  const { app } = makeApp({ answer: noContent });
  const target = { ...INBOX, aliases: [{ uuid: 'boite-uuid', name: 'Boite' }] };
  app.messages = [inboxRow('m1'), { uuid: 'm2', is_read: false, folder: { uuid: 'boite-uuid' } }];

  await app._markFolderAllRead(target);

  assert.deepEqual(app.messages.map((m) => m.is_read), [true, true]);
});

test('a folder its server refused to mark read stays unread, with a warning', async () => {
  const detail = 'The mail server refused to mark these messages read. Try again later.';
  const { app, calls } = makeApp({ answer: () => json({ detail }, 502) });
  const target = { ...INBOX, unread_count: 4 };
  app.messages = [inboxRow('m1')];
  app.messageDetail = inboxRow('m1');

  await app._markFolderAllRead(target);

  assert.deepEqual(calls.warnings, [detail]);
  assert.equal(target.unread_count, 4);
  assert.equal(app.messages[0].is_read, false);
  assert.equal(app.messageDetail.is_read, false);
  assert.deepEqual(calls.folderLoads, [ACCOUNT], 'the mailboxes that took it are counted again');
});

test('a proxy error is no refusal of the server to read as done', async () => {
  const { app, calls } = makeApp({
    answer: () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError('Unexpected token <'); } }),
  });
  const target = { ...INBOX, unread_count: 4 };
  app.messages = [inboxRow('m1')];

  await app._markFolderAllRead(target);

  assert.deepEqual(calls.warnings, ['The mail server refused to mark these messages read. Try again later.']);
  assert.equal(target.unread_count, 4);
  assert.equal(app.messages[0].is_read, false);
});

test('a folder that could not be marked read at all stays unread', async () => {
  const { app, calls } = makeApp({ answer: () => json({ detail: 'Not found.' }, 404) });
  const target = { ...INBOX, unread_count: 4 };
  app.messages = [inboxRow('m1')];

  await app._markFolderAllRead(target);

  assert.equal(target.unread_count, 4);
  assert.equal(app.messages[0].is_read, false);
  assert.deepEqual(calls.warnings, []);
});

test('turning auto-labeling off and on writes is_ai_classified', async () => {
  const { app, calls } = makeApp();
  const target = { ...WORK };
  app.selectedFolder = { ...WORK };

  await app._toggleFolderClassify(target);
  await app._toggleFolderClassify(target);

  assert.deepEqual(calls.requests.map((r) => r.body), [
    { is_ai_classified: false },
    { is_ai_classified: true },
  ]);
  assert.equal(target.is_ai_classified, true);
  assert.equal(app.selectedFolder.is_ai_classified, true);
});

const leavings = [
  ['hiding', '_hideFolder', { method: 'PATCH', body: { is_hidden: true } }, () => json({})],
  ['deleting', '_deleteFolder', { method: 'DELETE' }, noContent],
];

for (const [name, leave, request, answer] of leavings) {
  test(`${name} the folder on screen takes it out of its account and lists every inbox`, async () => {
    const { app, calls } = makeApp({ dialog: { confirm: true }, answer });
    app.selectedFolder = app.folders[ACCOUNT][3];
    app.messages = [{ uuid: 'm1' }];
    app.selectedMessages = ['m1'];

    await app[leave](app.selectedFolder);

    assert.deepEqual(calls.requests, [{ url: '/api/v1/mail/folders/old-uuid', ...request }]);
    assert.deepEqual(Array.from(app.folders[ACCOUNT], (f) => f.uuid), ['inbox-uuid', 'work-uuid', 'projects-uuid']);
    assert.equal(app.selectedFolder, null);
    assert.equal(app.unifiedInbox, true);
    assert.equal(app.messages.length, 0);
    assert.equal(app.selectedMessages.length, 0, 'the batch bar would act on messages nobody sees');
    assert.equal(calls.cleared, 1);
    assert.equal(calls.reloads, 1);
    assert.deepEqual(calls.replaced, ['/mail']);
  });
}
