'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript } = require('../../../common/tests/js/loader');

// Build a mailApp-like instance from the rules mixin with just enough state
// and stubbed globals (fetch / getCSRFToken / AppDialog) for the list side of
// the rules dialog: applying a rule to a folder, and ordering the rules.
// `fetchImpl` lets each test decide what the endpoints return.
function makeApp(fetchImpl) {
  const alerts = [];
  const dialog = { open: true, showModal() { this.open = true; } };
  const ctx = loadScript('workspace/mail/ui/static/mail/ui/js/mail_rules.js', {
    fetch: fetchImpl,
    getCSRFToken: () => 'csrf',
    AppDialog: { confirm: async () => true },
    AppAlert: { show: (alert) => alerts.push({ ...alert }) },
    document: { getElementById: () => dialog },
  });
  const app = ctx.mailRulesMixin();
  Object.assign(app, {
    rulesApplying: { uuid: 'rule-1', name: 'My rule' },
    rulesApplyFolderId: 'folder-1',
    rulesApplyResult: null,
    rulesApplyBusy: false,
    rulesApplyView: 0,
    rulesApplyRunning: false,
    alerts,
    dialog,
    rulesAccount: { uuid: 'acc-1' },
    loadFolders: async () => {},
    loadMessages: async () => {},
  });
  return app;
}

test('rulesRunApply clears a stale preview even when the apply returns nothing', async () => {
  // Endpoint fails -> _rulesApplyRequest returns null -> rulesRunApply early
  // returns. The previously requested dry-run preview must already be gone,
  // otherwise the panel keeps showing stale "X of Y match" numbers.
  const app = makeApp(async () => ({ ok: false }));
  app.rulesApplyResult = { matched: 7, scanned: 100, applied_run: false };

  await app.rulesRunApply();

  assert.equal(app.rulesApplyResult, null);
});

// Records what the rules dialog sends and answers from `routes`, keyed by
// "METHOD path"; anything else answers 200 with an empty list.
function recordingFetch(routes = {}) {
  const requests = [];
  const fetchImpl = async (url, opts = {}) => {
    const request = { url, method: opts.method || 'GET' };
    if (opts.body !== undefined) request.body = JSON.parse(opts.body);
    requests.push(request);
    const answer = routes[`${request.method} ${url}`];
    return answer ? answer() : { ok: true, status: 200, json: async () => [] };
  };
  return { requests, fetchImpl };
}

const APPLY_URL = '/api/v1/mail/rules/rule-1/apply';
const applyResult = (extra = {}) => () => ({
  ok: true,
  status: 200,
  json: async () => ({ scanned: 500, matched: 7, applied: 0, imap_failed: 0, total: 1200, is_capped: true, ...extra }),
});

test('a preview posts the folder as a dry run and keeps what the server found', async () => {
  const { requests, fetchImpl } = recordingFetch({ [`POST ${APPLY_URL}`]: applyResult() });
  const app = makeApp(fetchImpl);

  await app.rulesPreviewApply();

  assert.deepEqual(requests, [
    { url: APPLY_URL, method: 'POST', body: { folder: 'folder-1', is_dry_run: true } },
  ]);
  assert.equal(app.rulesApplyResult.matched, 7);
  assert.equal(app.rulesApplyResult.is_capped, true);
  assert.equal(app.rulesApplyResult.applied_run, false);
  assert.equal(app.rulesApplyBusy, false);
});

test('a real apply posts is_dry_run false, then refreshes what it changed', async () => {
  const { requests, fetchImpl } = recordingFetch({ [`POST ${APPLY_URL}`]: applyResult({ applied: 7 }) });
  const app = makeApp(fetchImpl);
  const refreshed = [];
  app.loadFolders = async (uuid) => { refreshed.push(`folders ${uuid}`); };
  app.loadMessages = async () => { refreshed.push('messages'); };

  await app.rulesRunApply();

  assert.deepEqual(requests[0].body, { folder: 'folder-1', is_dry_run: false });
  assert.equal(app.rulesApplyResult.applied_run, true);
  assert.deepEqual(refreshed, ['folders acc-1', 'messages']);
});

test('an apply that changed nothing refreshes nothing', async () => {
  const { fetchImpl } = recordingFetch({ [`POST ${APPLY_URL}`]: applyResult({ applied: 0 }) });
  const app = makeApp(fetchImpl);
  let refreshed = 0;
  app.loadFolders = async () => { refreshed += 1; };
  app.loadMessages = async () => { refreshed += 1; };

  await app.rulesRunApply();

  assert.equal(refreshed, 0);
});

test('an apply with no folder picked sends nothing', async () => {
  const { requests, fetchImpl } = recordingFetch();
  const app = makeApp(fetchImpl);
  app.rulesApplyFolderId = '';

  await app.rulesPreviewApply();

  assert.deepEqual(requests, []);
});

// ----- Order -----
//
// Older rules may all sit at position 0: a move names every rule of the
// account, in the order the list should have.

