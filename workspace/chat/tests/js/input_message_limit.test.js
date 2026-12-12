const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const ctx = loadScripts([
  'workspace/common/static/ui/js/attachment_input.js',
  'workspace/chat/ui/static/chat/ui/js/input.js',
]);
ctx.getUserLocale = () => 'en';

// The composer counts toward the server's limit the way the server counts: the
// trimmed body, one character per code point.
function makeComposer(messageBody, max = 100) {
  return Object.assign(ctx.chatInputMixin(), {
    messageBody,
    messageMaxLength: () => max,
  });
}

test('characters left count the trimmed body', () => {
  assert.equal(makeComposer('  hello \n').messageCharsLeft(), 95);
});

test('the ends the server trims are not counted, U+0085 and U+001C included', () => {
  // String#trim keeps both: a body at the limit read one character too long.
  assert.equal(makeComposer('\x1c' + 'x'.repeat(100) + '\x85').messageTooLong(), false);
});

test('a U+FEFF the server keeps is counted', () => {
  // Python strips the U+0085 and stops there; String#trim would take the U+FEFF too.
  assert.equal(makeComposer('x'.repeat(100) + '﻿\x85').messageTooLong(), true);
});

test('an emoji counts as one character, like the server counts it', () => {
  assert.equal(makeComposer('😀😀').messageCharsLeft(), 98);
});

test('a body at the limit is not too long, one past it is', () => {
  assert.equal(makeComposer('x'.repeat(100)).messageTooLong(), false);
  assert.equal(makeComposer('x'.repeat(101)).messageTooLong(), true);
});

test('the counter shows over the last tenth of the limit only', () => {
  assert.equal(makeComposer('x'.repeat(89)).messageNearLimit(), false);
  assert.equal(makeComposer('x'.repeat(90)).messageNearLimit(), true);
});

test('the label says how many characters are left, or how many too many', () => {
  assert.equal(
    makeComposer('x'.repeat(19000), 20000).messageLimitLabel(),
    '1,000 characters left',
  );
  assert.equal(makeComposer('x'.repeat(99)).messageLimitLabel(), '1 character left');
  assert.equal(makeComposer('x'.repeat(103)).messageLimitLabel(), '3 characters too many');
});

test('without the embedded limit nothing is ever too long', () => {
  const composer = Object.assign(ctx.chatInputMixin(), { messageBody: 'x'.repeat(50000) });
  ctx.document = { getElementById: () => null };
  assert.equal(composer.messageTooLong(), false);
  assert.equal(composer.messageNearLimit(), false);
});
