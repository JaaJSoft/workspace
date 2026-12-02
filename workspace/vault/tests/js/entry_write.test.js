// What a written entry carries, and what it signs.
//
// The signature covers the whole record, so this is where a mistake is
// expensive: a payload that omits a field the row stores is a row nobody can
// verify afterwards, including its own author.
const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const VAULT = { uuid: 'v-1', wrapped_key: 'AQ', key_version: 3 };

function builder(overrides = {}) {
  const signed = [];
  const ctx = loadScripts([
    'workspace/vault/ui/static/vault/ui/js/entry_write.js',
    'workspace/vault/ui/static/vault/ui/js/vault_resign.js',
  ], {
    TextEncoder: globalThis.TextEncoder,
    TextDecoder: globalThis.TextDecoder,
    vaultCrypto: {
      toBase64Url: (value) => 'b64:' + new TextDecoder().decode(value),
      // The sealed bytes are the plaintext and the slot, so a test can read
      // which value went into which field without a real cipher.
      seal: async (key, plaintext, ad, options) =>
        new TextEncoder().encode(
          new TextDecoder().decode(plaintext) + '@' + ad + '@kv' + options.keyVersion,
        ),
      AD: { entryFieldAd: (uuid, field) => uuid + '|' + field },
      entryMetadataPayload: (fields) => fields,
      KDF_HKDF_SHA256: 0x01,
      // 'CQ' is a signature whose first byte names suite 9, the one refused.
      fromBase64Url: (value) => Uint8Array.of(value === 'CQ' ? 9 : 1),
      mayResign: (id) => id !== 9,
      ...overrides.crypto,
    },
  });
  const session = {
    accountUuid: () => 'account-1',
    openEntryKey: async () => new Uint8Array(32),
    sign: async (payload) => { signed.push(payload); return 'signature'; },
    ...overrides.session,
  };
  return { ctx, session, signed };
}

const DRAFT = {
  uuid: 'e-1',
  type: 'login',
  folder: null,
  tags: ['t-1'],
  favorite: true,
  name: 'GitHub',
  notes: '',
  values: { username: 'chevron-j', password: 'hunter2' },
  isNew: true,
};

test('every value is sealed under its own field slot', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, DRAFT);
  assert.equal(body.encrypted_name, 'b64:GitHub@e-1|name@kv3');
  assert.equal(body.fields.username, 'b64:chevron-j@e-1|username@kv3');
  assert.equal(body.fields.password, 'b64:hunter2@e-1|password@kv3');
});

test('an empty value removes the field rather than sealing an empty string', async () => {
  // A row keeping an empty ciphertext would still be a row the action
  // endpoint offers to copy a password from.
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(
    session,
    VAULT,
    Object.assign({}, DRAFT, { values: { username: 'jc', password: '' } }),
  );
  assert.deepStrictEqual(Object.keys(body.fields), ['username']);
});

test('the signed payload covers every field the body carries', async () => {
  const { ctx, session, signed } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, DRAFT);
  const payload = signed[0];
  assert.equal(payload.entry_uuid, 'e-1');
  assert.equal(payload.vault_uuid, 'v-1');
  assert.equal(payload.signer_account_uuid, 'account-1');
  assert.equal(payload.entry_type, 'login');
  assert.equal(payload.folder_uuid, null);
  assert.equal(payload.encrypted_name, body.encrypted_name);
  assert.equal(payload.encrypted_notes, body.encrypted_notes);
  assert.equal(payload.is_favorite, true);
  assert.deepStrictEqual(Array.from(payload.tag_uuids), ['t-1']);
  assert.deepStrictEqual({ ...payload.fields }, { ...body.fields });
});

test('the key version signed is the one the fields were sealed under', async () => {
  // A row created after a rotation and signed under the column default would
  // name a generation it was never encrypted with.
  const { ctx, session, signed } = builder();
  await ctx.buildEntryWriteRequest(session, VAULT, DRAFT);
  assert.equal(signed[0].key_version, 3);
});

