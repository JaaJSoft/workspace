// The component is state plus two POSTs; the crypto it calls is already
// pinned by the vector suites. What matters here is that no step can be
// skipped and that the strength floor counts what the norm says it counts.
const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

function component(extra = {}) {
  // session.js defines VAULT_SECRET_STORAGE_KEY, the constant
  // rememberOnThisDevice() writes and reads - both pages load it in that
  // order in the browser, so the test does too.
  const ctx = loadScripts([
    'workspace/vault/ui/static/vault/ui/js/session.js',
    'workspace/vault/ui/static/vault/ui/js/vault_password_floor.js',
    'workspace/vault/ui/static/vault/ui/js/emergency_kit.js',
    'workspace/vault/ui/static/vault/ui/js/onboarding.js',
  ], {
    crypto: globalThis.crypto,
    TextEncoder: globalThis.TextEncoder,
    document: { cookie: '', createElement: () => ({ click() {} }) },
    // base.html loads ui/js/csrf.js on every page; the component reads it.
    getCSRFToken: () => 'test-csrf-token',
    fetch: async () => ({ ok: true, status: 201, json: async () => ({}) }),
    setTimeout: (fn) => fn(),
    addEventListener: () => {},
    localStorage: { setItem: () => {}, removeItem: () => {} },
    // finish() mints the first vault's UUID itself, so every test that
    // reaches it needs this much of the crypto module even when it stubs the
    // builder that would otherwise have used it.
    vaultCrypto: { uuidV7: () => 'first-vault-uuid' },
    ...extra,
    // api.js hands the page's own requests their deadline; a test that stubs
    // the client keeps that part of it.
    vaultApi: { deadline: () => 'deadline', ...(extra.vaultApi || {}) },
  });
  return ctx.vaultOnboarding();
}

test('the flow starts on the first step', () => {
  assert.equal(component().step, 1);
});

test('the kit step cannot be left until the box is ticked', () => {
  const app = component();
  app.step = 3;
  assert.equal(app.canFinish(), false);
  app.acknowledged = true;
  assert.equal(app.canFinish(), true);
});

test('a password that misses the floor keeps onboarding from advancing', () => {
  const app = component();
  app.password = 'short';
  app.confirmation = 'short';
  app.score = 4;
  app.breachStatus = 'clean';
  assert.equal(app.passwordAcceptable(), false);
  app.password = 'correct horse battery staple';
  app.confirmation = app.password;
  assert.equal(app.passwordAcceptable(), true);
});

test('the secret is grouped so it can be copied by hand', () => {
  const app = component();
  app.secretText = 'ABCDEFGHIJ';
  assert.equal(app.groupedSecret(), 'ABCD-EFGH-IJ');
});

test('the password and the secret bytes are gone once the kit is shown', () => {
  // The norm wipes the vault password and the recovery secret from memory as
  // soon as the kit has been shown; only the text on screen survives.
  const app = component();
  app.password = 'correct horse battery staple';
  app.confirmation = app.password;
  app.secretBytes = new Uint8Array([1, 2, 3]);
  app.secretText = 'ABCD-EFGH';
  app.forgetSecrets();
  assert.equal(app.password, '');
  assert.equal(app.confirmation, '');
  assert.deepEqual(Array.from(app.secretBytes), [0, 0, 0]);
  assert.equal(app.secretText, 'ABCD-EFGH');
});

// --- sealing --------------------------------------------------------------
//
// The crypto is pinned by the vector suites; what these stubs stand in for is
// the shape of the calls, so the tests can exercise what the component does
// around them - which is where a lost response turns into a vault nobody can
// open.
// What seal was handed, so a test can read the header the component asked
// for. The bytes themselves are the vector suites' business; what is checked
// here is the label the component puts on them.
const SEAL_CALLS = [];
// Every other call whose arguments name an algorithm, in call order.
const CRYPTO_CALLS = [];
const SENT_BODIES = {};

