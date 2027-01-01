// The unlock sequence, with the cryptography stubbed: what is under test is
// the order of the steps and what survives them. The real primitives are
// pinned by the vectors, and the real sequence by the browser walk in
// tests/e2e/test_unlock_browser.py.
const test = require('node:test');
const assert = require('node:assert');
const vm = require('node:vm');
const { loadScripts } = require('../../../common/tests/js/loader');

const ENVELOPE = {
  uuid: '0192f3a4-1111-7d8e-9f01-23456789abcd',
  kdf_algo: 'argon2id',
  kdf_params: { v: '1.3', m: 65536, t: 3, p: 2 },
  kdf_salt: 'c2FsdA',
  kex_public: 'AQtrZXg',
  // Must decode to exactly what publicKeyFromSeed recomputes below, minus
  // the algorithm prefix: otherwise every unlock in this file fails as a
  // substituted key and the tests prove the opposite of what they claim.
  sig_public: 'Xsigpub',
  wrapped_kex_priv: 'd3JhcHBlZC1rZXg',
  wrapped_sig_priv: 'd3JhcHBlZC1zaWc',
  sig_over_kex_pub: 'AXNpZ25hdHVyZQ',
  state: 'active',
};

function harness(overrides = {}) {
  const calls = [];
  const amk = Uint8Array.from([1, 2, 3, 4]);
  // 32 bytes each: kexPriv is an X25519 scalar and sigSeed an Ed25519 seed,
  // and sigSeed in particular reaches the real (unmocked) pkcs8FromSeed via
  // publicKeyFromSeed - a short fixture would trip its length check before
  // the stubbed crypto.subtle ever runs.
  const kexPriv = Uint8Array.from({ length: 32 }, (_, i) => i + 1);
  const sigSeed = Uint8Array.from({ length: 32 }, (_, i) => i + 33);
  // The decoded recovery key and the opened vault key, tracked the same way:
  // a fixed non-zero fixture so a test can prove the session zeroed the one
  // reference it actually held, not just that a fresh all-zero array exists.
  const secretBytes = Uint8Array.from({ length: 32 }, (_, i) => i + 65);
  const vaultKeyRaw = Uint8Array.from({ length: 32 }, (_, i) => i + 129);
  const storage = new Map();
  // The envelope the fetch stub serves, mutable after the harness is built so
  // a test can edit a field the overrides could not reach.
  const envelope = { ...(overrides.envelope || ENVELOPE) };
  // Every request, as [method, url, parsed body].
  const requests = [];

  const crypto = {
    // The recomputed signing public key. Equal to what the envelope carries
    // unless a test says otherwise.
    subtle: {
      importKey: async () => ({ handle: 'ed25519' }),
      exportKey: async () => ({ x: 'sigpub' }),
    },
  };

  const vaultCrypto = {
    AD: {
      unwrapInfo: () => 'unwrap-info',
      kexPrivAd: (uuid) => `kex:${uuid}`,
      sigPrivAd: (uuid) => `sig:${uuid}`,
      kexPubPayload: (uuid, pub) => `kexpub:${uuid}:${pub}`,
      vaultKeyInfo: (v, r) => `vaultkey:${v}:${r}`,
      vaultMetaInfo: (v) => `vaultmeta:${v}`,
    },
    crockfordDecode: () => secretBytes,
    fromBase64Url: (text) => Uint8Array.from(text, (c) => c.charCodeAt(0)),
    toBase64Url: (bytes) => String.fromCharCode(...bytes),
    equalBytes: (a, b) => String(a) === String(b),
    decodePublicKey: (bytes) => bytes.slice(1),
    assertAccountKdf: () => {},
    decodeCiphertext: () => ({}),
    suiteEntry: () => ({}),
    deriveAmk: async () => { calls.push('deriveAmk'); return amk; },
    hkdf: async () => { calls.push('hkdf'); return Uint8Array.from([13, 14]); },
    open: async (key, raw, ad) => {
      calls.push(`open:${ad}`);
      // What the seal stub produced reads back as the bytes it sealed.
      if (raw.length > 0 && raw[0] === 2) return raw.slice(1);
      // Lets a test fail only the second open (the signing key) while the
      // first (the key-exchange key) still succeeds and lands in kexPriv -
      // the partial-failure shape the wrong-password catch must still cover.
      if (overrides.failOpen && String(ad).startsWith(overrides.failOpen)) {
        throw new Error('tag mismatch');
      }
      if (String(ad).startsWith('kex')) return kexPriv;
      return sigSeed;
    },
    verifyBytes: async () => { calls.push('verifyBytes'); },
    importSigner: async () => { calls.push('importSigner'); return { sign: async () => new Uint8Array(1) }; },
    hpkeRecipient: async () => { calls.push('hpkeRecipient'); return { open: async () => vaultKeyRaw }; },
    canonicalCbor: () => new Uint8Array(2),
    CURRENT_SUITE: { kdf: { algo: 'argon2id', params: { v: '1.3', m: 65536, t: 3, p: 2 } } },
    KDF_DIRECT: 0,
    isCurrent: () => true,
    seal: async (key, plaintext, ad) => { calls.push(`seal:${ad}`); return Uint8Array.from([2, ...plaintext]); },
    ...(overrides.vaultCrypto || {}),
  };

  const ctx = loadScripts(
    [
      'workspace/vault/ui/static/vault/ui/js/api.js',
      'workspace/vault/ui/static/vault/ui/js/account_envelope.js',
      'workspace/vault/ui/static/vault/ui/js/session.js',
    ],
    {
      crypto,
      vaultCrypto,
      TextEncoder: globalThis.TextEncoder,
      getCSRFToken: () => 'csrf',
      localStorage: {
        getItem: (k) => (storage.has(k) ? storage.get(k) : null),
        setItem: (k, v) => storage.set(k, v),
        removeItem: (k) => storage.delete(k),
      },
      document: { addEventListener() {} },
      addEventListener() {},
      setInterval: () => 1,
      clearInterval: () => {},
      Date: globalThis.Date,
      AbortSignal,
      fetch: overrides.fetch || (async (url, init = {}) => {
        const method = init.method || 'GET';
        requests.push([method, url, init.body === undefined ? undefined : JSON.parse(init.body)]);
        // The envelope writes answer 204, as the server does.
        const fallback = method === 'GET' ? 200 : 204;
        const status = overrides.answer ? overrides.answer(method, url) : fallback;
        const isEnvelope = method === 'GET' && url === '/api/v1/vault/account';
        return { ok: status < 400, status, json: async () => (isEnvelope ? envelope : null) };
      }),
      ...overrides.globals,
    }
  );
  return {
    ctx, calls, amk, kexPriv, sigSeed, secretBytes, vaultKeyRaw, storage, envelope, requests,
    session: ctx.vaultSession,
  };
}

const SECRET = 'A'.repeat(53);

// A vault row as the server lists it. The suite is opaque to these stubs.
function vaultRow(uuid) {
  return { uuid, wrapped_key: 'd3JhcHBlZA', hpke_suite: { format: 2 } };
}

test('a session starts locked', () => {
  assert.equal(harness().session.isUnlocked(), false);
});

test('unlocking derives, unwraps both private keys and reports success', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(h.session.isUnlocked(), true);
  assert.deepEqual(h.calls.slice(0, 4), [
    'deriveAmk', 'hkdf',
    'open:kex:0192f3a4-1111-7d8e-9f01-23456789abcd',
    'open:sig:0192f3a4-1111-7d8e-9f01-23456789abcd',
  ]);
});

test('the account master key is zeroed once the unwrap key exists', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.ok(h.amk.every((byte) => byte === 0));
});

test('the private key buffers are zeroed once imported', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.ok(h.kexPriv.every((byte) => byte === 0));
  assert.ok(h.sigSeed.every((byte) => byte === 0));
});