test('an edit keeps the row version it was read at', async () => {
  const { ctx, session, signed } = builder();
  await ctx.buildEntryWriteRequest(
    session,
    VAULT,
    Object.assign({}, DRAFT, { entryVersion: 4 }),
  );
  assert.equal(signed[0].entry_version, 4);
});

test('notes stay an empty string rather than becoming absent', async () => {
  // Unlike a field, encrypted_notes is a column: there is no "absent" for it
  // to be, and the serializer refuses a missing one.
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, DRAFT);
  assert.equal(body.encrypted_notes, '');
});

// --- notes, carried by a re-signature and owned by an opened draft -----------------------------------------

test('a draft with no notes plaintext keeps the ciphertext it was handed', async () => {
  // The write is a full signed replacement over PUT, so a draft that dropped
  // the notes column would erase stored notes the first time the user renamed
  // an entry - silently, and with no way back.
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    notes: '',
    encryptedNotes: 'ct:notes-as-stored',
  });
  assert.equal(body.encrypted_notes, 'ct:notes-as-stored');
});

test('typed notes are sealed and replace the carried ciphertext', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    notes: 'a recovery hint',
    encryptedNotes: 'ct:notes-as-stored',
  });
  assert.equal(body.encrypted_notes, 'b64:a recovery hint@e-1|notes@kv3');
});

test('an opened draft with emptied notes writes empty notes', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    notesOpened: true,
    notes: '',
    encryptedNotes: 'old',
  });
  assert.equal(body.encrypted_notes, '');
});

test('an opened draft seals its notes under the notes slot', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    notesOpened: true,
    notes: 'PIN 1234',
    encryptedNotes: 'old',
  });
  assert.equal(body.encrypted_notes, 'b64:PIN 1234@e-1|notes@kv3');
});

test('an opened draft does not count notes as carried for the key version guard', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    notesOpened: true,
    notes: '',
    encryptedNotes: 'old',
    keyVersion: 2,
  });
  assert.equal(body.encrypted_notes, '');
});

test('a draft that never opened its notes still carries them', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    notes: '',
    encryptedNotes: 'old',
  });
  assert.equal(body.encrypted_notes, 'old');
});

test('an entry that never had notes writes an empty column', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, { ...DRAFT, notes: '' });
  assert.equal(body.encrypted_notes, '');
});

test('a field the form never opened survives the write', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    values: { username: 'ada' },
    // The row holds a totp the dialog does not edit. Rebuilding `fields` from
    // `values` alone would drop it, and the drop is silent: the record still
    // verifies, because it is re-signed without the field.
    carriedFields: { totp: 'ct:totp' },
    keyVersion: VAULT.key_version,
  });
  assert.equal(body.fields.totp, 'ct:totp');
  assert.ok(body.fields.username, 'the edited field is still written');
});

test('an edited field wins over the carried ciphertext', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    values: { password: 'typed' },
    carriedFields: { password: 'ct:stale' },
    keyVersion: VAULT.key_version,
  });
  assert.notEqual(body.fields.password, 'ct:stale');
});

test('an emptied field is removed even when it was carried', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    values: { totp: '' },
    carriedFields: { totp: 'ct:totp' },
    keyVersion: VAULT.key_version,
  });
  assert.ok(!('totp' in body.fields), 'clearing a field must beat carrying it');
});

test('carrying a ciphertext sealed under another key version is refused', async () => {
  const { ctx, session } = builder();
  await assert.rejects(
    ctx.buildEntryWriteRequest(session, VAULT, {
      ...DRAFT,
      values: { username: 'ada' },
      carriedFields: { totp: 'ct:totp' },
      keyVersion: VAULT.key_version - 1,
    }),
    /key version/i,
  );
});

