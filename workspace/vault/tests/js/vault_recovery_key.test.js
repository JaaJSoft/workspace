const test = require('node:test');
const assert = require('node:assert');
const vm = require('node:vm');
const { loadScripts } = require('../../../common/tests/js/loader');

const ENVELOPE = {
  uuid: 'acct', kdf_salt: 'c2FsdA', kdf_algo: 'argon2id',
  kdf_params: { v: '1.3', m: 19456, t: 2, p: 1 },
  wrapped_kex_priv: 'old-kex', wrapped_sig_priv: 'old-sig',
};
const WITH_PREVIOUS = {
  ...ENVELOPE,
  previous_kdf_algo: 'argon2id',
  previous_kdf_params: { v: '1.3', m: 19456, t: 2, p: 1 },
  previous_wrapped_kex_priv: 'prev-kex',
  previous_wrapped_sig_priv: 'prev-sig',
};
const CURRENT = { algo: 'argon2id', params: { v: '1.3', m: 65536, t: 3, p: 2 } };
const OLD_KEY = 'A'.repeat(53);
const NEW_KEY = 'NEWKEY0123';
const NEW_KEY_GROUPED = 'NEWK-EY01-23';
// What prepare() hands the dialog against ENVELOPE, and the dialog the page.
const ROTATION = {
  sealed: { wrapped_kex_priv: 'new-kex', wrapped_sig_priv: 'new-sig' },
  expected: 'old-kex',
  confirmFirst: false,
};
const LANDED = { ...ENVELOPE, wrapped_kex_priv: 'new-kex' };
// Another tab or device rotated first: the envelope is neither the one the
// rotation names nor its own.
const MOVED_ON = { ...ENVELOPE, wrapped_kex_priv: 'elsewhere-kex' };

// The envelope helper and the crypto are stubbed - their own behaviour is
// pinned by account_envelope.test.js and the vector suites - and the rotation
// sequence runs for real, as in vault_password.test.js. What is under test is
// the dialog around it: what it shows, and what it sends when.
function harness(overrides = {}) {
  const posts = [];
  const derived = [];
  const decoded = [];
  const buffers = [];
  const order = [];
  const windowEvents = [];
  const kits = [];
  const session = {
    locks: 0, unlocked: true, remembered: overrides.remembered || null, envelope: overrides.envelope || ENVELOPE,
    // The stored envelope the session on screen was opened by: the one a
    // rotation replaces, unless a test says the new key opened it.
    openedBy: overrides.openedBy === undefined ? 'old-kex' : overrides.openedBy,
  };
  const fresh = (n) => { const b = Uint8Array.from({ length: 4 }, () => n); buffers.push(b); return b; };
  const ctx = loadScripts(
    [
      // For the one sentence the gate and the dialogs share.
      'workspace/vault/ui/static/vault/ui/js/vault_unlock.js',
      'workspace/vault/ui/static/vault/ui/js/envelope_rotation.js',
      'workspace/vault/ui/static/vault/ui/js/opening_key.js',
      'workspace/vault/ui/static/vault/ui/js/emergency_kit.js',
      'workspace/vault/ui/static/vault/ui/js/vault_recovery_key.js',
    ],
    {
      vaultCrypto: {
        CURRENT_SUITE: { kdf: CURRENT },
        randomBytes: () => fresh(5),
        crockfordEncode: () => NEW_KEY,
        crockfordDecode: overrides.crockfordDecode || ((text) => { decoded.push(text); return fresh(9); }),
        fromBase64Url: () => new Uint8Array(32),
      },
      vaultEnvelope: {
        deriveUnwrapKey: overrides.deriveUnwrapKey
          ? async (fields, password, secret) => { derived.push([fields.kdf_params, password, secret]); return overrides.deriveUnwrapKey(fresh); }
          : async (fields, password, secret) => { derived.push([fields.kdf_params, password, secret]); return fresh(7); },
        openKeys: overrides.openKeys || (async () => ({ kexPriv: fresh(1), sigSeed: fresh(2) })),
        // The contract of the real helper, pinned by account_envelope.test.js.
        openWithFallback: overrides.openWithFallback || async function (envelope, password, secret) {
          const unwrapKey = await this.deriveUnwrapKey(envelope, password, secret);
          try {
            return { opened: 'current', unwrapKey, keys: await this.openKeys(unwrapKey, envelope) };
          } catch (err) {
            if (err && err.name === 'UnsupportedAlgorithmError') throw err;
            const wrong = new Error('wrong'); wrong.name = 'VaultEnvelopeWrongPassword'; throw wrong;
          }
        },
        sealAndReread: overrides.sealAndReread || (async () => ({ wrapped_kex_priv: 'new-kex', wrapped_sig_priv: 'new-sig' })),
        rotateBody: (sealed, expected) => ({ ...sealed, expected_wrapped_kex_priv: expected }),
        previousOf: (envelope) => (envelope.previous_wrapped_kex_priv ? { wrapped_kex_priv: envelope.previous_wrapped_kex_priv } : null),
      },
      vaultApi: {
        fetchEnvelope: overrides.fetchEnvelope || (async () => {
          if (session.offline) throw new TypeError('network error');
          return session.envelope;
        }),
        confirmEnvelope: overrides.confirmEnvelope || (async (expected) => { order.push(['confirm', expected]); }),
        rotateEnvelope: overrides.rotateEnvelope || (async (body) => {
          order.push(['rotate']);
          posts.push(body);
          return null;
        }),
      },
      vaultSession: {
        rememberedSecret: () => session.remembered,
        rememberDevice: (text) => { order.push(['remember', text]); session.remembered = text; },
        forgetDevice: () => { order.push(['forget']); session.remembered = null; },
        envelopeWrites: overrides.envelopeWrites || (() => null),
        lock: () => { order.push(['lock']); session.locks += 1; session.unlocked = false; },
        isUnlocked: () => session.unlocked,
        openedEnvelope: () => session.openedBy,
      },
      // Already on the page, so the loader resolves without a script tag.
      vaultOnboardingTools: overrides.vaultOnboardingTools === undefined
        ? { buildEmergencyKitPdf: (kit) => { kits.push(kit); return { pdf: true }; } }
        : overrides.vaultOnboardingTools,
      document: overrides.document,
      downloadBlob: (blob, filename) => { kits.push({ blob, filename }); },
      userTzDayKey: () => '2026-11-26',
      location: { origin: 'https://workspace.example' },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
      dispatchEvent: (event) => {
        assert.equal(event.type, 'vault-recovery-key-outcome');
        order.push(['told', event.detail.outcome]);
        windowEvents.push([event.detail.outcome, event.detail.rotation.sealed.wrapped_kex_priv]);
      },
    }
  );
  const component = ctx.vaultRecoveryKeyChange();
  const events = [];
  component.$dispatch = (name) => events.push(name);
  const focused = [];
  component.$root = {
    dataset: { email: 'owner@example.com', kitBundle: '/static/kit.js' },
    querySelector: (selector) => ({ focus: () => focused.push({ selector, busy: component.busy }) }),
  };
  component.$nextTick = (callback) => callback();
  component.init();
  return { ctx, component, posts, derived, decoded, buffers, session, events, windowEvents, order, kits, focused };
}

function typed(component, overrides = {}) {
  Object.assign(component, { currentPassword: 'the password', secretText: OLD_KEY, ...overrides });
}

async function shown(overrides = {}) {
  const h = harness(overrides);
  typed(h.component, h.session.remembered ? { secretText: h.component.secretText } : {});
  await h.component.prepare();
  assert.equal(h.component.step, 'kit', h.component.error);
  return h;
}

const gone = (status) => { const err = new Error('refused'); err.status = status; return err; };
const tick = () => new Promise((resolve) => setImmediate(resolve));
// What left the dialog, and what it wrote: the page is told separately.
const acts = (h) => h.order.filter(([name]) => name !== 'told');
const told = (h) => h.windowEvents.map(([outcome]) => outcome);

// --- the first step: nothing leaves, and a key appears only if the account opened

test('without a password the first step stays closed', async () => {
  const h = harness();
  typed(h.component, { currentPassword: '' });
  assert.equal(h.component.canPrepare(), false);
  await h.component.prepare();
  assert.deepStrictEqual(h.derived, []);
  assert.equal(h.component.step, 'credentials');
});

test('a wrong password or key draws no new key and sends nothing', async () => {
  const h = harness({ openKeys: async () => { throw new Error('tag mismatch'); } });
  typed(h.component);
  await h.component.prepare();
  assert.equal(h.component.error, 'Master password or recovery key is incorrect.');
  assert.equal(h.component.step, 'credentials');
  assert.equal(h.component.nextSecretText, '');
  assert.deepStrictEqual(h.events, []);
  assert.deepStrictEqual(h.order, []);
});

// --- a key this device remembers, which may have been replaced from elsewhere

const TYPED_KEY = 'C'.repeat(53);

