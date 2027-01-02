// What a date cell shows.
const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

function load({ locale = 'en-US', timeZone = 'UTC' } = {}) {
  return loadScript('workspace/vault/ui/static/vault/ui/js/vault_format.js', {
    getUserLocale: () => locale,
    getUserTimeZone: () => timeZone,
  });
}

test('a timestamp becomes a short date', () => {
  assert.equal(load().vaultFormat.shortDate('2026-08-28T10:00:00Z'), 'Aug 28, 2026');
});

test('an unreadable value shows a dash rather than "Invalid Date"', () => {
  for (const bad of ['', null, undefined, 'not a date']) {
    assert.equal(load().vaultFormat.shortDate(bad), '-');
  }
});

test('a date follows the interface language, not the browser default', () => {
  assert.match(load({ locale: 'ja' }).vaultFormat.shortDate('2026-08-28T10:00:00Z'), /年/);
});

test('a date is the day it was in the configured timezone, not in the browser one', () => {
  // 05:00 on August 5 in Tokyo, 16:00 on August 4 in New York.
  const modified = '2026-08-04T20:00:00Z';
  assert.equal(load({ timeZone: 'Asia/Tokyo' }).vaultFormat.shortDate(modified), 'Aug 5, 2026');
  assert.equal(load({ timeZone: 'America/New_York' }).vaultFormat.shortDate(modified), 'Aug 4, 2026');
});
