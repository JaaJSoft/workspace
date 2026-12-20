const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

function harness(overrides = {}) {
  const calls = [];
  const storage = new Map();
  const globals = {
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    vaultCrypto: {
      fromBase64Url: () => new Uint8Array([1]),
      mayResign: () => true,
    },
    vaultApi: {
      listMigrations: async () => [{ vault: 'v', has_stale_metadata: true, has_stale_wrap: true, folders: [], tags: [], entries: ['e1'] }],
      listVaults: async () => [{ uuid: 'v', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ', key_version: 1 }],
      listFolders: async () => [],
      listTags: async () => [],
      listEntries: async () => [{ uuid: 'e1', vault: 'v', metadata_sig: 'AQ' }, { uuid: 'e2', vault: 'v', metadata_sig: 'AQ' }],
      listTrash: async () => [],
      migrateVault: async (uuid, items) => { calls.push(['migrate', uuid, Array.from(items, (i) => i.kind + ':' + (i.uuid || ''))]); return null; },
    },
    vaultReader: {
      readVault: async (session, row) => ({ ...row, name: 'Vault' }),
      readFolders: async () => ({ rows: [], verifiedRows: [] }),
      readTags: async () => ({ rows: [], verifiedRows: [] }),
      readEntries: async (session, vault, rows) => ({ rows, verifiedRows: rows }),
    },
    buildEntryMigrateItem: async (s, v, row) => ({ kind: 'entry', uuid: row.uuid, fields: {}, encrypted_name: 'x' }),
    buildFolderMigrateItem: async (s, v, row) => ({ kind: 'folder', uuid: row.uuid, encrypted_name: 'x' }),
    buildTagMigrateItem: async (s, v, row) => ({ kind: 'tag', uuid: row.uuid, encrypted_name: 'x' }),
    buildVaultMetadataMigrateItem: async () => ({ kind: 'metadata', encrypted_name: 'x' }),
    ...overrides,
  };
  const session = { isUnlocked: () => true, withEntryKeyCache: async (run) => run(), rewrapVaultKey: async () => ({ wrapped_key: 'n', hpke_suite: {} }), ...(overrides.session || {}) };
  const ctx = loadScript('workspace/vault/ui/static/vault/ui/js/vault_migrate.js', globals);
  return { ctx, calls, storage, session, globals };
}

test('migrates only the listed rows, wrap and metadata first', async () => {
  const { ctx, calls, session } = harness();
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'clean');
  assert.equal(result.wrote, true);
  assert.deepStrictEqual(calls, [['migrate', 'v', ['wrap:', 'metadata:', 'entry:e1']]]);
});

test('an empty listing sends nothing', async () => {
  const { ctx, calls, session } = harness({ vaultApi: { ...harness().globals.vaultApi, listMigrations: async () => [] } });
  const result = await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(calls, []);
  assert.equal(result.wrote, false);
});

test('a row the reader rejected is never rewritten', async () => {
  const base = harness().globals;
  const { ctx, calls, session } = harness({
    vaultReader: { ...base.vaultReader, readEntries: async (s, v, rows) => ({ rows: [], verifiedRows: [] }) },
  });
  await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(calls, [['migrate', 'v', ['wrap:', 'metadata:']]]);
});

test('a vault whose metadata did not verify is skipped entirely, wrap included', async () => {
  const base = harness().globals;
  const { ctx, calls, session } = harness({
    vaultReader: { ...base.vaultReader, readVault: async (s, row) => ({ ...row, tampered: true }) },
  });
  await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(calls, []);
});

test('a signature that may not be re-signed is skipped', async () => {
  const base = harness().globals;
  const { ctx, calls, session } = harness({ vaultCrypto: { ...base.vaultCrypto, mayResign: () => false } });
  await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(calls, [['migrate', 'v', ['wrap:']]]);
});

test('batches stop at 200 items', async () => {
  const base = harness().globals;
  const many = Array.from({ length: 450 }, (_, i) => 'e' + i);
  const sizes = [];
  const { ctx, session } = harness({
    vaultApi: {
      ...base.vaultApi,
      migrateVault: async (uuid, items) => { sizes.push(items.length); return null; },
      listMigrations: async () => [{ vault: 'v', has_stale_metadata: false, has_stale_wrap: false, folders: [], tags: [], entries: many }],
      listEntries: async (v) => many.map((uuid) => ({ uuid, vault: 'v', metadata_sig: 'AQ' })),
    },
  });
  await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(sizes, [200, 200, 50]);
});

test('a 409 then an empty listing is a clean pass', async () => {
  const base = harness().globals;
  let listings = 0;
  const conflict = Object.assign(new Error('x'), { name: 'VaultApiError', status: 409 });
  const { ctx, session, storage } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => (listings++ === 0 ? base.vaultApi.listMigrations() : []),
      migrateVault: async () => { throw conflict; },
    },
  });
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'clean');
  assert.equal(storage.get('vault.migration.failures'), '0');
});