test('with a remembered key, a failed open blames neither the password nor the key alone', async () => {
  const h = harness({ remembered: OLD_KEY, openKeys: async () => { throw new Error('tag mismatch'); } });
  typed(h.component, { secretText: h.component.secretText });
  await h.component.prepare();
  // The same tag fails for both, and the key is one the user cannot see:
  // the message names the two causes, in the unlock form's words.
  assert.match(h.component.error, /Either the master password is wrong/);
  assert.match(h.component.error, /the recovery key remembered on this device is not the right one/);
  assert.match(h.component.error, /was replaced since/);
  assert.equal(h.component.step, 'credentials');
  assert.deepStrictEqual(h.order, []);
  // A mistyped password fails the same way: the device keeps its key.
  assert.equal(h.session.remembered, OLD_KEY);
  assert.equal(h.component.secretRemembered, true);
});

test('setting the remembered key aside asks for one, and leaves the device as it is', () => {
  const h = harness({ remembered: OLD_KEY });
  assert.equal(h.component.secretRemembered, true);
  h.component.typeAnotherKey();
  assert.equal(h.component.secretRemembered, false);
  assert.equal(h.component.secretText, '', 'the remembered key was printed into the field');
  assert.deepStrictEqual(h.focused.map((entry) => entry.selector), ['[data-opening-key]']);
  assert.equal(h.session.remembered, OLD_KEY);
  h.component.currentPassword = 'the password';
  assert.equal(h.component.canPrepare(), false);
  h.component.secretText = TYPED_KEY;
  assert.equal(h.component.canPrepare(), true);
});

// The device holds a key replaced from elsewhere, and its owner types the
// one in place.
async function shownWithTypedKey(overrides = {}) {
  const h = harness({ remembered: OLD_KEY, ...overrides });
  h.component.typeAnotherKey();
  typed(h.component, { secretText: TYPED_KEY });
  await h.component.prepare();
  assert.equal(h.component.step, 'kit', h.component.error);
  return h;
}

test('a key typed in place of the remembered one opens the account, and the device is handed the new key', async () => {
  const h = await shownWithTypedKey();
  assert.equal(h.decoded[0], TYPED_KEY);
  assert.equal(h.component.secretText, '', 'a typed key outlived the step it was typed on');
  // The device remembered a key when the dialog came up: it holds the new
  // one unless told not to, and the stale one is gone either way.
  assert.equal(h.component.remember, true);
  h.component.acknowledged = true;
  await h.component.replace();
  assert.deepStrictEqual(acts(h), [['rotate'], ['remember', NEW_KEY_GROUPED], ['lock']]);
  assert.equal(h.session.remembered, NEW_KEY_GROUPED);
});

test('an attempt withdrawn after a key was typed goes on asking for one', async () => {
  const h = await shownWithTypedKey({ rotateEnvelope: async () => { throw gone(409); } });
  h.component.acknowledged = true;
  await h.component.replace();
  assert.equal(h.component.step, 'credentials');
  // The device still holds the key that was set aside: read again, it would
  // be back in place of the field, to fail once more.
  assert.equal(h.component.secretRemembered, false);
  assert.equal(h.component.secretText, '');
  assert.equal(h.session.remembered, OLD_KEY);
});

test('a current key that does not decode says so and asks for it again', async () => {
  const h = harness({ remembered: OLD_KEY, crockfordDecode: () => { throw new Error('bad symbol'); } });
  typed(h.component, { secretText: h.component.secretText });
  await h.component.prepare();
  assert.match(h.component.error, /could not be read/);
  assert.deepStrictEqual(h.derived, []);
  assert.equal(h.component.secretRemembered, false);
  assert.equal(h.component.secretText, '');
});

test('an envelope this build cannot read asks for a reload, not for the password again', async () => {
  const unsupported = new Error('unknown aead'); unsupported.name = 'UnsupportedAlgorithmError';
  const h = harness({ openKeys: async () => { throw unsupported; } });
  typed(h.component);
  await h.component.prepare();
  assert.equal(h.component.error, 'This vault was saved by a newer version of the app. Reload the page to update it.');
  assert.equal(h.component.step, 'credentials');
});

test('a reseal that does not reread shows no key', async () => {
  const h = harness({
    sealAndReread: async () => { const e = new Error('x'); e.name = 'VaultEnvelopeMismatch'; throw e; },
  });
  typed(h.component);
  await h.component.prepare();
  assert.equal(h.component.error, 'The new recovery key could not be applied.');
  assert.equal(h.component.step, 'credentials');
  assert.equal(h.component.nextSecretText, '');
});

test('the new key is shown before anything is sent', async () => {
  const h = await shown();
  assert.equal(h.component.groupedSecret(), NEW_KEY_GROUPED);
  assert.deepStrictEqual(h.events, ['vault-recovery-key-shown']);
  assert.deepStrictEqual(h.order, [], 'a request or a storage write left before the key was saved');
  assert.equal(h.session.locks, 0);
});

test('the same password seals under the new key, spelled as the kit prints it', async () => {
  const h = await shown();
  assert.deepStrictEqual(h.decoded, [OLD_KEY, NEW_KEY_GROUPED]);
  assert.deepStrictEqual(
    JSON.parse(JSON.stringify(h.derived.map(([params, password]) => [params, password]))),
    [[ENVELOPE.kdf_params, 'the password'], [CURRENT.params, 'the password']]
  );
  // Two different secrets went into the two derivations.
  assert.notStrictEqual(h.derived[0][2], h.derived[1][2]);
});

test('the password and every raw buffer are gone once the key is on screen', async () => {
  const h = await shown();
  assert.equal(h.component.currentPassword, '');
  assert.equal(h.component.secretText, '');
  assert.ok(h.buffers.length >= 6);
  for (const buffer of h.buffers) assert.deepStrictEqual(Array.from(buffer), [0, 0, 0, 0]);
});

test('the raw buffers are zeroed on a failure too', async () => {
  const h = harness({ sealAndReread: async () => { throw new Error('x'); } });
  typed(h.component);
  await h.component.prepare();
  for (const buffer of h.buffers) assert.deepStrictEqual(Array.from(buffer), [0, 0, 0, 0]);
});

test('the envelope is read only once the unlock has written it back', async () => {
  let release;
  const writes = new Promise((resolve) => { release = resolve; });
  let fetched = 0;
  const h = harness({ envelopeWrites: () => writes, fetchEnvelope: async () => { fetched += 1; return ENVELOPE; } });
  typed(h.component);
  const pending = h.component.prepare();
  await tick();
  assert.equal(fetched, 0, 'the envelope was read under the unlock\'s writes');
  release();
  await pending;
  assert.equal(fetched, 1);
});

test('a dialog that went away during the derivation shows nothing', async () => {
  let release;
  let calls = 0;
  const h = harness({
    deriveUnwrapKey: (fresh) => {
      calls += 1;
      if (calls > 1) return fresh(7);
      return new Promise((resolve) => { release = () => resolve(fresh(7)); });
    },
  });
  typed(h.component);
  const pending = h.component.prepare();
  await tick();
  h.component.destroy();
  release();
  await pending;
  assert.deepStrictEqual(h.events, []);
  assert.equal(h.component.nextSecretText, '');
  for (const [, password] of h.derived) assert.notEqual(password, '');
  for (const buffer of h.buffers) assert.deepStrictEqual(Array.from(buffer), [0, 0, 0, 0]);
});

// --- the kit

test('the first step can be left while it prepares, the second not while a rotation is out', async () => {
  // Nothing is sent before the second step is confirmed: a read that stalls
  // must not hold its user in a dialog that has changed nothing.
  let answer;
  const first = harness({ fetchEnvelope: () => new Promise((resolve) => { answer = () => resolve(ENVELOPE); }) });
  typed(first.component);
  const preparing = first.component.prepare();
  await tick();
  assert.equal(first.component.busy, true);
  assert.equal(first.component.closable(), true);
  first.component.destroy();
  answer();
  await preparing;
  assert.deepStrictEqual(first.events, [], 'a key prepared for a dialog that left was shown');

  const second = await shown({ rotateEnvelope: () => new Promise(() => {}) });
  assert.equal(second.component.closable(), true);
  second.component.acknowledged = true;
  second.component.replace();
  await tick();
  assert.equal(second.component.closable(), false);
});

test('the kit carries the new key and the account it belongs to', async () => {
  const h = await shown();
  await h.component.downloadKit();
  assert.deepStrictEqual(JSON.parse(JSON.stringify(h.kits[0])), {
    email: 'owner@example.com',
    serverUrl: 'https://workspace.example',
    secretText: NEW_KEY_GROUPED,
    createdAt: '2026-11-26',
  });
  assert.equal(h.kits[1].filename, 'vault-emergency-kit.pdf');
  assert.deepStrictEqual(h.order, [], 'saving the kit sent something');
});