test('carrying a notes ciphertext sealed under another key version is refused', async () => {
  // An entry with notes but no unedited field slot still carries
  // encryptedNotes unchecked - the same silent, unrecoverable corruption the
  // carriedFields guard exists to prevent, just for the one field that is a
  // column instead of a slot.
  const { ctx, session } = builder();
  await assert.rejects(
    ctx.buildEntryWriteRequest(session, VAULT, {
      ...DRAFT,
      values: { username: 'ada' },
      notes: '',
      encryptedNotes: 'ct:notes-as-stored',
      keyVersion: VAULT.key_version - 1,
    }),
    /key version/i,
  );
});

test('the signed payload covers the carried field', async () => {
  const { ctx, session, signed } = builder();
  await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    values: { username: 'ada' },
    carriedFields: { totp: 'ct:totp' },
    keyVersion: VAULT.key_version,
  });
  assert.equal(signed[0].fields.totp, 'ct:totp');
});

test('a vault with no explicit key version still accepts a carried field at version 1', async () => {
  // Both sides of the guard must fall back to the same default. Comparing a
  // defaulted draft version against a raw, possibly-undefined vault version
  // would refuse a write neither side actually disagrees about.
  const { ctx, session } = builder();
  const vaultWithNoVersion = { uuid: 'v-2', wrapped_key: 'AQ' };
  const body = await ctx.buildEntryWriteRequest(session, vaultWithNoVersion, {
    ...DRAFT,
    values: { username: 'ada' },
    carriedFields: { totp: 'ct:totp' },
    keyVersion: 1,
  });
  assert.equal(body.fields.totp, 'ct:totp');
});

test('a rejected carry names the draft version and the vault version, not the same number twice', async () => {
  const { ctx, session } = builder();
  await assert.rejects(
    ctx.buildEntryWriteRequest(session, VAULT, {
      ...DRAFT,
      values: { username: 'ada' },
      carriedFields: { totp: 'ct:totp' },
      keyVersion: 1,
    }),
    (err) => {
      assert.equal(err.message, 'cannot carry fields sealed under key version 1 into 3');
      return true;
    },
  );
});

test('the signed key version is the vault key version when the draft agrees with it', async () => {
  const { ctx, session, signed } = builder();
  await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    keyVersion: VAULT.key_version,
  });
  assert.equal(signed[0].key_version, VAULT.key_version);
});

test('a stale key version remembered on the draft never relabels the write', async () => {
  // No carried fields here, so the guard has nothing to refuse - this isolates
  // the label from the guard. openEntryKey always derives the sealing key from
  // the vault's current wrapped key, so the record must be signed under the
  // vault's key version, not whatever the draft happened to remember from
  // before a rotation.
  const { ctx, session, signed } = builder();
  await ctx.buildEntryWriteRequest(session, VAULT, {
    ...DRAFT,
    keyVersion: 1,
  });
  assert.equal(signed[0].key_version, VAULT.key_version);
});

test('a draft with no key version at all still signs under the vault key version', async () => {
  const { ctx, session, signed } = builder();
  await ctx.buildEntryWriteRequest(session, VAULT, { ...DRAFT });
  assert.equal(signed[0].key_version, VAULT.key_version);
});