const CRYPTO_STUB = {
  uuidV7: () => 'first-vault-uuid',
  KDF_DIRECT: 0,
  KDF_HKDF_SHA256: 1,
  // Values no real suite carries, so a test can tell the suite's answer from
  // anything the component could have spelled on its own.
  CURRENT_SUITE: {
    kexPublicKeyAlg: 0x71,
    sigPublicKeyAlg: 0x72,
    kdf: { algo: 'suite-kdf', params: { v: 'suite', m: 1, t: 2, p: 3 } },
  },
  AD: {
    unwrapInfo: () => 'unwrap',
    kexPrivAd: () => 'kex',
    sigPrivAd: () => 'sig',
    kexPubPayload: () => 'payload',
  },
  randomBytes: (() => {
    let draw = 0;
    return (n) => new Uint8Array(n).fill(++draw);
  })(),
  crockfordEncode: (bytes) => 'SECRET' + bytes[0],
  fromBase64Url: () => new Uint8Array(16),
  toBase64Url: () => 'b64',
  deriveAmk: async (options) => {
    CRYPTO_CALLS.push(['deriveAmk', options.params], ['deriveAmk:algo', options.algo]);
    return new Uint8Array(32);
  },
  hkdf: async () => new Uint8Array(32),
  seal: async (key, plaintext, ad, options) => {
    SEAL_CALLS.push({ ad, options });
    return new Uint8Array(8);
  },
  signBytes: async () => new Uint8Array(64),
  encodePublicKey: (raw, alg) => { CRYPTO_CALLS.push(['encodePublicKey', alg]); return new Uint8Array(33); },
  importSigner: async () => ({ sign: async () => new Uint8Array(64) }),
  decodePublicKey: (stored, usage) => { CRYPTO_CALLS.push(['decodePublicKey', usage]); return new Uint8Array(32); },
};

const SUBTLE_STUB = {
  generateKey: async () => ({ privateKey: {}, publicKey: {} }),
  exportKey: async () => new Uint8Array(48),
};

function sealing({ responses, ...extra } = {}) {
  SEAL_CALLS.length = 0;
  CRYPTO_CALLS.length = 0;
  const calls = [];
  const app = component({
    vaultCrypto: CRYPTO_STUB,
    crypto: { subtle: SUBTLE_STUB, getRandomValues: (a) => a },
    fetch: async (url, init) => {
      // Creating the account and reading it share a path: the method tells
      // them apart.
      const call = `${(init && init.method) || 'GET'} ${url}`;
      calls.push(call);
      if (init && init.body) SENT_BODIES[call] = JSON.parse(init.body);
      const reply = responses[call];
      if (typeof reply === 'function') return reply(calls);
      return reply;
    },
    ...extra,
  });
  app.password = 'correct-horse-battery-staple';
  return { app, calls };
}

const INIT_OK = {
  ok: true,
  status: 201,
  json: async () => ({ uuid: 'uuid', kdf_salt: 'salt', state: 'pending' }),
};

test('a sealed account reaches the kit step', async () => {
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': { ok: true, status: 204 },
    },
  });
  await app.generateAndSeal();
  assert.equal(app.step, 3);
  assert.equal(app.error, '');
  assert.ok(app.secretText);
  // The first vault is created on this same page, right after the kit - it
  // needs a signer and the account's own key-exchange public key.
  assert.ok(app.vaultSigner);
  assert.ok(app.accountKexPublic);
});

test('the account wraps declare the derivation that actually produced them', async () => {
  // Both are sealed with the unwrap key as it is, not with a per-ciphertext
  // HKDF output, and a password change re-seals them rather than bumping a
  // version - so the header says direct, version zero. Nothing reads these
  // bytes at runtime, which is exactly why only a test keeps them honest.
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': { ok: true, status: 204 },
    },
  });

  await app.generateAndSeal();

  const wraps = SEAL_CALLS.filter((call) => call.ad === 'kex' || call.ad === 'sig');
  assert.equal(wraps.length, 2, 'both account wraps are sealed here');
  for (const wrap of wraps) {
    assert.equal(wrap.options.kdfId, CRYPTO_STUB.KDF_DIRECT);
    assert.equal(wrap.options.keyVersion, 0);
  }
});

