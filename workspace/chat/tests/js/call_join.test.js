'use strict';

// Joining a call the server refuses hands the microphone back and says why,
// instead of leaving the button spinning on an answer it cannot read.

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const SCRIPTS = [
  'workspace/common/static/ui/js/uuid.js',
  'workspace/common/static/ui/js/api_errors.js',
  'workspace/chat/ui/static/chat/ui/js/call.js',
];

function joining(answer) {
  const alerts = [];
  const stopped = [];
  const stream = { getTracks: () => [{ stop: () => stopped.push('mic') }] };
  const ctx = loadScripts(SCRIPTS, {
    getCSRFToken: () => 'token',
    fetch: answer,
    navigator: { mediaDevices: { getUserMedia: async () => stream } },
    console: { error: () => {}, warn: () => {} },
  });
  ctx.AppAlert = {
    error: (message) => alerts.push(['error', message]),
    warning: (message) => alerts.push(['warning', message]),
  };
  const app = Object.assign(ctx.chatCallMixin(), {
    activeConversation: { uuid: 'c1' },
    currentUserId: 1,
  });
  return { app, alerts, stopped };
}

test('a join the server refuses says why and lets the microphone go', async () => {
  const { app, alerts, stopped } = joining(async () => ({
    ok: false,
    status: 403,
    json: async () => ({ detail: 'You are not a member of this conversation.' }),
  }));

  await app.startOrJoinCall();

  assert.equal(app.joiningCall, false);
  assert.equal(app.inCall, false);
  assert.deepStrictEqual(stopped, ['mic']);
  assert.deepStrictEqual(alerts, [['error', 'You are not a member of this conversation.']]);
});

test('a join that never reached the server says it failed', async () => {
  const { app, alerts, stopped } = joining(async () => {
    throw new TypeError('Failed to fetch');
  });

  await app.startOrJoinCall();

  assert.equal(app.joiningCall, false);
  assert.deepStrictEqual(stopped, ['mic']);
  assert.deepStrictEqual(alerts, [['error', 'Could not join the call.']]);
});

test('a full call is still a warning of its own', async () => {
  const { app, alerts } = joining(async () => ({ ok: false, status: 409, json: async () => ({}) }));

  await app.startOrJoinCall();

  assert.deepStrictEqual(alerts, [['warning', 'This call is full.']]);
});
