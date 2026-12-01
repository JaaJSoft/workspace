'use strict';

// Going on with a draft of the Drafts folder (Edit draft).
//
// The composer opens what the server read back from the draft
// (services/compose.build_draft, covered by tests/test_compose.py and
// tests/test_compose_prefill_view.py). These tests pin what the composer
// does with it: the draft is the one later saves replace and the send
// deletes, it is not written again when closed untouched, and its
// attachments follow the draft that replaced it, the one they were read
// from being deleted by the save.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

function _defaultCompose() {
  return {
    account: '', to: [], cc: [], bcc: [],
    subject: '', body: '', is_reply: false, in_reply_to: null,
    mail_attachments: [], sending: false, error: '',
    replaces: null, saving: false, last_saved: null,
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

// The prefill endpoint answers PREFILL; a draft save answers the next
// uuid of `savedDrafts` with the attachments the save sent, under new
// uuids, as the Drafts folder sync stores them. Everything else is "ok".
// With `holdSaves`, a save answers only when the test calls `releaseSave()`.
function makeInstance({ prefill = PREFILL, holdSaves = false } = {}) {
  const requests = [];
  const heldSaves = [];
  let saves = 0;
  const instance = {
    compose: _defaultCompose(),
    accounts: [{ uuid: 'acct-1', email: 'me@example.com', signature: 'Me' }],
    showCcBcc: false,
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
      if (url === '/api/v1/mail/drafts' && options.method === 'POST') {
        saves += 1;
        const saved = {
          uuid: `draft-${saves + 1}`,
          attachments: Array.from(options.body.attachments, (uuid, i) => (
            { uuid: `${uuid}-v${saves + 1}`, filename: `file-${i}`, size: 1, embedded: false }
          )),
        };
        const response = { ok: true, json: () => Promise.resolve(saved) };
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

const draftSaves = (app) => app.requests.filter((r) => r.url === '/api/v1/mail/drafts');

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

test('saving an edited draft replaces it, then a second save replaces the new one', async () => {
  const app = makeInstance();
  app.messageDetail = { uuid: 'draft-1' };
  await app.editDraft(DRAFT_ROW);
  app.compose.body = 'Got them, thanks.\n-- \nMe\n';

  await app._saveDraft();

  const [first] = draftSaves(app);
  assert.equal(first.options.body.account, 'acct-1');
  assert.equal(first.options.body.replaces, 'draft-1');
  assert.equal(first.options.body.in_reply_to, 'msg-1');
  assert.deepEqual(Array.from(first.options.body.bcc), ['dave@example.com']);
  assert.deepEqual(Array.from(first.options.body.attachments), ['att-1']);
  assert.equal(app.compose.replaces, 'draft-2');
  assert.equal(app.closed, 1, 'the reader no longer shows the deleted draft');

  await app._saveDraft();
  assert.equal(draftSaves(app).length, 1, 'unchanged since the save, nothing to write');

  app.compose.subject = 'Re: Numbers (final)';
  await app._saveDraft();
  const second = draftSaves(app)[1];
  assert.equal(second.options.body.replaces, 'draft-2');
  assert.deepEqual(Array.from(second.options.body.attachments), ['att-1-v2'],
    'the attachments are read from the draft that replaced the first one');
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

  assert.deepEqual(Array.from(app.compose.mail_attachments, (a) => a.uuid), ['att-2-v2']);
});

test('sending a resumed draft carries its attachments and deletes it', async () => {
  const app = makeInstance();
  app.messageDetail = { uuid: 'draft-1' };
  await app.editDraft(DRAFT_ROW);

  await app.sendEmail();

  const send = app.requests.find((r) => r.url === '/api/v1/mail/messages/send');
  assert.deepEqual(send.options.body.getAll('account'), ['acct-1']);
  assert.deepEqual(send.options.body.getAll('attachments'), ['att-1']);
  assert.deepEqual(send.options.body.getAll('bcc'), ['dave@example.com']);
  assert.deepEqual(send.options.body.getAll('in_reply_to'), ['msg-1']);
  assert.ok(app.requests.some((r) => r.url === '/api/v1/mail/drafts/draft-1' && r.options.method === 'DELETE'));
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

test('a send started while a save is out deletes the draft that save stored', async () => {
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
  assert.deepEqual(send.options.body.getAll('attachments'), ['att-1-v2']);
  const deleted = app.requests.filter((r) => r.options?.method === 'DELETE').map((r) => r.url);
  assert.deepEqual(deleted, ['/api/v1/mail/drafts/draft-2']);
  assert.equal(localStorageStub.getItem('mail_compose_draft'), null, 'nothing restores the sent draft');
});
