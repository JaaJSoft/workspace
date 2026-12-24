// The URLs and methods the vault client sends. The endpoints themselves are
// covered by the Django suite; what is pinned here is the shape of the call,
// because a wrong method or a missing token fails at runtime with a status
// code that says nothing about which of the two it was.
const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

function answer(body, options = {}) {
  const status = options.status === undefined ? 200 : options.status;
  return {
    ok: status < 400,
    status,
    headers: { get: (name) => (name === 'X-Has-More' ? options.hasMore || 'false' : null) },
    json: () => (options.unreadable
      ? Promise.reject(new SyntaxError('Unexpected end of JSON input'))
      : Promise.resolve(body)),
  };
}

// `reply(url, options, index)` answers each request; a bare array by default.
// A reply that is a promise is handed back as it is, so a test can keep one
// pending or reject it the way a dropped connection does.
function withFetch(reply, abortSignal = AbortSignal) {
  const calls = [];
  const fetchStub = (url, options) => {
    calls.push({ url, options });
    return Promise.resolve(reply ? reply(url, options, calls.length - 1) : answer([]));
  };
  const ctx = loadScript('workspace/vault/ui/static/vault/ui/js/api.js', {
    fetch: fetchStub,
    getCSRFToken: () => 'token',
    AbortSignal: abortSignal,
    URLSearchParams,
  });
  return { ctx, calls, api: ctx.vaultApi };
}

// A fetch that settles only once its signal aborts, as the browser's does.
function heldUntilAborted(url, options) {
  return new Promise((resolve, reject) => {
    const { signal } = options;
    if (signal.aborted) reject(signal.reason);
    else signal.addEventListener('abort', () => reject(signal.reason));
  });
}

// AbortSignal with a deadline the test fires itself, and the delays it was
// asked for.
function controlledDeadline() {
  const controllers = [];
  const delays = [];
  return {
    delays,
    expire: () => controllers.forEach((controller) => controller.abort(
      new DOMException('signal timed out', 'TimeoutError'),
    )),
    AbortSignal: {
      timeout: (ms) => {
        delays.push(ms);
        const controller = new AbortController();
        controllers.push(controller);
        return controller.signal;
      },
    },
  };
}

const sent = (call) => JSON.parse(call.options.body);

const VAULT = '018f3f6e-0000-7000-8000-00000000000b';
const ENTRY = '018f3f6e-0000-7000-8000-00000000000a';
const OTHER = '018f3f6e-0000-7000-8000-00000000000c';
const FOLDER = '018f3f6e-0000-7000-8000-000000000001';

// ---- paged lists ----------------------------------------------------------

test('listEntries asks for the entries of one vault, a thousand at a time', async () => {
  const { api, calls } = withFetch();
  await api.listEntries(VAULT);
  assert.equal(
    calls[0].url, `/api/v1/vault/entries?vault=${VAULT}&limit=1000&offset=0`,
  );
});

test('the trash is a list of its own, ordered like the entries out of it', async () => {
  const { api, calls } = withFetch();
  await api.listTrash(VAULT);
  assert.equal(
    calls[0].url,
    `/api/v1/vault/entries/trash?vault=${VAULT}&ordering=-created_at&limit=1000&offset=0`,
  );
});

test('a paged list is read to its end, each page starting on the last row read', async () => {
  // A vault past a thousand entries would otherwise open on its first page
  // and sign removals over a set the server knows to be incomplete.
  const pages = [
    answer([{ uuid: 'a' }, { uuid: 'b' }], { hasMore: 'true' }),
    answer([{ uuid: 'b' }, { uuid: 'c' }], { hasMore: 'true' }),
    answer([{ uuid: 'c' }, { uuid: 'd' }], { hasMore: 'false' }),
  ];
  const { api, calls } = withFetch((url, options, index) => pages[index]);

  const rows = await api.listEntries(VAULT);

  assert.deepEqual(rows.map((row) => row.uuid), ['a', 'b', 'c', 'd']);
  assert.deepEqual(
    calls.map((call) => new URL(call.url, 'http://x').searchParams.get('offset')),
    ['0', '1', '2'],
  );
});

