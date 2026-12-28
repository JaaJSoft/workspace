'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const { userDisplayName } = loadScript('workspace/users/ui/static/users/ui/js/user_name.js');

test('a user goes by the names they gave', () => {
  assert.equal(userDisplayName({ first_name: 'Alice', last_name: 'Dupont', username: 'alice' }), 'Alice Dupont');
  assert.equal(userDisplayName({ first_name: 'Alice', last_name: '', username: 'alice' }), 'Alice');
  assert.equal(userDisplayName({ first_name: '', last_name: 'Dupont', username: 'alice' }), 'Dupont');
});

test('a user who gave none goes by their username', () => {
  assert.equal(userDisplayName({ first_name: '', last_name: '', username: 'alice42' }), 'alice42');
  assert.equal(userDisplayName({ username: 'bob' }), 'bob');
});
