'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript, loadScripts } = require('../../../common/tests/js/loader');

const ctx = loadScript('workspace/mail/ui/static/mail/ui/js/mail.js');

// Suggestions as GET /api/v1/mail/recipients answers them.
const person = {
  type: 'person', name: 'Alice Martin', person: 'p1', user: null, avatar_url: null, count: 0,
  emails: [{ value: 'alice@work.com', type: 'work' }, { value: 'ally@home.org', type: 'home' }],
};
const account = {
  type: 'account', name: 'Carol', person: null, count: 0,
  user: { id: 7, username: 'carol', first_name: 'Carol', last_name: '', avatar_url: '/users/7/avatar' },
  avatar_url: '/users/7/avatar',
  emails: [{ value: 'carol@corp.com', type: '' }],
};
const history = {
  type: 'history', name: 'Bob', person: null, user: null, avatar_url: null, count: 3,
  emails: [{ value: 'bob@example.com', type: '' }],
};

const rows = (suggestions, existing = []) =>
  Array.from(ctx._recipientRows(suggestions, new Set(existing))).map(r => ({ ...r }));

test('a person yields one row per address, the name on the first only', () => {
  const result = rows([person]);
  assert.deepEqual(result.map(r => [r.email, r.type, r.first]), [
    ['alice@work.com', 'work', true],
    ['ally@home.org', 'home', false],
  ]);
  assert.ok(result.every(r => r.kind === 'person' && r.uuid === 'p1' && r.name === 'Alice Martin'));
});

test('an account row carries the user to promote and its avatar', () => {
  const [row] = rows([account]);
  assert.deepEqual(
    [row.kind, row.email, row.user_id, row.username, row.avatar_url, row.uuid],
    ['account', 'carol@corp.com', 7, 'carol', '/users/7/avatar', null],
  );
});

test('a history row carries how many messages were exchanged, and no user', () => {
  const [row] = rows([history]);
  assert.deepEqual(
    [row.kind, row.email, row.count, row.user_id, row.username],
    ['history', 'bob@example.com', 3, null, ''],
  );
});

test('a row starts unlinked to a person, and not being promoted', () => {
  assert.ok(rows([person, account, history]).every(r => r.person_uuid === null && r.promoting === false));
});

test('row keys are unique across kinds', () => {
  const keys = rows([person, account, history]).map(r => r.key);
  assert.equal(new Set(keys).size, keys.length);
});

test('sectionStart marks the first row of each kind', () => {
  assert.deepEqual(
    rows([person, account, history]).map(r => [r.kind, r.sectionStart]),
    [['person', true], ['person', false], ['account', true], ['history', true]],
  );
});

test('addresses already added are dropped, case-insensitively', () => {
  const result = rows([person, history], ['alice@work.com', 'bob@example.com']);
  assert.deepEqual(result.map(r => [r.email, r.first, r.sectionStart]), [
    ['ally@home.org', true, true],
  ]);
});

test('an existing address is matched against the lowercased suggestion', () => {
  const upper = { ...history, emails: [{ value: 'Bob@Example.com', type: '' }] };
  assert.deepEqual(rows([upper], ['bob@example.com']), []);
});

// ----- The search behind the rows -----

// The search waits for a pause in typing: the test runs the timer itself.
function makeComposer(suggestions) {
  const timers = [];
  const requests = [];
  const alerts = [];
  const composeCtx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_compose.js',
    'workspace/mail/ui/static/mail/ui/js/mail.js',
  ], {
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout() {},
    AppAlert: { error: (message) => alerts.push(message) },
  });
  const app = composeCtx.mailComposeMixin();
  Object.assign(app, {
    compose: { account: 'acct-1', to: ['alice@work.com'], cc: [], bcc: [] },
    _autocomplete: { results: [], highlight: -1, show: false, loading: false, field: null, _timer: null, _requestId: 0 },
    async _fetch(url) {
      requests.push(url);
      return { ok: true, status: 200, json: async () => suggestions };
    },
  });
  return { app, requests, alerts, typed: () => timers.at(-1)() };
}

test('typing asks for recipients by q and by the composing account', async () => {
  const { app, requests, typed } = makeComposer([person, history]);
  app._tagInput.cc = 'al & co';

  app._acSearch('cc');
  await typed();

  assert.deepEqual(requests, ['/api/v1/mail/recipients?q=al%20%26%20co&account=acct-1']);
  assert.deepEqual(
    Array.from(app._autocomplete.results, (r) => [r.kind, r.email]),
    [['person', 'ally@home.org'], ['history', 'bob@example.com']],
    'the address already in To is not offered again',
  );
  assert.equal(app._acIsOpen('cc'), true);
});

test('a composer with no account yet asks without one', async () => {
  const { app, requests, typed } = makeComposer([]);
  app.compose.account = '';
  app._tagInput.to = 'bo';

  app._acSearch('to');
  await typed();

  assert.deepEqual(requests, ['/api/v1/mail/recipients?q=bo']);
  assert.equal(app._acIsOpen('to'), false, 'nothing to show');
});

test('a single character asks nothing', () => {
  const { app, requests } = makeComposer([]);
  app._tagInput.to = 'b';

  app._acSearch('to');

  assert.deepEqual(requests, []);
});

test('a directory account is promoted by its user, a correspondent by its address', async () => {
  const { app } = makeComposer([]);
  const promoted = [];
  app._fetch = async (url, opts) => {
    promoted.push({ url, body: JSON.parse(JSON.stringify(opts.body)) });
    return { ok: false, status: 400 };
  };
  const [accountRow] = rows([account]);
  const [historyRow] = rows([history]);

  await app._acAddToContacts(accountRow);
  await app._acAddToContacts(historyRow);

  assert.deepEqual(promoted, [
    { url: '/api/v1/people/promote', body: { user: 7 } },
    { url: '/api/v1/people/promote', body: { email: 'bob@example.com', name: 'Bob' } },
  ]);
});

test('a correspondent the address book refuses says why', async () => {
  const { app, alerts } = makeComposer([]);
  app._fetch = async () => ({ ok: false, status: 400, json: async () => ({ email: ['Enter a valid email address.'] }) });
  const [historyRow] = rows([history]);

  await app._acAddToContacts(historyRow);

  assert.deepEqual(alerts, ['Enter a valid email address.']);
  assert.equal(historyRow.person_uuid ?? null, null);
  assert.equal(historyRow.promoting, false);
});