test('every algorithm the envelope names comes from the current suite', async () => {
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': { ok: true, status: 204 },
    },
  });
  const suite = CRYPTO_STUB.CURRENT_SUITE;
  await app.generateAndSeal();
  const finalized = SENT_BODIES['POST /api/v1/vault/account/finalize'];
  assert.equal(finalized.kdf_algo, suite.kdf.algo);
  assert.deepStrictEqual({ ...finalized.kdf_params }, suite.kdf.params);
  assert.deepStrictEqual(
    CRYPTO_CALLS.map(([name, arg]) => [name, typeof arg === 'object' ? { ...arg } : arg]),
    [
      ['deriveAmk', suite.kdf.params],
      ['deriveAmk:algo', suite.kdf.algo],
      ['encodePublicKey', suite.kexPublicKeyAlg],
      ['encodePublicKey', suite.sigPublicKeyAlg],
      ['decodePublicKey', 'kex'],
    ]
  );
});

test('an account the server refuses to start does not reach the kit step', async () => {
  // Without the status check the body of a 409 parses as an empty object and
  // the flow carries on, deriving keys against an undefined salt.
  const { app, calls } = sealing({
    responses: {
      'POST /api/v1/vault/account': { ok: false, status: 500, json: async () => ({}) },
    },
  });
  await app.generateAndSeal();
  assert.equal(app.step, 1);
  assert.match(app.error, /could not be created/);
  // The point of the check: nothing derived from an undefined salt is offered
  // to the server.
  assert.deepEqual(calls, ['POST /api/v1/vault/account']);
});

test('a retry after a lost finalize shows the key rather than stranding it', async () => {
  // The worst failure this flow has. finalize commits, its reply is lost, and
  // the probe cannot reach the server either - so the user clicks again. The
  // account now answers 409, because the identity is already active:
  // sealed by this very page, with the secret only this page still holds.
  // Reading that as a refusal leaves an account nobody can ever open.
  let attempt = 0;
  let online = false;
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': () => {
        attempt += 1;
        return attempt === 1 ? INIT_OK : { ok: false, status: 409 };
      },
      'POST /api/v1/vault/account/finalize': () => {
        throw new TypeError('network error');
      },
      'GET /api/v1/vault/account': () => {
        if (!online) throw new TypeError('network error');
        return { ok: true, json: async () => ({ state: 'active', kex_public: 'b64' }) };
      },
    },
  });

  await app.generateAndSeal();
  assert.equal(app.step, 1, 'the first attempt cannot know yet');
  assert.match(app.error, /could not confirm from here whether your vault was set up/);
  assert.doesNotMatch(app.error, /Nothing was saved/);
  const secret = app.secretText;

  online = true;
  await app.generateAndSeal();
  assert.equal(app.step, 3);
  assert.equal(app.secretText, secret, 'the key on screen must be the sealed one');
  assert.equal(app.error, '');
  // The second attempt never generated new keys - the account answered 409
  // before reaching that point - so there is nothing here to build a signer
  // from, even though the envelope this call confirms is the first
  // attempt's. finish() is the one that must cope with that gap.
  assert.equal(app.vaultSigner, null);
  assert.equal(app.accountKexPublic, null);
});

test('an envelope sealed by another tab never shows this page key', async () => {
  // Two tabs, one identity. The other one won: the key on the server unwraps
  // with its secret, not ours. Showing ours would have the user write down a
  // key that opens nothing.
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': { ok: false, status: 409 },
      'GET /api/v1/vault/account': {
        ok: true,
        json: async () => ({ state: 'active', kex_public: 'a-key-from-another-tab' }),
      },
    },
  });
  await app.generateAndSeal();
  assert.equal(app.step, 1);
  assert.match(app.error, /already set up elsewhere/);
});

