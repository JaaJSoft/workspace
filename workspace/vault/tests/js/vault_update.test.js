// Rewriting a vault's metadata. The request carries what changes and the
// signature covers the whole vault, so what is pinned here is that the two
// describe the same vault once the server has laid the request over the row
// it holds - a mismatch is a write refused, or a row the account can no
// longer verify.
const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const VAULT = {
  uuid: 'v-1',
  name: 'Personnel',
  icon: 'lock',
  color: 'primary',
  is_favorite: false,
  key_version: 1,
  wrapped_key: 'AQ',
  encrypted_description: '',
  metadata_sig: 'AQ',
};

function build(changes, overrides = {}) {
  const signed = [];
  const sealed = [];
  const ctx = loadScripts([
    'workspace/vault/ui/static/vault/ui/js/vault_reader.js',
    'workspace/vault/ui/static/vault/ui/js/vault_update.js',
    'workspace/vault/ui/static/vault/ui/js/vault_resign.js',
  ], {
    TextEncoder: globalThis.TextEncoder,
    vaultCrypto: {
      toBase64Url: () => 'sealed',
      seal: async (key, bytes) => {
        sealed.push(new TextDecoder().decode(bytes));
        return new Uint8Array(4);
      },
      KDF_HKDF_SHA256: 0x01,
      AD: { vaultFieldAd: (uuid, field) => `${uuid}|${field}` },
      vaultMetadataPayload: (fields) => fields,
      // 'CQ' is a signature whose first byte names suite 9, the one refused.
      fromBase64Url: (value) => Uint8Array.of(value === 'CQ' ? 9 : 1),
      mayResign: (id) => id !== 9,
      ...overrides.crypto,
    },
  });
  const session = {
    accountUuid: () => 'account-1',
    openVaultKey: async () => new Uint8Array(32),
    sign: async (payload) => {
      signed.push(payload);
      return 'signature';
    },
    ...overrides.session,
  };
  return ctx
    .buildVaultUpdateRequest(session, overrides.vault || VAULT, changes)
    .then((body) => ({ body, signed, sealed }));
}

test('a rename seals the new name and signs it', async () => {
  const { body, signed, sealed } = await build({ name: 'Travail' });
  assert.deepStrictEqual(Array.from(sealed), ['Travail']);
  assert.equal(body.encrypted_name, 'sealed');
  assert.equal(signed[0].encrypted_name, 'sealed');
});

test('the signed payload describes the values the request carries', async () => {
  // The one failure this file exists to prevent: a body saying one thing and
  // a signature covering another leaves a row nothing can verify.
  const { body, signed } = await build({ icon: 'briefcase', color: 'info' });
  assert.equal(body.icon, 'briefcase');
  assert.equal(body.color, 'info');
  assert.equal(body.icon, signed[0].icon);
  assert.equal(body.color, signed[0].color);
  assert.equal(body.encrypted_name, signed[0].encrypted_name);
});

test('an unchanged field is signed as the vault stores it and left out of the request', async () => {
  // The server lays the request over its row before it verifies: a field
  // left out is read from there, so the signature has to cover that value.
  const { body, signed } = await build({ is_favorite: true });
  assert.equal(body.is_favorite, true);
  assert.equal('icon' in body, false);
  assert.equal('color' in body, false);
  assert.equal('encrypted_description' in body, false);
  assert.equal(signed[0].icon, 'lock');
  assert.equal(signed[0].color, 'primary');
  assert.equal(signed[0].is_favorite, true);
});

test('a value the signature defaults is sent, so the row comes to match it', async () => {
  // A row with no icon is signed under the default one: left out of the
  // request, the server would verify the signature against the empty value.
  const { body, signed } = await build(
    { is_favorite: true },
    { vault: Object.assign({}, VAULT, { icon: '' }) },
  );
  assert.equal(signed[0].icon, 'lock');
  assert.equal(body.icon, 'lock');
});