test('reading stops when the header does not say there is more', async () => {
  // Anything but the literal `true`: a missing header must not be read as an
  // invitation to ask forever.
  const { api, calls } = withFetch(() => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    json: () => Promise.resolve([{ uuid: 'a' }]),
  }));

  const rows = await api.listEntries(VAULT);

  assert.equal(rows.length, 1);
  assert.equal(calls.length, 1);
});

test('a list that moved under the read is read again from its start', async () => {
  // Pages are cut by offset. `b` left the list after the first page, so `c`
  // slid into its place and the second page starts on `d`: without the
  // check on the row both pages share, `c` would never be read.
  const pages = [
    answer([{ uuid: 'a' }, { uuid: 'b' }], { hasMore: 'true' }),
    answer([{ uuid: 'd' }], { hasMore: 'false' }),
    answer([{ uuid: 'a' }, { uuid: 'c' }], { hasMore: 'true' }),
    answer([{ uuid: 'c' }, { uuid: 'd' }], { hasMore: 'false' }),
  ];
  const { api, calls } = withFetch((url, options, index) => pages[index]);

  const rows = await api.listEntries(VAULT);

  assert.deepEqual(rows.map((row) => row.uuid), ['a', 'c', 'd']);
  assert.deepEqual(
    calls.map((call) => new URL(call.url, 'http://x').searchParams.get('offset')),
    ['0', '1', '0', '1'],
  );
});

test('a row added ahead of the read voids it too', async () => {
  // `n` was created between the two pages: every row slid back one, and the
  // second page starts on `a` where `b` was expected.
  const pages = [
    answer([{ uuid: 'a' }, { uuid: 'b' }], { hasMore: 'true' }),
    answer([{ uuid: 'a' }, { uuid: 'b' }], { hasMore: 'false' }),
    answer([{ uuid: 'n' }, { uuid: 'a' }], { hasMore: 'true' }),
    answer([{ uuid: 'a' }, { uuid: 'b' }], { hasMore: 'false' }),
  ];
  const { api } = withFetch((url, options, index) => pages[index]);

  const rows = await api.listEntries(VAULT);

  assert.deepEqual(rows.map((row) => row.uuid), ['n', 'a', 'b']);
});

test('a page that promises more and brings nothing new voids the read', async () => {
  const pages = [
    answer([{ uuid: 'a' }], { hasMore: 'true' }),
    answer([{ uuid: 'a' }], { hasMore: 'true' }),
    answer([{ uuid: 'a' }], { hasMore: 'false' }),
  ];
  const { api, calls } = withFetch((url, options, index) => pages[index]);

  const rows = await api.listTrash(VAULT);

  assert.deepEqual(rows.map((row) => row.uuid), ['a']);
  assert.equal(calls.length, 3);
});

test('a list that keeps moving is refused rather than returned with a hole', async () => {
  // An export or a deletion would be built on whatever came back.
  const { api, calls } = withFetch((url) => (
    new URL(url, 'http://x').searchParams.get('offset') === '0'
      ? answer([{ uuid: 'a' }, { uuid: 'b' }], { hasMore: 'true' })
      : answer([{ uuid: 'z' }], { hasMore: 'false' })
  ));

  await assert.rejects(api.listEntries(VAULT), (err) => (
    err.name === 'VaultApiError' && err.status === 0
  ));
  assert.equal(calls.length, 6);
});

test('a page the server refuses rejects the whole reading', async () => {
  const pages = [
    answer([{ uuid: 'a' }], { hasMore: 'true' }),
    answer({ detail: 'no' }, { status: 500 }),
  ];
  const { api } = withFetch((url, options, index) => pages[index]);

  await assert.rejects(api.listEntries(VAULT), (err) => err.status === 500);
});

test('folders and tags are scoped to one vault and read in one request', async () => {
  const { api, calls } = withFetch();
  await api.listFolders(VAULT);
  await api.listTags(VAULT);
  assert.equal(calls[0].url, `/api/v1/vault/folders?vault=${VAULT}`);
  assert.equal(calls[1].url, `/api/v1/vault/tags?vault=${VAULT}`);
});

// ---- entries --------------------------------------------------------------

