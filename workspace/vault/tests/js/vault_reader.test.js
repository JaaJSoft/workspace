// What the listing is allowed to open, and what happens to a row that does
// not verify. Both are security properties, so both are pinned here rather
// than left to the browser walk to notice.
const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const VAULT = { uuid: 'v-1', wrapped_key: 'AQ' };

const ROW = {
  uuid: 'e-1',
  vault: 'v-1',
  type: 'login',
  folder: null,
  tags: ['t-1'],
  is_favorite: true,
  encrypted_name: 'ct:name',
  encrypted_notes: '',
  key_version: 1,
  entry_version: 1,
  metadata_sig: 'sig',
  deleted_at: null,
  updated_at: '2026-08-27',
  created_at: '2026-07-12',
  fields: { username: 'ct:username', password: 'ct:password', totp: 'ct:totp' },
};

function reader(overrides = {}) {
  const opened = [];
  const verified = [];
  const ctx = loadScript('workspace/vault/ui/static/vault/ui/js/vault_reader.js', {
    TextDecoder: globalThis.TextDecoder,
    TextEncoder: globalThis.TextEncoder,
    vaultCrypto: {
      fromBase64Url: (value) => value,
      // The plaintext is the associated data, so a test can see which slot a
      // value was opened under without a real cipher.
      open: async (key, ciphertext, ad) => {
        opened.push(ad);
        return new TextEncoder().encode('open:' + ad);
      },
      AD: {
        entryFieldAd: (uuid, field) => `${uuid}|${field}`,
        folderFieldAd: (uuid, field) => `folder:${uuid}|${field}`,
        tagFieldAd: (uuid, field) => `tag:${uuid}|${field}`,
      },
      entryMetadataPayload: (fields) => fields,
      folderMetadataPayload: (fields) => fields,
      tagMetadataPayload: (fields) => fields,
      ...overrides.crypto,
    },
  });
  const session = {
    accountUuid: () => 'account-1',
    openEntryKey: async () => new Uint8Array(32),
    openVaultKey: async () => new Uint8Array(32),
    verifyRecord: async (payload, sig, type) => { verified.push([payload, type]); },
    ...overrides.session,
  };
  return { ctx, session, opened, verified };
}

test('a listing opens the name and the login, and nothing else', async () => {
  // The rule the whole screen rests on: a page sitting open holds no secret
  // in component state, so a password never reaches it at load.
  const { ctx, session, opened } = reader();
  const { rows } = await ctx.vaultReader.readEntries(session, VAULT, [ROW]);
  assert.deepStrictEqual(Array.from(opened), ['e-1|name', 'e-1|username']);
  assert.equal(rows[0].name, 'open:e-1|name');
  assert.equal(rows[0].username, 'open:e-1|username');
  assert.ok(!('password' in rows[0]));
});

test('the row says which fields it carries without opening them', async () => {
  // What lets the browser tell a login holding an authenticator key from one
  // that does not, which is what the action endpoint keys its answer on.
  const { ctx, session } = reader();
  const { rows } = await ctx.vaultReader.readEntries(session, VAULT, [ROW]);
  assert.deepStrictEqual(Array.from(rows[0].fieldIds), ['username', 'password', 'totp']);
});

test('a row is verified before anything is opened', async () => {
  const order = [];
  const { ctx, session } = reader({
    session: {
      verifyRecord: async () => { order.push('verify'); },
      openEntryKey: async () => { order.push('key'); return new Uint8Array(32); },
    },
  });
  await ctx.vaultReader.readEntries(session, VAULT, [ROW]);
  assert.deepStrictEqual(Array.from(order), ['verify', 'key']);
});

test('the signed payload names the signer, not the vault owner', async () => {
  const { ctx, session, verified } = reader();
  await ctx.vaultReader.readEntries(session, VAULT, [ROW]);
  assert.equal(verified[0][0].signer_account_uuid, 'account-1');
  assert.equal(verified[0][1], 'entry-metadata');
});