test('a wrong password fails locally, with no request beyond the envelope', async () => {
  let requests = 0;
  const h = harness({
    fetch: async () => { requests += 1; return { ok: true, status: 200, json: async () => ENVELOPE }; },
    vaultCrypto: { open: async () => { throw new Error('tag mismatch'); } },
  });
  await assert.rejects(
    h.session.unlock({ password: 'wrong', secretText: SECRET, remember: false }),
    (err) => err.reason === 'password'
  );
  assert.equal(requests, 1);
  assert.equal(h.session.isUnlocked(), false);
});

test('a failure on the signing key still zeroes the already-unwrapped key exchange key', async () => {
  const h = harness({ failOpen: 'sig' });
  await assert.rejects(
    h.session.unlock({ password: 'wrong', secretText: SECRET, remember: false }),
    (err) => err.reason === 'password'
  );
  assert.ok(h.kexPriv.every((byte) => byte === 0));
});

test('a broken kdf derivation is refused with a defined reason and zeroes what was already derived', async () => {
  const h = harness({ vaultCrypto: { hkdf: async () => { throw new Error('boom'); } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'identity'
  );
  assert.ok(h.amk.every((byte) => byte === 0));
  assert.ok(h.secretBytes.every((byte) => byte === 0));
});

test('a malformed served signing key is refused with a defined reason and zeroes both unwrapped private keys', async () => {
  const h = harness({ vaultCrypto: { decodePublicKey: () => { throw new Error('bad algorithm byte'); } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'substituted-key'
  );
  assert.ok(h.kexPriv.every((byte) => byte === 0));
  assert.ok(h.sigSeed.every((byte) => byte === 0));
  // Never surfaced while the identity it names was never verified.
  assert.equal(h.session.accountUuid(), null);
});

test('a broken signer import is refused with a defined reason and zeroes both unwrapped private keys', async () => {
  const h = harness({ vaultCrypto: { importSigner: async () => { throw new Error('boom'); } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'substituted-key'
  );
  assert.ok(h.kexPriv.every((byte) => byte === 0));
  assert.ok(h.sigSeed.every((byte) => byte === 0));
});

test('a broken key-exchange import is refused with a defined reason and zeroes both unwrapped private keys', async () => {
  const h = harness({ vaultCrypto: { hpkeRecipient: async () => { throw new Error('boom'); } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'substituted-key'
  );
  assert.ok(h.kexPriv.every((byte) => byte === 0));
  assert.ok(h.sigSeed.every((byte) => byte === 0));
});

test('a second unlock that fails after importing keys leaves the live session exactly as it was', async () => {
  // Distinguishes which attempt's signer is actually in use: the default
  // importSigner/hpkeRecipient stubs are indistinguishable across calls, so
  // a bug that let the second (aborted) attempt clobber the live session
  // would otherwise pass unnoticed.
  let importCalls = 0;
  let hpkeCalls = 0;
  const h = harness({
    vaultCrypto: {
      importSigner: async () => {
        importCalls += 1;
        const id = importCalls;
        return { sign: async () => Uint8Array.from([id]) };
      },
      hpkeRecipient: async () => {
        hpkeCalls += 1;
        if (hpkeCalls === 1) return { open: async () => new Uint8Array(0) };
        throw new Error('boom');
      },
    },
  });

  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(h.session.isUnlocked(), true);
  const signatureBefore = await h.session.sign({ v: 1 });

  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'substituted-key'
  );

  // Still unlocked, through the original session - not a TypeError from a
  // nulled-out signer, and not a signature from the aborted attempt's key.
  assert.equal(h.session.isUnlocked(), true);
  const signatureAfter = await h.session.sign({ v: 1 });
  assert.equal(signatureAfter, signatureBefore);
});

test('a broken master-key derivation is refused with a defined reason and zeroes the decoded recovery key', async () => {
  const h = harness({ vaultCrypto: { deriveAmk: async () => { throw new Error('boom'); } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'identity'
  );
  assert.ok(h.secretBytes.every((byte) => byte === 0));
});

test('a mistyped recovery key is refused with its own reason, not identity', async () => {
  const h = harness({ vaultCrypto: { crockfordDecode: () => { throw new Error('invalid crockford input'); } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'recovery-key'
  );
});

test('a crash mapped to a defined reason keeps the original error as its cause', async () => {
  const original = new TypeError('kexPubPayload is not a function');
  const h = harness({ vaultCrypto: { hkdf: async () => { throw original; } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'identity' && err.cause === original
  );
});

test('a substituted signing public key is caught before it is trusted', async () => {
  const h = harness({
    globals: {
      crypto: {
        subtle: {
          importKey: async () => ({}),
          // Not the key the envelope carries.
          exportKey: async () => ({ x: 'other' }),
        },
      },
    },
  });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'substituted-key'
  );
  assert.equal(h.calls.includes('verifyBytes'), false);
  assert.equal(h.session.isUnlocked(), false);
});

test('an attestation under a signature algorithm this build cannot read is unsupported, not a substitution', async () => {
  const unsupported = Object.assign(new Error('unsupported signature 9'), {
    name: 'UnsupportedAlgorithmError',
  });
  const h = harness({ vaultCrypto: { verifyBytes: async () => { throw unsupported; } } });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'unsupported' && err.cause === unsupported
  );
});

test('the attestation is verified after the key comparison, never before', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.ok(h.calls.indexOf('verifyBytes') > h.calls.indexOf('open:sig:0192f3a4-1111-7d8e-9f01-23456789abcd'));
});

test('the attestation is verified against the recomputed key, never the served one', async () => {
  // Byte-identical to what publicKeyFromSeed recomputes (so the equality
  // check still passes and unlock proceeds), but tagged so a swap of
  // sigPublicRaw for the untrusted served value is observable even though
  // the two are indistinguishable by content alone.
  const servedKey = Object.assign(Uint8Array.from([115, 105, 103, 112, 117, 98]), { fromServer: true });
  let verifyBytesArg = null;
  const h = harness({
    vaultCrypto: {
      decodePublicKey: () => servedKey,
      verifyBytes: async (pub) => { verifyBytesArg = pub; },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(verifyBytesArg.fromServer, undefined);
  assert.deepEqual(Array.from(verifyBytesArg), [115, 105, 103, 112, 117, 98]);
});

test('an account with no identity is told so, not told the password is wrong', async () => {
  const h = harness({ fetch: async () => ({ ok: false, status: 404 }) });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'identity'
  );
});

test('a throttled envelope is not reported as a network failure', async () => {
  // The envelope endpoint carries a burst limit, and unlocking refetches it -
  // a session that locks on every tab hide reaches it often. Folding 429 into
  // 'network' tells the user to check a connection that is fine, and hides the
  // one fact that would let them act: waiting is what fixes it.
  const h = harness({ fetch: async () => ({ ok: false, status: 429 }) });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET, remember: false }),
    (err) => err.reason === 'throttled'
  );
});

test('an envelope request that never answers ends the unlock as a network failure', async () => {
  // A proxy holding the connection open: the form would otherwise spin with
  // its button disabled until the page is reloaded.
  const deadline = new AbortController();
  const h = harness({
    fetch: (url, init) => new Promise((resolve, reject) => {
      init.signal.addEventListener('abort', () => reject(init.signal.reason));
    }),
    globals: { AbortSignal: { timeout: () => deadline.signal } },
  });
  const unlocking = h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  deadline.abort(new DOMException('signal timed out', 'TimeoutError'));
  await assert.rejects(unlocking, (err) => err.reason === 'network' && err.cause.unanswered === true);
  assert.equal(h.session.isUnlocked(), false);
});

test('remembering the device stores the recovery key and nothing else', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: true });
  assert.deepEqual([...h.storage.keys()], ['vault.secret-key']);
  assert.equal(h.storage.get('vault.secret-key'), SECRET);
  assert.equal(h.session.rememberedSecret(), SECRET);
});

test('not remembering the device stores nothing', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(h.storage.size, 0);
});

test('a storage failure while remembering the device does not leave the session half-open', async () => {
  const h = harness({
    globals: {
      localStorage: {
        getItem: () => null,
        setItem: () => { throw new Error('quota exceeded'); },
        removeItem: () => {},
      },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: true });
  assert.equal(h.session.isUnlocked(), true);
  let locked = 0;
  h.session.onLock(() => { locked += 1; });
  h.session.lock();
  assert.equal(locked, 1);
  assert.equal(h.session.isUnlocked(), false);
});

test('forgetting the device clears the stored recovery key', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: true });
  h.session.forgetDevice();
  assert.equal(h.session.rememberedSecret(), null);
});

test('a device can be handed a key outside an unlock', () => {
  // The key a replacement just put in place: no unlock has happened with it
  // yet, and the next one must find it here.
  const h = harness();
  h.session.rememberDevice('NEW-KEY');
  assert.deepEqual([...h.storage.keys()], ['vault.secret-key']);
  assert.equal(h.session.rememberedSecret(), 'NEW-KEY');
});

test('a device that cannot store the new key does not go on offering the old one', async () => {
  // A full quota refuses the write and keeps what was there: the key that was
  // just replaced, which the next unlock would use without a word.
  const stored = new Map([['vault.secret-key', 'OLD-KEY']]);
  const h = harness({
    globals: {
      localStorage: {
        getItem: (key) => (stored.has(key) ? stored.get(key) : null),
        setItem: () => { throw new Error('quota exceeded'); },
        removeItem: (key) => { stored.delete(key); },
      },
    },
  });
  assert.equal(h.session.rememberedSecret(), 'OLD-KEY');
  h.session.rememberDevice('NEW-KEY');
  assert.equal(h.session.rememberedSecret(), null);
});

test('unlocking again without remembering revokes a previously remembered key', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: true });
  assert.equal(h.session.rememberedSecret(), SECRET);
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(h.session.rememberedSecret(), null);
});