test('updateEntry replaces the entry and patchEntry changes part of it', () => {
  const { api, calls } = withFetch();
  api.updateEntry(ENTRY, { type: 'login' });
  api.patchEntry(ENTRY, { is_favorite: true, metadata_sig: 'sig' });
  assert.equal(calls[0].options.method, 'PUT');
  assert.equal(calls[1].options.method, 'PATCH');
  for (const call of calls) assert.equal(call.url, `/api/v1/vault/entries/${ENTRY}`);
  assert.deepStrictEqual(sent(calls[1]), { is_favorite: true, metadata_sig: 'sig' });
});

test('trashing, restoring and destroying are one batch route, told apart by the action', () => {
  const { api, calls } = withFetch();
  api.batchEntries('trash', [ENTRY]);
  api.batchEntries('restore', [ENTRY]);
  api.batchEntries('delete', [ENTRY, OTHER]);
  for (const call of calls) {
    assert.equal(call.options.method, 'POST');
    assert.equal(call.url, '/api/v1/vault/entries/batch');
  }
  assert.deepStrictEqual(sent(calls[0]), { action: 'trash', uuids: [ENTRY] });
  assert.deepStrictEqual(sent(calls[1]), { action: 'restore', uuids: [ENTRY] });
  assert.deepStrictEqual(sent(calls[2]), { action: 'delete', uuids: [ENTRY, OTHER] });
});

test('a batch never names an entry twice', () => {
  // The server refuses the whole list on a repeated uuid.
  const { api, calls } = withFetch();
  api.batchEntries('trash', [ENTRY, OTHER, ENTRY.toUpperCase()]);
  assert.deepStrictEqual(sent(calls[0]).uuids, [ENTRY, OTHER]);
});

test('emptying a trash names the vault and never a list of rows', () => {
  // Sending uuids here would put the cap of a uuid list back in front of a
  // trash that has none.
  const { api, calls } = withFetch();
  api.emptyTrash(VAULT);
  assert.equal(calls[0].options.method, 'DELETE');
  assert.equal(calls[0].url, `/api/v1/vault/entries/trash?vault=${VAULT}`);
  assert.equal(calls[0].options.body, undefined);
});

// ---- folders and tags -----------------------------------------------------

test('deleting folders posts them with the re-signed entries rather than issuing a DELETE', () => {
  const { api, calls } = withFetch();
  api.deleteFolders([FOLDER, 'f-2'], [{ uuid: ENTRY, metadata_sig: 'sig' }]);
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].url, '/api/v1/vault/folders/batch');
  assert.deepStrictEqual(sent(calls[0]), {
    action: 'delete',
    uuids: [FOLDER, 'f-2'],
    data: { entries: [{ uuid: ENTRY, metadata_sig: 'sig' }] },
  });
});

test('deleting tags posts them with the re-signed carriers', () => {
  const { api, calls } = withFetch();
  api.deleteTags([FOLDER], [{ uuid: ENTRY, metadata_sig: 'sig' }]);
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].url, '/api/v1/vault/tags/batch');
  assert.deepStrictEqual(sent(calls[0]), {
    action: 'delete',
    uuids: [FOLDER],
    data: { entries: [{ uuid: ENTRY, metadata_sig: 'sig' }] },
  });
});

test('every unsafe call carries the CSRF token, and no read does', () => {
  const { api, calls } = withFetch();
  api.createEntry({});
  api.updateEntry(ENTRY, {});
  api.patchEntry(ENTRY, {});
  api.batchEntries('trash', [ENTRY]);
  api.emptyTrash(VAULT);
  api.createFolder({});
  api.updateFolder(FOLDER, {});
  api.deleteFolders([FOLDER], []);
  api.createTag({});
  api.updateTag(FOLDER, {});
  api.deleteTags([FOLDER], []);
  api.createVault({});
  api.updateVault(VAULT, {});
  api.deleteVault(VAULT);
  api.fetchEntryActions([ENTRY]);
  api.fetchVaultActions([VAULT]);
  assert.equal(calls.length, 16);
  for (const call of calls) {
    assert.notEqual(call.options.method, 'GET');
    assert.equal(call.options.headers['X-CSRFToken'], 'token');
  }
  api.getEntry(ENTRY);
  assert.equal(calls[16].options.headers['X-CSRFToken'], undefined);
});