test('a 400 abandons the vault and counts a failure', async () => {
  const base = harness().globals;
  const refused = Object.assign(new Error('x'), { name: 'VaultApiError', status: 400 });
  const { ctx, session, storage } = harness({ vaultApi: { ...base.vaultApi, migrateVault: async () => { throw refused; } } });
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'failed');
  assert.equal(storage.get('vault.migration.failures'), '1');
});

test('a lock while building the items stops the run before any send', async () => {
  const locked = Object.assign(new Error('locked'), { reason: 'locked' });
  const { ctx, session, storage, calls } = harness({
    buildEntryMigrateItem: async () => { throw locked; },
  });
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'locked');
  assert.deepStrictEqual(calls, []);
  assert.equal(storage.get('vault.migration.failures') ?? null, null);
});

test('warns after three failed passes in a row, never on storage errors', async () => {
  const base = harness().globals;
  const refused = Object.assign(new Error('x'), { name: 'VaultApiError', status: 503 });
  const { ctx, session, storage } = harness({ vaultApi: { ...base.vaultApi, migrateVault: async () => { throw refused; } } });
  storage.set('vault.migration.failures', '2');
  assert.equal((await ctx.vaultMigration.run(session)).warn, true);

  const broken = harness({
    localStorage: { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } },
    vaultApi: { ...base.vaultApi, migrateVault: async () => { throw refused; } },
  });
  assert.equal((await broken.ctx.vaultMigration.run(broken.session)).warn, false);
});

test('a lock after the first batch stops the run: no further send, counter untouched', async () => {
  const base = harness().globals;
  const many = Array.from({ length: 250 }, (_, i) => 'e' + i);
  let unlocked = true;
  const sizes = [];
  const { ctx, session, storage } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => [{ vault: 'v', has_stale_metadata: false, has_stale_wrap: false, folders: [], tags: [], entries: many }],
      listEntries: async (v) => many.map((uuid) => ({ uuid, vault: 'v', metadata_sig: 'AQ' })),
      migrateVault: async (uuid, items) => { sizes.push(items.length); unlocked = false; return null; },
    },
  });
  session.isUnlocked = () => unlocked;
  storage.set('vault.migration.failures', '2');
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'locked');
  assert.deepStrictEqual(sizes, [200]);
  assert.equal(storage.get('vault.migration.failures'), '2');
});