test('a kit that cannot be built says to write the key down', async () => {
  // No bundle on the page and a script tag that fails to load.
  const h = harness({
    vaultOnboardingTools: null,
    document: {
      createElement: () => ({}),
      head: { appendChild: (script) => { setImmediate(() => script.onerror()); } },
    },
  });
  typed(h.component);
  await h.component.prepare();
  await h.component.downloadKit();
  assert.equal(h.component.kitError, 'The emergency kit could not be produced. Write the key down instead, or try again.');
  assert.equal(h.component.step, 'kit', 'the key left the screen with the failure');
});

test('a kit download leaves what the step says of a rotation in doubt', async () => {
  // Once a rotation went unanswered the step no longer says that nothing has
  // changed: the line that says to keep the key is all there is, and a
  // download, working or not, must not take it away.
  let build = () => ({ pdf: true });
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: async () => { throw new TypeError('network error'); },
    vaultOnboardingTools: { buildEmergencyKitPdf: () => build() },
  });
  h.component.acknowledged = true;
  await h.component.replace();
  const said = h.component.error;
  assert.match(said, /could not check whether your recovery key was replaced/);
  await h.component.downloadKit();
  assert.equal(h.component.error, said);
  assert.equal(h.component.kitError, '');
  build = () => { throw new Error('no pdf'); };
  await h.component.downloadKit();
  assert.equal(h.component.error, said);
  assert.match(h.component.kitError, /could not be produced/);
  // The next download that works takes the kit's own line away, and only it.
  build = () => ({ pdf: true });
  await h.component.downloadKit();
  assert.equal(h.component.error, said);
  assert.equal(h.component.kitError, '');
});

// --- the second step: the rotation, and only once the key is acknowledged

test('a kit asked for a key since withdrawn is not saved', async () => {
  // The bundle was still loading when a conflict sent the step back: the kit
  // of that key would read exactly like a valid one.
  for (const fails of [false, true]) {
    const h = await shown({ remembered: OLD_KEY });
    let settle;
    h.ctx.vaultEmergencyKit.load = () => new Promise((resolve, reject) => {
      settle = () => (fails ? reject(new Error('no bundle')) : resolve());
    });
    const asked = h.component.downloadKit();
    h.component.withdraw();
    settle();
    await asked;
    assert.deepStrictEqual(h.kits, [], `fails ${fails}`);
    assert.equal(h.component.error, '', `fails ${fails}`);
    assert.equal(h.component.kitError, '', `fails ${fails}`);
  }
});

test('nothing is sent until the key is acknowledged as saved', async () => {
  const h = await shown();
  assert.equal(h.component.canReplace(), false);
  await h.component.replace();
  assert.deepStrictEqual(h.order, []);
  h.component.acknowledged = true;
  assert.equal(h.component.canReplace(), true);
});

test('a success rotates against the envelope read, hands the device the new key, tells the page, then locks', async () => {
  const h = await shown({ remembered: OLD_KEY });
  assert.equal(h.component.remember, true, 'a device that held the old key did not default to holding the new one');
  h.component.acknowledged = true;
  await h.component.replace();
  assert.equal(h.posts.length, 1);
  assert.equal(h.posts[0].expected_wrapped_kex_priv, 'old-kex');
  assert.equal(h.posts[0].wrapped_kex_priv, 'new-kex');
  // The page hears that a rotation is out before it leaves, the device is
  // handed the key before the page hears it landed, and the lock comes last.
  assert.deepStrictEqual(h.order, [
    ['told', 'sending'],
    ['rotate'],
    ['remember', NEW_KEY_GROUPED],
    ['told', 'landed'],
    ['lock'],
  ]);
});

test('a device that is not to remember the key forgets the old one', async () => {
  const h = await shown({ remembered: OLD_KEY });
  h.component.acknowledged = true;
  h.component.remember = false;
  await h.component.replace();
  assert.deepStrictEqual(acts(h), [['rotate'], ['forget'], ['lock']]);
  assert.equal(h.session.remembered, null);
});

test('a device that did not remember the old key is not handed the new one unasked', async () => {
  const h = await shown();
  assert.equal(h.component.remember, false);
});

test('a current envelope the dialog opened is confirmed before the rotation', async () => {
  const h = await shown({ envelope: WITH_PREVIOUS });
  h.component.acknowledged = true;
  await h.component.replace();
  assert.deepStrictEqual(acts(h).slice(0, 2), [['confirm', 'old-kex'], ['rotate']]);
});

test('an account the previous envelope opened is rotated without a confirm', async () => {
  const h = await shown({
    envelope: WITH_PREVIOUS,
    openWithFallback: async () => ({
      opened: 'previous', unwrapKey: Uint8Array.of(7), keys: { kexPriv: Uint8Array.of(1), sigSeed: Uint8Array.of(2) },
    }),
  });
  h.component.acknowledged = true;
  await h.component.replace();
  assert.deepStrictEqual(acts(h)[0], ['rotate']);
  assert.equal(h.posts[0].expected_wrapped_kex_priv, 'old-kex');
});

test('a refused confirm stops before the rotation and keeps the key on screen', async () => {
  // Throttled or failed, the confirm is reported as the rotation would be.
  for (const [status, wording] of [[429, /Too many changes to this account/], [503, /could not be replaced\. Try again\./]]) {
    const h = await shown({ envelope: WITH_PREVIOUS, confirmEnvelope: async () => { throw gone(status); } });
    h.component.acknowledged = true;
    await h.component.replace();
    assert.deepStrictEqual(h.posts, [], `status ${status}`);
    assert.equal(h.session.locks, 0);
    assert.match(h.component.error, wording);
    assert.equal(h.component.step, 'kit');
  }
});

test('a 409 says this attempt replaced nothing, withdraws the new key and keeps the session open', async () => {
  const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw gone(409); } });
  h.component.acknowledged = true;
  await h.component.replace();
  assert.match(h.component.error, /this attempt replaced nothing and left your recovery key as it was/);
  // The conflict is evidence that something changed elsewhere, and that may
  // be the key itself: the message must not vouch for the old one.
  assert.doesNotMatch(h.component.error, /still works/);
  assert.equal(h.component.step, 'credentials');
  assert.equal(h.component.nextSecretText, '');
  assert.equal(h.component.canReplace(), false);
  assert.equal(h.session.remembered, OLD_KEY);
  assert.equal(h.session.locks, 0);
  assert.deepStrictEqual(told(h), ['sending', 'absent']);
  // The button that was focused left with the second step. The first one
  // takes the focus once its fields are usable: a disabled field refuses it.
  assert.deepStrictEqual(h.focused.map((entry) => ({ ...entry })), [{ selector: '[data-step-focus]', busy: false }]);
});

test('a step that stays on screen keeps the focus where it is', async () => {
  const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw gone(429); } });
  h.component.acknowledged = true;
  await h.component.replace();
  assert.equal(h.component.step, 'kit');
  assert.equal(h.focused.length, 0);
});

test('a throttled rotation keeps the key on screen for a later attempt', async () => {
  let refuse = true;
  const h = await shown({
    rotateEnvelope: async (body) => { if (refuse) throw gone(429); h.posts.push(body); return null; },
  });
  h.component.acknowledged = true;
  await h.component.replace();
  assert.match(h.component.error, /Too many changes to this account/);
  assert.equal(h.component.step, 'kit');
  assert.equal(h.component.groupedSecret(), NEW_KEY_GROUPED);
  refuse = false;
  await h.component.replace();
  assert.equal(h.posts.length, 1);
  assert.equal(h.session.locks, 1);
});

test('a rotation whose answer was lost, and landed, is a replacement', async () => {
  for (const status of [undefined, 409]) {
    const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw gone(status); } });
    // What the server holds once the lost request has been applied.
    h.session.envelope = LANDED;
    h.component.acknowledged = true;
    await h.component.replace();
    assert.equal(h.component.error, '', `status ${status}`);
    assert.deepStrictEqual(acts(h), [['remember', NEW_KEY_GROUPED], ['lock']]);
    assert.deepStrictEqual(told(h), ['sending', 'landed']);
  }
});

test('a rotation the server itself refused replaced nothing', async () => {
  // A refusal from the application is the one answer that rules a write out.
  const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw gone(400); } });
  h.component.acknowledged = true;
  await h.component.replace();
  assert.equal(h.component.error, 'Your recovery key could not be replaced. Try again.');
  assert.equal(h.component.step, 'kit');
  assert.equal(h.component.outcomeUnknown, false);
  assert.equal(h.session.remembered, OLD_KEY);
  assert.deepStrictEqual(acts(h), []);
  assert.deepStrictEqual(told(h), ['sending', 'absent']);
});

test('a refusal the server made itself stands when the envelope cannot be read back', async () => {
  // Throttled, or refused as malformed: the one copy there is was turned
  // away, whatever the read that follows becomes. Called unknown, it would be
  // sent again at the next unlock without anyone asking.
  for (const [status, message] of [[429, /Too many changes to this account/], [400, /could not be replaced\. Try again\./]]) {
    const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw gone(status); } });
    h.session.offline = true;
    h.component.acknowledged = true;
    await h.component.replace();
    assert.deepStrictEqual(told(h), ['sending', 'absent'], `status ${status}`);
    assert.match(h.component.error, message, `status ${status}`);
    assert.equal(h.component.outcomeUnknown, false, `status ${status}`);
    assert.equal(h.component.step, 'kit', `status ${status}`);
  }
});