// ---- available actions ----------------------------------------------------

test('the action lookup posts its uuids as a body, and nothing else', () => {
  const { api, calls } = withFetch();
  api.fetchEntryActions([ENTRY, OTHER]);
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].url, '/api/v1/vault/entries/available-actions');
  assert.deepStrictEqual(sent(calls[0]), { uuids: [ENTRY, OTHER] });
});

test('vaults have a lookup of their own', () => {
  const { api, calls } = withFetch();
  api.fetchVaultActions([VAULT]);
  assert.equal(calls[0].url, '/api/v1/vault/vaults/available-actions');
  assert.deepStrictEqual(sent(calls[0]), { uuids: [VAULT] });
});

test('an action lookup never asks about a uuid twice', () => {
  // A uuid listed twice is a 400 for the whole list, and the answer is keyed
  // by the lowercase spelling whichever one was sent.
  const { api, calls } = withFetch();
  api.fetchEntryActions([ENTRY, ENTRY, OTHER.toUpperCase(), OTHER]);
  api.fetchVaultActions([VAULT, VAULT]);
  assert.deepStrictEqual(sent(calls[0]).uuids, [ENTRY, OTHER]);
  assert.deepStrictEqual(sent(calls[1]).uuids, [VAULT]);
});

// ---- migration ------------------------------------------------------------

test('listMigrations reads what is left to migrate', async () => {
  const { api, calls } = withFetch();
  await api.listMigrations();
  assert.equal(calls[0].url, '/api/v1/vault/migrations');
  assert.equal(calls[0].options.method, 'GET');
});

test('migrateVault posts its items to the vault', async () => {
  const { api, calls } = withFetch(() => answer(null, { status: 204 }));
  const items = [{ kind: 'wrap' }];
  await api.migrateVault(VAULT, items);
  assert.equal(calls[0].url, `/api/v1/vault/vaults/${VAULT}/migrate`);
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].options.headers['X-CSRFToken'], 'token');
  assert.deepStrictEqual(sent(calls[0]), { items });
});

// ---- the account ----------------------------------------------------------

test('the envelope is read from the account itself', async () => {
  const { api, calls } = withFetch(() => answer({ state: 'active' }));
  const envelope = await api.fetchEnvelope();
  assert.equal(calls[0].url, '/api/v1/vault/account');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(envelope.state, 'active');
});

test('rotateEnvelope posts its body as JSON with the CSRF token', () => {
  const { api, calls } = withFetch();
  api.rotateEnvelope({ kdf_algo: 'argon2id', expected_wrapped_kex_priv: 'old' });
  assert.equal(calls[0].url, '/api/v1/vault/account/rotate');
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].options.headers['X-CSRFToken'], 'token');
  assert.equal(calls[0].options.headers['Content-Type'], 'application/json');
  assert.deepStrictEqual(sent(calls[0]), {
    kdf_algo: 'argon2id', expected_wrapped_kex_priv: 'old',
  });
});

test('a write answered with no content resolves without reading a body', async () => {
  // A body read on an empty answer rejects, and the caller would report a
  // failure for an envelope the server has already replaced.
  const { api } = withFetch(() => answer(null, { status: 204, unreadable: true }));
  assert.equal(await api.rotateEnvelope({ kdf_algo: 'argon2id' }), null);
  assert.equal(await api.confirmEnvelope('x'), null);
});

test('confirmEnvelope posts the envelope it opened', () => {
  const { api, calls } = withFetch();
  api.confirmEnvelope('x');
  assert.equal(calls[0].url, '/api/v1/vault/account/confirm');
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].options.headers['X-CSRFToken'], 'token');
  assert.deepStrictEqual(sent(calls[0]), { wrapped_kex_priv: 'x' });
});

// ---- refusals -------------------------------------------------------------

