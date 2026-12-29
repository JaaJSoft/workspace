'use strict';

// Whatever becomes of a save or a send, the text of a message is on the
// server or in the browser, and the user is told when it is not where they
// expect it: a composer closed while its save or its send is out, a save the
// server refuses, a local copy another message would otherwise overwrite.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

const DRAFTS = '/api/v1/mail/drafts';
const SEND = '/api/v1/mail/messages/send';

const SAVED = { status: 'completed' };
const REFUSED = { status: 'failed', failure: 'refused', error: 'The mail server refused the draft.' };
const UNREACHABLE = { status: 'failed', failure: 'unreachable', error: 'The mail server could not be reached.' };

class FormDataStub {
  append() {}
}

// A server whose requests wait for `answer(url, status, data)`, oldest first,
// unless `auto` answers them: true for success, or a (url) => status. Reading
// a draft answers `outcomes[uuid]`, on its way to the mailbox by default.
function setup({ auto = null, outcomes = {}, signature = '', restore = false, fullStorage = false } = {}) {
  const store = {};
  const alerts = [];
  const confirms = [];
  const requests = [];
  const waiting = [];
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  let started = 0;

  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_signature.js',
    'workspace/mail/ui/static/mail/ui/js/mail.js',
    'workspace/mail/ui/static/mail/ui/js/mail_compose.js',
  ], {
    crypto: globalThis.crypto,
    FormData: FormDataStub,
    localStorage: {
      setItem(key, value) {
        if (fullStorage) throw new Error('QuotaExceededError');
        store[key] = String(value);
      },
      getItem: (key) => (key in store ? store[key] : null),
      removeItem(key) { delete store[key]; },
    },
    AppDialog: { confirm: (options) => { confirms.push(options); return Promise.resolve(restore); } },
    AppAlert: { error: (message, options) => alerts.push({ message, title: options.title }) },
    document: { getElementById: () => dialog },
  });

  const response = (url, method, status, body) => {
    if (status === 0) return Promise.reject(new TypeError('Failed to fetch'));
    const saved = () => (method === 'PUT' ? url.split('/').pop() : `md-${started += 1}`);
    const answered = status === 202 ? { uuid: saved(), copy: null } : body;
    return Promise.resolve({
      ok: status < 400,
      status,
      json: () => (status === 204 ? Promise.reject(new SyntaxError('empty')) : Promise.resolve(answered)),
    });
  };

  const app = {
    compose: ctx._defaultCompose(),
    accounts: [{ uuid: 'acct-1', email: 'me@example.com', signature }],
    showCcBcc: false,
    _autocomplete: {},
    messages: [],
    messageDetail: null,
    folders: {},
    _fetch(url, { method = 'GET', body } = {}) {
      requests.push({ url, method, body });
      if (method === 'GET' && url.startsWith(`${DRAFTS}/`)) {
        const draft = { status: 'pending', failure: null, error: null, ...outcomes[url.split('/').pop()] };
        return response(url, method, draft.httpStatus || 200, draft);
      }
      const success = url.startsWith(DRAFTS) && method !== 'DELETE' ? 202 : 204;
      if (auto || method === 'DELETE') {
        const status = typeof auto === 'function' ? auto(url) || success : success;
        return response(url, method, status, {});
      }
      return new Promise((resolve) => {
        waiting.push({ url, settle: (status, data) => resolve(response(url, method, status ?? success, data)) });
      });
    },
    appendAttachmentsTo() {},
    clearAttachments() {},
    ...ctx.mailComposeMixin(),
  };
  for (const key of Object.keys(app)) {
    if (typeof app[key] === 'function') app[key] = app[key].bind(app);
  }

  const settled = () => new Promise((resolve) => setImmediate(resolve));
  return {
    app, alerts, confirms, requests, store, dialog, settled, outcomes,
    async answer(url, status, data = {}) {
      await settled();
      const index = waiting.findIndex((request) => request.url.startsWith(url));
      assert.notEqual(index, -1, `no request waiting on ${url}`);
      waiting.splice(index, 1)[0].settle(status, data);
      await settled();
    },
    saves: () => requests.filter((r) => r.url.startsWith(DRAFTS) && ['POST', 'PUT'].includes(r.method)),
  };
}

async function write(app, subject, to = ['bob@example.com']) {
  await app.showCompose({ to, subject, body: `${subject} body` });
  return app.compose;
}