test('a row whose signature fails leaves the listing and is counted', async () => {
  // Not a partial render and not a name shown "to help identify it": the
  // count is all that may be said about it.
  const { ctx, session } = reader({
    session: {
      verifyRecord: async (payload) => {
        if (payload.entry_uuid === 'e-1') throw new Error('bad signature');
      },
    },
  });
  const second = { ...ROW, uuid: 'e-2' };
  const result = await ctx.vaultReader.readEntries(session, VAULT, [ROW, second]);
  assert.equal(result.tamperedCount, 1);
  assert.deepStrictEqual(Array.from(result.rows.map((r) => r.uuid)), ['e-2']);
});

test('readEntries returns the raw rows that verified, and only those', async () => {
  const { ctx, session } = reader({
    session: {
      verifyRecord: async (payload) => {
        if (payload.entry_uuid === 'bad') throw new Error('bad signature');
      },
    },
  });
  const rows = [{ ...ROW, uuid: 'good' }, { ...ROW, uuid: 'bad' }];
  const result = await ctx.vaultReader.readEntries(session, VAULT, rows);
  assert.deepStrictEqual(Array.from(result.verifiedRows, (r) => r.uuid), ['good']);
  assert.strictEqual(result.verifiedRows[0], rows[0]);
});

test('one unreadable row does not cost the others their listing', async () => {
  const { ctx, session } = reader({
    crypto: {
      open: async (key, ciphertext, ad) => {
        if (ad === 'e-1|name') throw new Error('cannot open');
        return new TextEncoder().encode('open:' + ad);
      },
    },
  });
  const result = await ctx.vaultReader.readEntries(session, VAULT, [ROW, { ...ROW, uuid: 'e-2' }]);
  assert.equal(result.tamperedCount, 1);
  assert.equal(result.rows.length, 1);
});

test('a row the build cannot read is counted apart from a tampered one', async () => {
  const { ctx, session } = reader({
    session: {
      verifyRecord: async (payload) => {
        if (payload.entry_uuid === 'e-2') {
          const err = new Error('unsupported signature 9');
          err.name = 'UnsupportedAlgorithmError';
          throw err;
        }
        if (payload.entry_uuid === 'e-3') throw new Error('signature does not verify');
      },
    },
  });
  const rows = [ROW, { ...ROW, uuid: 'e-2' }, { ...ROW, uuid: 'e-3' }];
  const result = await ctx.vaultReader.readEntries(session, VAULT, rows);
  assert.equal(result.rows.length, 1);
  assert.equal(result.unsupportedCount, 1);
  assert.equal(result.tamperedCount, 1);
});

test('a lock is not tampering', async () => {
  // Reporting an idle timeout as a forged signature would tell the user to
  // distrust a vault that merely closed.
  const { ctx, session } = reader({
    session: {
      verifyRecord: async () => {
        const err = new Error('locked');
        err.reason = 'locked';
        throw err;
      },
    },
  });
  await assert.rejects(
    () => ctx.vaultReader.readEntries(session, VAULT, [ROW]),
    (err) => err.reason === 'locked',
  );
});

test('a field is opened on demand, under its own slot', async () => {
  const { ctx, session, opened } = reader();
  const value = await ctx.vaultReader.openField(session, VAULT, ROW, 'password');
  assert.equal(value, 'open:e-1|password');
  assert.deepStrictEqual(Array.from(opened), ['e-1|password']);
});

test('asking for a field the row does not carry opens nothing', async () => {
  const { ctx, session, opened } = reader();
  const value = await ctx.vaultReader.openField(session, VAULT, ROW, 'uri');
  assert.equal(value, '');
  assert.deepStrictEqual(Array.from(opened), []);
});

