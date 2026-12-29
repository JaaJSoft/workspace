'use strict';

// Going on with a draft of the Drafts folder (Edit draft).
//
// The composer opens what the server read back from the draft
// (services/compose.build_draft, covered by tests/test_compose.py and
// tests/test_compose_prefill_view.py). These tests pin what the composer
// does with it: the first save starts the draft that goes on with it, later
// saves save that draft again, the send deletes it, and it is not written
// again when closed untouched.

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
    _saveTimer: null, _sigBlock: '', _savedFingerprint: null,
  };
}

class FormDataStub {
  constructor() { this.entries = []; }
  append(key, value) { this.entries.push([key, value]); }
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

const confirms = [];

const ctx = loadScripts([
  'workspace/common/static/ui/js/uuid.js',
  'workspace/common/static/ui/js/api_errors.js',
  'workspace/mail/ui/static/mail/ui/js/mail_signature.js',
  'workspace/mail/ui/static/mail/ui/js/mail_compose.js',
], {
  localStorage: localStorageStub,
  crypto: globalThis.crypto,
  _defaultCompose,
  _parseEmails: (v) => (Array.isArray(v) ? v.filter(Boolean) : []),
  FormData: FormDataStub,
  AppDialog: { confirm: (options) => { confirms.push(options); return Promise.resolve(false); } },
  AppAlert: { error() {} },
  document: { getElementById: () => ({ showModal() {}, close() {} }) },
});

const DRAFT_ROW = { uuid: 'draft-1', account: { uuid: 'acct-1' }, subject: 'Re: Numbers' };

const PREFILL = {
  account: { uuid: 'acct-1', email: 'me@example.com', display_name: 'Me' },
  to: ['alice@example.com'],
  cc: [],
  bcc: ['dave@example.com'],
  subject: 'Re: Numbers',
  body_text: 'Got them.\n-- \nMe\n',
  signature_block: '\n-- \nMe\n',
  in_reply_to: 'msg-1',
  attachments: [{ uuid: 'att-1', filename: 'agenda.pdf', size: 40 }],
  replaces: 'draft-1',
};

// The prefill endpoint answers PREFILL. Starting a draft answers `md-<n>`
// with the stored draft it replaces as its copy, `replaces` alone answers
// `taken-<uuid>`, and saving a draft again answers it, unless it is in
// `gone`. Everything else is "ok". With `holdSaves`, a save answers only when
// the test calls `releaseSave()`.
function makeInstance({ prefill = PREFILL, holdSaves = false, gone = [] } = {}) {
  const requests = [];
  const heldSaves = [];
  let started = 0;
  const answer = (data) => ({ ok: true, status: 202, json: () => Promise.resolve(data) });
  const instance = {
    compose: _defaultCompose(),
    accounts: [{ uuid: 'acct-1', email: 'me@example.com', signature: 'Me' }],
    showCcBcc: false,
    _autocomplete: {},
    messages: [],
    messageDetail: null,
    closed: 0,
    requests,
    _fetch(url, options) {
      requests.push({ url, options });
      if (url === '/api/v1/mail/messages/draft-1/compose?mode=draft') {
        const body = JSON.stringify(prefill);
        return Promise.resolve({ ok: true, json: () => Promise.resolve(JSON.parse(body)) });
      }
      if (url === '/api/v1/mail/drafts' && options.method === 'POST'
          && Object.keys(options.body).join() === 'replaces') {
        return Promise.resolve(answer({ uuid: `taken-${options.body.replaces}` }));
      }
      let response = null;
      if (url === '/api/v1/mail/drafts' && options.method === 'POST') {
        started += 1;
        const copy = options.body.replaces ? { uuid: options.body.replaces } : null;
        response = answer({ uuid: `md-${started}`, copy });
      } else if (url.startsWith('/api/v1/mail/drafts/') && options.method === 'PUT') {
        const uuid = url.split('/').pop();
        response = gone.includes(uuid)
          ? { ok: false, status: 404, json: () => Promise.resolve({ detail: 'Not found.' }) }
          : answer({ uuid, copy: null });
      }
      if (response) {
        if (!holdSaves) return Promise.resolve(response);
        return new Promise((resolve) => heldSaves.push(() => resolve(response)));
      }
      // A send and a draft delete answer 204: there is no body to read.
      return Promise.resolve({
        ok: true,
        status: 204,
        json: () => Promise.reject(new SyntaxError('Unexpected end of JSON input')),
      });
    },
    closeMessage() { this.closed += 1; this.messageDetail = null; },
    appendAttachmentsTo() {},
    clearAttachments() {},
    ...ctx.mailComposeMixin(),
    // After the mixin, which has its own: the folder list is not loaded here.
    _refreshDraftsFolderCounts() {},
  };
  for (const key of Object.keys(instance)) {
    if (typeof instance[key] === 'function') instance[key] = instance[key].bind(instance);
  }
  instance.releaseSave = () => heldSaves.shift()();
  return instance;
}

const draftSaves = (app) => app.requests.filter(
  (r) => r.url.startsWith('/api/v1/mail/drafts') && ['POST', 'PUT'].includes(r.options?.method));
const deletes = (app) => app.requests
  .filter((r) => r.options?.method === 'DELETE').map((r) => r.url);

test('Edit draft opens the draft as the server read it, signed once', async () => {
  const app = makeInstance();

  await app.editDraft(DRAFT_ROW);

  assert.deepEqual(Array.from(app.compose.to), ['alice@example.com']);
  assert.deepEqual(Array.from(app.compose.bcc), ['dave@example.com']);
  assert.equal(app.showCcBcc, true, 'the Bcc field shows the hidden recipients');
  assert.equal(app.compose.subject, 'Re: Numbers');
  assert.equal(app.compose.body, 'Got them.\n-- \nMe\n');
  assert.equal(app.compose._sigBlock, '\n-- \nMe\n');
  assert.equal(app.compose.account, 'acct-1');
  assert.equal(app.compose.in_reply_to, 'msg-1');
  assert.equal(app.compose.replaces, 'draft-1');
  assert.deepEqual(Array.from(app.compose.mail_attachments, (a) => a.uuid), ['att-1']);
});

test('an empty draft opens as it is, without offering a local one instead', async () => {
  confirms.length = 0;
  localStorageStub.setItem('mail_compose_draft', JSON.stringify({ subject: 'Other', saved_at: Date.now() }));
  const app = makeInstance({ prefill: { ...PREFILL, to: [], bcc: [], subject: '', body_text: '', signature_block: '' } });

  await app.editDraft(DRAFT_ROW);

  assert.equal(confirms.length, 0);
  assert.equal(app.compose.replaces, 'draft-1');
  localStorageStub.removeItem('mail_compose_draft');
});

test('closing a draft left untouched writes nothing', async () => {
  const app = makeInstance();
  await app.editDraft(DRAFT_ROW);

  await app.closeCompose();

  assert.deepEqual(draftSaves(app), []);
});

test('the first save goes on with the resumed draft, the next ones save that draft again', async () => {
  const app = makeInstance();
  app.messageDetail = { uuid: 'draft-1' };
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'Got them, thanks.\n-- \nMe\n';

  await app._saveDraft();

  const [first] = draftSaves(app);
  assert.equal(first.options.method, 'POST');
  assert.equal(first.options.body.account, 'acct-1');
  assert.equal(first.options.body.replaces, 'draft-1');
  assert.equal(first.options.body.in_reply_to, 'msg-1');
  assert.deepEqual(Array.from(first.options.body.bcc), ['dave@example.com']);
  assert.deepEqual(Array.from(first.options.body.attachments), ['att-1']);
  assert.equal(app.compose.draft, 'md-1');
  assert.equal(app.compose.replaces, null);
  assert.equal(app.closed, 1, 'the reader no longer shows the replaced draft');

  await app._saveDraft();
  assert.equal(draftSaves(app).length, 1, 'unchanged since the save, nothing to write');

  app.compose.subject = 'Re: Numbers (final)';
  await app._saveDraft();
  const second = draftSaves(app)[1];
  assert.equal(second.url, '/api/v1/mail/drafts/md-1');
  assert.equal(second.options.method, 'PUT');
  assert.equal(second.options.body.replaces, undefined);
  assert.deepEqual(Array.from(second.options.body.attachments), ['att-1']);
});

test('an edit made while the save is out is still saved after it', async () => {
  const app = makeInstance();
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'First edit';

  const saving = app._saveDraft();
  app.compose.body = 'Second edit';
  await saving;
  await app._saveDraft();

  assert.deepEqual(draftSaves(app).map((r) => r.options.body.body_text), ['First edit', 'Second edit']);
});

test('an attachment removed while the save is out stays removed', async () => {
  const app = makeInstance({
    prefill: { ...PREFILL, attachments: [
      { uuid: 'att-1', filename: 'agenda.pdf', size: 40 },
      { uuid: 'att-2', filename: 'notes.txt', size: 3 },
    ] },
  });
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'Edited';

  const saving = app._saveDraft();
  app.removeMailAttachment(0);
  await saving;
  await app._saveDraft();

  assert.deepEqual(Array.from(app.compose.mail_attachments, (a) => a.uuid), ['att-2']);
  assert.deepEqual(Array.from(draftSaves(app)[1].options.body.attachments), ['att-2']);
});

test('sending a resumed draft never saved again deletes it through the draft taking it over', async () => {
  const app = makeInstance();
  app.messageDetail = { uuid: 'draft-1' };
  await app.editDraft(DRAFT_ROW);

  await app.sendEmail();

  const send = app.requests.find((r) => r.url === '/api/v1/mail/messages/send');
  assert.deepEqual(send.options.body.getAll('account'), ['acct-1']);
  assert.deepEqual(send.options.body.getAll('attachments'), ['att-1']);
  assert.deepEqual(send.options.body.getAll('bcc'), ['dave@example.com']);
  assert.deepEqual(send.options.body.getAll('in_reply_to'), ['msg-1']);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(deletes(app), ['/api/v1/mail/drafts/taken-draft-1']);
  assert.equal(app.closed, 1);
});

test('an edit to a draft holding only Bcc recipients is saved on close', async () => {
  const app = makeInstance({
    prefill: { ...PREFILL, to: [], subject: '', body_text: '', signature_block: '', attachments: [] },
  });
  await app.editDraft(DRAFT_ROW);
  app.compose.bcc.push('erin@example.com');

  await app.closeCompose();

  const [save] = draftSaves(app);
  assert.ok(save, 'the edit was saved');
  assert.deepEqual(Array.from(save.options.body.bcc), ['dave@example.com', 'erin@example.com']);
  assert.equal(save.options.body.replaces, 'draft-1');
});

test('closing saves the address still being typed', async () => {
  const app = makeInstance();
  await app.editDraft(DRAFT_ROW);
  app._tagInput.to = 'erin@example.com';

  await app.closeCompose();

  const [save] = draftSaves(app);
  assert.ok(save, 'the edit was saved');
  assert.deepEqual(Array.from(save.options.body.to), ['alice@example.com', 'erin@example.com']);
  assert.equal(app._tagInput.to, '');
});

test('a close still saving leaves alone the message started meanwhile', async () => {
  const app = makeInstance({ holdSaves: true });
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'Edited';
  const closing = app.closeCompose();

  await app.showCompose({ to: ['zoe@example.com'], subject: 'Lunch', body: 'Typed already' });
  app.releaseSave();
  await closing;

  assert.equal(app.compose.subject, 'Lunch');
  assert.equal(draftSaves(app)[0].options.body.body_text, 'Edited');
});

test('a send started while a save is out deletes the draft that save started', async () => {
  const app = makeInstance({ holdSaves: true });
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'Edited';
  const saving = app._saveDraft();

  const sending = app.sendEmail();
  await Promise.resolve();
  assert.equal(app.requests.filter((r) => r.url === '/api/v1/mail/messages/send').length, 0,
    'the send waits for the save');
  app.releaseSave();
  await saving;
  await sending;

  const send = app.requests.find((r) => r.url === '/api/v1/mail/messages/send');
  assert.deepEqual(send.options.body.getAll('attachments'), ['att-1']);
  assert.deepEqual(deletes(app), ['/api/v1/mail/drafts/md-1']);
  assert.equal(localStorageStub.getItem('mail_compose_draft'), null, 'nothing restores the sent draft');
});

test('a draft moved to another account starts another there, superseding the first', async () => {
  const app = makeInstance();
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'Edited';
  await app._saveDraft();

  app.compose.account = 'acct-2';
  await app._saveDraft();

  const second = draftSaves(app)[1];
  assert.equal(second.options.method, 'POST');
  assert.equal(second.options.body.account, 'acct-2');
  assert.equal(second.options.body.replaces, undefined);
  assert.equal(second.options.body.supersedes, 'md-1',
    'the server deletes the first draft once the new one is stored');
  assert.equal(app.compose.draft, 'md-2');
  assert.equal(app.compose.draft_account, 'acct-2');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(deletes(app), []);
});

test('a draft deleted meanwhile from another tab is started again', async () => {
  const app = makeInstance({ gone: ['md-1'] });
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'Edited';
  await app._saveDraft();

  app.compose.body = 'Edited again';
  await app._saveDraft();

  assert.deepEqual(draftSaves(app).map((r) => [r.options.method, r.url]), [
    ['POST', '/api/v1/mail/drafts'],
    ['PUT', '/api/v1/mail/drafts/md-1'],
    ['POST', '/api/v1/mail/drafts'],
  ]);
  assert.equal(app.compose.draft, 'md-2');
});