// Against the real bundle: a write re-seals what it edits under the current
// format and carries the rest byte for byte, so one entry ends up holding both
// formats - and the reader has to open each under the same key.
test('a carried format 1 field and a freshly sealed one both open through the reader', async () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');
  const { loadScripts } = require('../../../common/tests/js/loader');
  const ctx = loadScripts(
    [
      'workspace/vault/ui/static/vault/ui/js/vendor/vault-crypto.js',
      'workspace/vault/ui/static/vault/ui/js/entry_write.js',
      'workspace/vault/ui/static/vault/ui/js/vault_resign.js',
      'workspace/vault/ui/static/vault/ui/js/vault_reader.js',
    ],
    {
      crypto: globalThis.crypto,
      TextEncoder: globalThis.TextEncoder,
      TextDecoder: globalThis.TextDecoder,
      btoa: globalThis.btoa,
      atob: globalThis.atob,
      __vectorsText: fs.readFileSync(
        path.join(__dirname, '..', 'crypto_vectors.json'), 'utf8'
      ),
    },
  );
  const V = ctx.vaultCrypto;
  const frozen = vm.runInContext('JSON.parse(__vectorsText)', ctx)
    .aead.find((entry) => entry.id === 'format-1-aes-256-gcm');
  const entryUuid = frozen.context_body.split('|')[1];
  const vault = {
    uuid: '0192f3a4-2222-7d8e-9f01-23456789abcd',
    wrapped_key: 'AQ',
    hpke_suite: V.CURRENT_SUITE.hpke,
    key_version: frozen.key_version,
  };
  const session = {
    accountUuid: () => 'account-1',
    sign: async () => 'signature',
    openEntryKey: async (row, uuid) => {
      assert.equal(row, vault, 'the entry key is opened from the vault row itself');
      assert.equal(uuid, entryUuid);
      return V.importAeadKey(V.fromBase64Url(frozen.key_b64));
    },
  };

  const body = await ctx.buildEntryWriteRequest(session, vault, {
    uuid: entryUuid,
    type: 'login',
    name: 'GitHub',
    values: { username: 'ada' },
    carriedFields: { password: frozen.expected_wire_b64 },
    keyVersion: frozen.key_version,
    isNew: false,
    // Signature suite 1, which the bundle may re-sign.
    storedSig: 'AQ',
  });
  assert.equal(body.fields.password, frozen.expected_wire_b64);
  assert.equal(V.fromBase64Url(body.fields.password)[0], 1);
  assert.equal(V.fromBase64Url(body.fields.username)[0], V.CURRENT_SUITE.formatVersion);

  const row = {
    uuid: entryUuid,
    encrypted_name: body.encrypted_name,
    fields: body.fields,
  };
  assert.equal(await ctx.vaultReader.openField(session, vault, row, 'password'), frozen.plaintext);
  assert.equal(await ctx.vaultReader.openField(session, vault, row, 'username'), 'ada');
  assert.equal(await ctx.vaultReader.openField(session, vault, row, 'name'), 'GitHub');
});

// --- a signature algorithm marked broken ------------------------------------

const STORED_ROW = {
  uuid: 'e-1',
  type: 'login',
  folder: null,
  tags: [],
  is_favorite: false,
  encrypted_name: 'ct:name',
  encrypted_notes: '',
  key_version: 3,
  entry_version: 1,
  metadata_sig: 'CQ',
  fields: {},
};

test('a re-signature refuses a row signed under an algorithm marked broken', async () => {
  const { ctx, session, signed } = builder();
  await assert.rejects(
    ctx.buildEntryResignRequest(session, VAULT, STORED_ROW, { is_favorite: true }),
    (err) => err.name === 'VaultResignBlocked',
  );
  assert.equal(signed.length, 0);
});

test('an edit refuses to replace a row signed under an algorithm marked broken', async () => {
  const { ctx, session, signed } = builder();
  await assert.rejects(
    ctx.buildEntryWriteRequest(session, VAULT, Object.assign({}, DRAFT, { isNew: false, storedSig: 'CQ' })),
    (err) => err.name === 'VaultResignBlocked',
  );
  assert.equal(signed.length, 0);
});

test('an edit of a row under a current algorithm is signed', async () => {
  const { ctx, session, signed } = builder();
  await ctx.buildEntryWriteRequest(session, VAULT, Object.assign({}, DRAFT, { isNew: false, storedSig: 'AQ' }));
  assert.equal(signed.length, 1);
});

test('an edit that carries no stored signature is refused rather than written unchecked', async () => {
  const { ctx, session, signed } = builder();
  await assert.rejects(
    ctx.buildEntryWriteRequest(session, VAULT, Object.assign({}, DRAFT, { isNew: false })),
    (err) => err.name === 'VaultResignBlocked',
  );
  assert.equal(signed.length, 0);
});