test('closing an untouched signed message saves nothing and offers nothing', async () => {
  const { app, confirms, saves, store } = setup({ auto: true, signature: 'Me' });

  await app.showCompose();
  assert.equal(app.compose.body, '\n-- \nMe\n');
  await app.closeCompose();
  await app.showCompose();

  assert.deepEqual(saves(), []);
  assert.deepEqual(store, {});
  assert.equal(confirms.length, 0);
});

test('a line written above the signature is saved', async () => {
  const { app, saves } = setup({ auto: true, signature: 'Me' });
  await app.showCompose();
  app.compose.body = `Hello${app.compose.body}`;

  await app.closeCompose();

  assert.equal(saves().length, 1);
});

test('closing while a save is out stores the final text', async () => {
  const { app, answer, saves } = setup();
  await write(app, 'Numbers');
  app._saveDraft();
  app.compose.body = 'The last words';

  const closing = app.closeCompose();
  await answer(DRAFTS);
  await answer(DRAFTS);
  await closing;

  assert.deepEqual(saves().map((r) => [r.method, r.body.body_text]), [
    ['POST', 'Numbers body'],
    ['PUT', 'The last words'],
  ]);
});

test('closing a message emptied since its save deletes the stored text', async () => {
  const { app, answer, saves, requests, store, alerts } = setup();
  await write(app, 'Numbers');
  app._saveDraft();
  Object.assign(app.compose, { to: [], subject: '', body: '' });

  const closing = app.closeCompose();
  await answer(DRAFTS);
  await closing;

  assert.equal(saves().length, 1);
  assert.deepEqual(requests.filter((r) => r.method === 'DELETE').map((r) => r.url), [`${DRAFTS}/md-1`]);
  assert.deepEqual(store, {});
  assert.deepEqual(alerts, []);
});

test('a stored draft emptied is deleted, one that opened blank is left alone', async () => {
  for (const [subject, deleted] of [['Numbers', 1], ['', 0]]) {
    const { app, requests } = setup({ auto: true });
    await app.showCompose({ replaces: 'msg-1', subject, _sigBlock: '' });
    app.compose.subject = '';

    await app.closeCompose();

    assert.equal(requests.filter((r) => r.method === 'DELETE').length, deleted);
    if (!deleted) assert.deepEqual(requests, []);
  }
});

test('typing while the composer closes sets no save for after it', async () => {
  const { app, answer } = setup();
  const written = await write(app, 'Numbers');

  const closing = app.closeCompose();
  app.compose.body = 'A last word';
  app._scheduleDraftSave();
  await answer(DRAFTS);
  await closing;

  assert.equal(written._saveTimer, null);
  assert.equal(app._getLocalStorageDraft().body, 'A last word', 'offered at the next message');
});

test('discarding during that close stores nothing more', async () => {
  const { app, answer, saves, requests, store } = setup();
  await write(app, 'Numbers');
  app._saveDraft();
  app.compose.body = 'The last words';

  const closing = app.closeCompose();
  const discarding = app.discardCompose();
  await answer(DRAFTS);
  await Promise.all([closing, discarding]);

  assert.equal(saves().length, 1);
  assert.deepEqual(requests.filter((r) => r.method === 'DELETE').map((r) => r.url), [`${DRAFTS}/md-1`]);
  assert.deepEqual(store, {});
});

for (const [name, status, body, problem] of [
  ['refuses', 409, { detail: 'The account has no Drafts folder.' }, 'The account has no Drafts folder.'],
  ['does not answer', 0, {}, 'Draft not saved'],
]) {
  test(`a draft the server ${name} is reported once on close and kept`, async () => {
    const { app, answer, alerts, dialog } = setup();
    await write(app, 'Numbers');

    const closing = app.closeCompose();
    app.closeCompose();
    await answer(DRAFTS, status, body);
    await closing;

    assert.equal(dialog.open, false);
    assert.equal(alerts.length, 1);
    assert.equal(alerts[0].title, problem);
    assert.match(alerts[0].message, /kept in this browser/);
    assert.equal(app._getLocalStorageDraft().subject, 'Numbers');
  });
}

test('a draft neither the server nor the browser takes stays on screen', async () => {
  const { app, dialog } = setup({ auto: () => 409, fullStorage: true });
  const written = await write(app, 'Numbers');

  await app.closeCompose();

  assert.equal(dialog.open, true);
  assert.equal(app.compose, written);
  assert.equal(written.error, 'Draft not saved');
});

