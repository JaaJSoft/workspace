// The container's public header is the only thing a reader has before it can
// derive anything, so its layout is the format. These offsets are the ones
// docs/vault/CRYPTO.md publishes.
const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');
const { zoneGlobals } = require('../../../common/tests/js/zone');

const SCRIPT = 'workspace/vault/ui/static/vault/ui/js/vault_archive.js';

function withCrypto(overrides = {}) {
  const V = Object.assign({
    CURRENT_SUITE: { kdf: { params: { v: '1.3', m: 65536, t: 3, p: 2 } } },
    KDF_HKDF_SHA256: 0x01,
    randomBytes: (count) => new Uint8Array(count).fill(0xab),
    deriveArchiveKey: async () => new Uint8Array(32).fill(1),
    cborSizeBound: () => 8,
    encodeCbor: (tree, arena) => { arena[0] = 0xa0; return arena.subarray(0, 1); },
    seal: async () => new Uint8Array([9, 9, 9]),
  }, overrides);
  return loadScript(SCRIPT, { vaultCrypto: V });
}

test('the public header is 50 bytes and starts with the magic', () => {
  const ctx = withCrypto();
  const header = ctx.vaultArchive.encodeHeader({
    salt: new Uint8Array(32).fill(5), params: { m: 65536, t: 3, p: 2 },
  });
  assert.equal(header.length, 50);
  assert.equal(Buffer.from(header.slice(0, 7)).toString('ascii'), 'VLTARCH');
  assert.equal(header[7], 0x01, 'container version');
  assert.equal(header[8], 0x01, 'kdf id: argon2id');
});

test('the header carries the Argon2 parameters big-endian', () => {
  const ctx = withCrypto();
  const header = ctx.vaultArchive.encodeHeader({
    salt: new Uint8Array(32), params: { m: 65536, t: 3, p: 2 },
  });
  const view = new DataView(header.buffer, header.byteOffset, header.byteLength);
  assert.equal(view.getUint32(9, false), 65536);
  assert.equal(view.getUint32(13, false), 3);
  assert.equal(header[17], 2);
});

test('the header carries the salt at offset 18', () => {
  const ctx = withCrypto();
  const salt = Uint8Array.from({ length: 32 }, (_, i) => i);
  const header = ctx.vaultArchive.encodeHeader({ salt, params: { m: 65536, t: 3, p: 2 } });
  assert.deepStrictEqual(Array.from(header.slice(18, 50)), Array.from(salt));
});

test('the whole public header is the associated data of the seal', async () => {
  // Not decoration: it turns a flipped byte into "this archive has been
  // altered" instead of "wrong passphrase", which is the difference between
  // a user who retypes forever and one who knows the file is broken.
  let seenAd = null;
  const ctx = withCrypto({
    seal: async (key, plaintext, associatedData) => {
      seenAd = associatedData;
      return new Uint8Array([1]);
    },
  });
  const bytes = await ctx.vaultArchive.buildArchive({
    tree: { format: 'vault-archive' }, passphrase: 'x',
  });
  assert.equal(seenAd.length, 50);
  assert.deepStrictEqual(Array.from(seenAd), Array.from(bytes.slice(0, 50)));
});

test('the payload is sealed with the HKDF kdf id and key version zero', async () => {
  // A kdf id left on its default claims a derivation that never happened,
  // and the vector would freeze the claim.
  let seenOptions = null;
  const ctx = withCrypto({
    seal: async (key, plaintext, ad, options) => {
      seenOptions = options;
      return new Uint8Array([1]);
    },
  });
  await ctx.vaultArchive.buildArchive({ tree: {}, passphrase: 'x' });
  assert.equal(seenOptions.kdfId, 0x01);
  assert.equal(seenOptions.keyVersion, 0);
});

test('the encoded tree is wiped once it has been sealed', async () => {
  // The whole account in one contiguous buffer, and the largest single copy
  // of it that exists. The strings inside the tree cannot be wiped - a JS
  // string is immutable - so this buffer is the part that can be.
  let arena = null;
  let seenDuringSeal = null;
  const ctx = withCrypto({
    cborSizeBound: () => 4,
    encodeCbor: (tree, buffer) => { arena = buffer; buffer.set([1, 2, 3, 4]); return buffer; },
    seal: async (key, bytes) => {
      seenDuringSeal = Array.from(bytes);
      return new Uint8Array([9]);
    },
  });
  await ctx.vaultArchive.buildArchive({ tree: {}, passphrase: 'x' });
  // Read during the seal, or the assertion below would also pass on a writer
  // that sealed four zero bytes.
  assert.deepStrictEqual(seenDuringSeal, [1, 2, 3, 4]);
  assert.deepStrictEqual(Array.from(arena), [0, 0, 0, 0]);
});

test('the tree is encoded into an arena sized by the bound, not into cbor-x', async () => {
  // cbor-x grows its own buffer by copying into a larger one and abandoning
  // the old: every buffer it grows past keeps a prefix of the account nobody
  // can wipe. The arena is what keeps the encoding in one place.
  let sizedFor = null;
  let handed = null;
  const tree = { vaults: [] };
  const ctx = withCrypto({
    cborSizeBound: (value) => { sizedFor = value; return 16; },
    encodeCbor: (value, buffer) => { handed = buffer; return buffer.subarray(0, 1); },
  });
  await ctx.vaultArchive.buildArchive({ tree: tree, passphrase: 'x' });
  assert.equal(sizedFor, tree, 'the bound was not computed from the tree');
  assert.equal(handed.length, 16, 'the encoder was not handed the arena the bound sized');
});

test('a seal that throws still wipes the encoded tree', async () => {
  let arena = null;
  const ctx = withCrypto({
    cborSizeBound: () => 4,
    encodeCbor: (tree, buffer) => { arena = buffer; buffer.set([1, 2, 3, 4]); return buffer; },
    seal: async () => { throw new Error('nope'); },
  });
  await assert.rejects(() => ctx.vaultArchive.buildArchive({ tree: {}, passphrase: 'x' }));
  assert.deepStrictEqual(Array.from(arena), [0, 0, 0, 0]);
});

test('an encoder that throws still wipes the derived key and the arena', async () => {
  const key = new Uint8Array(32).fill(7);
  let arena = null;
  const ctx = withCrypto({
    deriveArchiveKey: async () => key,
    cborSizeBound: () => 4,
    encodeCbor: (tree, buffer) => {
      arena = buffer;
      buffer.set([1, 2]);
      throw new Error('unencodable');
    },
  });
  await assert.rejects(() => ctx.vaultArchive.buildArchive({ tree: {}, passphrase: 'x' }));
  assert.deepStrictEqual(Array.from(key), new Array(32).fill(0));
  assert.deepStrictEqual(Array.from(arena), [0, 0, 0, 0]);
});

test('the filename carries the day of the export where its owner lives', () => {
  // 09:00 on December 26 in Auckland, 15:00 on December 25 in New York.
  const exported = new Date('2026-12-25T20:00:00Z');
  const filename = (zone) =>
    loadScript(SCRIPT, { vaultCrypto: {}, ...zoneGlobals(zone) }).vaultArchive.archiveFilename(exported);
  assert.equal(filename('Pacific/Auckland'), 'vault-export-2026-12-26.vaultarchive');
  assert.equal(filename('America/New_York'), 'vault-export-2026-12-25.vaultarchive');
});
