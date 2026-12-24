const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { API_ERROR_SCRIPTS, reply } = require('./api');

const SCRIPTS = [
  ...API_ERROR_SCRIPTS,
  'workspace/files/ui/static/files/ui/js/shared_by_me.js',
];

// The component with what the page gives it: `answer` is what fetch resolves
// to (a function may throw, like a dropped connection).
function page({ answer = () => reply(204, null), confirmed = true } = {}) {
  const seen = { requests: [], errors: [], successes: [], events: [], swaps: [], asked: [] };
  const ctx = loadScripts(SCRIPTS, {
    fetch: async (url, options) => {
      seen.requests.push([options.method, url, options.body]);
      return answer();
    },
    getCSRFToken: () => 'token',
    AppAlert: {
      error: (message) => seen.errors.push(message),
      success: (message) => seen.successes.push(message),
    },
    AppDialog: {
      confirm: async (options) => {
        seen.asked.push(options.message);
        return confirmed;
      },
    },
    CustomEvent: class {
      constructor(type, init) { this.type = type; this.detail = init && init.detail; }
    },
    location: { pathname: '/files/shared-by-me', search: '?links=50', origin: 'https://host' },
  });
  ctx.dispatchEvent = (event) => seen.events.push(event.type);
  const app = ctx.sharedByMe();
  app.$ajax = (url, options) => seen.swaps.push([url, options.target]);
  return { app, seen };
}

function select(value, saved) {
  return { value, disabled: false, dataset: { permission: saved } };
}

test('a permission is saved as soon as it is picked', async () => {
  const { app, seen } = page({ answer: () => reply(200, {}) });
  const field = select('rw', 'ro');

  await app.changePermission(field, 's1');

  assert.deepStrictEqual(seen.requests, [
    ['PATCH', '/api/v1/files/shares/s1', '{"permission":"rw"}'],
  ]);
  assert.deepStrictEqual({ ...field }, { value: 'rw', disabled: false, dataset: field.dataset });
  assert.equal(field.dataset.permission, 'rw');
  assert.deepStrictEqual(seen.events, ['shares-changed']);
});

test('a refused permission goes back to the one that holds, and says why', async () => {
  const { app, seen } = page({ answer: () => reply(403, { detail: 'Not yours.' }) });
  const field = select('rw', 'ro');

  await app.changePermission(field, 's1');

  assert.equal(field.value, 'ro');
  assert.equal(field.disabled, false);
  assert.deepStrictEqual(seen.errors, ['Not yours.']);
  assert.deepStrictEqual(seen.events, []);
});

test('a revocation is confirmed, then the lists are rendered again as long as they were', async () => {
  const { app, seen } = page();

  await app.revokeShare('s1', 'a.txt');
  await app.revokeLink('l1', 'a.txt');
  await app.revokeExpired(2);

  assert.equal(seen.asked.length, 3);
  assert.deepStrictEqual(seen.requests.map(([method, url]) => [method, url]), [
    ['DELETE', '/api/v1/files/shares/s1'],
    ['DELETE', '/api/v1/files/share-links/l1'],
    ['POST', '/api/v1/files/share-links/revoke-expired'],
  ]);
  assert.deepStrictEqual(seen.swaps, Array(3).fill(['/files/shared-by-me?links=50', 'shared-by-me-lists']));
  assert.equal(app.busy, false);
});

test('a revocation the user backs out of sends nothing', async () => {
  const { app, seen } = page({ confirmed: false });

  await app.revokeShare('s1', 'a.txt');

  assert.deepStrictEqual(seen.requests, []);
});

test('a share someone else already revoked counts as revoked', async () => {
  const { app, seen } = page({ answer: () => reply(404, { detail: 'Not found.' }) });

  await app.revokeShare('s1', 'a.txt');

  assert.deepStrictEqual(seen.errors, []);
  assert.equal(seen.swaps.length, 1);
});

test('a revocation that did not go through leaves the row and the buttons', async () => {
  const { app, seen } = page({ answer: () => { throw new TypeError('Failed to fetch'); } });

  await app.revokeLink('l1', 'a.txt');

  assert.deepStrictEqual(seen.errors, ['The link could not be revoked.']);
  assert.deepStrictEqual(seen.swaps, []);
  assert.equal(app.busy, false);
});

test('a click asking for a new tab is left to the browser', () => {
  const { app, seen } = page();
  let prevented = 0;
  const click = (keys) => ({ ...keys, preventDefault: () => { prevented += 1; } });

  app.openFile(click({ ctrlKey: true }), { uuid: 'f1' });
  assert.deepStrictEqual([prevented, seen.events], [0, []]);

  app.openFile(click({}), { uuid: 'f1' });
  assert.deepStrictEqual([prevented, seen.events], [1, ['open-file-viewer']]);
});