test('the builders and the reads receive the opened vault, not the listing row', async () => {
  const base = harness().globals;
  const seen = [];
  const opened = { uuid: 'v', name: 'Opened', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ', marker: 'opened' };
  const spy = (kind) => async (s, v) => { seen.push(kind + ':' + v.marker); return { kind, uuid: 'x', encrypted_name: 'x' }; };
  const { ctx, session } = harness({
    vaultApi: { ...base.vaultApi, listMigrations: async () => [{ vault: 'v', has_stale_metadata: true, has_stale_wrap: true, folders: ['f'], tags: ['t'], entries: ['e1'] }],
      listFolders: async () => [{ uuid: 'f', vault: 'v', metadata_sig: 'AQ' }], listTags: async () => [{ uuid: 't', vault: 'v', metadata_sig: 'AQ' }] },
    vaultReader: {
      readVault: async () => opened,
      readFolders: async (s, v, rows) => { seen.push('readFolders:' + v.marker); return { rows, verifiedRows: rows }; },
      readTags: async (s, v, rows) => { seen.push('readTags:' + v.marker); return { rows, verifiedRows: rows }; },
      readEntries: async (s, v, rows) => { seen.push('readEntries:' + v.marker); return { rows, verifiedRows: rows }; },
    },
    buildEntryMigrateItem: spy('entry'),
    buildFolderMigrateItem: spy('folder'),
    buildTagMigrateItem: spy('tag'),
    buildVaultMetadataMigrateItem: spy('metadata'),
    session: { rewrapVaultKey: async (v) => { seen.push('rewrap:' + v.marker); return { wrapped_key: 'n', hpke_suite: {} }; } },
  });
  await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(Array.from(seen).sort(), [
    'entry:opened', 'folder:opened', 'metadata:opened', 'readEntries:opened',
    'readFolders:opened', 'readTags:opened', 'rewrap:opened', 'tag:opened',
  ]);
});

test('a second run while a pass is in flight does nothing', async () => {
  const base = harness().globals;
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let fetches = 0;
  const { ctx, session } = harness({
    vaultApi: { ...base.vaultApi, listMigrations: async () => { fetches += 1; await gate; return []; } },
  });
  const first = ctx.vaultMigration.run(session);
  const second = await ctx.vaultMigration.run(session);
  assert.equal(second.outcome, 'busy');
  release();
  assert.equal((await first).outcome, 'clean');
  assert.equal(fetches, 1);
  assert.equal((await ctx.vaultMigration.run(session)).outcome, 'clean');
});

test('a clean pass resets the failure counter', async () => {
  const { ctx, session, storage } = harness();
  storage.set('vault.migration.failures', '2');
  await ctx.vaultMigration.run(session);
  assert.equal(storage.get('vault.migration.failures'), '0');
});

test('a second 409 abandons the vault without counting a failure', async () => {
  const base = harness().globals;
  const conflict = Object.assign(new Error('x'), { name: 'VaultApiError', status: 409 });
  const { ctx, session, storage } = harness({ vaultApi: { ...base.vaultApi, migrateVault: async () => { throw conflict; } } });
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'clean');
  assert.equal(storage.get('vault.migration.failures'), '0');
});

test('a 5xx stops the run before the next vault', async () => {
  const base = harness().globals;
  const down = Object.assign(new Error('x'), { name: 'VaultApiError', status: 503 });
  let sent = 0;
  const two = { vault: 'v', has_stale_metadata: false, has_stale_wrap: true, folders: [], tags: [], entries: [] };
  const { ctx, session } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => [two, { ...two, vault: 'w' }],
      listVaults: async () => [
        { uuid: 'v', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
        { uuid: 'w', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
      ],
      migrateVault: async () => { sent += 1; throw down; },
    },
  });
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'failed');
  assert.equal(sent, 1);
});

test('a listed row of another vault is never handed to the readers or builders', async () => {
  const base = harness().globals;
  const read = [];
  const { ctx, calls, session } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => [{ vault: 'v', has_stale_metadata: false, has_stale_wrap: false, folders: ['f'], tags: ['t'], entries: ['e1'] }],
      listFolders: async () => [{ uuid: 'f', vault: 'other', metadata_sig: 'AQ' }],
      listTags: async () => [{ uuid: 't', vault: 'other', metadata_sig: 'AQ' }],
      listEntries: async (v) => [{ uuid: 'e1', vault: 'other', metadata_sig: 'AQ' }],
    },
    vaultReader: {
      ...base.vaultReader,
      readFolders: async (s, v, rows) => { read.push(...rows.map((r) => r.uuid)); return { rows, verifiedRows: rows }; },
      readTags: async (s, v, rows) => { read.push(...rows.map((r) => r.uuid)); return { rows, verifiedRows: rows }; },
      readEntries: async (s, v, rows) => { read.push(...rows.map((r) => r.uuid)); return { rows, verifiedRows: rows }; },
    },
  });
  await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(read, []);
  assert.deepStrictEqual(calls, []);
});

test('each entry key is derived once: the entries step runs inside the key cache', async () => {
  const base = harness().globals;
  let cache = null;
  let derivations = 0;
  const openEntryKey = async (vault, uuid) => {
    if (cache && cache.has(uuid)) return cache.get(uuid);
    derivations += 1;
    if (cache) cache.set(uuid, 'k');
    return 'k';
  };
  const { ctx, session } = harness({
    vaultReader: {
      ...base.vaultReader,
      readEntries: async (s, v, rows) => {
        for (const row of rows) await s.openEntryKey(v, row.uuid);
        return { rows, verifiedRows: rows };
      },
    },
    buildEntryMigrateItem: async (s, v, row) => {
      await s.openEntryKey(v, row.uuid);
      return { kind: 'entry', uuid: row.uuid, fields: {}, encrypted_name: 'x' };
    },
    session: {
      openEntryKey,
      withEntryKeyCache: async (run) => {
        cache = new Map();
        try { return await run(); } finally { cache = null; }
      },
    },
  });
  await ctx.vaultMigration.run(session);
  assert.equal(derivations, 1);
});

