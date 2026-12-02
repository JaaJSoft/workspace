'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('./loader');

const ctx = loadScripts([
  'workspace/common/static/ui/js/uuid.js',
  'workspace/common/static/ui/js/api_errors.js',
]);
const { apiErrorMessage, apiErrorFrom } = ctx;

const GONE = '0190a7c2-5b1e-7c3d-9e4f-0a1b2c3d4e5f';
const ALSO_GONE = '0190a7c2-5b1e-7c3d-9e4f-0a1b2c3d4e60';

test('the detail of a refused request comes first', () => {
  assert.equal(apiErrorMessage({ detail: 'Not allowed.', name: ['Too long.'] }, 'x'), 'Not allowed.');
});

test('a refused value says what was wrong with it', () => {
  assert.equal(
    apiErrorMessage({ message: ['This item does not exist or is out of your reach.'] }, 'x'),
    'This item does not exist or is out of your reach.',
  );
});

test('a refusal of the values together comes before one of a value', () => {
  assert.equal(
    apiErrorMessage({ name: ['Required.'], non_field_errors: ['Give exactly one of user and group.'] }, 'x'),
    'Give exactly one of user and group.',
  );
});

test('a refusal nested under an item of a list is found', () => {
  assert.equal(apiErrorMessage({ slots: [{}, { start: ['Invalid date.'] }] }, 'x'), 'Invalid date.');
});

test('rows a batch names as gone are counted, never shown by uuid', () => {
  assert.equal(
    apiErrorMessage({ uuids: [`Item ${GONE} does not exist or is out of your reach.`] }, 'x'),
    '1 item no longer exists or is out of your reach.',
  );
  assert.equal(
    apiErrorMessage({ uuids: [`Item ${GONE} does not exist or is out of your reach.`, `Item ${ALSO_GONE} does not exist or is out of your reach.`] }, 'x'),
    '2 items no longer exist or are out of your reach.',
  );
});

test('rows gone from another list than uuids are counted too', () => {
  // A merge names the clusters it takes in under `clusters`.
  assert.equal(
    apiErrorMessage({ clusters: [`Item ${GONE} does not exist or is out of your reach.`] }, 'x'),
    '1 item no longer exists or is out of your reach.',
  );
});

test('a refusal of the uuid list itself is shown as it is', () => {
  assert.equal(
    apiErrorMessage({ uuids: ['Ensure this field has no more than 1000 elements.'] }, 'x'),
    'Ensure this field has no more than 1000 elements.',
  );
});

test('a body that says nothing falls back', () => {
  assert.equal(apiErrorMessage(null, 'Failed to save.'), 'Failed to save.');
  assert.equal(apiErrorMessage({}, 'Failed to save.'), 'Failed to save.');
  assert.equal(apiErrorMessage({ detail: '' }, 'Failed to save.'), 'Failed to save.');
  assert.equal(apiErrorMessage('<html>', 'Failed to save.'), 'Failed to save.');
  assert.equal(apiErrorMessage({}), 'Something went wrong');
});

test('a refused response is read through its JSON body', async () => {
  const refused = { json: async () => ({ folder: ['This item does not exist or is out of your reach.'] }) };
  assert.equal(await apiErrorFrom(refused, 'x'), 'This item does not exist or is out of your reach.');
  const notJson = { json: async () => { throw new SyntaxError('Unexpected token <'); } };
  assert.equal(await apiErrorFrom(notJson, 'Failed to save.'), 'Failed to save.');
});

test('a request that got no response says the fallback', async () => {
  assert.equal(await apiErrorFrom(null, 'Failed to save.'), 'Failed to save.');
});
