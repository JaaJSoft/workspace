'use strict';

// Checks that reach outside the app succeed when they ran, whatever they
// found: testing a connection answers the account with what each server said
// (`imap_error`, `smtp_error`, null when it let the account in), and
// autodiscover answers every setting null for a domain that publishes nothing.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

const json = (body, status = 200) => ({ ok: status < 300, status, json: async () => body });

function makeApp(answer) {
  const calls = { requests: [], dialogs: [], opened: [] };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_accounts.js',
  ], {
    AppDialog: { async message(options) { calls.dialogs.push(options); } },
    screen: { width: 1280, height: 900 },
    document: { getElementById: () => ({ showModal() {}, close() {} }) },
    open: (...args) => calls.opened.push(args),
  });
  const app = ctx.mailAccountsMixin();
  Object.assign(app, {
    accounts: [{ uuid: 'acc-1', email: 'me@example.org', expanded: true }],
    newAccount: {
      email: 'me@example.org', display_name: '',
      imap_host: '', imap_port: 993, has_imap_ssl: true,
      smtp_host: '', smtp_port: 587, has_smtp_starttls: true,
      username: '', password: '',
    },
    accountError: '',
    autoDiscovering: false,
    async _fetch(url, opts = {}) {
      const request = { url, method: opts.method || 'GET' };
      if (opts.body !== undefined) request.body = JSON.parse(JSON.stringify(opts.body));
      calls.requests.push(request);
      return answer(request);
    },
  });
  return { app, calls };
}

// ----- Connection test -----

const tested = (errors) => json({ uuid: 'acc-1', email: 'me@example.org', imap_error: null, smtp_error: null, ...errors });

test('a connection both servers accept reads OK twice', async () => {
  const { app, calls } = makeApp(() => tested({}));

  await app.testAccount('acc-1');

  assert.deepEqual(calls.requests, [{ url: '/api/v1/mail/accounts/acc-1/test', method: 'POST' }]);
  assert.equal(calls.dialogs.length, 1);
  assert.equal(calls.dialogs[0].message, 'IMAP: OK\nSMTP: OK');
  assert.equal(calls.dialogs[0].icon, 'check-circle');
});

test('a server that refused shows what it answered, next to the one that did not', async () => {
  const { app, calls } = makeApp(() => tested({ smtp_error: 'Authentication failed' }));

  await app.testAccount('acc-1');

  assert.equal(calls.dialogs[0].message, 'IMAP: OK\nSMTP: Failed: Authentication failed');
  assert.equal(calls.dialogs[0].icon, 'alert-triangle');
});

test('a test that could not run says so, with what the server answered', async () => {
  const { app, calls } = makeApp(() => json({ detail: 'Not found.' }, 404));

  await app.testAccount('acc-1');

  assert.equal(calls.dialogs.length, 1);
  assert.equal(calls.dialogs[0].message, 'Not found.');
  assert.equal(calls.dialogs[0].icon, 'alert-triangle');
});

test('a test the network dropped says so too', async () => {
  const { app, calls } = makeApp(() => { throw new Error('offline'); });

  await app.testAccount('acc-1');

  assert.equal(calls.dialogs.length, 1);
  assert.equal(calls.dialogs[0].message, 'The connection test could not run.');
});

test('both servers refusing show both answers', async () => {
  const { app, calls } = makeApp(() => tested({
    imap_error: 'Connection refused',
    smtp_error: 'Certificate has expired',
  }));

  await app.testAccount('acc-1');

  assert.equal(
    calls.dialogs[0].message,
    'IMAP: Failed: Connection refused\nSMTP: Failed: Certificate has expired',
  );
  assert.equal(calls.dialogs[0].icon, 'alert-triangle');
});

test('the tested account replaces the copy of the page, keeping UI fields', async () => {
  const { app } = makeApp(() => tested({ imap_error: 'Connection refused' }));

  await app.testAccount('acc-1');

  assert.equal(app.accounts[0].imap_error, 'Connection refused');
  assert.equal(app.accounts[0].expanded, true);
});

