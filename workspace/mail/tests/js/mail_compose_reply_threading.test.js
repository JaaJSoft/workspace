'use strict';

// Regression test for: replies were sent without any link to their parent.
//
// replyTo/replyAll already stored the parent (`in_reply_to`) in the compose
// state, but neither the send FormData nor the draft payload carried it, so the
// server had no way to write In-Reply-To / References and every reply started a
// new thread.
// These tests pin the wire format of both requests; the header derivation
// itself is covered by the Python tests in tests/test_reply_threading.py.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

function _defaultCompose() {
  return {
    account: '', to: [], cc: [], bcc: [],
    subject: '', body: '', is_reply: false, in_reply_to: null,
    mail_attachments: [], sending: false, error: '',
    replaces: null, draft: null, draft_account: null,
    saving: false, last_saved: null,
    _saveTimer: null, _sigBlock: '',
  };
}

function _parseEmails(str) {
  if (Array.isArray(str)) return str.filter(Boolean);
  if (!str || typeof str !== 'string') return [];
  return str.split(/[,;]\s*/).map(s => s.trim()).filter(Boolean);
}

// Minimal FormData: records every append so a test can assert on the payload.
class FormDataStub {
  constructor() { this.entries = []; }
  append(key, value) { this.entries.push([key, value]); }
  get(key) {
    const hit = this.entries.find(([k]) => k === key);
    return hit ? hit[1] : null;
  }
  getAll(key) { return this.entries.filter(([k]) => k === key).map(([, v]) => v); }
}

const localStorageStub = (() => {
  const store = {};
  return {
    setItem(k, v) { store[k] = String(v); },
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    removeItem(k) { delete store[k]; },
  };
})();

// mail_accounts.js holds the helper that reads a refused field's sentence.
const ctx = loadScripts([
  'workspace/common/static/ui/js/uuid.js',
  'workspace/common/static/ui/js/api_errors.js',
  'workspace/mail/ui/static/mail/ui/js/mail_accounts.js',
  'workspace/mail/ui/static/mail/ui/js/mail_compose.js',
], {
  localStorage: localStorageStub,
  _defaultCompose,
  _parseEmails,
  FormData: FormDataStub,
  AppDialog: {},
  document: { getElementById: () => ({ showModal() {}, close() {} }) },
  window: { mailSignature: {}, clipboardData: null },
});

const mixin = ctx.mailComposeMixin;

// Builds a component exposing the mixin methods plus a _fetch that records the
// request and answers "not ok", which keeps sendEmail/_saveDraft on their short
// error path instead of touching the rest of the app.
function makeInstance() {
  const requests = [];
  const instance = {
    compose: _defaultCompose(),
    accounts: [],
    showCcBcc: false,
    requests,
    _fetch(url, options) {
      requests.push({ url, options });
      return Promise.resolve({ ok: false, json: () => Promise.resolve({}) });
    },
    _refreshDraftsFolderCounts() {},
    // From attachmentInputMixin, spread into mailApp's root in production.
    appendAttachmentsTo() {},
    clearAttachments() {},
    ...mixin(),
  };
  for (const key of Object.keys(instance)) {
    if (typeof instance[key] === 'function') {
      instance[key] = instance[key].bind(instance);
    }
  }
  return instance;
}

test('sendEmail forwards in_reply_to so the server can thread the reply', async () => {
  const app = makeInstance();
  app.compose.account = 'acct-1';
  app.compose.to = ['bob@example.com'];
  app.compose.subject = 'Re: Hello';
  app.compose.in_reply_to = 'parent-uuid';

  await app.sendEmail();

  const body = app.requests[0].options.body;
  assert.equal(
    body.get('in_reply_to'),
    'parent-uuid',
    'the parent uuid is in compose state but never reached the send request',
  );
});

test('sendEmail omits in_reply_to on a fresh compose', async () => {
  const app = makeInstance();
  app.compose.account = 'acct-1';
  app.compose.to = ['bob@example.com'];
  app.compose.subject = 'Hello';

  await app.sendEmail();

  assert.equal(app.requests[0].options.body.get('in_reply_to'), null);
});