test('a conflict with the envelope out of reach stays open', async () => {
  // The one refusal that speaks of the envelope: it is no longer the one
  // named, and may be this rotation's own.
  const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw gone(409); } });
  h.session.offline = true;
  h.component.acknowledged = true;
  await h.component.replace();
  assert.deepStrictEqual(told(h), ['sending', 'unknown']);
  assert.match(h.component.error, /could not check/);
  assert.equal(h.component.step, 'kit');
});

test('a rotation that got no answer is not called absent on an envelope read too early', async () => {
  // No answer, or a gateway's: the server may still be holding the request,
  // and commit it after this read came back with the old envelope.
  for (const failure of [new TypeError('network error'), gone(502), gone(504)]) {
    const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw failure; } });
    h.component.acknowledged = true;
    await h.component.replace();
    const label = `status ${failure.status}`;
    assert.match(h.component.error, /could not check whether your recovery key was replaced/, label);
    assert.equal(h.component.step, 'kit', label);
    assert.equal(h.component.outcomeUnknown, true, label);
    assert.deepStrictEqual(told(h), ['sending', 'unknown'], label);
    assert.deepStrictEqual(acts(h), [], label);
  }
});

test('a rotation that got no answer and can no longer land is not called void', async () => {
  // A third envelope is in place: the rotation, conditional on the one it
  // read, can never be committed now. Whether it was before that envelope
  // arrived is beyond telling - a password change made since with the new
  // key seals an envelope this key opens.
  for (const failure of [new TypeError('network error'), gone(502)]) {
    const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw failure; } });
    h.session.envelope = MOVED_ON;
    h.component.acknowledged = true;
    await h.component.replace();
    const label = `status ${failure.status}`;
    assert.deepStrictEqual(told(h), ['sending', 'superseded'], label);
    assert.match(h.component.error, /can no longer tell whether the new recovery key/, label);
    assert.match(h.component.error, /Keep that key/, label);
    assert.doesNotMatch(h.component.error, /opens nothing|discard|not replaced/, label);
    // Nothing more to send: the step is over, and nothing was done to the device.
    assert.equal(h.component.step, 'credentials', label);
    assert.equal(h.component.outcomeUnknown, false, label);
    assert.deepStrictEqual(acts(h), [], label);
  }
});

test('a conflict on the only copy sent replaced nothing, whatever the envelope became', async () => {
  // The server answered the one request there was: it was never applied.
  const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw gone(409); } });
  h.session.envelope = MOVED_ON;
  h.component.acknowledged = true;
  await h.component.replace();
  assert.deepStrictEqual(told(h), ['sending', 'absent']);
  assert.match(h.component.error, /this attempt replaced nothing/);
});

test('a confirm that failed with nothing sent replaced nothing, server in reach or not', async () => {
  for (const offline of [false, true]) {
    const h = await shown({
      envelope: WITH_PREVIOUS,
      confirmEnvelope: async () => { throw new TypeError('network error'); },
    });
    h.session.offline = offline;
    h.component.acknowledged = true;
    await h.component.replace();
    assert.equal(h.component.error, 'Your recovery key could not be replaced. Try again.', `offline ${offline}`);
    assert.equal(h.component.outcomeUnknown, false);
    assert.deepStrictEqual(h.posts, []);
    assert.deepStrictEqual(told(h), ['sending', 'absent']);
  }
});

test('a rotation nobody answered, with the server out of reach, is not called a failure', async () => {
  // The request died on the wire and so does the question that follows it:
  // the key on screen may be the one in place, or may open nothing.
  const h = await shown({ remembered: OLD_KEY, rotateEnvelope: async () => { throw new TypeError('network error'); } });
  h.session.offline = true;
  h.component.acknowledged = true;
  await h.component.replace();
  assert.match(h.component.error, /could not check whether your recovery key was replaced/);
  assert.doesNotMatch(h.component.error, /could not be replaced|opens nothing/);
  assert.equal(h.component.step, 'kit');
  assert.equal(h.component.groupedSecret(), NEW_KEY_GROUPED);
  assert.equal(h.component.canReplace(), true, 'the key cannot be tried again');
  assert.equal(h.session.remembered, OLD_KEY);
  assert.equal(h.session.locks, 0);
  assert.deepStrictEqual(h.windowEvents, [['sending', 'new-kex'], ['unknown', 'new-kex']]);
  // The step can no longer say that nothing has changed.
  assert.equal(h.component.outcomeUnknown, true);
});

test('trying again settles a rotation nobody answered, whichever way it went', async () => {
  for (const landed of [true, false]) {
    let calls = 0;
    const h = await shown({
      remembered: OLD_KEY,
      rotateEnvelope: async (body) => {
        calls += 1;
        if (calls === 1) throw new TypeError('network error');
        // The second request finds what the first left: a conflict when it
        // had landed, an envelope still to replace when it had not.
        if (landed) throw gone(409);
        h.posts.push(body);
        return null;
      },
    });
    h.session.offline = true;
    h.component.acknowledged = true;
    await h.component.replace();
    h.session.offline = false;
    if (landed) h.session.envelope = { ...ENVELOPE, wrapped_kex_priv: 'new-kex' };
    await h.component.replace();
    assert.equal(h.component.error, '', `landed ${landed}`);
    assert.equal(h.session.remembered, NEW_KEY_GROUPED);
    assert.equal(h.session.locks, 1);
    assert.equal(told(h).at(-1), 'landed');
  }
});

test('a later refusal does not clear an earlier attempt still in doubt, and a conflict only ends the doubt', async () => {
  // The first request may still land. A throttle on the second says nothing
  // about it. A conflict says the envelope both name has moved, so neither
  // can be committed any more - but not that the first never was.
  for (const [status, outcome] of [[429, 'unknown'], [400, 'unknown'], [409, 'superseded']]) {
    let calls = 0;
    const h = await shown({
      rotateEnvelope: async () => {
        calls += 1;
        if (calls === 1) throw new TypeError('network error');
        if (status === 409) h.session.envelope = MOVED_ON;
        throw gone(status);
      },
    });
    h.session.offline = true;
    h.component.acknowledged = true;
    await h.component.replace();
    assert.equal(h.component.outcomeUnknown, true);
    h.session.offline = false;
    await h.component.replace();
    assert.equal(told(h).at(-1), outcome, `status ${status}`);
    assert.equal(h.component.outcomeUnknown, outcome === 'unknown', `status ${status}`);
    if (outcome === 'unknown') {
      assert.match(h.component.error, /could not check/);
    } else {
      assert.equal(h.component.step, 'credentials');
      assert.match(h.component.error, /can no longer tell/);
      assert.doesNotMatch(h.component.error, /opens nothing|discard/);
    }
  }
});

test('the step stops saying nothing has changed while the request is out', async () => {
  // The server may already have committed it by the time the eye reaches
  // the warning.
  let release;
  const h = await shown({ rotateEnvelope: () => new Promise((resolve) => { release = () => resolve(null); }) });
  h.component.acknowledged = true;
  assert.equal(h.component.outcomeUnknown, false);
  const pending = h.component.replace();
  await tick();
  assert.equal(h.component.outcomeUnknown, true);
  release();
  await pending;
});

test('an unanswered rotation is reported to the page even after a lock took the dialog', async () => {
  // The lock could only assume the key was never sent. Left at that, the page
  // would tell its owner to throw away a key that may open the account.
  let release;
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: () => new Promise((resolve, reject) => { release = () => reject(new TypeError('network error')); }),
  });
  h.session.offline = true;
  h.component.acknowledged = true;
  const pending = h.component.replace();
  await tick();
  h.component.destroy();
  release();
  await pending;
  assert.deepStrictEqual(told(h), ['sending', 'unknown']);
  assert.equal(h.session.remembered, OLD_KEY);
});

test('a rotation that lands after a lock took the dialog still reaches the device and the page', async () => {
  // The account opens with the new key from that moment on, dialog or not: a
  // device left holding the old one would go on unlocking with it, and the
  // page would go on saying nothing was replaced.
  let release;
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: () => new Promise((resolve) => { release = () => resolve(null); }),
  });
  h.component.acknowledged = true;
  const pending = h.component.replace();
  await tick();
  h.component.destroy();
  release();
  await pending;
  assert.equal(h.session.remembered, NEW_KEY_GROUPED);
  assert.deepStrictEqual(h.windowEvents.at(-1), ['landed', 'new-kex']);
});