test('an account already set up before this page started says so', async () => {
  const { app } = sealing({
    responses: { 'POST /api/v1/vault/account': { ok: false, status: 409 } },
  });
  await app.generateAndSeal();
  assert.equal(app.step, 1);
  assert.match(app.error, /already been set up/);
});

test('a lost finalize response still shows the key when the account is active', async () => {
  // The worst failure this flow has: the server committed, so the identity can
  // only ever be opened with the secret this page is holding, and the browser
  // never saw the reply. Telling the user nothing was saved would send them
  // away from the only screen that can still show it - and onboarding refuses
  // to run twice, so there is no second chance.
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': () => {
        throw new TypeError('network error');
      },
      'GET /api/v1/vault/account': {
        ok: true,
        json: async () => ({ state: 'active', kex_public: 'b64' }),
      },
    },
  });
  await app.generateAndSeal();
  assert.equal(app.step, 3);
  assert.equal(app.error, '');
  // This recovery still ran inside the same attempt that drew the keys, so
  // unlike the cross-attempt retry above, the signer is there to build.
  assert.ok(app.vaultSigner);
  assert.ok(app.accountKexPublic);
});

test('a lost finalize response over an account still pending keeps the page open', async () => {
  // The read says nothing landed yet, not that nothing will: the finalize
  // may still be on its way, and only this page holds the recovery key.
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': () => {
        throw new TypeError('network error');
      },
      'GET /api/v1/vault/account': {
        ok: true,
        json: async () => ({ state: 'pending', kex_public: '' }),
      },
    },
  });
  await app.generateAndSeal();
  assert.equal(app.step, 1);
  assert.match(app.error, /could not confirm from here whether your vault was set up/);
});

test('a retry that finds the account active never claims nothing was saved', async () => {
  // A 409 on creating the account proves an ACTIVE identity exists; a non-empty
  // sentKexPublic proves this page is the one that sent an envelope. When the
  // probe that would tell those two apart cannot answer - a throttled or
  // unreachable account read - the one thing certainly false is "nothing was
  // saved", and it is the sentence that sends the user away from the only
  // screen that can still show them the recovery key.
  var started = 0;
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': () => {
        started += 1;
        return started === 1 ? INIT_OK : { ok: false, status: 409 };
      },
      'POST /api/v1/vault/account/finalize': () => {
        throw new TypeError('network error');
      },
      'GET /api/v1/vault/account': () => {
        throw new TypeError('network error');
      },
    },
  });
  await app.generateAndSeal();
  assert.ok(app.sentKexPublic);

  await app.generateAndSeal();
  assert.equal(app.step, 1);
  assert.doesNotMatch(app.error, /Nothing was saved/);
  assert.match(app.error, /do not close this page/i);
});

test('a retry keeps the secret the first attempt may already have sealed', async () => {
  // A pending account is answered again as it is, so the retry derives the
  // same keys - from the same secret. A fresh draw would put a key on screen
  // that does not open the vault.
  let attempts = 0;
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': () => {
        attempts += 1;
        if (attempts === 1) throw new TypeError('network error');
        return { ok: true, status: 204 };
      },
      'GET /api/v1/vault/account': { ok: true, json: async () => ({ state: 'pending', kex_public: '' }) },
    },
  });
  await app.generateAndSeal();
  const first = app.secretText;
  await app.generateAndSeal();
  assert.equal(app.step, 3);
  assert.equal(app.secretText, first);
});