const REORDER_URL = '/api/v1/mail/rules/reorder';
const LIST_URL = '/api/v1/mail/rules?account=acc-1';
const ruleList = () => ['a', 'b', 'c'].map((uuid) => ({ uuid, name: uuid }));
const noContent = () => ({ ok: true, status: 204 });

test('moving a rule up posts the whole order of the account, then reloads it', async () => {
  const { requests, fetchImpl } = recordingFetch({ [`POST ${REORDER_URL}`]: noContent });
  const app = makeApp(fetchImpl);
  app.rulesList = ruleList();

  await app.rulesMove(app.rulesList[2], -1);

  assert.deepEqual(requests, [
    { url: REORDER_URL, method: 'POST', body: { uuids: ['a', 'c', 'b'] } },
    { url: LIST_URL, method: 'GET' },
  ]);
});

test('moving a rule down posts the whole order too', async () => {
  const { requests, fetchImpl } = recordingFetch({ [`POST ${REORDER_URL}`]: noContent });
  const app = makeApp(fetchImpl);
  app.rulesList = ruleList();

  await app.rulesMove(app.rulesList[0], 1);

  assert.deepEqual(requests[0].body, { uuids: ['b', 'a', 'c'] });
});

test('a rule already at the edge, or not in the list, sends nothing', async () => {
  const { requests, fetchImpl } = recordingFetch();
  const app = makeApp(fetchImpl);
  app.rulesList = ruleList();

  await app.rulesMove(app.rulesList[0], -1);
  await app.rulesMove(app.rulesList[2], 1);
  await app.rulesMove({ uuid: 'gone' }, 1);

  assert.deepEqual(requests, []);
  assert.equal(app.rulesCanMoveUp(app.rulesList[0]), false);
  assert.equal(app.rulesCanMoveDown(app.rulesList[2]), false);
  assert.equal(app.rulesCanMoveDown(app.rulesList[0]), true);
});

test('a refused move keeps the list as it is', async () => {
  const { requests, fetchImpl } = recordingFetch({
    [`POST ${REORDER_URL}`]: () => ({ ok: false, status: 400 }),
  });
  const app = makeApp(fetchImpl);
  app.rulesList = ruleList();

  await app.rulesMove(app.rulesList[1], 1);

  assert.equal(requests.length, 1, 'the list is not asked for again');
  assert.deepEqual(app.rulesList.map((r) => r.uuid), ['a', 'b', 'c']);
});

test('a rule made from a message belongs to the account of the message', async () => {
  const { requests, fetchImpl } = recordingFetch();
  const app = makeApp(fetchImpl);
  let opened = false;
  Object.assign(app, {
    accounts: [{ uuid: 'acc-1' }, { uuid: 'acc-2' }],
    folders: { 'acc-2': [] },
    labels: [],
    labelsLoaded: true,
    rulesForm: {},
    rulesEditing: null,
    rulesOpenForm() { opened = true; this.rulesEditing = { name: '' }; },
  });

  await app.openRuleFromMessage({
    uuid: 'm1',
    account: { uuid: 'acc-2' },
    from_address: { name: 'Alice', email: 'alice@example.com' },
  });

  assert.equal(app.rulesAccount.uuid, 'acc-2');
  assert.deepEqual(requests, [{ url: '/api/v1/mail/rules?account=acc-2', method: 'GET' }]);
  assert.equal(opened, true);
  assert.deepEqual({ ...app.rulesForm.simpleCondition }, { field: 'from', op: 'equals', value: 'alice@example.com' });
  assert.equal(app.rulesEditing.name, 'From Alice');
});

test('opening the dialog leaves the apply view of another account', async () => {
  const { fetchImpl } = recordingFetch();
  const app = makeApp(fetchImpl);
  Object.assign(app, { folders: { 'acc-2': [] }, labelsLoaded: true, rulesApplyResult: { matched: 7 } });

  await app.showRules({ uuid: 'acc-2' });

  assert.equal(app.rulesApplying, null);
  assert.equal(app.rulesApplyFolderId, '');
  assert.equal(app.rulesApplyResult, null);
});

// Apply requests that stay pending until the test answers them, in the order
// they were sent.
function pendingApplies() {
  const answers = [];
  const { fetchImpl: other } = recordingFetch();
  const fetchImpl = (url, opts) => (url.endsWith('/apply')
    ? new Promise((resolve) => { answers.push((extra) => resolve(applyResult(extra)())); })
    : other(url, opts));
  return { answers, fetchImpl };
}

const accountTwo = { folders: { 'acc-2': [] }, labelsLoaded: true, flatFolderOptions: () => [{ uuid: 'folder-2' }] };

test('a late answer leaves the apply view opened since alone', async () => {
  const { answers, fetchImpl } = pendingApplies();
  const app = Object.assign(makeApp(fetchImpl), accountTwo);

  const late = app.rulesPreviewApply();
  await app.showRules({ uuid: 'acc-2' });
  app.rulesOpenApply({ uuid: 'rule-2', name: 'Other rule' });
  const current = app.rulesPreviewApply();
  answers[0]({ matched: 7 });
  await late;

  assert.equal(app.rulesApplyResult, null);
  assert.equal(app.rulesApplyBusy, 'preview', 'the second request is still running');

  answers[1]({ matched: 2 });
  await current;
  assert.equal(app.rulesApplyResult.matched, 2);
  assert.equal(app.rulesApplyBusy, false);
});

