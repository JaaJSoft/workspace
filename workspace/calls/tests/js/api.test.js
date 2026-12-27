'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

function build(fetch) {
  const requests = [];
  const ctx = loadScript('workspace/calls/ui/static/calls/ui/js/api.js', {
    getCSRFToken: () => 'token',
    fetch: (url, options) => {
      requests.push({ url, ...options });
      return fetch(url, options);
    },
  });
  return { api: ctx.callsApi, requests };
}

test('a request names its method, its body and the token of the page', async () => {
  const answer = { ok: true, status: 204 };
  const { api, requests } = build(async () => answer);

  assert.equal(await api.send('/participants/p1/say', { body: { text: 'Hello' } }), answer);
  await api.send('/participants/p1', { method: 'DELETE', keepalive: true });

  const [said, left] = requests;
  assert.equal(said.url, '/api/v1/calls/participants/p1/say');
  assert.equal(said.method, 'POST');
  assert.equal(said.body, '{"text":"Hello"}');
  assert.equal(said.headers['X-CSRFToken'], 'token');
  assert.equal(said.keepalive, false);
  assert.equal(left.method, 'DELETE');
  assert.equal(left.body, undefined);
  assert.equal(left.keepalive, true, 'a page that closes still says it left');
});

test('a request nobody answered has no answer, and does not throw', async () => {
  const { api } = build(async () => { throw new TypeError('Failed to fetch'); });

  assert.equal(await api.send('/participants/p1/heartbeat'), null);
  assert.equal(await api.read('/ice-servers'), null);
});

test('reading gives what is there, null when it is refused or makes no sense', async () => {
  const answers = {
    '/api/v1/calls/c1': { ok: true, json: async () => ({ uuid: 'c1' }) },
    '/api/v1/calls/c2': { ok: false },
    // A page a proxy put in the way.
    '/api/v1/calls/c3': { ok: true, json: async () => JSON.parse('<html>') },
  };
  const { api, requests } = build(async (url) => answers[url]);

  assert.deepStrictEqual(await api.read('/c1'), { uuid: 'c1' });
  assert.equal(await api.read('/c2'), null);
  assert.equal(await api.read('/c3'), null);
  assert.equal(requests[0].method, 'GET');
});