test('the kit is built from the account state and handed to the shared download helper', () => {
  // The anchor/object-URL mechanics (insertion order, deferred revocation)
  // belong to the shared downloadBlob helper and are pinned there; this only
  // has to prove downloadKit builds the right pdf and calls that helper.
  let builtWith = null;
  let handedOff = null;
  const kitBlob = { marker: 'kit-pdf' };
  const app = component({
    location: { origin: 'https://workspace.example' },
    vaultOnboardingTools: {
      buildEmergencyKitPdf: (args) => {
        builtWith = args;
        return kitBlob;
      },
    },
    downloadBlob: (blob, filename) => { handedOff = { blob, filename }; },
    userTzDayKey: () => '2026-08-22',
  });
  app.$root = { dataset: { email: 'owner@example.com' } };
  app.secretText = 'SECRET';
  app.downloadKit();
  assert.equal(builtWith.email, 'owner@example.com');
  assert.equal(builtWith.serverUrl, 'https://workspace.example');
  assert.equal(builtWith.secretText, 'SECR-ET');
  assert.equal(builtWith.createdAt, '2026-08-22');
  assert.deepEqual(handedOff, { blob: kitBlob, filename: 'vault-emergency-kit.pdf' });
});

test('the csrf token comes from the shared helper', () => {
  // The component used to parse document.cookie itself with an unanchored
  // pattern, which matches a cookie merely ending in "csrftoken" and sends
  // the wrong value - a 403 the UI reports as "could not be created".
  let sent = null;
  const app = component({
    fetch: async (url, options) => {
      sent = options.headers['X-CSRFToken'];
      return { ok: true, status: 201 };
    },
    getCSRFToken: () => 'the-real-token',
    document: { cookie: 'mycsrftoken=decoy; csrftoken=the-real-token' },
  });
  app.post('/api/v1/vault/account');
  assert.equal(sent, 'the-real-token');
});

test('leaving the page is guarded until the key is acknowledged', async () => {
  // The key is on this page and nowhere else - not on the server, not in
  // storage. A reload or a closed tab takes it, and only the browser's own
  // prompt reaches those.
  const listeners = {};
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': { ok: true, status: 204 },
    },
    addEventListener: (type, fn) => {
      listeners[type] = fn;
    },
  });

  assert.equal(listeners.beforeunload, undefined, 'nothing to lose yet');
  await app.generateAndSeal();
  assert.equal(typeof listeners.beforeunload, 'function');

  const prevented = () => {
    let stopped = false;
    listeners.beforeunload({
      preventDefault: () => {
        stopped = true;
      },
    });
    return stopped;
  };
  assert.equal(prevented(), true, 'the key is on screen and unacknowledged');

  app.acknowledged = true;
  assert.equal(prevented(), false, 'the user says they have saved it');
});

// --- finishing onboarding --------------------------------------------------
//
// finish() hands off to the vault screen by navigating there. $root and
// location are stubbed here so a finish() that never calls
// window.location.assign fails these tests instead of disappearing into
// finish()'s own catch - which every test below did, silently, before this
// file stubbed either.
function finishing(extra = {}) {
  const navigated = [];
  const app = component({
    location: { assign: (url) => navigated.push(url) },
    ...extra,
  });
  app.$root = { dataset: { vaultUrl: '/vault/' } };
  // Stands in for what generateAndSeal's success path leaves behind - these
  // tests exercise finish() on its own, without going through it.
  app.vaultSigner = { sign: async () => new Uint8Array(1) };
  app.accountKexPublic = new Uint8Array(32);
  return { app, navigated };
}

test('acknowledging the kit creates the first vault', async () => {
  const created = [];
  const { app, navigated } = finishing({
    buildVaultCreateRequest: async () => ({ uuid: 'v1' }),
    vaultApi: { createVault: async (body) => { created.push(body); return body; } },
  });
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  assert.equal(created.length, 1);
  assert.deepEqual(navigated, ['/vault/']);
});

