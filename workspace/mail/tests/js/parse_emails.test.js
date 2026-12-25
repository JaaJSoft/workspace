'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript } = require('../../../common/tests/js/loader');

const ctx = loadScript('workspace/mail/ui/static/mail/ui/js/mail.js');

// _parseEmails runs in the vm realm, so the arrays it returns carry that
// realm's Array.prototype and fail deepStrictEqual's prototype check.
// Re-wrap into a local array before asserting.
const parseEmails = (input) => Array.from(ctx._parseEmails(input));

test('splits on commas', () => {
  assert.deepEqual(parseEmails('a@b.com, c@d.com'), ['a@b.com', 'c@d.com']);
});

test('splits on semicolons', () => {
  assert.deepEqual(parseEmails('a@b.com; c@d.com'), ['a@b.com', 'c@d.com']);
});

test('splits on mixed separators without surrounding spaces', () => {
  assert.deepEqual(parseEmails('a@b.com,c@d.com;e@f.com'), ['a@b.com', 'c@d.com', 'e@f.com']);
});

test('trims whitespace around entries', () => {
  assert.deepEqual(parseEmails('  a@b.com  '), ['a@b.com']);
});

test('drops empty entries from consecutive or trailing separators', () => {
  assert.deepEqual(parseEmails('a@b.com,,c@d.com,'), ['a@b.com', 'c@d.com']);
});

test('returns a single entry when there is no separator', () => {
  assert.deepEqual(parseEmails('a@b.com'), ['a@b.com']);
});

test('splits on lines', () => {
  assert.deepEqual(parseEmails('a@b.com\r\nc@d.com\n\ne@f.com\n'), ['a@b.com', 'c@d.com', 'e@f.com']);
  assert.deepEqual(parseEmails('a@b.com,\r\n c@d.com'), ['a@b.com', 'c@d.com']);
});

test('keeps the address of a named recipient, whatever its name holds', () => {
  assert.deepEqual(parseEmails('"Doe, John" <john@x.com>, jane@x.com'), ['john@x.com', 'jane@x.com']);
  assert.deepEqual(
    parseEmails('John Doe <john@x.com>; "A; B <c>" <ab@x.com>; <c@x.com>'),
    ['john@x.com', 'ab@x.com', 'c@x.com']
  );
});

test('an escaped quote does not end the quoted name', () => {
  assert.deepEqual(parseEmails('"A \\" B" <a@x.com>, <b@x.com>'), ['a@x.com', 'b@x.com']);
  assert.deepEqual(parseEmails('"A \\", B" <a@x.com>, <b@x.com>'), ['a@x.com', 'b@x.com']);
  // The backslash is the one escaped here, and the quote closes the name.
  assert.deepEqual(parseEmails('"A \\\\" <a@x.com>, <b@x.com>'), ['a@x.com', 'b@x.com']);
});

test('a quote left open does not swallow the lines after it', () => {
  assert.deepEqual(parseEmails('"John <john@x.com>\njane@x.com, bob@x.com'), ['john@x.com', 'jane@x.com', 'bob@x.com']);
});

test('passes arrays through, dropping falsy entries', () => {
  assert.deepEqual(parseEmails(['a@b.com', '', null, undefined, 'c@d.com']), ['a@b.com', 'c@d.com']);
});

test('returns an empty array for empty or non-string input', () => {
  assert.deepEqual(parseEmails(''), []);
  assert.deepEqual(parseEmails(null), []);
  assert.deepEqual(parseEmails(undefined), []);
  assert.deepEqual(parseEmails(42), []);
});