test('a draft that does not say it is new is checked as an edit', async () => {
  const { ctx, session, signed } = builder();
  const draft = Object.assign({}, DRAFT);
  delete draft.isNew;
  await assert.rejects(
    ctx.buildEntryWriteRequest(session, VAULT, draft),
    (err) => err.name === 'VaultResignBlocked',
  );
  assert.equal(signed.length, 0);
});

// --- what travels ------------------------------------------------------------

test('a new entry names itself and its vault', async () => {
  // The browser mints the uuid: the entry key is derived from it before the
  // request exists, so the server cannot be the one to choose it.
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, DRAFT);
  assert.equal(body.uuid, 'e-1');
  assert.equal(body.vault, 'v-1');
});

test('an edit is addressed by its URL and carries every signed attribute', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(
    session, VAULT, Object.assign({}, DRAFT, { isNew: false, storedSig: 'AQ' }),
  );
  assert.deepStrictEqual(Object.keys(body).sort(), [
    'encrypted_name',
    'encrypted_notes',
    'expected_sig',
    'fields',
    'folder',
    'is_favorite',
    'metadata_sig',
    'tags',
    'type',
  ]);
  // The row the edit was made from: the server refuses it once that changed.
  assert.equal(body.expected_sig, 'AQ');
});

test('a new entry names no row it was made from', async () => {
  const { ctx, session } = builder();
  const body = await ctx.buildEntryWriteRequest(session, VAULT, DRAFT);
  assert.equal('expected_sig' in body, false);
});

const SIGNED_ROW = Object.assign({}, STORED_ROW, {
  metadata_sig: 'AQ',
  folder: 'f-1',
  tags: ['t-1'],
  fields: { password: 'ct:password', username: 'ct:username' },
});

test('a re-signature sends what it changes and the two signatures, nothing else', async () => {
  // The server lays the body over the row it holds: sending the rest would
  // be sending a second copy to disagree with. `expected_sig` is the
  // signature the row was read with, which the server writes against.
  const { ctx, session } = builder();
  const favorite = await ctx.buildEntryResignRequest(session, VAULT, SIGNED_ROW, { is_favorite: true });
  const moved = await ctx.buildEntryResignRequest(session, VAULT, SIGNED_ROW, { folder: null });
  const tagged = await ctx.buildEntryResignRequest(session, VAULT, SIGNED_ROW, { tags: ['t-1', 't-2'] });

  const signatures = { expected_sig: 'AQ', metadata_sig: 'signature' };
  assert.deepStrictEqual({ ...favorite }, { is_favorite: true, ...signatures });
  assert.deepStrictEqual({ ...moved }, { folder: null, ...signatures });
  assert.deepStrictEqual(
    { ...tagged, tags: Array.from(tagged.tags) },
    { tags: ['t-1', 't-2'], ...signatures },
  );
});

test('a re-signature still covers the whole entry as it will be stored', async () => {
  const { ctx, session, signed } = builder();
  await ctx.buildEntryResignRequest(session, VAULT, SIGNED_ROW, { is_favorite: true });

  const payload = signed[0];
  assert.equal(payload.entry_uuid, 'e-1');
  assert.equal(payload.vault_uuid, 'v-1');
  assert.equal(payload.is_favorite, true);
  assert.equal(payload.folder_uuid, 'f-1');
  assert.deepStrictEqual(Array.from(payload.tag_uuids), ['t-1']);
  assert.equal(payload.encrypted_name, 'ct:name');
  assert.deepStrictEqual(
    { ...payload.fields }, { password: 'ct:password', username: 'ct:username' },
  );
});

test('a re-signature reads the fields as the map the server lists them in', async () => {
  // The row is used as it was listed: a field the signature left out would
  // be refused, since the server verifies against every field it stores.
  const { ctx, session, signed } = builder();
  await ctx.buildEntryResignRequest(session, VAULT, SIGNED_ROW, { folder: null });
  assert.deepStrictEqual(Object.keys(signed[0].fields).sort(), ['password', 'username']);
});