test('the first vault is called Personal', async () => {
  // The draft, not a bare string: the builder takes everything the create
  // form offers, and a stub that swallowed the shape would hide a caller
  // left behind by the change.
  let draft = null;
  const { app } = finishing({
    buildVaultCreateRequest: async (session, given) => { draft = given; return { uuid: 'v1' }; },
    vaultApi: { createVault: async (body) => body },
  });
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  assert.equal(typeof draft, 'object');
  assert.equal(draft.name, 'Personal');
});

test('a failed first vault keeps the user on the kit screen', async () => {
  const { app, navigated } = finishing({
    buildVaultCreateRequest: async () => ({ uuid: 'v1' }),
    vaultApi: { createVault: async () => { throw new Error('refused'); } },
  });
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  assert.equal(app.step, 3);
  assert.match(app.error, /vault could not be created/i);
  // A refused creation must not send the user anywhere: the kit screen is
  // the only place that can still show the recovery key.
  assert.deepEqual(navigated, []);
});

test('retrying the first vault never touches the account endpoints again', async () => {
  const posted = [];
  const { app } = finishing({
    buildVaultCreateRequest: async () => ({ uuid: 'v1' }),
    vaultApi: { createVault: async () => { throw new Error('refused'); } },
    fetch: async (url) => { posted.push(url); return { ok: true, status: 201, json: async () => ({}) }; },
  });
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  await app.finish();
  // The identity is already active: a retry that started or finalized it again
  // would be refused by the server and would read as a lost account.
  assert.deepEqual(posted, []);
  assert.equal(app.step, 3);
});

test('a retried first vault carries the UUID the first attempt sent', async () => {
  // The server turns a lost answer into a conflict by matching the UUID the
  // client minted. A fresh one on the retry describes a different vault, so
  // the account that lost one answer ends up with two "Personal" vaults.
  let minted = 0;
  const seen = [];
  const { app } = finishing({
    buildVaultCreateRequest: async (session, name, uuid) => { seen.push(uuid); return { uuid }; },
    vaultApi: { createVault: async () => { throw new Error('refused'); } },
    vaultCrypto: { uuidV7: () => 'first-vault-' + ++minted },
  });
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  await app.finish();
  assert.equal(seen.length, 2);
  assert.ok(seen[0], 'the UUID has to be minted here, not inside the builder');
  assert.equal(seen[0], seen[1]);
});

test('a conflict on the first vault means it is already there', async () => {
  const { app, navigated } = finishing({
    buildVaultCreateRequest: async (session, name, uuid) => ({ uuid }),
    vaultApi: {
      createVault: async () => {
        const err = new Error('conflict');
        err.status = 409;
        throw err;
      },
    },
    vaultCrypto: { uuidV7: () => 'first-vault' },
  });
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  assert.equal(app.error, '');
  assert.deepEqual(navigated, ['/vault/']);
});

test('the recovery key is not stored unless the box is ticked', async () => {
  const stored = new Map();
  const { app } = finishing({
    localStorage: { setItem: (k, v) => stored.set(k, v), removeItem: (k) => stored.delete(k) },
    buildVaultCreateRequest: async () => ({ uuid: 'v1' }),
    vaultApi: { createVault: async () => ({}) },
  });
  app.step = 3;
  app.acknowledged = true;
  app.secretText = 'A'.repeat(53);
  await app.finish();
  assert.equal(stored.size, 0);
});

test('ticking the box stores the key in the spelling the sheet shows', async () => {
  const stored = new Map();
  const { app } = finishing({
    localStorage: { setItem: (k, v) => stored.set(k, v), removeItem: (k) => stored.delete(k) },
    buildVaultCreateRequest: async () => ({ uuid: 'v1' }),
    vaultApi: { createVault: async () => ({}) },
  });
  app.step = 3;
  app.acknowledged = true;
  app.remember = true;
  app.secretText = 'A'.repeat(53);
  await app.finish();
  assert.equal(stored.get('vault.secret-key'), app.groupedSecret());
});