test('locking leaves nothing reachable on the module', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.session.lock();
  assert.equal(h.session.isUnlocked(), false);
  // Every key the session holds lives in the closure, not on the object: a
  // property holding one would be readable from the console after a lock.
  assert.ok(
    Object.values(h.session).every((value) => typeof value === 'function')
  );
});

test('locking runs the registered callbacks once', async () => {
  const h = harness();
  let locked = 0;
  h.session.onLock(() => { locked += 1; });
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.session.lock();
  h.session.lock();
  assert.equal(locked, 1);
});

test('signing before unlocking is refused rather than silently empty', async () => {
  await assert.rejects(harness().session.sign({ v: 1 }));
});

test('a broken metadata-key derivation still zeroes the opened vault key', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.ctx.vaultCrypto.hkdf = async () => { throw new Error('boom'); };
  await assert.rejects(h.session.openVaultKey(vaultRow('0192f3a4-2222-7d8e-9f01-23456789abcd')));
  assert.ok(h.vaultKeyRaw.every((byte) => byte === 0));
});

test('pkcs8FromSeed refuses a seed shorter than 32 bytes', () => {
  const { ctx } = harness();
  assert.throws(() => ctx.pkcs8FromSeed(new Uint8Array(31)), /32/);
});

test('pkcs8FromSeed refuses a seed longer than 32 bytes', () => {
  const { ctx } = harness();
  assert.throws(() => ctx.pkcs8FromSeed(new Uint8Array(40)), /32/);
});

function clockHarness() {
  let current = 1000;
  const h = harness({
    globals: {
      Date: { now: () => current },
      addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; },
    },
  });
  return { ...h, advance: (ms) => { current += ms; }, at: () => current };
}

test('a fresh unlock leaves five minutes on the clock', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(h.session.secondsUntilLock(), 300);
});

test('the countdown runs down with the clock', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.advance(120000);
  assert.equal(h.session.secondsUntilLock(), 180);
});

test('activity puts the five minutes back', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.advance(240000);
  h.session.noteActivity();
  assert.equal(h.session.secondsUntilLock(), 300);
});

test('the session locks itself once the countdown reaches zero', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.advance(300001);
  h.session.tick();
  assert.equal(h.session.isUnlocked(), false);
});

test('input that arrives once the deadline has passed locks instead of renewing', async () => {
  // A machine back from sleep delivers a click before the first tick.
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.advance(300001);
  h.session.noteActivity();
  assert.equal(h.session.isUnlocked(), false);
});

test('a delay changed once the deadline has passed locks instead of renewing', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.advance(300001);
  h.session.setIdleTimeout(15);
  assert.equal(h.session.isUnlocked(), false);
});

test('the countdown reads zero rather than a negative once locked', () => {
  // A session that never unlocked has expiresAt at its initial 0. Advancing
  // the clock below that (negative is fine - this Date is fully mocked, not
  // real wall-clock time) makes (expiresAt - Date.now()) positive, so the
  // Math.max(0, ...) clamp alone would no longer save a naive read: only the
  // `!unlocked` guard keeps this at zero.
  const h = clockHarness();
  h.advance(-2000);
  assert.equal(h.session.secondsUntilLock(), 0);
});

test('activity on a locked session does not resurrect the countdown', () => {
  const h = clockHarness();
  h.session.noteActivity();
  assert.equal(h.session.secondsUntilLock(), 0);
});

test('noteActivity never touches the clock while locked', () => {
  // secondsUntilLock() has its own `!unlocked` guard, so reading it back
  // cannot distinguish a noteActivity that wrote a stale expiresAt from one
  // that didn't - both read back as zero. Watching whether the guarded
  // statement ran at all (via a Date.now spy) isolates noteActivity's own
  // guard from that other one.
  let calls = 0;
  const h = harness({ globals: { Date: { now: () => { calls += 1; return 1000; } } } });
  h.session.noteActivity();
  assert.equal(calls, 0);
});

function watchHarness(overrides = {}) {
  const docListeners = {};
  const winListeners = {};
  const doc = {
    visibilityState: 'visible',
    addEventListener(name, handler) { (docListeners[name] ||= []).push(handler); },
  };
  const h = harness({
    ...overrides,
    globals: {
      document: doc,
      addEventListener(name, handler) { (winListeners[name] ||= []).push(handler); },
      ...overrides.globals,
    },
  });
  return { ...h, doc, docListeners, winListeners };
}

test('watchForIdle registers each listener once, even called twice', () => {
  const h = watchHarness();
  h.session.watchForIdle();
  h.session.watchForIdle();
  assert.equal(h.docListeners.pointerdown.length, 1);
  assert.equal(h.docListeners.keydown.length, 1);
  assert.equal(h.docListeners.wheel.length, 1);
  assert.equal(h.docListeners.visibilitychange.length, 1);
  assert.equal(h.winListeners.pagehide.length, 1);
});

test('a hidden tab locks the session', async () => {
  const h = watchHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.session.watchForIdle();
  h.doc.visibilityState = 'hidden';
  h.docListeners.visibilitychange[0]();
  assert.equal(h.session.isUnlocked(), false);
});

test('accountKexPublicRaw is null before unlock', () => {
  const h = harness();
  assert.equal(h.session.accountKexPublicRaw(), null);
});

test('accountKexPublicRaw is set after unlock and cleared again after lock', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.ok(h.session.accountKexPublicRaw() instanceof Uint8Array);
  h.session.lock();
  assert.equal(h.session.accountKexPublicRaw(), null);
});

test('pagehide locks the session', async () => {
  const h = watchHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.session.watchForIdle();
  h.winListeners.pagehide[0]();
  assert.equal(h.session.isUnlocked(), false);
});