test('folders and tags are verified and named the same way', async () => {
  const { ctx, session, verified } = reader();
  const folders = await ctx.vaultReader.readFolders(session, VAULT, [
    { uuid: 'f-1', vault: 'v-1', parent: null, encrypted_name: 'ct', position: 0, metadata_sig: 'sig' },
  ]);
  const tags = await ctx.vaultReader.readTags(session, VAULT, [
    { uuid: 't-1', vault: 'v-1', encrypted_name: 'ct', color: '#22c55e', metadata_sig: 'sig' },
  ]);
  assert.equal(folders.rows[0].name, 'open:folder:f-1|name');
  assert.equal(tags.rows[0].name, 'open:tag:t-1|name');
  assert.equal(tags.rows[0].color, '#22c55e');
  assert.deepStrictEqual(
    Array.from(verified.map((entry) => entry[1])),
    ['folder-metadata', 'tag-metadata'],
  );
});

// --- a vault's own metadata ------------------------------------------------

const VAULT_ROW = {
  uuid: 'v-1',
  owner_account_uuid: 'account-1',
  encrypted_name: 'ct:name',
  encrypted_description: 'ct:description',
  icon: 'briefcase',
  color: 'info',
  key_version: 1,
  is_favorite: true,
  metadata_sig: 'sig',
  wrapped_key: 'AQ',
};

function vaultReaderCtx(overrides = {}) {
  const { ctx, session } = reader(overrides);
  const crypto = ctx.vaultCrypto;
  crypto.AD.vaultFieldAd = (uuid, field) => `vault:${uuid}|${field}`;
  crypto.vaultMetadataPayload = (fields) => fields;
  session.verifyVaultMetadata = overrides.verifyVaultMetadata || (async () => {});
  return { ctx, session };
}

test('a vault is verified, then its name and description are opened', async () => {
  const { ctx, session } = vaultReaderCtx();
  const vault = await ctx.vaultReader.readVault(session, VAULT_ROW);
  assert.equal(vault.name, 'open:vault:v-1|name');
  assert.equal(vault.description, 'open:vault:v-1|description');
  // Everything else is in the clear and travels through untouched.
  assert.equal(vault.icon, 'briefcase');
  assert.equal(vault.color, 'info');
  assert.equal(vault.is_favorite, true);
});

test('a vault with no description gets an empty one, never a failed open', async () => {
  // Every vault written before the field was offered stores an empty string,
  // and opening one would throw where nothing is wrong.
  const { ctx, session } = vaultReaderCtx();
  const vault = await ctx.vaultReader.readVault(
    session, Object.assign({}, VAULT_ROW, { encrypted_description: '' })
  );
  assert.equal(vault.description, '');
  assert.equal(vault.name, 'open:vault:v-1|name');
});

test('a vault whose signature fails keeps neither name nor description', async () => {
  const { ctx, session } = vaultReaderCtx({
    verifyVaultMetadata: async () => { throw new Error('forged'); },
  });
  const vault = await ctx.vaultReader.readVault(session, VAULT_ROW);
  assert.equal(vault.tampered, true);
  assert.equal(vault.name, '');
  assert.equal(vault.description, '');
});

test('a vault with no key wrap is unopenable and says nothing about itself', async () => {
  const { ctx, session } = vaultReaderCtx();
  const vault = await ctx.vaultReader.readVault(
    session, Object.assign({}, VAULT_ROW, { wrapped_key: null })
  );
  assert.equal(vault.unopenable, true);
  assert.equal(vault.name, '');
  assert.equal(vault.description, '');
  // Review Focus 4: a missing hpke_suite is not an unknown one - it must
  // never be read as the algorithm this build cannot support.
  assert.equal(!!vault.unsupported, false);
});

test('a vault with no key wrap is unopenable even when its signature fails', async () => {
  // An owner whose identity was deleted keeps a vault a member still holds a
  // key for. Its metadata was signed by the old identity, so it cannot verify
  // against the new one - which is not tampering.
  const { ctx, session } = vaultReaderCtx({
    verifyVaultMetadata: async () => { throw new Error('old identity'); },
  });
  const vault = await ctx.vaultReader.readVault(
    session, Object.assign({}, VAULT_ROW, { wrapped_key: null })
  );
  assert.equal(vault.unopenable, true);
  assert.equal(!!vault.tampered, false);
  assert.equal(vault.name, '');
  assert.equal(vault.description, '');
});

