const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

const ctx = loadScripts([
  'workspace/common/static/ui/js/uuid.js',
  'workspace/common/static/ui/js/popover.js',
  'workspace/common/static/ui/js/card_popover.js',
  'workspace/files/ui/static/files/ui/js/note_card.js',
], { URLSearchParams });

test('extracts uuid from /notes?file=', () => {
  assert.equal(
    ctx.noteCardFileUuidFromHref('/notes?file=550e8400-e29b-41d4-a716-446655440000'),
    '550e8400-e29b-41d4-a716-446655440000'
  );
});

test('extracts uuid from a trailing &file=', () => {
  assert.equal(
    ctx.noteCardFileUuidFromHref('/x?a=1&file=550e8400-e29b-41d4-a716-446655440000'),
    '550e8400-e29b-41d4-a716-446655440000'
  );
});

test('leaves the fragment and the other parameters out', () => {
  assert.equal(
    ctx.noteCardFileUuidFromHref('/notes?file=550e8400-e29b-41d4-a716-446655440000&view=all#top'),
    '550e8400-e29b-41d4-a716-446655440000'
  );
  assert.equal(
    ctx.noteCardFileUuidFromHref('/notes?profile=550e8400-e29b-41d4-a716-446655440000'),
    null
  );
});

test('extracts uuid after a value holding a question mark', () => {
  assert.equal(
    ctx.noteCardFileUuidFromHref('/notes?q=hello?world&file=550e8400-e29b-41d4-a716-446655440000'),
    '550e8400-e29b-41d4-a716-446655440000'
  );
});

test('returns null for a file named outside the query', () => {
  assert.equal(ctx.noteCardFileUuidFromHref('file=550e8400-e29b-41d4-a716-446655440000'), null);
});

test('returns null when there is no file param', () => {
  assert.equal(ctx.noteCardFileUuidFromHref('/notes'), null);
});

test('returns null for empty input', () => {
  assert.equal(ctx.noteCardFileUuidFromHref(''), null);
});