test('a device told to forget while the answer was out is not handed the new key', async () => {
  // The lock took the dialog, and the gate's Forget was pressed before the
  // answer came: that is the later word on what this device keeps.
  let release;
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: () => new Promise((resolve) => { release = () => resolve(null); }),
  });
  h.component.acknowledged = true;
  h.component.remember = true;
  const pending = h.component.replace();
  await tick();
  h.component.destroy();
  h.session.remembered = null;
  release();
  await pending;
  assert.equal(h.session.remembered, null);
  assert.equal(acts(h).some(([name]) => name === 'remember'), false);
  // The page is told all the same, and the gate asks for the new key.
  assert.deepStrictEqual(h.windowEvents.at(-1), ['landed', 'new-kex']);
});

test('an answer that comes after the old key unlocked again still locks, and the device holds no old key', async () => {
  // The request was still out when that unlock read the envelope, so the old
  // key opened the page again. The next gate must ask for the new one.
  for (const [typedAtTheGate, remember, kept] of [
    // The device went on holding its key: the dialog's choice stands.
    [OLD_KEY, true, NEW_KEY_GROUPED],
    [OLD_KEY, false, null],
    // An older key typed and remembered at that gate is not the one in place.
    ['OLDER-KEY', true, null],
  ]) {
    let release;
    const h = await shown({
      remembered: OLD_KEY,
      rotateEnvelope: () => new Promise((resolve) => { release = () => resolve(null); }),
    });
    // What the page recorded of its last unlock, as the dialog reads it.
    h.component.recoveryKeyOpenedBy = 'old-kex';
    h.component.acknowledged = true;
    h.component.remember = remember;
    const pending = h.component.replace();
    await tick();
    h.component.destroy();
    h.session.remembered = typedAtTheGate;
    release();
    await pending;
    assert.equal(h.session.remembered, kept, `${typedAtTheGate} ${remember}`);
    assert.equal(h.session.locks, 1);
    assert.deepStrictEqual(h.windowEvents.at(-1), ['landed', 'new-kex']);
  }
});

test('an answer that comes after the new key unlocked leaves the device and that session to it', async () => {
  // The rotation is in place and its answer held. The user locks, unlocks
  // with the new key and declines to have it remembered: the dialog's own
  // choice, made before that, must not put the key back on the device, nor
  // lock the session the new key just opened.
  let release;
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: () => new Promise((resolve) => { release = () => resolve(null); }),
  });
  // What the page recorded of its last unlock, as the dialog reads it.
  h.component.recoveryKeyOpenedBy = 'old-kex';
  h.component.acknowledged = true;
  h.component.remember = true;
  const pending = h.component.replace();
  await tick();
  h.component.destroy();
  h.session.remembered = null;
  h.component.recoveryKeyOpenedBy = 'new-kex';
  release();
  await pending;
  assert.equal(h.session.remembered, null, 'a key the last unlock declined to remember was stored');
  assert.deepStrictEqual(acts(h).map(([name]) => name).filter((name) => ['remember', 'forget', 'lock'].includes(name)), []);
  assert.deepStrictEqual(h.windowEvents.at(-1), ['found', 'new-kex']);
});

test('an answer found by reading the envelope after the new key unlocked is handed over the same way', async () => {
  // The request failed in transit and the envelope read back is the new one.
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: async () => {
      h.session.envelope = LANDED;
      h.component.destroy();
      h.component.recoveryKeyOpenedBy = 'new-kex';
      throw new TypeError('network error');
    },
  });
  h.component.recoveryKeyOpenedBy = 'old-kex';
  h.component.acknowledged = true;
  await h.component.replace();
  assert.equal(h.session.remembered, OLD_KEY);
  assert.equal(h.session.locks, 0);
  assert.deepStrictEqual(h.windowEvents.at(-1), ['found', 'new-kex']);
});

test('an answer that comes after a later key unlocked the page undoes nothing of that unlock', async () => {
  // The rotation landed and its answer was held. From another device the new
  // key was proved and replaced in turn; this page, locked meanwhile, was
  // unlocked with that later key and told to remember it.
  let release;
  const { h, mixin, lock } = await wired({
    remembered: OLD_KEY,
    rotateEnvelope: () => new Promise((resolve) => { release = () => resolve(null); }),
  });
  mixin.recoveryKeyUnlocked();
  h.component.acknowledged = true;
  const pending = h.component.replace();
  await tick();
  lock();
  Object.assign(h.session, { unlocked: true, openedBy: 'elsewhere-kex', remembered: 'LATER-KEY' });
  mixin.recoveryKeyUnlocked();
  await tick();
  release();
  await pending;
  assert.equal(h.session.remembered, 'LATER-KEY', 'the key a later unlock stored was dropped');
  assert.equal(h.session.locks, 0, 'a session a later key opened was locked');
  // Over, and nothing is said of the key this dialog showed.
  assert.equal(mixin.recoveryKeyNotice, 'superseded');
  assert.equal(mixin.recoveryKeyUnsettled, null);
});

test('an answer that comes after the old key unlocked through the envelope it replaced is a replacement all the same', async () => {
  // The session the rotation left from had gone through the envelope before
  // that one, a previous password's. The old key opening the page again is
  // no later envelope: the gate that follows asks for the new key.
  let release;
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: () => new Promise((resolve) => { release = () => resolve(null); }),
  });
  h.component.recoveryKeyOpenedBy = 'older-kex';
  h.component.acknowledged = true;
  const pending = h.component.replace();
  await tick();
  h.component.destroy();
  h.component.recoveryKeyOpenedBy = 'old-kex';
  release();
  await pending;
  // The device went on holding its key, so the dialog's choice stands.
  assert.equal(h.session.remembered, NEW_KEY_GROUPED);
  assert.equal(h.session.locks, 1);
  assert.deepStrictEqual(h.windowEvents.at(-1), ['landed', 'new-kex']);
});

test('a rotation that fails after a lock took the dialog touches nothing', async () => {
  let release;
  const h = await shown({
    remembered: OLD_KEY,
    rotateEnvelope: () => new Promise((resolve, reject) => { release = () => reject(gone(409)); }),
  });
  h.component.acknowledged = true;
  const pending = h.component.replace();
  await tick();
  h.component.destroy();
  release();
  await pending;
  assert.equal(h.session.remembered, OLD_KEY);
  // The lock that took the dialog assumed nothing was sent; the page is told
  // what the server said, so its notice is about that.
  assert.deepStrictEqual(h.windowEvents.at(-1), ['absent', 'new-kex']);
  assert.equal(h.session.locks, 0);
});

test('closing the dialog lets go of the password and of both keys', async () => {
  const h = await shown();
  h.component.currentPassword = 'typed again';
  h.component.destroy();
  assert.equal(h.component.currentPassword, '');
  assert.equal(h.component.secretText, '');
  assert.equal(h.component.nextSecretText, '');
  assert.equal(h.component.pending, null);
});

test('a dialog that went away before the rotation left tells the page nothing was sent', async () => {
  // Between the confirm and the rotation: the first is out, the second never
  // goes.
  let release;
  const h = await shown({
    envelope: WITH_PREVIOUS,
    confirmEnvelope: () => new Promise((resolve) => { release = resolve; }),
  });
  h.component.acknowledged = true;
  const pending = h.component.replace();
  await tick();
  h.component.destroy();
  release();
  await pending;
  assert.deepStrictEqual(h.posts, []);
  assert.deepStrictEqual(told(h), ['sending', 'absent']);
});

// --- the dialog and the page together, across a lock

function wired(overrides) {
  return shown(overrides).then((h) => {
    const mixin = h.ctx.vaultRecoveryKeyDialogMixin();
    mixin.readRememberedSecret = () => {};
    mixin.openRecoveryKeyDialog();
    mixin.recoveryKeyWasShown();
    h.ctx.dispatchEvent = (event) => mixin.recoveryKeyOutcome(event.detail.outcome, event.detail.rotation);
    // The dialog is mounted inside the page's component, and reads what it
    // does not hold itself from that scope.
    Object.setPrototypeOf(h.component, mixin);
    // What a lock does to the two of them.
    const lock = () => { h.component.destroy(); mixin.closeRecoveryKeyDialog(); };
    return { h, mixin, lock };
  });
}

test('a lock while the rotation is still out does not say the key opens nothing', async () => {
  // The request may be reaching the server at this very moment: until it
  // settles, the gate has no ground to call the key void.
  for (const lands of [true, false]) {
    let settle;
    const { h, mixin, lock } = await wired({
      remembered: OLD_KEY,
      rotateEnvelope: () => new Promise((resolve, reject) => {
        settle = () => (lands ? resolve(null) : reject(gone(409)));
      }),
    });
    h.component.acknowledged = true;
    const pending = h.component.replace();
    await tick();
    lock();
    assert.equal(mixin.recoveryKeyNotice, 'unsettled', `before the request settles, lands ${lands}`);
    settle();
    await pending;
    assert.equal(mixin.recoveryKeyNotice, lands ? 'replaced' : 'discarded');
    assert.equal(mixin.recoveryKeyUnsettled, null);
  }
});