test('a draft nothing takes is still reported once another message replaced it', async () => {
  const { app, answer, alerts } = setup({ fullStorage: true });
  await write(app, 'Numbers');
  const closing = app.closeCompose();
  const next = await write(app, 'Another');
  await answer(DRAFTS, 409, { detail: 'The account has no Drafts folder.' });
  await closing;

  assert.deepEqual(alerts.map((a) => a.message), ['The account has no Drafts folder.']);
  assert.equal(app.compose, next);
});

test('an unsaved draft outlives the messages sent, closed and discarded after it', async () => {
  let refuse = true;
  const { app, confirms } = setup({
    auto: (url) => (refuse && url === DRAFTS ? 409 : null), restore: true, outcomes: { 'md-1': SAVED },
  });
  await write(app, 'Lost?');
  await app.closeCompose();
  refuse = false;

  await write(app, 'Sent');
  await app.sendEmail();
  await write(app, 'Closed');
  await app.closeCompose();
  await write(app, 'Discarded');
  await app.discardCompose();
  await app.showCompose();

  assert.equal(confirms.length, 1);
  assert.equal(app.compose.subject, 'Lost?');

  await app.sendEmail();
  assert.equal(app._getLocalStorageDraft(), null, 'sent, there is nothing left to restore');
});

test('refusing to restore a draft drops that one', async () => {
  const { app, store } = setup({ auto: () => 409 });
  await write(app, 'Numbers');
  await app.closeCompose();

  await app.showCompose();

  assert.equal(app.compose.subject, '');
  assert.deepEqual(store, {});
});

test('a draft written from the account of somebody else is not offered', async () => {
  const { app } = setup({ auto: () => 409 });
  await write(app, 'Numbers');
  await app.closeCompose();

  app.accounts = [{ uuid: 'acct-2', email: 'other@example.com', signature: '' }];

  assert.equal(app._getLocalStorageDraft(), null);
});

test('a send that fails after its composer closed saves the message and says so', async () => {
  const { app, answer, alerts, dialog, saves } = setup();
  await write(app, 'Numbers');

  const sending = app.sendEmail();
  await app.closeCompose();
  assert.equal(dialog.open, false);
  assert.deepEqual(saves(), []);
  await answer(SEND, 502, { detail: 'Failed to send email' });
  await answer(DRAFTS);
  await sending;

  assert.deepEqual(saves().map((r) => r.body.subject), ['Numbers']);
  assert.deepEqual(alerts, [{ message: 'Your message is being saved to your drafts.', title: 'Failed to send email' }]);
});

test('with the network gone the message closed while sending stays in the browser', async () => {
  const { app, alerts, answer } = setup();
  await write(app, 'Numbers');

  const sending = app.sendEmail();
  await app.closeCompose();
  await answer(SEND, 0);
  await answer(DRAFTS, 0);
  await sending;

  assert.equal(alerts[0].title, 'Failed to send email');
  assert.match(alerts[0].message, /kept in this browser/);
  assert.equal(app._getLocalStorageDraft().subject, 'Numbers');
});

test('a message closed while sending is not offered before its outcome, nor once sent', async () => {
  const { app, answer, alerts, confirms, store } = setup();
  await write(app, 'Numbers');

  const sending = app.sendEmail();
  await app.closeCompose();
  assert.equal(JSON.parse(store.mail_compose_draft).length, 1, 'kept in case the page goes');
  await app.showCompose();
  assert.equal(confirms.length, 0);
  await answer(SEND);
  await sending;

  assert.deepEqual(store, {});
  assert.deepEqual(alerts, []);
});

test('a message discarded while sending is not brought back by a failed send', async () => {
  const { app, answer, alerts, saves, store } = setup();
  await write(app, 'Numbers');

  const sending = app.sendEmail();
  await app.discardCompose();
  await answer(SEND, 502);
  await sending;

  assert.deepEqual(saves(), []);
  assert.deepEqual(alerts, []);
  assert.deepEqual(store, {});
});

// ----- What became of a save the server accepted -----

async function closeSaved(options) {
  const page = setup({ auto: true, ...options });
  await write(page.app, 'Numbers');
  await page.app.closeCompose();
  return page;
}

for (const [name, outcome] of [
  ['a save that reached the Drafts folder', SAVED],
  ['one that left older copies next to it', { ...REFUSED, failure: 'incomplete' }],
  ['a draft sent or discarded from another page', { httpStatus: 404 }],
]) {
  test(`${name} drops the browser copy, and says nothing`, async () => {
    const { app, alerts, store } = await closeSaved({ outcomes: { 'md-1': outcome } });

    await app.settleDraft('md-1');

    assert.deepEqual(store, {});
    assert.deepEqual(alerts, []);
  });
}