test('the payload names the vault owner, never the signer of the moment', async () => {
  // Frozen asymmetry with an entry, whose payload names its signer: in v2 a
  // member signs an entry they do not own, and never a vault.
  const { signed } = await build({ name: 'Travail' });
  assert.equal(signed[0].owner_account_uuid, 'account-1');
  assert.equal(signed[0].vault_uuid, 'v-1');
});

test('the name is sealed under the vault it belongs to', async () => {
  // Associated data is what stops a sealed name being moved to another
  // vault, so it has to name this one.
  let ad = null;
  await build(
    { name: 'Travail' },
    {
      crypto: {
        seal: async (key, bytes, associated) => {
          ad = associated;
          return new Uint8Array(4);
        },
      },
    },
  );
  assert.equal(ad, 'v-1|name');
});

test('changing nothing sends the name sealed again and the two signatures, nothing else', async () => {
  // The name is sealed again on every write, so its ciphertext always
  // changes and the signature with it.
  const { body } = await build();
  assert.deepStrictEqual(
    Object.keys(body).sort(), ['encrypted_name', 'expected_sig', 'metadata_sig'],
  );
});

test('an update names the signature the vault was read with', async () => {
  // What the server writes against: a vault another tab changed since is
  // refused instead of written over.
  const { body } = await build({ is_favorite: true });
  assert.equal(body.expected_sig, VAULT.metadata_sig);
});


test('a description left alone is signed as the ciphertext it already was, and not sent', async () => {
  // Re-sealing an unchanged description would spend a key operation to store
  // the same plaintext under a new nonce, and the signature covers the
  // ciphertext either way.
  const { body, sealed, signed } = await build(
    { name: 'Perso' },
    { vault: Object.assign({}, VAULT, { encrypted_description: 'ct:kept' }) },
  );
  assert.equal('encrypted_description' in body, false);
  assert.equal(signed[0].encrypted_description, 'ct:kept');
  assert.deepStrictEqual(Array.from(sealed), ['Perso']);
});

test('a changed description is re-sealed under its own slot', async () => {
  const { body, sealed, signed } = await build(
    { name: 'Perso', description: 'Everyday logins' },
    { vault: Object.assign({}, VAULT, { encrypted_description: 'ct:old' }) },
  );
  assert.ok(sealed.includes('Everyday logins'));
  assert.equal(signed[0].encrypted_description, body.encrypted_description);
  assert.notEqual(body.encrypted_description, 'ct:old');
});

test('a description cleared to nothing becomes an empty string, not a ciphertext', async () => {
  const { body, sealed } = await build(
    { name: 'Perso', description: '' },
    { vault: Object.assign({}, VAULT, { encrypted_description: 'ct:old' }) },
  );
  assert.equal(body.encrypted_description, '');
  assert.deepStrictEqual(Array.from(sealed), ['Perso']);
});

test('a vault signed under an algorithm marked broken is never re-signed', async () => {
  await assert.rejects(
    build({ is_favorite: true }, { vault: Object.assign({}, VAULT, { metadata_sig: 'CQ' }) }),
    (err) => err.name === 'VaultResignBlocked',
  );
});

test('a vault that could not be read is never signed again', async () => {
  // Its name was emptied on the way in: sealing that would lose the real one,
  // and the signature would vouch for whatever was altered.
  for (const flag of ['tampered', 'unopenable', 'unreadable', 'unsupported']) {
    let opened = 0;
    let signed = 0;
    await assert.rejects(
      build({ is_favorite: true }, {
        vault: { ...VAULT, name: '', [flag]: true },
        session: {
          openVaultKey: async () => { opened += 1; return new Uint8Array(32); },
          sign: async () => { signed += 1; return 'signature'; },
        },
      }),
      (err) => err.name === 'VaultResignBlocked',
      flag,
    );
    assert.deepStrictEqual([opened, signed], [0, 0], flag);
  }
});