test('onTick subscribers fire on every tick, not just the one that locks', () => {
  const h = clockHarness();
  let calls = 0;
  h.session.onTick(() => { calls += 1; });
  h.session.tick();
  h.session.tick();
  assert.equal(calls, 2);
});

test('a tick reports the same remaining time the countdown itself would read', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.advance(60000);
  let seen = null;
  h.session.onTick(() => { seen = h.session.secondsUntilLock(); });
  h.session.tick();
  assert.equal(seen, 240);
});

test('a storage that refuses every access does not take the screen down with it', () => {
  // Private-browsing Safari and "block site data" throw on access rather than
  // returning null. The write in unlock() has always been wrapped; these two
  // were not, and vaultApp.init() calls rememberedSecret() as its first
  // statement - a throw there aborts the rest of init, so onLock, onTick and
  // watchForIdle never register and the session stops auto-locking.
  const denied = () => { throw new Error('access denied'); };
  const { session } = harness({
    globals: { localStorage: { getItem: denied, setItem: denied, removeItem: denied } },
  });
  assert.equal(session.rememberedSecret(), null);
  assert.doesNotThrow(() => session.forgetDevice());
  assert.doesNotThrow(() => session.rememberDevice('NEW-KEY'));
});

// A metadata-key harness: the unlock path's hkdf stub returns a two-byte
// placeholder, which says nothing about what openVaultKey does with it.
function metaKeyHarness(overrides = {}) {
  const metaRaw = Uint8Array.from({ length: 32 }, (_, i) => i + 200);
  const imported = { algorithm: { name: 'AES-GCM' }, extractable: false };
  const seen = [];
  const h = harness({
    vaultCrypto: {
      // The unwrap key gets its own buffer. Handing metaRaw back for both
      // derivations would let unlock() zero it before openVaultKey ever runs,
      // and the zeroing assertions below would hold with no zeroing at all.
      hkdf: async (_raw, info) =>
        (info === 'unwrap-info' ? Uint8Array.from([13, 14]) : metaRaw),
      importAeadKey: async (raw) => {
        seen.push(raw);
        if (overrides.failImport) throw new Error('import failed');
        return imported;
      },
    },
  });
  return { ...h, metaRaw, imported, seen };
}

const A_VAULT = '0192f3a4-2222-7d8e-9f01-23456789abcd';

test('openVaultKey hands back an imported key, never the raw metadata bytes', async () => {
  const h = metaKeyHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const key = await h.session.openVaultKey(vaultRow(A_VAULT));
  assert.equal(key, h.imported);
  assert.equal(h.seen.length, 1, 'the derived bytes must be imported exactly once');
  assert.ok(!(key instanceof Uint8Array), 'openVaultKey must not return raw bytes');
});

test('openVaultKey zeroes the metadata bytes it derived', async () => {
  const h = metaKeyHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  await h.session.openVaultKey(vaultRow(A_VAULT));
  assert.ok(h.metaRaw.every((byte) => byte === 0));
  assert.ok(h.vaultKeyRaw.every((byte) => byte === 0));
});

test('a failed import still zeroes the metadata bytes', async () => {
  const h = metaKeyHarness({ failImport: true });
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  await assert.rejects(h.session.openVaultKey(vaultRow(A_VAULT)));
  assert.ok(h.metaRaw.every((byte) => byte === 0));
});