test('a preview says nothing of a folder picked while it ran', async () => {
  const { answers, fetchImpl } = pendingApplies();
  const app = makeApp(fetchImpl);

  const preview = app.rulesPreviewApply();
  app.rulesApplyFolderId = 'folder-2';
  answers[0]({ matched: 7 });
  await preview;

  assert.equal(app.rulesApplyResult, null);
  assert.equal(app.rulesApplyBusy, false);
});

test('a real apply that ends after its view was left still refreshes its account', async () => {
  const { answers, fetchImpl } = pendingApplies();
  const app = Object.assign(makeApp(fetchImpl), accountTwo);
  const refreshed = [];
  app.loadFolders = async (uuid) => { refreshed.push(`folders ${uuid}`); };
  app.loadMessages = async () => { refreshed.push('messages'); };

  const run = app.rulesRunApply();
  await new Promise(setImmediate);
  await app.showRules({ uuid: 'acc-2' });
  answers[0]({ applied: 7 });
  await run;

  assert.equal(app.rulesApplyResult, null);
  assert.deepEqual(refreshed, ['folders acc-1', 'messages']);
});

test('a real apply whose view was left reports in a toast that stays', async () => {
  const { answers, fetchImpl } = pendingApplies();
  const app = Object.assign(makeApp(fetchImpl), accountTwo);

  const run = app.rulesRunApply();
  await new Promise(setImmediate);
  await app.showRules({ uuid: 'acc-2' });
  answers[0]({ applied: 7, imap_failed: 2 });
  await run;

  assert.equal(app.alerts.length, 1);
  const [alert] = app.alerts;
  assert.equal(alert.title, 'My rule');
  assert.equal(alert.type, 'warning');
  assert.equal(alert.duration, 0);
  assert.match(alert.message, /Applied to 7 messages/);
  assert.match(alert.message, /2 actions failed/);
  assert.match(alert.message, /only the 500 most recent/);
});

test('a real apply that ends with the dialog closed reports in a toast too', async () => {
  const { answers, fetchImpl } = pendingApplies();
  const app = makeApp(fetchImpl);

  const run = app.rulesRunApply();
  await new Promise(setImmediate);
  app.dialog.open = false;
  answers[0]({ applied: 1, is_capped: false });
  await run;

  assert.equal(app.alerts.length, 1);
  assert.equal(app.alerts[0].type, 'success');
  assert.equal(app.alerts[0].message, 'Applied to 1 message.');
});

test('a result its view shows, or a preview left behind, raises no toast', async () => {
  const { answers, fetchImpl } = pendingApplies();
  const app = Object.assign(makeApp(fetchImpl), accountTwo);

  const run = app.rulesRunApply();
  await new Promise(setImmediate);
  answers[0]({ applied: 7 });
  await run;
  assert.equal(app.rulesApplyResult.applied, 7);

  const preview = app.rulesPreviewApply();
  await app.showRules({ uuid: 'acc-2' });
  answers[1]();
  await preview;
  assert.deepEqual(app.alerts, []);
});

test('no second real apply starts while one runs, whatever the view', async () => {
  const { answers, fetchImpl } = pendingApplies();
  const app = Object.assign(makeApp(fetchImpl), accountTwo);

  const run = app.rulesRunApply();
  await new Promise(setImmediate);
  await app.showRules({ uuid: 'acc-2' });
  app.rulesOpenApply({ uuid: 'rule-2', name: 'Other rule' });
  // Not awaited: on its own request it would wait for an answer.
  app.rulesRunApply();
  await new Promise(setImmediate);
  assert.equal(answers.length, 1);
  assert.equal(app.rulesApplyRunning, true);

  answers[0]();
  await run;
  assert.equal(app.rulesApplyRunning, false);
});

test('a real apply the server refuses lets the next one start', async () => {
  const app = makeApp(async () => ({ ok: false }));

  await app.rulesRunApply();

  assert.equal(app.rulesApplyRunning, false);
  assert.deepEqual(app.alerts, []);
});

test('a rule that moves to trash is listed and found under that name', () => {
  const app = makeApp(recordingFetch().fetchImpl);
  const conditions = { field: 'from', op: 'equals', value: 'a' };
  const rule = { uuid: 'r', name: 'Newsletters', conditions, actions: [{ type: 'delete' }] };
  app.rulesList = [rule, { uuid: 's', name: 'Other', conditions, actions: [{ type: 'star' }] }];

  assert.match(app.rulesDescribe(rule), /Move to trash/);
  app.rulesSearch = 'trash';
  assert.deepEqual(Array.from(app.filteredRulesList(), (r) => r.uuid), ['r']);
});
