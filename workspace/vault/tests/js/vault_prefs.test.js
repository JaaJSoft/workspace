'use strict';

// The vault preferences stored on the account: applied at once, put back
// with an error when the server does not keep them.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

function boot(reply) {
  const calls = [];
  const timeouts = [];
  const ctx = loadScripts([
    'workspace/core/static/core/js/user_settings.js',
    'workspace/vault/ui/static/vault/ui/js/vault_prefs.js',
  ], {
    getCSRFToken: () => 'token',
    fetch: (url, options) => {
      calls.push({ url, options });
      return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
    },
    vaultSession: { setIdleTimeout: (minutes) => timeouts.push(minutes) },
  });
  const prefs = ctx.vaultPrefsMixin();
  prefs.sortField = 'default';
  return { prefs, calls, timeouts };
}

test('a preference is put under its key and applied', async () => {
  const { prefs, calls, timeouts } = boot({ ok: true, status: 200 });
  await prefs.updatePref('lock_after_minutes', 15);

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/v1/settings/vault/lock_after_minutes');
  assert.equal(calls[0].options.method, 'PUT');
  assert.deepEqual(JSON.parse(calls[0].options.body), { value: 15 });
  assert.equal(prefs.prefs.lockAfterMinutes, 15);
  assert.deepEqual(timeouts, [15]);
  assert.equal(prefs.error, undefined);
});

test('a refused preference is put back and reported', async () => {
  const { prefs, timeouts } = boot({ ok: false, status: 400 });
  await prefs.updatePref('default_sort', 'name');

  assert.equal(prefs.prefs.defaultSort, 'default');
  assert.equal(prefs.sortField, 'default');
  assert.equal(timeouts.at(-1), 5);
  assert.match(prefs.error, /could not be saved/);
});

test('a preference lost to the network is put back and reported', async () => {
  const { prefs } = boot(new TypeError('offline'));
  await prefs.updatePref('lock_after_minutes', 30);

  assert.equal(prefs.prefs.lockAfterMinutes, 5);
  assert.match(prefs.error, /could not be saved/);
});

const DAY_MS = 24 * 60 * 60 * 1000;

// The preferences on a page holding one vault of the user's and one shared
// with them, `count` entries of which are already past the chosen delay.
function retention({
  reply = { ok: true, status: 200 }, count = 0, confirms = true, isUnlocked = () => true,
} = {}) {
  const calls = [];
  const counted = [];
  const asked = [];
  const ctx = loadScripts([
    'workspace/core/static/core/js/user_settings.js',
    'workspace/vault/ui/static/vault/ui/js/vault_prefs.js',
  ], {
    getCSRFToken: () => 'token',
    fetch: (url, options) => {
      calls.push(JSON.parse(options.body).value);
      return Promise.resolve(reply);
    },
    vaultSession: { isUnlocked },
    userTzDayKey: (date) => date.toISOString().slice(0, 10),
    vaultApi: {
      countTrashedBefore: (day, uuids) => {
        counted.push([day, Array.from(uuids)]);
        return count instanceof Error ? Promise.reject(count) : Promise.resolve(count);
      },
    },
  });
  const prefs = ctx.vaultPrefsMixin();
  prefs.vaults = [{ uuid: 'mine' }, { uuid: 'shared' }];
  prefs.openVault = prefs.vaults[0];
  prefs.isMember = (vault) => vault.uuid === 'shared';
  prefs.confirm = (message) => { asked.push(message); return Promise.resolve(confirms); };
  return { prefs, calls, counted, asked };
}

test('a retention that condemns nothing is saved without a question', async () => {
  const { prefs, calls, counted, asked } = retention();
  await prefs.updateTrashRetention(30);

  const day = new Date(Date.now() - 30 * DAY_MS).toISOString().slice(0, 10);
  assert.deepEqual(counted, [[day, ['mine']]]);
  assert.equal(asked.length, 0);
  assert.deepEqual(calls, [30]);
  assert.equal(prefs.prefs.trashRetentionDays, 30);
  assert.equal(prefs.savingTrashRetention, false);
});

test('a retention entries already exceed asks first', async () => {
  const { prefs, calls, asked } = retention({ count: 3 });
  await prefs.updateTrashRetention(7);

  assert.equal(asked.length, 1);
  assert.match(asked[0], /^3 entries/);
  assert.deepEqual(calls, [7]);
});

test('a retention turned down is put back and never sent', async () => {
  const { prefs, calls } = retention({ count: 1, confirms: false });
  await prefs.updateTrashRetention(7);

  assert.deepEqual(calls, []);
  assert.equal(prefs.prefs.trashRetentionDays, null);
  assert.equal(prefs.error, undefined);
  assert.equal(prefs.savingTrashRetention, false);
});

test('a lock while the victims are counted drops the choice without asking', async () => {
  let unlocked = true;
  let answerCount;
  const { prefs, calls, counted, asked } = retention({
    count: new Promise((resolve) => { answerCount = resolve; }),
    isUnlocked: () => unlocked,
  });
  const updating = prefs.updateTrashRetention(7);
  assert.equal(counted.length, 1);
  unlocked = false;
  answerCount(3);
  await updating;

  assert.equal(asked.length, 0);
  assert.deepEqual(calls, []);
  assert.equal(prefs.prefs.trashRetentionDays, null);
});

test('a retention whose victims cannot be counted is not turned on', async () => {
  const { prefs, calls } = retention({ count: new Error('offline') });
  await prefs.updateTrashRetention(7);

  assert.deepEqual(calls, []);
  assert.equal(prefs.prefs.trashRetentionDays, null);
  assert.match(prefs.error, /could not be saved/);
});

test('a retention the server refuses is put back and reported', async () => {
  const { prefs } = retention({ reply: { ok: false, status: 400 } });
  prefs.prefs.trashRetentionDays = 90;
  await prefs.updateTrashRetention(7);

  assert.equal(prefs.prefs.trashRetentionDays, 90);
  assert.match(prefs.error, /could not be saved/);
});

test('never is saved as no value at all, without counting', async () => {
  const { prefs, calls, counted } = retention({ count: 3 });
  prefs.prefs.trashRetentionDays = 7;
  await prefs.updateTrashRetention(null);

  assert.deepEqual(counted, []);
  assert.deepEqual(calls, [null]);
  assert.equal(prefs.prefs.trashRetentionDays, null);
});

test('a trashed entry says how long it has left', () => {
  const { prefs } = retention();
  const trashed = (days) => ({
    trashed: true, deletedAt: new Date(Date.now() - days * DAY_MS).toISOString(),
  });
  assert.equal(prefs.trashCountdown(trashed(1)), '');

  prefs.prefs.trashRetentionDays = 7;
  assert.equal(prefs.trashCountdown(trashed(0.5)), '7 days left');
  assert.equal(prefs.trashCountdown(trashed(5.5)), '2 days left');
  assert.equal(prefs.trashCountdown(trashed(6.5)), 'Last day');
  // Past its time and waiting for the night.
  assert.equal(prefs.trashCountdown(trashed(20)), 'Last day');
  assert.equal(prefs.trashCountdown({ trashed: false, deletedAt: null }), '');
});

test('the retention of a member says nothing of a vault shared with them', () => {
  const { prefs } = retention();
  prefs.prefs.trashRetentionDays = 7;
  prefs.openVault = prefs.vaults[1];
  assert.equal(
    prefs.trashExpiry({ trashed: true, deletedAt: new Date().toISOString() }), null
  );
});