test('a 400 on one vault abandons it and the pass moves on to the next', async () => {
  const base = harness().globals;
  const refused = Object.assign(new Error('x'), { name: 'VaultApiError', status: 400 });
  const sent = [];
  const two = { vault: 'v', has_stale_metadata: false, has_stale_wrap: true, folders: [], tags: [], entries: [] };
  const { ctx, session, storage } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => [two, { ...two, vault: 'w' }],
      listVaults: async () => [
        { uuid: 'v', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
        { uuid: 'w', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
      ],
      migrateVault: async (uuid) => { sent.push(uuid); if (uuid === 'v') throw refused; return null; },
    },
  });
  const result = await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(sent, ['v', 'w']);
  assert.equal(result.outcome, 'failed');
  assert.equal(result.wrote, true);
  assert.equal(storage.get('vault.migration.failures'), '1');
});

test('a row that fails to build abandons its vault and the pass moves on to the next', async () => {
  const base = harness().globals;
  const sent = [];
  const listed = (uuid) => ({ vault: uuid, has_stale_metadata: false, has_stale_wrap: false, folders: [], tags: [], entries: ['e1'] });
  const { ctx, session, storage } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => [listed('v'), listed('w')],
      listVaults: async () => [
        { uuid: 'v', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
        { uuid: 'w', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
      ],
      listEntries: async (vault) => [{ uuid: 'e1', vault, metadata_sig: 'AQ' }],
      migrateVault: async (uuid) => { sent.push(uuid); return null; },
    },
    buildEntryMigrateItem: async (s, vault, row) => {
      if (vault.uuid === 'v') throw new Error('unknown AEAD');
      return { kind: 'entry', uuid: row.uuid, fields: {}, encrypted_name: 'x' };
    },
  });
  const result = await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(sent, ['w']);
  assert.equal(result.outcome, 'failed');
  assert.equal(result.wrote, true);
  assert.equal(storage.get('vault.migration.failures'), '1');
});

test('an entry in the trash is rewritten with the others', async () => {
  // The trash is a list of its own: an entry read from the live list alone
  // would stay under the superseded algorithm until it was restored.
  const base = harness().globals;
  const sent = [];
  const { ctx, session } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => [{ vault: 'v', has_stale_metadata: false, has_stale_wrap: false, folders: [], tags: [], entries: ['e1', 't1'] }],
      listTrash: async () => [{ uuid: 't1', vault: 'v', metadata_sig: 'AQ' }],
      migrateVault: async (uuid, items) => { sent.push(...Array.from(items, (item) => item.uuid)); return null; },
    },
  });
  await ctx.vaultMigration.run(session);
  assert.deepStrictEqual(sent, ['e1', 't1']);
});

// ---- requests that never answer -------------------------------------------

const unanswered = () => Object.assign(new Error('the vault did not answer'), {
  name: 'VaultApiError', status: 0, unanswered: true,
});

test('a batch left unanswered stops the run and reloads as if it had landed', async () => {
  // It may well have been applied: a page that does not reload would go on
  // showing rows signed under the superseded algorithm.
  const base = harness().globals;
  const { ctx, session } = harness({
    vaultApi: { ...base.vaultApi, migrateVault: async () => { throw unanswered(); } },
  });
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'failed');
  assert.equal(result.wrote, true);
});

test('a listing left unanswered while building stops the run, not just the vault', async () => {
  const base = harness().globals;
  const two = { vault: 'v', has_stale_metadata: false, has_stale_wrap: false, folders: [], tags: [], entries: ['e1'] };
  let listed = 0;
  const { ctx, calls, session } = harness({
    vaultApi: {
      ...base.vaultApi,
      listMigrations: async () => [two, { ...two, vault: 'w' }],
      listVaults: async () => [
        { uuid: 'v', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
        { uuid: 'w', wrapped_key: 'w', hpke_suite: {}, metadata_sig: 'AQ' },
      ],
      listEntries: async () => { listed += 1; throw unanswered(); },
    },
  });
  const result = await ctx.vaultMigration.run(session);
  assert.equal(result.outcome, 'failed');
  assert.equal(listed, 1);
  assert.deepStrictEqual(calls, []);
});