test('with no signer for this identity, finish sends the user to the vault without attempting to create one', async () => {
  // The lost-response recovery path in generateAndSeal can land here with
  // vaultSigner still null - a retry that found the account active without
  // generating new keys of its own. The account is real either way; only
  // the vault creation this step would normally do is unavailable, and a
  // retry that can never succeed must not trap the user on this screen.
  let attempted = false;
  const { app, navigated } = finishing({
    buildVaultCreateRequest: async () => { attempted = true; return { uuid: 'v1' }; },
    vaultApi: { createVault: async () => { attempted = true; return {}; } },
  });
  app.vaultSigner = null;
  app.accountKexPublic = null;
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  assert.equal(attempted, false);
  assert.deepEqual(navigated, ['/vault/']);
  assert.equal(app.error, '');
});

test('with no signer for this identity, the recovery key is still remembered if ticked', async () => {
  const stored = new Map();
  const { app } = finishing({
    localStorage: { setItem: (k, v) => stored.set(k, v), removeItem: (k) => stored.delete(k) },
  });
  app.vaultSigner = null;
  app.accountKexPublic = null;
  app.step = 3;
  app.acknowledged = true;
  app.remember = true;
  app.secretText = 'A'.repeat(53);
  await app.finish();
  assert.equal(stored.get('vault.secret-key'), app.groupedSecret());
});

// A throwing localStorage (Safari private mode, a storage policy, an
// extension) must never be mistaken for a failed vault creation, and must
// never block the navigation that follows - on either branch of finish().
const THROWING_STORAGE = {
  setItem: () => { throw new Error('quota exceeded'); },
  removeItem: () => { throw new Error('quota exceeded'); },
};

test('a storage failure does not turn a successful creation into a reported failure', async () => {
  const created = [];
  const { app, navigated } = finishing({
    localStorage: THROWING_STORAGE,
    buildVaultCreateRequest: async () => ({ uuid: 'v1' }),
    vaultApi: { createVault: async (body) => { created.push(body); return body; } },
  });
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  assert.equal(created.length, 1);
  assert.deepEqual(navigated, ['/vault/']);
  assert.equal(app.error, '');
});

test('a storage failure does not block the no-signer path from reaching the vault', async () => {
  let attempted = false;
  const { app, navigated } = finishing({
    localStorage: THROWING_STORAGE,
    buildVaultCreateRequest: async () => { attempted = true; return { uuid: 'v1' }; },
    vaultApi: { createVault: async () => { attempted = true; return {}; } },
  });
  app.vaultSigner = null;
  app.accountKexPublic = null;
  app.step = 3;
  app.acknowledged = true;
  await app.finish();
  assert.equal(attempted, false);
  assert.deepEqual(navigated, ['/vault/']);
  assert.equal(app.error, '');
});

test('the page\'s own requests carry the vault client\'s deadline', async () => {
  // A finalize a proxy holds open would otherwise keep the page busy for good;
  // past the deadline it lands in the catch that asks the server what it kept.
  const signals = [];
  const onboarding = component({
    fetch: async (url, init) => {
      signals.push(init.signal);
      return { ok: false, status: 500, json: async () => ({}) };
    },
  });
  onboarding.password = 'orbit-lantern-pebble-quartz-71';
  await onboarding.generateAndSeal();
  assert.ok(signals.length > 0);
  assert.ok(signals.every((signal) => signal === 'deadline'));
});

test('an account that cannot be read back is not taken for one never set up', async () => {
  const { app } = sealing({
    responses: {
      'POST /api/v1/vault/account': INIT_OK,
      'POST /api/v1/vault/account/finalize': { ok: false, status: 500 },
      'GET /api/v1/vault/account': { ok: false, status: 503 },
    },
  });
  await app.generateAndSeal();
  assert.equal(app.step, 1);
  assert.match(app.error, /could not confirm from here whether your vault was set up/);
});