test('_saveDraft forwards in_reply_to', async () => {
  const app = makeInstance();
  app.compose.account = 'acct-1';
  app.compose.to = ['bob@example.com'];
  app.compose.subject = 'Re: Hello';
  app.compose.in_reply_to = 'parent-uuid';

  await app._saveDraft();

  assert.equal(app.requests[0].options.body.in_reply_to, 'parent-uuid');
});

test('a restored localStorage draft keeps its parent message', () => {
  const app = makeInstance();
  app.compose.to = ['bob@example.com'];
  app.compose.subject = 'Re: Hello';
  app.compose.in_reply_to = 'parent-uuid';

  app._saveComposeToLocalStorage();

  assert.equal(app._getLocalStorageDraft().in_reply_to, 'parent-uuid');
});

// A send left pending until the test calls `answer()`: 204 with no body when
// it went out, or `answer(body, false)` for a refusal.
function makeSendingInstance() {
  const app = makeInstance();
  let resolve;
  app._fetch = (url, options) => {
    app.requests.push({ url, options });
    return new Promise((r) => {
      resolve = (body, ok = true) => r({
        ok,
        status: ok ? 204 : 400,
        json: () => (ok
          ? Promise.reject(new SyntaxError('Unexpected end of JSON input'))
          : Promise.resolve(body)),
      });
    });
  };
  app.messages = [
    { uuid: 'parent-a', account: { uuid: 'acct-1' }, is_answered: false },
    { uuid: 'parent-b', account: { uuid: 'acct-1' }, is_answered: false },
  ];
  app.messageDetail = app.messages[1];
  app.compose.account = 'acct-1';
  app.compose.to = ['bob@example.com'];
  app.compose.in_reply_to = 'parent-a';
  return { app, answer: (body, ok) => resolve(body, ok) };
}

// Discarded while the send was pending, then a new message started.
function replaceComposer(app) {
  app.compose = {
    ..._defaultCompose(),
    to: ['carol@example.com'],
    subject: 'Another message',
    body: 'half written',
  };
  return app.compose;
}

test('a send that lands leaves alone the composer opened meanwhile', async () => {
  const { app, answer } = makeSendingInstance();
  const sentComposer = app.compose;
  sentComposer.replaces = 'draft-of-the-sent-message';
  const deleted = [];
  app._deleteDraft = (composer) => deleted.push(composer.replaces);

  const sending = app.sendEmail();
  const next = replaceComposer(app);
  answer();
  await sending;

  assert.equal(app.compose, next, 'the composer opened during the send was reset');
  assert.deepEqual(
    [next.subject, next.body, Array.from(next.to)],
    ['Another message', 'half written', ['carol@example.com']],
  );
  assert.deepEqual(deleted, ['draft-of-the-sent-message']);
  assert.equal(sentComposer.sending, false);
});

test('a send that fails reports on its own composer, not the one opened meanwhile', async () => {
  const { app, answer } = makeSendingInstance();
  const sentComposer = app.compose;

  const sending = app.sendEmail();
  const next = replaceComposer(app);
  answer({ detail: 'Account not found' }, false);
  await sending;

  assert.equal(next.error, '');
  assert.equal(sentComposer.error, 'Account not found');
});

test('the message marked answered is the one the sent composer answered', async () => {
  const { app, answer } = makeSendingInstance();

  const sending = app.sendEmail();
  // Closed and reopened on another message while the send was pending.
  app.compose = { ..._defaultCompose(), account: 'acct-1', in_reply_to: 'parent-b' };
  answer();
  await sending;

  assert.equal(app.messages[0].is_answered, true);
  assert.equal(
    app.messages[1].is_answered,
    false,
    'the reply in flight answered parent-a, not the message the dialog moved on to',
  );
});

test('the open message is marked answered along with its row', async () => {
  const { app, answer } = makeSendingInstance();
  app.messageDetail = { uuid: 'parent-a', account: { uuid: 'acct-1' }, is_answered: false };

  const sending = app.sendEmail();
  answer();
  await sending;

  assert.equal(app.messageDetail.is_answered, true);
  assert.equal(app.messages[0].is_answered, true);
});