test('openEntryKey derives from the entry info, not the vault metadata info', async () => {
  const seen = [];
  const h = harness({
    vaultCrypto: {
      hkdf: async (_raw, info) => { seen.push(info); return new Uint8Array(32); },
      importAeadKey: async () => ({ extractable: false }),
      AD: {
        unwrapInfo: () => 'unwrap-info',
        kexPrivAd: (uuid) => `kex:${uuid}`,
        sigPrivAd: (uuid) => `sig:${uuid}`,
        kexPubPayload: (uuid, pub) => `kexpub:${uuid}:${pub}`,
        vaultKeyInfo: (v, r) => `vaultkey:${v}:${r}`,
        vaultMetaInfo: (v) => `vaultmeta:${v}`,
        entryKeyInfo: (e) => `entrykey:${e}`,
      },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  seen.length = 0;
  await h.session.openEntryKey(vaultRow(A_VAULT), 'an-entry');
  assert.deepStrictEqual(Array.from(seen), ['entrykey:an-entry']);
  await h.session.openVaultKey(vaultRow(A_VAULT));
  assert.equal(seen[1], `vaultmeta:${A_VAULT}`);
});

test('verifyRecord passes the expected type through to verify', async () => {
  const seen = [];
  const h = harness({
    vaultCrypto: {
      VAULT_METADATA_TYPE: 'vault-metadata',
      verify: async (_pk, _bytes, _sig, type) => { seen.push(type); },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  await h.session.verifyRecord({ v: 1 }, 'AQ', 'entry-metadata');
  await h.session.verifyVaultMetadata({ v: 1 }, 'AQ');
  assert.deepStrictEqual(Array.from(seen), ['entry-metadata', 'vault-metadata']);
});

// A key operation is several awaits long and the idle timer fires between
// them. These hold a derivation open, lock underneath it, and let it finish.
function racingHarness(overrides = {}) {
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  const derived = Uint8Array.from({ length: 32 }, (_, i) => i + 200);
  const imported = { algorithm: { name: 'AES-GCM' }, extractable: false };
  const h = harness({
    vaultCrypto: {
      hkdf: async (_raw, info) => {
        if (info === 'unwrap-info') return Uint8Array.from([13, 14]);
        await pending;
        return derived;
      },
      importAeadKey: async () => imported,
      ...(overrides.vaultCrypto || {}),
    },
  });
  return { ...h, release, derived, imported };
}

test('a key operation that outlived its session is refused', async () => {
  const h = racingHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const opening = h.session.openVaultKey(vaultRow(A_VAULT));
  h.session.lock();
  h.release();
  await assert.rejects(opening, (err) => err.reason === 'locked');
  assert.ok(h.vaultKeyRaw.every((byte) => byte === 0), 'the vault key must still be zeroed');
});

test('a key operation that spanned a lock and a fresh unlock is refused too', async () => {
  // The case a plain `unlocked` re-check would miss: by the time the call
  // resumes the flag is true again, but the keys it captured belong to a
  // session nobody is in any more.
  const h = racingHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const opening = h.session.openVaultKey(vaultRow(A_VAULT));
  h.session.lock();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(h.session.isUnlocked(), true);
  h.release();
  await assert.rejects(opening, (err) => err.reason === 'locked');
});

test('a signature that outlived its session is refused', async () => {
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  const h = harness({
    vaultCrypto: {
      importSigner: async () => ({
        sign: async () => { await pending; return new Uint8Array(1); },
      }),
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const signing = h.session.sign({ v: 1 });
  h.session.lock();
  release();
  await assert.rejects(signing, (err) => err.reason === 'locked');
});

test('an operation still resolves when no lock interrupts it', async () => {
  const h = racingHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const opening = h.session.openVaultKey(vaultRow(A_VAULT));
  h.release();
  assert.equal(await opening, h.imported);
});

test('the idle delay can be changed, and the change moves the deadline', async () => {
  // Hard-coded at five minutes until now. Stored and never handed over, the
  // preference would change nothing until the page was reloaded.
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  assert.equal(h.session.secondsUntilLock(), 300);
  h.session.setIdleTimeout(15);
  assert.equal(h.session.secondsUntilLock(), 900);
});

test('a delay that is not a positive number leaves the deadline alone', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  for (const bad of [0, -1, 'soon', null, undefined, NaN]) {
    h.session.setIdleTimeout(bad);
  }
  assert.equal(h.session.secondsUntilLock(), 300);
});

test('setting the delay on a locked session does not open one', async () => {
  const h = clockHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.session.lock();
  h.session.setIdleTimeout(15);
  assert.equal(h.session.isUnlocked(), false);
  assert.equal(h.session.secondsUntilLock(), 0);
});

// The previous envelope a rotation keeps until the current one has opened.
const PREVIOUS = {
  previous_kdf_algo: 'argon2id',
  previous_kdf_params: { v: '1.3', m: 65536, t: 3, p: 2 },
  previous_wrapped_kex_priv: 'cHJldi1rZXg',
  previous_wrapped_sig_priv: 'cHJldi1zaWc',
};

test('a wrong password on the current envelope falls back to the previous one', async () => {
  const opened = [];
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS },
    vaultCrypto: {
      open: async (key, raw, ad) => {
        const text = String.fromCharCode(...raw);
        opened.push(text);
        // The stub decodes base64url as raw characters: the current envelope's
        // two values are exactly ENVELOPE's.
        if (text === ENVELOPE.wrapped_kex_priv || text === ENVELOPE.wrapped_sig_priv) {
          throw new Error('tag mismatch');
        }
        return String(ad).startsWith('kex') ? h.kexPriv : h.sigSeed;
      },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  assert.equal(h.session.isUnlocked(), true);
  assert.equal(h.session.openedWithPrevious(), true);
  assert.equal(h.session.openedEnvelope(), PREVIOUS.previous_wrapped_kex_priv);
  assert.deepStrictEqual(opened, [ENVELOPE.wrapped_kex_priv, PREVIOUS.previous_wrapped_kex_priv, PREVIOUS.previous_wrapped_sig_priv]);
  await h.session.envelopeWrites();
  assert.deepStrictEqual(h.requests.filter((r) => r[0] === 'POST'), []);
});

test('a stale current envelope that only the previous one stands in for is never resealed', async () => {
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS, kdf_params: { v: '1.3', m: 16384, t: 1, p: 1 } },
    vaultCrypto: {
      open: async (key, raw, ad) => {
        const text = String.fromCharCode(...raw);
        if (text === ENVELOPE.wrapped_kex_priv || text === ENVELOPE.wrapped_sig_priv) {
          throw new Error('tag mismatch');
        }
        return String(ad).startsWith('kex') ? h.kexPriv : h.sigSeed;
      },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  assert.equal(h.session.openedWithPrevious(), true);
  // One derivation per envelope tried, none for a reseal under the current suite.
  assert.equal(h.calls.filter((c) => c === 'deriveAmk').length, 2);
  assert.equal(h.calls.some((c) => String(c).startsWith('seal:')), false);
  await h.session.envelopeWrites();
  assert.deepStrictEqual(h.requests.filter((r) => r[0] === 'POST'), []);
});

test('the first attempt of a fallback leaves no unwrap key behind', async () => {
  const unwrapKeys = [];
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS },
    vaultCrypto: {
      hkdf: async () => { const key = Uint8Array.from([13, 14]); unwrapKeys.push(key); return key; },
      open: async (key, raw, ad) => {
        if (String.fromCharCode(...raw) === ENVELOPE.wrapped_kex_priv) throw new Error('tag mismatch');
        return String(ad).startsWith('kex') ? h.kexPriv : h.sigSeed;
      },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  assert.equal(unwrapKeys.length, 2);
  for (const key of unwrapKeys) assert.deepStrictEqual(Array.from(key), [0, 0]);
  assert.ok(h.secretBytes.every((byte) => byte === 0));
});

test('no previous envelope: a wrong password stays a wrong password', async () => {
  const h = harness({ failOpen: 'kex' });
  await assert.rejects(h.session.unlock({ password: 'pw', secretText: SECRET }), (e) => e.reason === 'password');
});

test('a substituted key never falls back to the previous envelope', async () => {
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS },
    vaultCrypto: { equalBytes: () => false },
  });
  await assert.rejects(h.session.unlock({ password: 'pw', secretText: SECRET }), (e) => e.reason === 'substituted-key');
  assert.equal(h.calls.filter((c) => c === 'deriveAmk').length, 1);
});

test('a current envelope this build cannot read never falls back', async () => {
  const unsupported = Object.assign(new Error('aead 7'), { name: 'UnsupportedAlgorithmError' });
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS },
    vaultCrypto: { open: async () => { throw unsupported; } },
  });
  await assert.rejects(
    h.session.unlock({ password: 'pw', secretText: SECRET }),
    (e) => e.reason === 'unsupported' && e.cause === unsupported
  );
  assert.equal(h.calls.filter((c) => c === 'deriveAmk').length, 1);
});

test('a previous envelope this build cannot read is unsupported, not a wrong password', async () => {
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS },
    failOpen: 'kex',
    vaultCrypto: {
      assertAccountKdf: (algo, params) => {
        if (params.m === 1) {
          const err = new Error('kdf'); err.name = 'UnsupportedAlgorithmError'; throw err;
        }
      },
    },
  });
  h.envelope.previous_kdf_params = { v: '1.3', m: 1, t: 1, p: 1 };
  await assert.rejects(h.session.unlock({ password: 'pw', secretText: SECRET }), (e) => e.reason === 'unsupported');
});

test('opening the current envelope while a previous one exists confirms it', async () => {
  const h = harness({ envelope: { ...ENVELOPE, ...PREVIOUS } });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  assert.equal(h.session.openedWithPrevious(), false);
  assert.equal(h.session.openedEnvelope(), ENVELOPE.wrapped_kex_priv);
  await h.session.envelopeWrites();
  const posts = h.requests.filter((r) => r[0] === 'POST');
  assert.deepStrictEqual(posts.map((r) => r[1]), ['/api/v1/vault/account/confirm']);
  assert.deepStrictEqual(posts[0][2], { wrapped_kex_priv: ENVELOPE.wrapped_kex_priv });
});

test('a current envelope with nothing to do sends nothing', async () => {
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  await h.session.envelopeWrites();
  assert.deepStrictEqual(h.requests.filter((r) => r[0] === 'POST'), []);
  assert.equal(h.calls.some((c) => String(c).startsWith('seal:')), false);
});

test('a stale envelope is resealed, reread and sent after the session committed', async () => {
  const h = harness({ vaultCrypto: { isCurrent: (axis, id) => !(axis === 'format' && id === 1), decodeCiphertext: () => ({ formatVersion: 1, aeadId: 1 }) } });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  assert.equal(h.calls.filter((c) => String(c).startsWith('seal:')).length, 2);
  // Only one derivation: the format alone is stale, the unwrap key is reused.
  assert.equal(h.calls.filter((c) => c === 'deriveAmk').length, 1);
  await h.session.envelopeWrites();
  const posts = h.requests.filter((r) => r[0] === 'POST');
  assert.deepStrictEqual(posts.map((r) => r[1]), ['/api/v1/vault/account/rotate']);
  assert.equal(posts[0][2].expected_wrapped_kex_priv, ENVELOPE.wrapped_kex_priv);
  assert.deepStrictEqual(Array.from(h.kexPriv), new Array(32).fill(0));
  assert.deepStrictEqual(Array.from(h.sigSeed), new Array(32).fill(0));
});

