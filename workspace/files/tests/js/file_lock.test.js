'use strict';

// The editing lock an open editor holds: taken and renewed with a PUT, handed
// back with a DELETE, and a 423 naming who holds it instead.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS, reply } = require('./api');

const LOCK_URL = '/api/v1/files/f1/lock';
const HELD = { detail: 'Locked.', locked_by: { id: 3, username: 'ann' } };

function makeLock(answers) {
  const requests = [];
  const intervals = [];
  const alerts = [];
  const listeners = {};
  const ctx = loadScripts([...API_ERROR_SCRIPTS, 'workspace/files/ui/static/files/ui/js/file_lock.js'], {
    fetch: async (url, options) => {
      requests.push(`${options.method} ${url}`);
      return answers.shift();
    },
    setInterval: (fn) => { intervals.push(fn); return intervals.length; },
    clearInterval: () => {},
    addEventListener: (type, fn) => { listeners[type] = fn; },
    removeEventListener: (type) => { delete listeners[type]; },
    AppAlert: { error: (message) => alerts.push(message) },
    console: { error() {} },
  });
  const lock = ctx.fileLock('f1', () => 'token');
  return { lock, requests, intervals, alerts, listeners };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

test('an editor takes the lock with a PUT and keeps it with the same request', async () => {
  const { lock, requests, intervals } = makeLock([reply(200, {}), reply(200, {})]);
  const editor = { lockOwner: 'someone' };
  let acquired = 0;

  lock.acquire(editor, { onAcquired: () => { acquired += 1; } });
  await settle();

  assert.deepEqual(requests, [`PUT ${LOCK_URL}`]);
  assert.equal(acquired, 1);
  assert.equal(editor.lockOwner, null);

  intervals[0]();
  await settle();
  assert.deepEqual(requests, [`PUT ${LOCK_URL}`, `PUT ${LOCK_URL}`]);
});

test('a lock someone else holds answers 423 and names them', async () => {
  const { lock, intervals } = makeLock([reply(423, HELD)]);
  const editor = { lockOwner: null };
  let locked = 0;
  let acquired = 0;

  lock.acquire(editor, { onLocked: () => { locked += 1; }, onAcquired: () => { acquired += 1; } });
  await settle();

  assert.equal(editor.lockOwner, 'ann');
  assert.deepEqual([locked, acquired], [1, 0]);
  assert.equal(intervals.length, 0, 'nothing to renew');
});

test('a lock taken over while the editor is open is noticed at the next renewal', async () => {
  const { lock, intervals } = makeLock([reply(200, {}), reply(423, HELD)]);
  const editor = { lockOwner: null };
  let locked = 0;

  lock.acquire(editor, { onLocked: () => { locked += 1; } });
  await settle();
  intervals[0]();
  await settle();

  assert.equal(editor.lockOwner, 'ann');
  assert.equal(locked, 1);
});

test('a holder the answer does not name still reads as someone', async () => {
  const { lock } = makeLock([reply(423, { detail: 'Locked.', locked_by: null })]);
  const editor = { lockOwner: null };

  lock.acquire(editor, {});
  await settle();

  assert.equal(editor.lockOwner, 'Another user');
});

test('forcing the lock hands it back, then takes it', async () => {
  const { lock, requests } = makeLock([reply(204, null), reply(200, {})]);
  const editor = { lockOwner: 'ann' };
  let acquired = 0;

  lock.forceUnlock(editor, { onAcquired: () => { acquired += 1; } });
  await settle();

  assert.deepEqual(requests, [`DELETE ${LOCK_URL}`, `PUT ${LOCK_URL}`]);
  assert.equal(editor.lockOwner, null);
  assert.equal(acquired, 1);
});

test('a forced lock the holder keeps says so', async () => {
  const { lock, alerts } = makeLock([reply(423, HELD), reply(423, HELD)]);
  const editor = { lockOwner: 'ann' };
  let failed = 0;

  lock.forceUnlock(editor, { onFailed: () => { failed += 1; } });
  await settle();

  assert.equal(failed, 1);
  assert.deepEqual(alerts, ['Locked.']);
  assert.equal(editor.lockOwner, 'ann');
});

test('a forced lock refused without a reason says so in the words of the editor', async () => {
  const { lock, alerts } = makeLock([reply(204, null), reply(500, null)]);

  lock.forceUnlock({ lockOwner: 'ann' }, {});
  await settle();

  assert.deepEqual(alerts, ['Failed to acquire lock']);
});

test('closing the editor hands back a lock it holds, and nothing otherwise', async () => {
  const held = makeLock([reply(200, {}), reply(204, null)]);
  held.lock.acquire({ lockOwner: null }, {});
  await settle();
  held.lock.dispose();
  assert.deepEqual(held.requests, [`PUT ${LOCK_URL}`, `DELETE ${LOCK_URL}`]);

  const refused = makeLock([reply(423, HELD)]);
  refused.lock.acquire({ lockOwner: null }, {});
  await settle();
  refused.lock.dispose();
  assert.deepEqual(refused.requests, [`PUT ${LOCK_URL}`]);
});

test('a lock granted after the editor closed is handed back, and keeps nothing alive', async () => {
  let grant;
  const late = new Promise((resolve) => { grant = resolve; });
  const { lock, requests, intervals, listeners } = makeLock([late, reply(204, null)]);
  const editor = { lockOwner: 'someone' };
  let acquired = 0;

  lock.acquire(editor, { onAcquired: () => { acquired += 1; } });
  lock.dispose();
  grant(reply(200, {}));
  await settle();

  assert.deepEqual(requests, [`PUT ${LOCK_URL}`, `DELETE ${LOCK_URL}`]);
  assert.equal(intervals.length, 0, 'no heartbeat holds the closed editor');
  assert.equal(listeners.beforeunload, undefined);
  assert.equal(acquired, 0);
  assert.equal(editor.lockOwner, 'someone');
});

test('a forced lock granted after the editor closed is handed back', async () => {
  let grant;
  const late = new Promise((resolve) => { grant = resolve; });
  const { lock, requests, intervals } = makeLock([reply(204, null), late, reply(204, null)]);
  let acquired = 0;

  lock.forceUnlock({ lockOwner: 'ann' }, { onAcquired: () => { acquired += 1; } });
  await settle();
  lock.dispose();
  grant(reply(200, {}));
  await settle();

  assert.deepEqual(requests, [`DELETE ${LOCK_URL}`, `PUT ${LOCK_URL}`, `DELETE ${LOCK_URL}`]);
  assert.equal(intervals.length, 0);
  assert.equal(acquired, 0);
});