// ----- Autodiscover -----

const FOUND = {
  imap_host: 'imap.example.org', imap_port: 993, has_imap_ssl: true,
  smtp_host: 'smtp.example.org', smtp_port: 465, has_smtp_starttls: false,
};
const NOTHING = {
  imap_host: null, imap_port: null, has_imap_ssl: null,
  smtp_host: null, smtp_port: null, has_smtp_starttls: null,
};

test('settings a domain publishes fill the form under the names an account takes', async () => {
  const { app, calls } = makeApp(() => json(FOUND));

  await app.autodiscoverSettings();

  assert.deepEqual(calls.requests, [
    { url: '/api/v1/mail/autodiscover', method: 'POST', body: { email: 'me@example.org' } },
  ]);
  assert.deepEqual(
    Object.fromEntries(Object.keys(FOUND).map((key) => [key, app.newAccount[key]])),
    FOUND,
  );
  assert.equal(app.newAccount.username, 'me@example.org');
  assert.equal(app.accountError, '');
  assert.equal(app.autoDiscovering, false);
});

test('a username already typed is kept', async () => {
  const { app } = makeApp(() => json(FOUND));
  app.newAccount.username = 'me';

  await app.autodiscoverSettings();

  assert.equal(app.newAccount.username, 'me');
});

test('a domain that publishes nothing shows the error and leaves the form alone', async () => {
  const { app } = makeApp(() => json(NOTHING));
  const before = { ...app.newAccount };

  await app.autodiscoverSettings();

  assert.equal(app.accountError, 'Could not auto-detect settings for this email. Please fill in manually.');
  assert.deepEqual({ ...app.newAccount }, before, 'the defaults are not overwritten with nulls');
  assert.equal(app.autoDiscovering, false);
});

test('an address the server refuses shows the same error', async () => {
  const { app } = makeApp(() => json({ email: ['Enter a valid email address.'] }, 400));

  await app.autodiscoverSettings();

  assert.equal(app.accountError, 'Could not auto-detect settings for this email. Please fill in manually.');
});

test('a lookup that cannot reach the server says detection failed', async () => {
  const { app } = makeApp(() => { throw new TypeError('Failed to fetch'); });

  await app.autodiscoverSettings();

  assert.equal(app.accountError, 'Auto-detection failed. Please fill in settings manually.');
  assert.equal(app.autoDiscovering, false);
});

// ----- OAuth -----

test('the OAuth popup opens the page route, with the provider encoded', () => {
  const { app, calls } = makeApp(() => json({}));

  app.startOAuth('micro soft&x');

  assert.equal(calls.opened.length, 1);
  assert.equal(calls.opened[0][0], '/mail/oauth2/authorize?provider=micro%20soft%26x');
  assert.equal(calls.opened[0][1], 'oauth2');
});

// ----- Account form -----

test('the edit form reads and writes the security flags under their API names', async () => {
  const { app, calls } = makeApp(() => json({ uuid: 'acc-1', has_imap_ssl: false, has_smtp_starttls: true }));
  app.showEditAccount({
    uuid: 'acc-1', email: 'me@example.org', display_name: 'Me',
    imap_host: 'imap.example.org', imap_port: 143, has_imap_ssl: false,
    smtp_host: 'smtp.example.org', smtp_port: 587, has_smtp_starttls: true,
    username: 'me',
  });

  await app.saveAccount();

  assert.deepEqual(calls.requests[0], {
    url: '/api/v1/mail/accounts/acc-1',
    method: 'PATCH',
    body: {
      display_name: 'Me',
      imap_host: 'imap.example.org', imap_port: 143, has_imap_ssl: false,
      smtp_host: 'smtp.example.org', smtp_port: 587, has_smtp_starttls: true,
      username: 'me',
    },
  });
});