test('a vault whose wrap names an unknown suite is unsupported, never tampered', async () => {
  const { ctx, session } = vaultReaderCtx({
    session: {
      openVaultKey: async () => {
        const err = new Error('unknown suite');
        err.name = 'UnsupportedAlgorithmError';
        throw err;
      },
    },
  });
  const vault = await ctx.vaultReader.readVault(session, VAULT_ROW);
  assert.equal(vault.unsupported, true);
  assert.equal(!!vault.tampered, false);
  assert.equal(vault.name, '');
  assert.equal(vault.description, '');
});

test('a vault whose signature algorithm this build cannot verify is unsupported, never tampered', async () => {
  const { ctx, session } = vaultReaderCtx({
    verifyVaultMetadata: async () => {
      const err = new Error('signature suite 9');
      err.name = 'UnsupportedAlgorithmError';
      throw err;
    },
  });
  const vault = await ctx.vaultReader.readVault(session, VAULT_ROW);
  assert.equal(vault.unsupported, true);
  assert.equal(!!vault.tampered, false);
});

test('the name and the notes open from their own columns, under their own slots', async () => {
  const { ctx, session, opened } = reader();
  const row = { ...ROW, encrypted_notes: 'ct:notes' };
  assert.equal(await ctx.vaultReader.openField(session, VAULT, row, 'notes'), 'open:e-1|notes');
  assert.equal(await ctx.vaultReader.openField(session, VAULT, row, 'name'), 'open:e-1|name');
  assert.deepStrictEqual(Array.from(opened), ['e-1|notes', 'e-1|name']);
});

test('an entry saved without notes opens nothing for them', async () => {
  const { ctx, session, opened } = reader();
  assert.equal(await ctx.vaultReader.openField(session, VAULT, ROW, 'notes'), '');
  assert.deepStrictEqual(Array.from(opened), []);
});

// --- the field map and the two entry lists -----------------------------------

test('the fields a row lists are verified as the map the server sent', async () => {
  // The signature covers every field of the entry: a field left out of the
  // payload would make a sound row read as tampered.
  const { ctx, session, verified } = reader();
  await ctx.vaultReader.readEntries(session, VAULT, [ROW]);
  assert.deepStrictEqual(
    { ...verified[0][0].fields },
    { username: 'ct:username', password: 'ct:password', totp: 'ct:totp' },
  );
});

test('a field the row does not list opens to nothing', async () => {
  const { ctx, session, opened } = reader();
  assert.equal(await ctx.vaultReader.openField(session, VAULT, ROW, 'uri'), '');
  assert.deepStrictEqual(Array.from(opened), []);
});

test('a vault is read from its entries and its trash, the two lists as one', async () => {
  // The trash is a view over rows the page already holds: restoring an entry
  // must not have to reconcile two listings.
  const { ctx, session } = reader();
  const trashed = Object.assign({}, ROW, { uuid: 'e-2', deleted_at: '2026-09-01T00:00:00Z' });
  const asked = [];
  ctx.vaultApi = {
    listFolders: async (uuid) => { asked.push(['folders', uuid]); return []; },
    listTags: async (uuid) => { asked.push(['tags', uuid]); return []; },
    listEntries: async (uuid) => { asked.push(['entries', uuid]); return [ROW]; },
    listTrash: async (uuid) => { asked.push(['trash', uuid]); return [trashed]; },
  };

  const contents = await ctx.vaultReader.readContents(session, VAULT);

  assert.deepStrictEqual(asked, [
    ['folders', VAULT.uuid], ['tags', VAULT.uuid], ['entries', VAULT.uuid], ['trash', VAULT.uuid],
  ]);
  assert.deepStrictEqual(contents.rows.map((row) => row.uuid), ['e-1', 'e-2']);
  assert.deepStrictEqual(
    Array.from(contents.entries.rows, (entry) => [entry.uuid, entry.trashed]),
    [['e-1', false], ['e-2', true]],
  );
});