test('a lock between the confirm and the rotation leaves a notice that speaks of the key only', async () => {
  // The confirm went through and retired the credentials before the current
  // ones; the rotation never left. The key on screen opens nothing, and
  // that is all the page can say: something did change.
  let release;
  const confirmed = [];
  const { h, mixin, lock } = await wired({
    envelope: WITH_PREVIOUS,
    confirmEnvelope: (expected) => new Promise((resolve) => { confirmed.push(expected); release = resolve; }),
  });
  h.component.acknowledged = true;
  const pending = h.component.replace();
  await tick();
  lock();
  release();
  await pending;
  assert.deepStrictEqual(confirmed, ['old-kex']);
  assert.deepStrictEqual(h.posts, []);
  assert.equal(mixin.recoveryKeyNotice, 'discarded');
  assert.match(mixin.recoveryKeyNoticeText(), /was not replaced/);
  assert.match(mixin.recoveryKeyNoticeText(), /opens nothing/);
  assert.doesNotMatch(mixin.recoveryKeyNoticeText(), /nothing changed|nothing has changed/);
});

test('an unlock while the rotation is still out does not settle it on a stale read', async () => {
  // The envelope read by that unlock is the old one, and the request may land
  // a moment later: comparing now would call void a key about to be in place.
  for (const lands of [true, false]) {
    let settle;
    const { h, mixin, lock } = await wired({
      remembered: OLD_KEY,
      rotateEnvelope: () => new Promise((resolve, reject) => {
        settle = () => (lands ? resolve(null) : reject(gone(409)));
      }),
    });
    let reads = 0;
    const served = h.ctx.vaultApi.fetchEnvelope;
    h.ctx.vaultApi.fetchEnvelope = async () => { reads += 1; return served(); };
    h.component.acknowledged = true;
    const pending = h.component.replace();
    await tick();
    lock();
    mixin.recoveryKeyUnlocked();
    await tick();
    assert.equal(mixin.recoveryKeyNotice, 'unsettled', `before the request settles, lands ${lands}`);
    assert.equal(reads, 0, 'the envelope was compared while the rotation was still out');
    settle();
    await pending;
    // The old key opened that session: in place, the new one is asked for.
    assert.equal(mixin.recoveryKeyNotice, lands ? 'replaced' : 'discarded');
    assert.equal(mixin.recoveryKeyUnsettled, null);
    assert.equal(mixin.recoveryKeyInFlight, false);
    assert.equal(h.session.locks, lands ? 1 : 0);
  }
});

// --- the page around the dialog

function root(h) {
  const mixin = h.ctx.vaultRecoveryKeyDialogMixin();
  const reads = [];
  mixin.readRememberedSecret = () => reads.push('read');
  return { mixin, reads };
}

test('closing before any key was shown leaves no notice', () => {
  const { mixin } = root(harness());
  mixin.openRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyDialogOpen, true);
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyDialogOpen, false);
  assert.equal(mixin.recoveryKeyNotice, '');
  assert.equal(mixin.recoveryKeyNoticeText(), '');
});

test('closing once a key was shown says that key opens nothing', () => {
  const { mixin } = root(harness());
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'discarded');
  assert.match(mixin.recoveryKeyNoticeText(), /was not replaced/);
  // Of the key and no more: the same notice follows a replacement that
  // confirmed the envelope in place and then never left, and that confirm
  // retired the credentials before it.
  assert.doesNotMatch(mixin.recoveryKeyNoticeText(), /nothing changed|nothing has changed/);
  // A second close - the lock that follows a cancel - changes nothing, and
  // opening the dialog again clears the notice.
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'discarded');
  mixin.openRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, '');
});

test('a replacement closes the dialog, says so, and has the gate read the device again', () => {
  const { mixin, reads } = root(harness());
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.recoveryKeyOutcome('landed', ROTATION);
  assert.equal(mixin.recoveryKeyDialogOpen, false);
  assert.equal(mixin.recoveryKeyNotice, 'replaced');
  assert.deepStrictEqual(reads, ['read']);
  // The lock that follows closes the dialog again: the key was sent, so the
  // notice must not turn into the one for a key that was not.
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'replaced');
});

test('a replacement heard after a lock took the dialog overrides the notice that lock left', () => {
  const { mixin } = root(harness());
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'discarded');
  mixin.recoveryKeyOutcome('landed', ROTATION);
  assert.equal(mixin.recoveryKeyNotice, 'replaced');
});

test('a replacement heard at the gate has it read the device again, but not over a key being typed there', () => {
  // The lock took the dialog while the request was out. The gate offers the
  // key the device held; its owner may set that aside and start typing the
  // new one before the answer comes.
  for (const [typedSince, unlockedAgain, expected] of [
    [false, false, ['read']],
    [true, false, []],
    // A field changed at a gate that is no longer up was that unlock's.
    [true, true, ['read']],
  ]) {
    const h = harness({ remembered: OLD_KEY });
    const { mixin, reads } = root(h);
    mixin.secretText = OLD_KEY;
    mixin.openRecoveryKeyDialog();
    mixin.recoveryKeyWasShown();
    mixin.recoveryKeyOutcome('sending', ROTATION);
    h.session.unlocked = false;
    mixin.closeRecoveryKeyDialog();
    if (typedSince) mixin.secretText = 'NEWK-EY';
    h.session.unlocked = unlockedAgain;
    mixin.recoveryKeyOutcome('landed', ROTATION);
    assert.equal(mixin.recoveryKeyNotice, 'replaced');
    assert.deepStrictEqual(reads, expected, `typed since: ${typedSince}, unlocked again: ${unlockedAgain}`);
  }
});

test('closing on a rotation nobody answered does not say the key opens nothing', () => {
  const { mixin } = root(harness());
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.recoveryKeyOutcome('unknown', ROTATION);
  // The dialog is still up and says it itself.
  assert.equal(mixin.recoveryKeyNotice, '');
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'unsettled');
  assert.match(mixin.recoveryKeyNoticeText(), /could not check/);
  assert.doesNotMatch(mixin.recoveryKeyNoticeText(), /opens nothing|not replaced/);
  // It checks again, and may still not know: no answer is promised.
  assert.match(mixin.recoveryKeyNoticeText(), /checks again at your next unlock/);
  assert.doesNotMatch(mixin.recoveryKeyNoticeText(), /will say which/);
});

test('an unanswered rotation heard after a lock replaces the notice that lock left', () => {
  const { mixin } = root(harness());
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'discarded');
  mixin.recoveryKeyOutcome('unknown', ROTATION);
  assert.equal(mixin.recoveryKeyNotice, 'unsettled');
});

test('a rotation in doubt that can no longer land is said so, and its key is not called void', () => {
  const { mixin } = root(harness());
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.recoveryKeyOutcome('unknown', ROTATION);
  mixin.recoveryKeyOutcome('superseded', ROTATION);
  assert.equal(mixin.recoveryKeyUnsettled, null);
  assert.equal(mixin.recoveryKeyNotice, 'superseded');
  // The close that follows must not turn it into the notice for a key that
  // was never sent.
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'superseded');
  assert.equal(mixin.recoveryKeyWarns(), true);
  assert.match(mixin.recoveryKeyNoticeText(), /can no longer tell whether the new recovery key/);
  assert.doesNotMatch(mixin.recoveryKeyNoticeText(), /opens nothing|discard|not replaced/);
  // A key that unlocks is not thereby the key in use: the envelope a later
  // rotation replaced still opens with it, and the vault warns when it does.
  assert.match(mixin.recoveryKeyNoticeText(), /unlocks your vault without the warning about a previous password or recovery key/);
  assert.doesNotMatch(mixin.recoveryKeyNoticeText(), /whichever unlocks/);
  // Nothing is in doubt any more: the dialog opens again.
  mixin.openRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyDialogOpen, true);
});

test('only the notices that warn are shown as warnings', () => {
  const { mixin } = root(harness());
  for (const [notice, warns] of [['', false], ['replaced', false], ['landed', false], ['discarded', true], ['unsettled', true], ['superseded', true]]) {
    mixin.recoveryKeyNotice = notice;
    assert.equal(mixin.recoveryKeyWarns(), warns, notice);
  }
});

// --- what became of a rotation nobody answered for

// The dialog is gone and the page holds the rotation it sent. The next unlock
// is the first moment the server is known to be in reach.
function unanswered(options = {}) {
  const h = harness({ remembered: OLD_KEY, ...options });
  const { mixin, reads } = root(h);
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.recoveryKeyOutcome('sending', ROTATION);
  mixin.recoveryKeyOutcome('unknown', ROTATION);
  mixin.closeRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyNotice, 'unsettled');
  return { h, mixin, reads };
}

async function unlockedAfterAnUnansweredRotation(options) {
  const { h, mixin, reads } = unanswered(options);
  h.session.envelope = options.envelope;
  h.session.offline = !!options.offline;
  mixin.recoveryKeyUnlocked();
  await tick();
  return { h, mixin, reads };
}

