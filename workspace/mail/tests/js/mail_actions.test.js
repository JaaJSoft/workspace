'use strict';

// Message actions run side by side: the busy state lasts until the last one
// finishes, and an AI summary requested for one message never lands on the
// message opened after it.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

const MSG_A = '55555555-5555-4555-8555-555555555555';
const MSG_B = '66666666-6666-4666-8666-666666666666';
const TASK = '77777777-7777-4777-8777-777777777777';

// A request the test answers when it chooses to.
function pending(log, url, opts = {}) {
  return new Promise((resolve) => {
    log.push({
      url,
      method: opts.method || 'GET',
      answer: (body = {}, ok = true) => resolve({ ok, json: async () => body }),
    });
  });
}

function makeApp() {
  const fetches = [];
  const actions = [];
  const intervals = [];
  const errors = [];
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
      document: { getElementById: () => null, addEventListener() {} },
      addEventListener() {},
      sidebarPreference: sidebarPreferenceStub(),
      _mailPrefsCache: {},
      getCSRFToken: () => 'token',
      AppDialog: { confirm: async () => true, error({ message: text }) { errors.push(text); } },
      fetch: (url, opts) => pending(fetches, url, opts),
      setInterval: (fn) => { intervals.push(fn); return intervals.length; },
      clearInterval: () => {},
    },
  );
  const app = ctx.mailApp();
  Object.assign(app, {
    async loadMessages() {},
    async loadFolders() {},
    async fetchLabels() {},
    _fetch(url, opts) {
      // Opening a message reads it and its body; everything else is an action.
      if ((opts?.method || 'GET') === 'GET') {
        const answer = url.endsWith('/body') ? { ...BODY } : message(url.split('/').pop());
        return Promise.resolve({ ok: true, json: async () => answer });
      }
      return pending(actions, url, opts);
    },
  });
  return { app, fetches, actions, errors };
}

const BODY = { text: 'Hello', html: '', has_remote_images: false, embedded_attachments: [] };
const message = (uuid) => ({ uuid, is_read: false, is_starred: false, labels: [] });
const settle = () => new Promise((resolve) => setImmediate(resolve));

test('the busy state lasts until the last of two actions finishes', async () => {
  const { app, actions } = makeApp();
  const msg = message(MSG_A);
  app.messages = [msg];
  const starring = app.toggleStar(msg);
  const reading = app.toggleRead(msg, true);
  assert.equal(app.actionInProgress, true);
  actions[0].answer();
  await starring;
  assert.equal(app.actionInProgress, true);
  actions[1].answer();
  await reading;
  assert.equal(app.actionInProgress, false);
});

test('a failed action still releases its share of the busy state', async () => {
  const { app, actions } = makeApp();
  const msg = message(MSG_A);
  app.messages = [msg];
  const deleting = app.deleteMessage(msg);
  await settle();
  const starring = app.toggleStar(msg);
  actions[0].answer({}, false);
  await settle();
  assert.equal(app.actionInProgress, true);
  actions[1].answer({}, false);
  await Promise.all([deleting, starring]);
  assert.equal(app.actionInProgress, false);
});

test('a summary still polling is not written onto the next message opened', async () => {
  const { app, fetches } = makeApp();
  await app.selectMessage(message(MSG_A));
  const summarizing = app.summarizeMessage(app.messageDetail);
  fetches[0].answer({ uuid: TASK });
  await summarizing;
  assert.equal(fetches[1].url, `/api/v1/ai/tasks/${TASK}`);

  await app.selectMessage(message(MSG_B));
  fetches[1].answer({ status: 'completed', result_html: '<p>About A</p>' });
  await settle();

  assert.equal(app.messageDetail.uuid, MSG_B);
  assert.equal(app.aiSummary, null);
  assert.equal(app.aiSummarizing, false);
});

test('a summary started for a message left before it was queued never polls', async () => {
  const { app, fetches } = makeApp();
  await app.selectMessage(message(MSG_A));
  const summarizing = app.summarizeMessage(app.messageDetail);
  await app.selectMessage(message(MSG_B));
  fetches[0].answer({ uuid: TASK });
  await summarizing;
  await settle();

  assert.equal(fetches.length, 1);
  assert.equal(app.aiSummary, null);
  assert.equal(app.aiSummarizing, false);
});

test('the summary of the message on screen still lands', async () => {
  const { app, fetches } = makeApp();
  await app.selectMessage(message(MSG_A));
  const summarizing = app.summarizeMessage(app.messageDetail);
  fetches[0].answer({ uuid: TASK });
  await summarizing;
  fetches[1].answer({ status: 'completed', result_html: '<p>About A</p>' });
  await settle();

  assert.equal(app.aiSummary, '<p>About A</p>');
  assert.equal(app.aiSummarizing, false);
});

test('a summary that renders to nothing never shows the raw answer of the model', async () => {
  const { app, fetches, errors } = makeApp();
  await app.selectMessage(message(MSG_A));
  const summarizing = app.summarizeMessage(app.messageDetail);
  fetches[0].answer({ uuid: TASK });
  await summarizing;
  fetches[1].answer({ status: 'completed', result: '[x]: http://a "<b>injected</b>"', result_html: '' });
  await settle();

  assert.equal(app.aiSummary, null);
  assert.equal(app.aiSummarizing, false);
  assert.deepEqual(errors, ['AI task failed']);
});

// ----- Original message: headers -----

test('the headers of a message are shown as the server sends them', async () => {
  const { app } = makeApp();
  app._fetch = async () => ({ ok: true, status: 200, json: async () => ({ headers: 'From: alice@example.com' }) });

  await app.showHeaders({ uuid: MSG_A, subject: 'Hi' });

  assert.equal(app.headersDialog.text, 'From: alice@example.com');
  assert.equal(app.headersDialog.error, '');
  assert.equal(app.headersDialog.loading, false);
});

test('headers the server could not read say why', async () => {
  const { app } = makeApp();
  const detail = 'The mail server did not answer.';
  app._fetch = async () => ({ ok: false, status: 502, json: async () => ({ detail }) });

  await app.showHeaders({ uuid: MSG_A, subject: 'Hi' });

  assert.equal(app.headersDialog.error, detail);
  assert.equal(app.headersDialog.loading, false);
});
