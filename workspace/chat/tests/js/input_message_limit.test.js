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

// Past the limit, the body leaves the composer as a Markdown file queued for
// the next send.
ctx.File = File;

function makeOverLimitComposer(messageBody, extra = {}) {
  const input = { tagName: 'TEXTAREA', focused: false, resized: false, focus() { this.focused = true; } };
  return Object.assign(makeComposer(messageBody, 10), {
    input,
    $nextTick: (fn) => fn(),
    getMessageInput: () => input,
    autoResize(el) { el.resized = true; },
  }, extra);
}

test('a body past the limit can be sent as a Markdown file, not one at it', () => {
  assert.equal(makeOverLimitComposer('x'.repeat(10)).canSendBodyAsFile(), false);
  assert.equal(makeOverLimitComposer('x'.repeat(11)).canSendBodyAsFile(), true);
});

test('sending the body as a file queues message.md and empties the body', async () => {
  const composer = makeOverLimitComposer('\n# Log\n' + 'x'.repeat(20) + '\n');

  composer.sendBodyAsFile();

  assert.equal(composer.messageBody, '');
  assert.equal(composer.pendingFiles.length, 1);
  const [file] = composer.pendingFiles;
  assert.equal(file.name, 'message.md');
  assert.equal(file.type, 'text/markdown');
  assert.equal(await file.text(), '# Log\n' + 'x'.repeat(20));
  assert.equal(composer.messageTooLong(), false);
  assert.equal(composer.hasComposerContent(), true);
  // The input shrinks back and keeps the focus, for a few words of context.
  assert.equal(composer.input.resized, true);
  assert.equal(composer.input.focused, true);
});

test('a second body sent as a file gets a name of its own and both stay queued', () => {
  // addFiles drops a file whose name and size are already pending: two bodies
  // of the same length both named message.md lost the second one.
  const composer = makeOverLimitComposer('a'.repeat(11));
  composer.sendBodyAsFile();
  composer.messageBody = 'b'.repeat(11);
  composer.sendBodyAsFile();

  assert.deepStrictEqual(Array.from(composer.pendingFiles, (f) => f.name), ['message.md', 'message-2.md']);
});

test('an edit is never turned into a file', () => {
  const body = 'x'.repeat(11);
  const composer = makeOverLimitComposer(body, { editingMessageUuid: 'm1' });

  assert.equal(composer.canSendBodyAsFile(), false);
  composer.sendBodyAsFile();
  assert.equal(composer.messageBody, body);
  assert.equal(composer.pendingFiles.length, 0);
});

test('a body whose file was not queued stays in the composer', () => {
  // The body is the only copy of the text: it is cleared once the file holds it.
  const body = 'x'.repeat(11);
  const composer = makeOverLimitComposer(body, { addFiles() {} });

  composer.sendBodyAsFile();

  assert.equal(composer.messageBody, body);
});

test('sending the body as a file closes the mention dropdown it ended in', () => {
  // Left open, the next Enter inserted the mention instead of sending.
  const composer = makeOverLimitComposer('x'.repeat(11) + ' @rea', {
    mentionActive: true,
    mentionQuery: 'rea',
    mentionResults: [{ username: 'reader' }],
    mentionHighlight: 0,
  });

  composer.sendBodyAsFile();

  assert.equal(composer.mentionActive, false);
  assert.equal(composer.mentionResults.length, 0);
});