test('an unlock finds that the unanswered rotation had landed, and stops the device offering the old key', async () => {
  // The old key, through the envelope the rotation left as the previous one.
  const { h, mixin, reads } = await unlockedAfterAnUnansweredRotation({ envelope: LANDED, openedBy: 'old-kex' });
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.match(mixin.recoveryKeyNoticeText(), /was replaced after all/);
  assert.equal(h.session.remembered, null, 'the device still offers the key that was replaced');
  assert.deepStrictEqual(reads, ['read']);
  assert.equal(mixin.recoveryKeyUnsettled, null);
  assert.deepStrictEqual(h.posts, [], 'a rotation already in place was sent again');
});

test('an unlock the new key itself opened leaves the device as that unlock set it', async () => {
  // Typed from the kit and remembered by that unlock: forgetting it here
  // would undo what the user just asked for.
  const { h, mixin } = await unlockedAfterAnUnansweredRotation({
    envelope: LANDED, openedBy: 'new-kex', remembered: NEW_KEY_GROUPED,
  });
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(h.session.remembered, NEW_KEY_GROUPED);
  assert.deepStrictEqual(h.order.filter(([name]) => ['forget', 'remember', 'lock'].includes(name)), []);
});

test('the session that sent the rotation finds it in place and stops the device offering the old key', async () => {
  // No lock in between: the old key opened this session while its envelope
  // was the current one, so nothing about that unlock says "previous". It is
  // the replaced key all the same, and the next gate must not offer it.
  const h = harness({ remembered: OLD_KEY });
  const { mixin, reads } = root(h);
  mixin.recoveryKeyUnlocked();
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.recoveryKeyOutcome('sending', ROTATION);
  mixin.recoveryKeyOutcome('unknown', ROTATION);
  mixin.closeRecoveryKeyDialog();
  h.session.envelope = LANDED;
  mixin.openRecoveryKeyDialog();
  await tick();
  assert.equal(mixin.recoveryKeyDialogOpen, false);
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(h.session.remembered, null, 'the device still offers the key that was replaced');
  assert.deepStrictEqual(reads, ['read']);
  assert.deepStrictEqual(h.posts, []);
  assert.equal(h.session.locks, 0);
});

test('a rotation heard in place after the new key unlocked leaves the device as that unlock set it', async () => {
  // The dialog's answer came after a lock and an unlock with the new key: it
  // applied nothing of its own and left the page to say what was found.
  for (const [openedBy, remembered, kept] of [
    ['new-kex', NEW_KEY_GROUPED, NEW_KEY_GROUPED],
    ['new-kex', null, null],
  ]) {
    const h = harness({ remembered: OLD_KEY });
    const { mixin } = root(h);
    mixin.recoveryKeyUnlocked();
    mixin.openRecoveryKeyDialog();
    mixin.recoveryKeyWasShown();
    mixin.recoveryKeyOutcome('sending', ROTATION);
    mixin.closeRecoveryKeyDialog();
    h.session.openedBy = openedBy;
    h.session.remembered = remembered;
    mixin.recoveryKeyUnlocked();
    await tick();
    assert.equal(mixin.recoveryKeyNotice, 'unsettled', 'settled while the dialog\'s copy was still out');
    mixin.recoveryKeyOutcome('found', ROTATION);
    assert.equal(mixin.recoveryKeyNotice, 'landed', `${openedBy} ${remembered}`);
    assert.equal(mixin.recoveryKeyUnsettled, null);
    assert.equal(mixin.recoveryKeyInFlight, false);
    assert.equal(h.session.remembered, kept, `${openedBy} ${remembered}`);
    assert.equal(h.session.locks, 0);
    assert.deepStrictEqual(h.posts, []);
  }
});

test('a rotation heard in place once that later session has locked still knows what opened it', async () => {
  // The session says which envelope opened it only while it lasts. The page
  // keeps it: a key the new key's own unlock had remembered must stay.
  const h = harness({ remembered: OLD_KEY });
  const { mixin } = root(h);
  mixin.recoveryKeyUnlocked();
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyOutcome('sending', ROTATION);
  mixin.closeRecoveryKeyDialog();
  h.session.openedBy = 'new-kex';
  h.session.remembered = NEW_KEY_GROUPED;
  mixin.recoveryKeyUnlocked();
  await tick();
  h.session.openedBy = null;
  h.session.unlocked = false;
  mixin.recoveryKeyOutcome('found', ROTATION);
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(h.session.remembered, NEW_KEY_GROUPED, 'the key the new key\'s unlock stored was dropped');
});

test('an envelope that has moved on ends the doubt without calling the key void', async () => {
  // The rotation may have landed before that envelope arrived, and a password
  // change made since with the new key seals an envelope the new key opens.
  const { h, mixin } = await unlockedAfterAnUnansweredRotation({ envelope: MOVED_ON });
  assert.equal(mixin.recoveryKeyNotice, 'superseded');
  assert.match(mixin.recoveryKeyNoticeText(), /Keep that key/);
  assert.doesNotMatch(mixin.recoveryKeyNoticeText(), /opens nothing|discard|not replaced/);
  assert.equal(mixin.recoveryKeyUnsettled, null);
  assert.equal(h.session.remembered, OLD_KEY);
  assert.deepStrictEqual(h.posts, [], 'a rotation that can no longer land was sent again');
});

test('an unlock sends again a rotation still waiting on the envelope it names', async () => {
  // The old envelope read back proves nothing: the first copy may be held on
  // its way. Only the server's answer to the rotation does, so it is asked.
  const { h, mixin, reads } = await unlockedAfterAnUnansweredRotation({ envelope: ENVELOPE });
  assert.deepStrictEqual(h.posts, [{
    wrapped_kex_priv: 'new-kex', wrapped_sig_priv: 'new-sig', expected_wrapped_kex_priv: 'old-kex',
  }]);
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(mixin.recoveryKeyUnsettled, null);
  assert.equal(mixin.recoveryKeyInFlight, false);
  // The session was opened by the old key, which the device must stop offering.
  assert.equal(h.session.remembered, null);
  assert.deepStrictEqual(reads, ['read']);
  // And it locks, as after any replacement: the next unlock proves the new key.
  assert.equal(h.session.locks, 1);
  assert.deepStrictEqual(h.order.filter(([name]) => name !== 'rotate').map(([name]) => name), ['forget', 'lock']);
});

test('a rotation found in place does not lock the session that found it', async () => {
  // The old key opened through the previous envelope, with its banner: that
  // is the state every replacement leaves until the new key is used.
  const { h } = await unlockedAfterAnUnansweredRotation({ envelope: LANDED, openedBy: 'old-kex' });
  assert.equal(h.session.locks, 0);
});

test('a lock during the check does not cost the old key its cleanup', async () => {
  // The session says which envelope opened it only while it lasts. Asked
  // after the wait, a lock in between would leave nothing to compare.
  let answer;
  const { h, mixin } = unanswered();
  h.ctx.vaultApi.fetchEnvelope = () => new Promise((resolve) => { answer = () => resolve(LANDED); });
  mixin.recoveryKeyUnlocked();
  await tick();
  h.session.openedBy = null;
  h.session.unlocked = false;
  answer();
  await tick();
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(h.session.remembered, null, 'the device still offers the key that was replaced');
});

test('a key remembered by an unlock made during the check is kept, and that session left open', async () => {
  // The page's own copy lands, its answer is slow, and the user unlocks
  // meanwhile and has the key remembered: the new one, or one that replaced
  // it in turn from another device - and then the page's key opens nothing
  // any more, so nothing tells its owner to unlock with it.
  for (const [openedBy, remembered, notice] of [
    ['new-kex', NEW_KEY_GROUPED, 'landed'],
    ['elsewhere-kex', 'LATER-KEY', 'superseded'],
  ]) {
    let answer;
    const { h, mixin } = unanswered({
      rotateEnvelope: () => new Promise((resolve) => { answer = () => resolve(null); }),
    });
    mixin.recoveryKeyUnlocked();
    await tick();
    h.session.openedBy = openedBy;
    h.session.remembered = remembered;
    mixin.recoveryKeyUnlocked();
    await tick();
    answer();
    await tick();
    assert.equal(mixin.recoveryKeyNotice, notice, `after an unlock through ${openedBy}`);
    assert.equal(mixin.recoveryKeyUnsettled, null);
    assert.equal(h.session.remembered, remembered, 'the key a later unlock stored was dropped');
    assert.equal(h.session.locks, 0, `a session ${openedBy} opened was locked`);
  }
});

test('a session the old key opened while the page\'s own copy was on its way is locked when it lands', async () => {
  // The copy is held. The user locks and unlocks with the old key, which the
  // envelope still in place opens as the current one: no banner warns of it,
  // and the new key is put in place under that session.
  // Whatever opened the session the check began in: that envelope again, or
  // the one before it, a previous password's.
  for (const began of ['old-kex', 'older-kex']) {
    let answer;
    const { h, mixin } = unanswered({
      openedBy: began,
      rotateEnvelope: () => new Promise((resolve) => { answer = () => resolve(null); }),
    });
    mixin.recoveryKeyUnlocked();
    await tick();
    h.session.unlocked = false;
    Object.assign(h.session, { unlocked: true, openedBy: 'old-kex' });
    mixin.recoveryKeyUnlocked();
    await tick();
    answer();
    await tick();
    assert.equal(mixin.recoveryKeyNotice, 'landed');
    assert.equal(h.session.remembered, null);
    assert.equal(h.session.locks, 1, `a session the old key opened was left open under the new key (${began})`);
  }
});

