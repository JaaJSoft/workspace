'use strict';

// Starting an AI summary or an AI-written email. A refusal shows what the
// server said, about the request as a whole ({detail}) or about one of its
// fields ({message: [...]}, {account: [...]}), never a generic sentence when
// the server gave a reason.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

const MESSAGE_GONE = 'This item does not exist or is out of your reach.';

const json = (body, status) => ({ ok: status < 300, status, json: async () => body });

function makeApp(answer) {
  const calls = { requests: [], errors: [] };
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/api_errors.js',
      'workspace/common/static/ui/js/latest_only.js',
      'workspace/mail/ui/static/mail/ui/js/mail_accounts.js',
      'workspace/mail/ui/static/mail/ui/js/mail_ai.js',
    ],
    {
      getCSRFToken: () => 'csrf',
      AppDialog: { error: async ({ message }) => { calls.errors.push(message); } },
      fetch: async (url, opts = {}) => {
        calls.requests.push({ url, body: JSON.parse(opts.body) });
        return answer();
      },
    },
  );
  const app = ctx.mailAiMixin();
  Object.assign(app, {
    aiSummarizing: false,
    aiSummary: null,
    aiComposing: false,
    aiComposePrompt: 'Say yes',
    compose: { is_reply: false, in_reply_to: null, body: '', account: 'acc-1' },
  });
  return { app, calls };
}

test('a summary refused on its message shows why', async () => {
  const { app, calls } = makeApp(() => json({ message: [MESSAGE_GONE] }, 400));

  await app.summarizeMessage({ uuid: 'm1' });

  assert.deepEqual(calls.requests, [{ url: '/api/v1/ai/tasks', body: { type: 'summarize', message: 'm1' } }]);
  assert.deepEqual(calls.errors, [MESSAGE_GONE]);
  assert.equal(app.aiSummarizing, false);
});

test('a summary refused as a whole shows the detail', async () => {
  const { app, calls } = makeApp(() => json({ detail: 'No AI provider is configured.' }, 503));

  await app.summarizeMessage({ uuid: 'm1' });

  assert.deepEqual(calls.errors, ['No AI provider is configured.']);
});

test('an AI reply refused on the message it answers shows why', async () => {
  const { app, calls } = makeApp(() => json({ message: [MESSAGE_GONE] }, 400));
  app.compose = { ...app.compose, is_reply: true, in_reply_to: 'm1' };

  await app.aiCompose();

  assert.deepEqual(calls.requests[0].body, { type: 'reply', message: 'm1', instructions: 'Say yes' });
  assert.deepEqual(calls.errors, [MESSAGE_GONE]);
  assert.equal(app.aiComposing, false);
});

test('an AI-written email refused on its account shows why', async () => {
  const refusal = 'This item does not exist or is out of your reach.';
  const { app, calls } = makeApp(() => json({ account: [refusal] }, 400));

  await app.aiCompose();

  assert.equal(calls.requests[0].body.type, 'compose');
  assert.deepEqual(calls.errors, [refusal]);
});

test('a refusal that says nothing falls back to a sentence of the page', async () => {
  const { app, calls } = makeApp(() => ({
    ok: false,
    status: 502,
    json: async () => { throw new SyntaxError('Unexpected token <'); },
  }));

  await app.summarizeMessage({ uuid: 'm1' });
  await app.aiCompose();

  assert.deepEqual(calls.errors, ['Failed to start summarization', 'Failed to start AI composition']);
});
