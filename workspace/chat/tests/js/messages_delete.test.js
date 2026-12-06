'use strict';

// Deleting asks first, and names the author when the message is someone
// else's: a group admin moderating must see whose message goes.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const JS = 'workspace/chat/ui/static/chat/ui/js/';

function deleting(bubble) {
  const asked = [];
  const requests = [];
  const ctx = loadScript(`${JS}messages.js`, {
    getCSRFToken: () => 'token',
    fetch: async (url, options = {}) => {
      requests.push([options.method, url]);
      return { ok: true, json: async () => ({}) };
    },
    console: { error: () => {} },
    document: { querySelectorAll: () => (bubble ? [bubble] : []) },
    AppDialog: {
      confirm: async (options) => {
        asked.push(options.message);
        return false;
      },
    },
  });
  return { app: ctx.chatMessagesMixin(), asked, requests };
}

test('one\'s own message is deleted without naming anybody', async () => {
  const { app, asked, requests } = deleting({ dataset: { own: '', authorName: 'Me' } });

  await app.deleteMessage('m1');

  assert.deepStrictEqual(asked, ['Are you sure you want to delete this message?']);
  assert.deepStrictEqual(requests, []);
});

test('someone else\'s message names its author', async () => {
  const { app, asked } = deleting({ dataset: { authorName: 'Alice Martin' } });

  await app.deleteMessage('m1');

  assert.deepStrictEqual(asked, [
    'Delete this message from Alice Martin? It will be removed for everyone in the conversation.',
  ]);
});