test('a session a previous envelope opened is locked all the same when the page puts the new key in place', async () => {
  // Opened with a previous password, through the envelope before the one the
  // rotation names: neither the new key's session nor a later one.
  const { h, mixin } = await unlockedAfterAnUnansweredRotation({ envelope: ENVELOPE, openedBy: 'older-kex' });
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(h.session.locks, 1);
});

test('a lock during the check leaves a key being typed at the gate in its field', async () => {
  let answer;
  const { h, mixin, reads } = unanswered();
  mixin.secretText = OLD_KEY;
  h.ctx.vaultApi.fetchEnvelope = () => new Promise((resolve) => { answer = () => resolve(LANDED); });
  mixin.recoveryKeyUnlocked();
  await tick();
  h.session.unlocked = false;
  mixin.secretText = 'NEWK-EY';
  answer();
  await tick();
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(h.session.remembered, null, 'the device still offers the key that was replaced');
  assert.deepStrictEqual(reads, []);
});

test('a session locked during the check is not locked again', async () => {
  let answer;
  const { h, mixin } = unanswered({
    rotateEnvelope: () => new Promise((resolve) => { answer = () => resolve(null); }),
  });
  mixin.recoveryKeyUnlocked();
  await tick();
  h.session.unlocked = false;
  answer();
  await tick();
  assert.equal(mixin.recoveryKeyNotice, 'landed');
  assert.equal(h.session.remembered, null);
  assert.equal(h.session.locks, 0);
});

test('the envelope is compared only once the unlock has written it back', async () => {
  // A re-wrap that unlock is still sending replaces the envelope the rotation
  // names: read before it lands, the rotation would look worth sending again.
  let written;
  const { h, mixin } = unanswered({ envelopeWrites: () => new Promise((resolve) => { written = resolve; }) });
  let reads = 0;
  const served = h.ctx.vaultApi.fetchEnvelope;
  h.ctx.vaultApi.fetchEnvelope = async () => { reads += 1; return served(); };
  mixin.recoveryKeyUnlocked();
  await tick();
  assert.equal(reads, 0);
  h.session.envelope = MOVED_ON;
  written();
  await tick();
  assert.equal(mixin.recoveryKeyNotice, 'superseded');
  assert.deepStrictEqual(h.posts, []);
});

test('an unlock that still cannot ask keeps the question open', async () => {
  const { h, mixin } = await unlockedAfterAnUnansweredRotation({ envelope: ENVELOPE, offline: true });
  assert.equal(mixin.recoveryKeyNotice, 'unsettled');
  assert.equal(mixin.recoveryKeyUnsettled, ROTATION);
  assert.equal(mixin.recoveryKeyInFlight, false);
  assert.deepStrictEqual(h.posts, []);
});

test('no delay rules out a rotation nobody answered for', async () => {
  // Held on its way, a request can be committed at any time. However long
  // ago it left, an old envelope and a second copy that got no answer either
  // leave the question as open as it was.
  for (const failure of [new TypeError('network error'), gone(502), gone(429)]) {
    let calls = 0;
    const { h, mixin } = unanswered({
      rotateEnvelope: async (body) => {
        calls += 1;
        if (calls === 1) throw failure;
        h.posts.push(body);
        return null;
      },
    });
    // The clock the script reads is its own realm's.
    const clock = vm.runInContext('Date', h.ctx);
    const real = clock.now;
    clock.now = () => real() + 24 * 60 * 60 * 1000;
    const label = `status ${failure.status}`;

    mixin.recoveryKeyUnlocked();
    await tick();
    assert.equal(mixin.recoveryKeyNotice, 'unsettled', label);
    assert.equal(mixin.recoveryKeyUnsettled, ROTATION, `the question was closed on a wait, ${label}`);
    assert.equal(h.session.remembered, OLD_KEY, label);

    // A later unlock asks again, and this time the server answers.
    mixin.recoveryKeyUnlocked();
    await tick();
    assert.equal(mixin.recoveryKeyNotice, 'landed', label);
    assert.equal(mixin.recoveryKeyUnsettled, null, label);
    assert.equal(h.posts.length, 1, label);
  }
});

test('a rotation sent again that meets a conflict is settled by the envelope in place', async () => {
  // The envelope moved between the read and the second copy: to the first
  // copy's own, which had been held until then, or to another tab's.
  for (const [inPlace, notice] of [[LANDED, 'landed'], [MOVED_ON, 'superseded']]) {
    const { h, mixin } = unanswered({
      rotateEnvelope: async () => { h.session.envelope = inPlace; throw gone(409); },
    });
    mixin.recoveryKeyUnlocked();
    await tick();
    assert.equal(mixin.recoveryKeyNotice, notice);
    assert.equal(mixin.recoveryKeyUnsettled, null);
    assert.equal(h.session.remembered, inPlace === LANDED ? null : OLD_KEY);
  }
});

test('an unlock during the check does not send the rotation a second time', async () => {
  let answer;
  let sent = 0;
  const { mixin } = unanswered({
    rotateEnvelope: () => { sent += 1; return new Promise((resolve) => { answer = resolve; }); },
  });
  mixin.recoveryKeyUnlocked();
  await tick();
  mixin.recoveryKeyUnlocked();
  await tick();
  assert.equal(sent, 1);
  assert.equal(mixin.recoveryKeyNotice, 'unsettled');
  answer(null);
  await tick();
  assert.equal(mixin.recoveryKeyNotice, 'landed');
});

// --- one rotation in doubt at a time

test('asking for the dialog over a rotation in doubt settles that rotation instead', async () => {
  // A second replacement would leave two keys that may each be the one in
  // place, and a page that only answers for the last.
  const { h, mixin } = unanswered();
  h.session.envelope = MOVED_ON;
  mixin.openRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyDialogOpen, false);
  await tick();
  assert.equal(mixin.recoveryKeyDialogOpen, false);
  assert.equal(mixin.recoveryKeyNotice, 'superseded');
  // Settled: the next request opens the dialog.
  mixin.openRecoveryKeyDialog();
  assert.equal(mixin.recoveryKeyDialogOpen, true);
  assert.equal(mixin.recoveryKeyNotice, '');
});

test('a rotation that stays in doubt keeps the dialog closed, and its key tracked', async () => {
  const { h, mixin } = unanswered();
  h.session.offline = true;
  mixin.openRecoveryKeyDialog();
  // Emptied while it asks, so a notice that was dismissed is built again.
  assert.equal(mixin.recoveryKeyNotice, '');
  await tick();
  assert.equal(mixin.recoveryKeyDialogOpen, false);
  assert.equal(mixin.recoveryKeyNotice, 'unsettled');
  assert.equal(mixin.recoveryKeyUnsettled, ROTATION);
});

test('asking for the dialog while the rotation is still out sends and reads nothing', async () => {
  const h = harness({ remembered: OLD_KEY });
  let reads = 0;
  h.ctx.vaultApi.fetchEnvelope = async () => { reads += 1; return ENVELOPE; };
  const { mixin } = root(h);
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.recoveryKeyOutcome('sending', ROTATION);
  mixin.closeRecoveryKeyDialog();
  mixin.openRecoveryKeyDialog();
  await tick();
  assert.equal(mixin.recoveryKeyDialogOpen, false);
  assert.equal(mixin.recoveryKeyNotice, 'unsettled');
  assert.equal(reads, 0);
  assert.deepStrictEqual(h.posts, []);
});

test('asking for a dialog that is already open changes nothing', async () => {
  // Its own retry is the one that settles a rotation it still shows.
  const h = harness();
  const { mixin } = root(h);
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.recoveryKeyOutcome('unknown', ROTATION);
  mixin.openRecoveryKeyDialog();
  await tick();
  assert.equal(mixin.recoveryKeyDialogOpen, true);
  assert.equal(mixin.recoveryKeyUnsettled, ROTATION);
  assert.deepStrictEqual(h.posts, [], 'the page sent the rotation under its own dialog');
});

test('an unlock with nothing left open only clears the notices', async () => {
  const h = harness();
  let fetched = 0;
  h.ctx.vaultApi.fetchEnvelope = async () => { fetched += 1; return ENVELOPE; };
  const { mixin } = root(h);
  mixin.openRecoveryKeyDialog();
  mixin.recoveryKeyWasShown();
  mixin.closeRecoveryKeyDialog();
  mixin.recoveryKeyUnlocked();
  await tick();
  assert.equal(mixin.recoveryKeyNotice, '');
  assert.equal(fetched, 0, 'every unlock would cost a read of the envelope');
});