test('a refusal carries its status and the body the server answered with', async () => {
  const refusal = { metadata_sig: ['The signature does not verify.'] };
  const { api } = withFetch(() => answer(refusal, { status: 400 }));

  await assert.rejects(api.patchEntry(ENTRY, {}), (err) => {
    assert.equal(err.name, 'VaultApiError');
    assert.equal(err.status, 400);
    assert.deepStrictEqual({ ...err.body }, refusal);
    return true;
  });
});

test('a refusal with no readable body still carries its status', async () => {
  // A proxy answers an HTML page, not JSON: the status is all there is.
  const { api } = withFetch(() => answer(null, { status: 502, unreadable: true }));

  await assert.rejects(api.listVaults(), (err) => {
    assert.equal(err.status, 502);
    assert.equal(err.body, null);
    return true;
  });
});

// ---- requests that never answer -------------------------------------------

test('every request carries a deadline', async () => {
  const clock = controlledDeadline();
  const { api, calls } = withFetch(null, clock.AbortSignal);

  await api.listVaults();
  await api.rotateEnvelope({ kdf_algo: 'argon2id' });

  assert.equal(calls.length, 2);
  calls.forEach((call) => assert.ok(call.options.signal, 'no signal on ' + call.url));
  assert.deepStrictEqual(clock.delays, [30000, 30000]);
});

test('a request held past its deadline rejects as unanswered', async () => {
  // A proxy that accepts the connection and stays silent: without the
  // deadline the unlock form would spin for as long as the browser waits.
  const clock = controlledDeadline();
  const { api } = withFetch(heldUntilAborted, clock.AbortSignal);

  const pending = api.fetchEnvelope();
  clock.expire();

  await assert.rejects(pending, (err) => {
    assert.equal(err.name, 'VaultApiError');
    assert.equal(err.unanswered, true);
    assert.equal(err.status, 0);
    assert.equal(err.cause.name, 'TimeoutError');
    return true;
  });
});

test('a body that never arrives is unanswered too', async () => {
  // The headers came, the write may well have been applied, and the answer
  // that would say so never finished: that is not a refusal.
  const clock = controlledDeadline();
  const { api } = withFetch((url, options) => ({
    ok: true,
    status: 201,
    headers: { get: () => null },
    json: () => heldUntilAborted(url, options),
  }), clock.AbortSignal);

  const pending = api.createEntry({});
  clock.expire();

  await assert.rejects(pending, (err) => err.unanswered === true);
});

test('a dropped connection is unanswered, not refused', async () => {
  const { api } = withFetch(() => Promise.reject(new TypeError('Failed to fetch')));

  await assert.rejects(api.patchEntry(ENTRY, {}), (err) => {
    assert.equal(err.unanswered, true);
    assert.equal(err.body, null);
    return true;
  });
});

test('a refusal is never unanswered', async () => {
  const { api } = withFetch(() => answer({ detail: 'x' }, { status: 409 }));

  await assert.rejects(api.createEntry({}), (err) => err.status === 409 && err.unanswered === false);
});

test('a paged list held past its deadline rejects as unanswered', async () => {
  const clock = controlledDeadline();
  const { api } = withFetch(heldUntilAborted, clock.AbortSignal);

  const pending = api.listEntries(VAULT);
  clock.expire();

  await assert.rejects(pending, (err) => err.unanswered === true);
});

test('the deadline is the one a request outside the client can use', () => {
  const clock = controlledDeadline();
  const { api } = withFetch(null, clock.AbortSignal);

  assert.ok(api.deadline());
  assert.deepStrictEqual(clock.delays, [30000]);
});

test('entries trashed before a day are counted, not fetched', async () => {
  const { api, calls } = withFetch(() => ({
    ok: true,
    status: 200,
    headers: { get: (name) => (name === 'X-Total-Count' ? '4' : null) },
    json: () => Promise.resolve([]),
  }));

  assert.equal(await api.countTrashedBefore('2026-03-10', ['v-1', 'v-2']), 4);

  const url = new URL(calls[0].url, 'http://localhost');
  assert.equal(url.pathname, '/api/v1/vault/entries/trash');
  assert.deepEqual(Object.fromEntries(url.searchParams), {
    vault: 'v-1,v-2', deleted_at_before: '2026-03-10', limit: '1', count: 'true',
  });
});