test('a save the mail server refuses after the composer closed is reported once and kept', async () => {
  const { app, alerts, outcomes } = await closeSaved();
  outcomes['md-1'] = REFUSED;

  await app.settleDraft('md-1');
  await app.settleDraftCopies();

  assert.equal(alerts.length, 1);
  assert.equal(alerts[0].title, 'The mail server refused the draft.');
  assert.match(alerts[0].message, /kept in this browser/);
  assert.equal(app._getLocalStorageDraft().subject, 'Numbers');
});

test('a server out of reach is said to be tried again, and the copy goes once it answered', async () => {
  const { app, alerts, outcomes, store } = await closeSaved();
  outcomes['md-1'] = UNREACHABLE;
  await app.settleDraft('md-1');
  assert.match(alerts[0].message, /once the server answers/);

  outcomes['md-1'] = SAVED;
  await app.settleDraft('md-1');

  assert.equal(alerts.length, 1);
  assert.deepEqual(store, {});
});

test('a refusal shows in the composer still open, and closing it saves again', async () => {
  const { app, alerts, outcomes, saves } = setup({ auto: true });
  const written = await write(app, 'Numbers');
  await app._saveDraft();
  outcomes['md-1'] = REFUSED;

  await app.settleDraft('md-1');
  assert.equal(written.save_error, 'The mail server refused the draft.');
  assert.deepEqual(alerts, []);

  await app.closeCompose();
  assert.equal(saves().length, 2);
  await app.settleDraft('md-1');
  assert.equal(alerts.length, 1);
});

test('the open composer takes back its error once a new attempt landed', async () => {
  const { app, outcomes, saves } = setup({ auto: true });
  const written = await write(app, 'Numbers');
  await app._saveDraft();
  outcomes['md-1'] = UNREACHABLE;
  await app.settleDraft('md-1');
  assert.equal(written.save_error, UNREACHABLE.error);
  outcomes['md-1'] = SAVED;

  await app.settleDraft('md-1');

  assert.equal(written.save_error, '');
  await app.closeCompose();
  assert.equal(saves().length, 1, 'nothing changed since the save that landed');
});

test('the news of a save that comes before its answer waits for it', async () => {
  const { app, answer, alerts, settled } = setup({ outcomes: { 'md-1': REFUSED } });
  await write(app, 'Numbers');

  const closing = app.closeCompose();
  await app.settleDraft('md-1');
  assert.deepEqual(alerts, []);
  await answer(DRAFTS);
  await closing;
  await settled();

  assert.deepEqual(alerts.map((a) => a.title), ['The mail server refused the draft.']);
  assert.equal(app._getLocalStorageDraft().subject, 'Numbers');
});

test('the outcome of an older save leaves the newer one alone', async () => {
  const { app, outcomes, store } = setup({ auto: true });
  await write(app, 'Numbers');
  await app._saveDraft();
  outcomes['md-1'] = SAVED;

  const settling = app.settleDraft('md-1');
  app.compose.body = 'Newer';
  await app._saveDraft();
  await settling;

  assert.equal(JSON.parse(store.mail_compose_draft)[0].body, 'Newer');
});

test('several saves on their way are all kept until their outcome', async () => {
  const { app, outcomes, store } = setup({ auto: true });
  for (const subject of ['One', 'Two']) {
    await write(app, subject);
    await app.closeCompose();
  }
  assert.equal(JSON.parse(store.mail_compose_draft).length, 2);
  outcomes['md-2'] = SAVED;
  outcomes['md-1'] = REFUSED;

  await app.settleDraftCopies();

  assert.deepEqual(JSON.parse(store.mail_compose_draft).map((c) => c.subject), ['One']);
});

test('a new message offers only what did not reach the Drafts folder', async () => {
  for (const [outcome, offered] of [[SAVED, 0], [REFUSED, 1]]) {
    const { app, alerts, confirms } = await closeSaved({ outcomes: { 'md-1': outcome } });

    await app.showCompose();

    assert.equal(confirms.length, offered);
    assert.deepEqual(alerts, [], 'offering it back says enough');
  }
});

test('the copy of another user of the browser is neither asked about nor dropped', async () => {
  const { app, requests, store } = await closeSaved();
  app.accounts = [{ uuid: 'acct-2', email: 'other@example.com', signature: '' }];

  await app.settleDraftCopies();
  await app.settleDraft('md-1');

  assert.deepEqual(requests.filter((r) => r.method === 'GET'), []);
  assert.equal(JSON.parse(store.mail_compose_draft).length, 1);
});