test('stale params derive a second time, under the current suite', async () => {
  const derived = [];
  const unwrapKeys = [];
  const h = harness({
    envelope: { ...ENVELOPE, kdf_params: { v: '1.3', m: 16384, t: 1, p: 1 } },
    vaultCrypto: {
      deriveAmk: async (args) => { derived.push({ ...args.params }); return Uint8Array.from([1, 2]); },
      hkdf: async () => { const key = Uint8Array.from([13, 14]); unwrapKeys.push(key); return key; },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  assert.deepStrictEqual(derived, [
    { v: '1.3', m: 16384, t: 1, p: 1 },
    { v: '1.3', m: 65536, t: 3, p: 2 },
  ]);
  // The unlock's unwrap key and the reseal's: neither outlives the unlock.
  for (const key of unwrapKeys) assert.deepStrictEqual(Array.from(key), [0, 0]);
  await h.session.envelopeWrites();
  const posts = h.requests.filter((r) => r[0] === 'POST');
  assert.deepStrictEqual(posts[0][2].kdf_params, { v: '1.3', m: 65536, t: 3, p: 2 });
});

test('a stale envelope opened by a substituted key is never resealed', async () => {
  const h = harness({
    envelope: { ...ENVELOPE, kdf_params: { v: '1.3', m: 16384, t: 1, p: 1 } },
    vaultCrypto: { equalBytes: () => false },
  });
  await assert.rejects(h.session.unlock({ password: 'pw', secretText: SECRET }), (e) => e.reason === 'substituted-key');
  assert.equal(h.calls.filter((c) => c === 'deriveAmk').length, 1);
  assert.equal(h.calls.some((c) => String(c).startsWith('seal:')), false);
});

test('confirm goes before the re-wrap', async () => {
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS, kdf_params: { v: '1.3', m: 16384, t: 1, p: 1 } },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  await h.session.envelopeWrites();
  assert.deepStrictEqual(
    h.requests.filter((r) => r[0] === 'POST').map((r) => r[1]),
    ['/api/v1/vault/account/confirm', '/api/v1/vault/account/rotate'],
  );
});

test('a 409 on the re-wrap is dropped silently and leaves the session open', async () => {
  const h = harness({
    envelope: { ...ENVELOPE, kdf_params: { v: '1.3', m: 16384, t: 1, p: 1 } },
    answer: (method) => (method === 'POST' ? 409 : 200),
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  await h.session.envelopeWrites();
  assert.equal(h.requests.filter((r) => r[0] === 'POST').length, 1);
  assert.equal(h.session.isUnlocked(), true);
});

test('a reseal that does not reread sends nothing and still unlocks', async () => {
  let reads = 0;
  const h = harness({
    envelope: { ...ENVELOPE, kdf_params: { v: '1.3', m: 16384, t: 1, p: 1 } },
    vaultCrypto: {
      open: async (key, raw, ad) => {
        reads += 1;
        if (reads > 2) return Uint8Array.from([0]);
        return String(ad).startsWith('kex') ? h.kexPriv : h.sigSeed;
      },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  await h.session.envelopeWrites();
  assert.equal(h.session.isUnlocked(), true);
  assert.deepStrictEqual(h.requests.filter((r) => r[0] === 'POST'), []);
});

test('locking forgets which envelope opened the session', async () => {
  // The same stub as the fallback test: the current envelope's keys fail, the
  // previous envelope's open.
  const h = harness({
    envelope: { ...ENVELOPE, ...PREVIOUS },
    vaultCrypto: {
      open: async (key, raw, ad) => {
        const text = String.fromCharCode(...raw);
        if (text === ENVELOPE.wrapped_kex_priv || text === ENVELOPE.wrapped_sig_priv) {
          throw new Error('tag mismatch');
        }
        return String(ad).startsWith('kex') ? Uint8Array.from({ length: 32 }, () => 1) : Uint8Array.from({ length: 32 }, () => 2);
      },
    },
  });
  await h.session.unlock({ password: 'pw', secretText: SECRET });
  assert.equal(h.session.openedWithPrevious(), true);
  assert.equal(h.session.openedEnvelope(), PREVIOUS.previous_wrapped_kex_priv);
  h.session.lock();
  assert.equal(h.session.openedWithPrevious(), false);
  // Which envelope opened a session says nothing once that session is over.
  assert.equal(h.session.openedEnvelope(), null);
});

// The entry keys the export walks the account with. Deriving one is an HPKE
// open plus an HKDF, and `hkdf` is already recorded by the harness, so the
// count of derivations is readable without touching the stubs.
function readerHarness() {
  return harness({
    vaultCrypto: {
      AD: {
        unwrapInfo: () => 'unwrap-info',
        kexPrivAd: (uuid) => `kex:${uuid}`,
        sigPrivAd: (uuid) => `sig:${uuid}`,
        kexPubPayload: (uuid, pub) => `kexpub:${uuid}:${pub}`,
        vaultKeyInfo: (v, r) => `vaultkey:${v}:${r}`,
        vaultMetaInfo: (v) => `vaultmeta:${v}`,
        entryKeyInfo: (uuid) => `entrykey:${uuid}`,
      },
      importAeadKey: async () => ({ handle: 'aead' }),
    },
  });
}

test('one read of the account derives each entry key once', async () => {
  // The export walks every entry twice - once to verify it and once to open
  // its content - and each pass asks for the same key. Uncached that is two
  // X25519 opens and two HKDFs per entry, which doubles the wall-clock of the
  // slowest thing this module does on exactly the accounts where it hurts.
  const h = readerHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const derivations = () => h.calls.filter((c) => c === 'hkdf').length;
  const before = derivations();

  await h.session.withEntryKeyCache(async () => {
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
  });

  assert.equal(derivations() - before, 1, 'the same key was derived twice in one read');
});

test('separate entries still get separate keys', async () => {
  // The cache is a memo, not a shortcut: two entries must never share a key.
  const h = readerHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const before = h.calls.filter((c) => c === 'hkdf').length;

  await h.session.withEntryKeyCache(async () => {
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-2');
  });

  assert.equal(h.calls.filter((c) => c === 'hkdf').length - before, 2);
});

test('the memo tells two hpke suites apart', async () => {
  // The suite is an input to the vault key open, so a hit keyed without it
  // would answer for a wrapped key under a suite it never opened.
  const h = readerHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const before = h.calls.filter((c) => c === 'hkdf').length;

  await h.session.withEntryKeyCache(async () => {
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
    await h.session.openEntryKey({ ...vaultRow('vault-1'), hpke_suite: { format: 3 } }, 'entry-1');
  });

  assert.equal(h.calls.filter((c) => c === 'hkdf').length - before, 2);
});

test('a key derived for one read is not reused by the next', async () => {
  // Scoped to the walk that needed it. Left standing, a key would outlive the
  // export and be handed to whatever asked next.
  const h = readerHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  const before = h.calls.filter((c) => c === 'hkdf').length;

  await h.session.withEntryKeyCache(async () => {
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
  });
  await h.session.withEntryKeyCache(async () => {
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
  });

  assert.equal(h.calls.filter((c) => c === 'hkdf').length - before, 2);
});

test('a lock is still a lock in the middle of a cached read', async () => {
  // The guard compares a generation precisely so a key derived before a lock
  // is never handed back after one. A cache that survived the lock would hand
  // one back without ever reaching the guard.
  const h = readerHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });

  await h.session.withEntryKeyCache(async () => {
    await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
    h.session.lock();
    await assert.rejects(
      h.session.openEntryKey(vaultRow('vault-1'), 'entry-1'),
      (err) => err.reason === 'locked'
    );
  });
});

test('the cache does not outlive a read that threw', async () => {
  const h = readerHarness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  await assert.rejects(
    h.session.withEntryKeyCache(async () => { throw new Error('boom'); }),
    /boom/
  );
  const before = h.calls.filter((c) => c === 'hkdf').length;
  await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
  await h.session.openEntryKey(vaultRow('vault-1'), 'entry-1');
  assert.equal(
    h.calls.filter((c) => c === 'hkdf').length - before, 2,
    'a cache survived the read that threw'
  );
});

test('an export scope that ends under a newer one leaves the newer memo alone', async () => {
  // A cancelled export can still be finishing when the next one opens its own
  // scope. Ending the old scope must not empty the live walk's memo, and no
  // memo may outlive every walk that held it - that would keep derived entry
  // keys reachable after the export is over.
  const h = harness();
  await h.session.unlock({ password: 'pw', secretText: SECRET, remember: false });
  h.ctx.vaultCrypto.AD.entryKeyInfo = (uuid) => `entry:${uuid}`;
  h.ctx.vaultCrypto.importAeadKey = async () => ({ handle: 'entry-key' });
  const derivations = () => h.calls.filter((call) => call === 'hkdf').length;
  const open = () => h.session.openEntryKey(
    vaultRow('0192f3a4-2222-7d8e-9f01-23456789abcd'), '0192f3a4-3333-7d8e-9f01-23456789abcd'
  );

  let releaseOlder;
  const older = h.session.withEntryKeyCache(
    () => new Promise((resolve) => { releaseOlder = resolve; })
  );
  const newer = h.session.withEntryKeyCache(async () => {
    await open();
    const before = derivations();
    releaseOlder();
    await older;
    await open();
    return derivations() - before;
  });
  assert.equal(await newer, 0, 'the live walk lost its memo when the older scope ended');

  const after = derivations();
  await open();
  await open();
  assert.equal(derivations() - after, 2, 'a memo outlived every walk that held it');
});

// The same unlock against the real bundle. The stubs above cannot say whether
// a byte the envelope carries is read as an algorithm or as a wrong password -
// that is decided by the bundle, so it is the bundle that has to run.
const BUNDLE_GLOBALS = {
  crypto: globalThis.crypto,
  TextEncoder: globalThis.TextEncoder,
  TextDecoder: globalThis.TextDecoder,
  btoa: globalThis.btoa,
  atob: globalThis.atob,
};
const BUNDLE = 'workspace/vault/ui/static/vault/ui/js/vendor/vault-crypto.js';
const V = loadScripts([BUNDLE], BUNDLE_GLOBALS).vaultCrypto;
const PASSWORD = 'correct horse battery staple';
// The manifest's floor, not its default: every unlock here runs Argon2 for
// real, and the cost is not what these tests are about.
const FAST_KDF = { v: '1.3', m: 8192, t: 1, p: 1 };

async function exportRaw(format, key) {
  return new Uint8Array(await crypto.subtle.exportKey(format, key));
}

let fixtureBuilt = null;
function fixture() {
  fixtureBuilt ||= (async () => {
    const accountUuid = V.uuidV7();
    const secretKey = V.randomBytes(32);
    const salt = V.randomBytes(32);
    const amk = await V.deriveAmk({ algo: 'argon2id', password: PASSWORD, secretKey, salt, params: FAST_KDF });
    const unwrapKey = await V.hkdf(amk, V.AD.unwrapInfo());
    const kexPair = await crypto.subtle.generateKey('X25519', true, ['deriveBits']);
    const sigPair = await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify']);
    const kexPriv = (await exportRaw('pkcs8', kexPair.privateKey)).slice(-32);
    const sigSeed = (await exportRaw('pkcs8', sigPair.privateKey)).slice(-32);
    const kexPublicRaw = await exportRaw('raw', kexPair.publicKey);
    const kexPublic = V.toBase64Url(
      V.encodePublicKey(kexPublicRaw, V.CURRENT_SUITE.kexPublicKeyAlg)
    );
    const sealed = { keyVersion: 0, kdfId: V.KDF_DIRECT };
    const envelope = {
      uuid: accountUuid,
      state: 'active',
      kdf_algo: V.CURRENT_SUITE.kdf.algo,
      kdf_params: FAST_KDF,
      kdf_salt: V.toBase64Url(salt),
      kex_public: kexPublic,
      sig_public: V.toBase64Url(V.encodePublicKey(
        await exportRaw('raw', sigPair.publicKey), V.CURRENT_SUITE.sigPublicKeyAlg
      )),
      wrapped_kex_priv: V.toBase64Url(
        await V.seal(unwrapKey, kexPriv, V.AD.kexPrivAd(accountUuid), sealed)
      ),
      wrapped_sig_priv: V.toBase64Url(
        await V.seal(unwrapKey, sigSeed, V.AD.sigPrivAd(accountUuid), sealed)
      ),
      sig_over_kex_pub: V.toBase64Url(
        await V.signBytes(sigSeed, V.AD.kexPubPayload(accountUuid, kexPublic))
      ),
    };
    const vaultUuid = V.uuidV7();
    const vault = {
      uuid: vaultUuid,
      hpke_suite: V.CURRENT_SUITE.hpke,
      wrapped_key: V.toBase64Url(await V.hpkeSeal(
        kexPublicRaw,
        V.AD.vaultKeyInfo(vaultUuid, accountUuid, V.CURRENT_SUITE.hpke),
        V.randomBytes(32),
        V.CURRENT_SUITE.hpke
      )),
    };
    return {
      envelope,
      vault,
      credentials: { password: PASSWORD, secretText: V.crockfordEncode(secretKey), remember: false },
    };
  })();
  return fixtureBuilt;
}

function realSession(envelope) {
  const ctx = loadScripts(
    [
      'workspace/vault/ui/static/vault/ui/js/api.js',
      BUNDLE,
      'workspace/vault/ui/static/vault/ui/js/account_envelope.js',
      'workspace/vault/ui/static/vault/ui/js/session.js',
    ],
    {
      ...BUNDLE_GLOBALS,
      getCSRFToken: () => 'csrf',
      localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
      document: { addEventListener() {} },
      addEventListener() {},
      setInterval: () => 1,
      clearInterval: () => {},
      Date: globalThis.Date,
      AbortSignal,
      fetch: async () => ({ ok: true, status: 200, json: async () => envelope }),
    }
  );
  return { ctx, session: ctx.vaultSession };
}

function withWrap(envelope, field, edit) {
  const wrapped = V.fromBase64Url(envelope[field]);
  edit(wrapped);
  return { ...envelope, [field]: V.toBase64Url(wrapped) };
}

test('the real envelope unlocks and opens a vault key sealed under the current suite', async () => {
  const { envelope, vault, credentials } = await fixture();
  const { ctx, session } = realSession(envelope);
  await session.unlock(credentials);
  const key = await session.openVaultKey(vault);
  // The keyring belongs to the session's own copy of the bundle.
  const V = ctx.vaultCrypto;
  const sealed = await V.seal(key, new TextEncoder().encode('x'), V.AD.vaultFieldAd(vault.uuid, 'name'), {
    keyVersion: 1, kdfId: V.KDF_HKDF_SHA256,
  });
  assert.equal(new TextDecoder().decode(await V.open(key, sealed, V.AD.vaultFieldAd(vault.uuid, 'name'))), 'x');
});

test('an envelope under an unknown kdf is unsupported, not a wrong password', async () => {
  const { envelope, credentials } = await fixture();
  const { session } = realSession({ ...envelope, kdf_algo: 'scrypt' });
  await assert.rejects(session.unlock(credentials), (err) => err.reason === 'unsupported');
});

test('an envelope whose kdf cost is out of bounds is unsupported, not a wrong password', async () => {
  const { envelope, credentials } = await fixture();
  const { session } = realSession({ ...envelope, kdf_params: { ...FAST_KDF, m: 4 * 1024 * 1024 } });
  await assert.rejects(session.unlock(credentials), (err) => err.reason === 'unsupported');
});

test('a wrapped private key under an unknown aead is unsupported, not a wrong password', async () => {
  const { envelope, credentials } = await fixture();
  const { session } = realSession(withWrap(envelope, 'wrapped_kex_priv', (w) => { w[1] = 0x07; }));
  await assert.rejects(session.unlock(credentials), (err) => err.reason === 'unsupported');
});

test('a format 2 wrap with a flipped key-version byte is a wrong password', async () => {
  const { envelope, credentials } = await fixture();
  assert.equal(V.fromBase64Url(envelope.wrapped_kex_priv)[0], 2);
  const { session } = realSession(withWrap(envelope, 'wrapped_kex_priv', (w) => { w[4] ^= 0x01; }));
  await assert.rejects(session.unlock(credentials), (err) => err.reason === 'password');
});

test('a lock during the keyring import hands back no key', async () => {
  // importAeadKey imports once per registered AEAD, so it is several awaits
  // long on its own - the lock lands between the last of them and the return.
  const { envelope, vault, credentials } = await fixture();
  const { ctx, session } = realSession(envelope);
  await session.unlock(credentials);
  const importAeadKey = ctx.vaultCrypto.importAeadKey;
  ctx.vaultCrypto.importAeadKey = async (...args) => {
    const keyring = await importAeadKey(...args);
    session.lock();
    return keyring;
  };
  await assert.rejects(session.openVaultKey(vault), (err) => err.reason === 'locked');
});

function withPrefix(envelope, field, id) {
  return withWrap(envelope, field, (bytes) => { bytes[0] = id; });
}

test('an attestation under an unknown signature id is unsupported, not a substitution', async () => {
  const { envelope, credentials } = await fixture();
  const { session } = realSession(withPrefix(envelope, 'sig_over_kex_pub', 0x7f));
  await assert.rejects(session.unlock(credentials), (err) => err.reason === 'unsupported');
});

test('a signing key under an unknown algorithm id is unsupported, not a substitution', async () => {
  const { envelope, credentials } = await fixture();
  const { session } = realSession(withPrefix(envelope, 'sig_public', 0x7f));
  await assert.rejects(session.unlock(credentials), (err) => err.reason === 'unsupported');
});

test('a key-exchange key under an unknown algorithm id is unsupported, not a substitution', async () => {
  const { envelope, credentials } = await fixture();
  const { session } = realSession(withPrefix(envelope, 'kex_public', 0x7f));
  await assert.rejects(session.unlock(credentials), (err) => err.reason === 'unsupported');
});

test('an unreadable envelope is refused before Argon2 runs', async () => {
  // Deciding after the derivation would still give the right answer, seconds
  // late - which is why the answer alone cannot pin this.
  const { envelope, credentials } = await fixture();
  for (const [field, edit] of [
    ['wrapped_kex_priv', (w) => { w[1] = 0x07; }],
    ['wrapped_sig_priv', (w) => { w[0] = 0x09; }],
    ['sig_over_kex_pub', (w) => { w[0] = 0x7f; }],
  ]) {
    const { ctx, session } = realSession(withWrap(envelope, field, edit));
    let derivations = 0;
    const deriveAmk = ctx.vaultCrypto.deriveAmk;
    ctx.vaultCrypto.deriveAmk = async (...args) => { derivations += 1; return deriveAmk(...args); };
    await assert.rejects(session.unlock(credentials), (err) => err.reason === 'unsupported', field);
    assert.equal(derivations, 0, `${field}: Argon2 ran before the refusal`);
  }
});

// An unlocked real session and a vault whose key is wrapped under the
// superseded HPKE format. The descriptor is built inside the context so the
// bundle sees objects of its own realm.
async function unlockedSessionWithVault() {
  const { envelope, credentials } = await fixture();
  const { ctx, session } = realSession(envelope);
  await session.unlock(credentials);
  const V = ctx.vaultCrypto;
  const formatOne = vm.runInContext(
    '(() => { const { format, ...rest } = vaultCrypto.CURRENT_SUITE.hpke; return rest; })()',
    ctx
  );
  const uuid = V.uuidV7();
  const vault = {
    uuid,
    hpke_suite: formatOne,
    wrapped_key: V.toBase64Url(await V.hpkeSeal(
      session.accountKexPublicRaw(),
      V.AD.vaultKeyInfo(uuid, session.accountUuid(), formatOne),
      V.randomBytes(32),
      formatOne
    )),
  };
  return { session, V, vault, ctx };
}

test('rewrapVaultKey re-seals under the current suite and opens to the same key', async () => {
  const { session, V, vault } = await unlockedSessionWithVault();
  const before = await session.openVaultKey(vault);
  const rewrapped = await session.rewrapVaultKey(vault);
  assert.equal(rewrapped.hpke_suite.format, 2);
  assert.notEqual(rewrapped.wrapped_key, vault.wrapped_key);
  const after = await session.openVaultKey({ ...vault, ...rewrapped });
  const ad = V.AD.vaultFieldAd(vault.uuid, 'name');
  const probe = await V.seal(before, new Uint8Array([1, 2, 3]), ad, { keyVersion: 1, kdfId: V.KDF_HKDF_SHA256 });
  assert.deepStrictEqual(Array.from(await V.open(after, probe, ad)), [1, 2, 3]);
});

test('rewrapVaultKey never returns a wrap that does not reopen', async () => {
  const { session, vault, ctx } = await unlockedSessionWithVault();
  const realSeal = ctx.vaultCrypto.hpkeSeal;
  ctx.vaultCrypto.hpkeSeal = async (...args) => {
    const sealed = await realSeal(...args);
    sealed[sealed.length - 1] ^= 1;
    return sealed;
  };
  await assert.rejects(session.rewrapVaultKey(vault), (err) => (
    err.reason !== 'locked' && err.message !== 'the new key wrap does not open to the vault key'
  ));
});

test('rewrapVaultKey refused when the session locks while sealing', async () => {
  const { session, vault, ctx } = await unlockedSessionWithVault();
  const realSeal = ctx.vaultCrypto.hpkeSeal;
  ctx.vaultCrypto.hpkeSeal = async (...args) => {
    const sealed = await realSeal(...args);
    session.lock();
    return sealed;
  };
  await assert.rejects(session.rewrapVaultKey(vault), (err) => err.reason === 'locked');
});

test('rewrapVaultKey refused when the session locks and unlocks again while sealing', async () => {
  const { credentials } = await fixture();
  const { session, vault, ctx } = await unlockedSessionWithVault();
  const realSeal = ctx.vaultCrypto.hpkeSeal;
  ctx.vaultCrypto.hpkeSeal = async (...args) => {
    const sealed = await realSeal(...args);
    session.lock();
    await session.unlock(credentials);
    return sealed;
  };
  await assert.rejects(session.rewrapVaultKey(vault), (err) => err.reason === 'locked');
});

test('rewrapVaultKey refused when the session locks after the wrap was compared', async () => {
  const { session, vault, ctx } = await unlockedSessionWithVault();
  const realEqual = ctx.vaultCrypto.equalBytes;
  ctx.vaultCrypto.equalBytes = (a, b) => {
    const same = realEqual(a, b);
    session.lock();
    return same;
  };
  await assert.rejects(session.rewrapVaultKey(vault), (err) => err.reason === 'locked');
});

test('rewrapVaultKey refuses a wrap that opens to a different key to a different key', async () => {
  const { session, vault, ctx } = await unlockedSessionWithVault();
  const V = ctx.vaultCrypto;
  const realSeal = V.hpkeSeal;
  V.hpkeSeal = async (pub, info, plain, suite) => realSeal(pub, info, V.randomBytes(32), suite);
  await assert.rejects(
    session.rewrapVaultKey(vault),
    (err) => err.message === 'the new key wrap does not open to the vault key'
  );
});

test('rewrapVaultKey seals for the session key, not a server field', async () => {
  const { session, vault, ctx } = await unlockedSessionWithVault();
  const V = ctx.vaultCrypto;
  const realSeal = V.hpkeSeal;
  let recipientSeen = null;
  V.hpkeSeal = async (pub, ...rest) => { recipientSeen = Array.from(pub); return realSeal(pub, ...rest); };
  const rewrapped = await session.rewrapVaultKey({ ...vault, recipient_public_key: 'AAAA' });
  assert.ok(rewrapped.wrapped_key);
  assert.deepStrictEqual(recipientSeen, Array.from(session.accountKexPublicRaw()));
});

test('rewrapVaultKey after a lock is refused', async () => {
  const { session, vault } = await unlockedSessionWithVault();
  session.lock();
  await assert.rejects(session.rewrapVaultKey(vault), (err) => err.reason === 'locked');
});