test('a parent of another account than the sending one stays unanswered', async () => {
  // The server threads nothing and marks nothing there.
  const { app, answer } = makeSendingInstance();
  app.messages[0].account = { uuid: 'acct-2' };

  const sending = app.sendEmail();
  answer();
  await sending;

  assert.deepEqual(app.messages.map(m => m.is_answered), [false, false]);
});

test('a send that fails marks nothing answered', async () => {
  const { app, answer } = makeSendingInstance();

  const sending = app.sendEmail();
  answer({ detail: 'Account not found' }, false);
  await sending;

  assert.deepEqual(app.messages.map(m => m.is_answered), [false, false]);
});

// ----- Field names -----

test('a send posts every field under the name the API reads', async () => {
  const app = makeInstance();
  const upload = { name: 'scan.pdf', size: 3 };
  // attachmentInputMixin in production: uploads under one key, Files uuids
  // under the other.
  app.appendAttachmentsTo = (formData, uploadKey, pickedKey) => {
    formData.append(uploadKey, upload);
    formData.append(pickedKey, 'files-uuid-1');
  };
  Object.assign(app.compose, {
    account: 'acct-1',
    to: ['bob@example.com', 'eve@example.com'],
    cc: ['carol@example.com'],
    bcc: ['dave@example.com'],
    subject: 'Re: Hello',
    body: 'See attached.',
    in_reply_to: 'parent-uuid',
    mail_attachments: [{ uuid: 'att-1' }, { uuid: 'att-2' }],
  });

  await app.sendEmail();

  const { url, options } = app.requests[0];
  assert.equal(url, '/api/v1/mail/messages/send');
  assert.equal(options.method, 'POST');
  const fields = {};
  for (const [key] of options.body.entries) fields[key] = options.body.getAll(key);
  assert.deepEqual(fields, {
    account: ['acct-1'],
    subject: ['Re: Hello'],
    body_text: ['See attached.'],
    in_reply_to: ['parent-uuid'],
    to: ['bob@example.com', 'eve@example.com'],
    cc: ['carol@example.com'],
    bcc: ['dave@example.com'],
    file: [upload],
    files: ['files-uuid-1'],
    attachments: ['att-1', 'att-2'],
  });
});

test('a draft save posts the same names, and the draft it replaces', async () => {
  const app = makeInstance();
  Object.assign(app.compose, {
    account: 'acct-1',
    to: ['bob@example.com'],
    cc: ['carol@example.com'],
    subject: 'Re: Hello',
    body: 'Half written',
    in_reply_to: 'parent-uuid',
    replaces: 'draft-1',
    mail_attachments: [{ uuid: 'att-1' }],
  });

  await app._saveDraft();

  const { url, options } = app.requests[0];
  assert.equal(url, '/api/v1/mail/drafts');
  assert.equal(options.method, 'POST');
  assert.deepEqual(JSON.parse(JSON.stringify(options.body)), {
    account: 'acct-1',
    to: ['bob@example.com'],
    cc: ['carol@example.com'],
    bcc: [],
    subject: 'Re: Hello',
    body_text: 'Half written',
    attachments: ['att-1'],
    replaces: 'draft-1',
    in_reply_to: 'parent-uuid',
  });
});

test('a first save of a new message names no draft and no parent', async () => {
  const app = makeInstance();
  Object.assign(app.compose, { account: 'acct-1', to: ['bob@example.com'], subject: 'Hello' });

  await app._saveDraft();

  const body = app.requests[0].options.body;
  assert.equal('replaces' in body, false);
  assert.equal('in_reply_to' in body, false);
});

test('a refused recipient shows the sentence of its field', async () => {
  const { app, answer } = makeSendingInstance();
  const sentComposer = app.compose;

  const sending = app.sendEmail();
  answer({ to: ['Enter a valid email address.'] }, false);
  await sending;

  assert.equal(sentComposer.error, 'Enter a valid email address.');
});
