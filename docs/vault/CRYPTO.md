# Vault cryptography

How the end-to-end encrypted vault protects its data, and why the choices that
look arbitrary from the outside are what they are. Written for whoever reviews
or extends the cryptographic code; the module's own documentation lands with
its interface.

## Key hierarchy

1. The vault password and the account `secret_key` derive an **account master
   key** through Argon2id.
2. HKDF-SHA256 derives an **unwrap key** from the AMK, which is the only thing
   that opens the account's sealed private keys.
3. Each account owns an X25519 key pair (key exchange) and an Ed25519 key pair
   (signatures); both private keys are sealed under the unwrap key.
4. Each vault owns a symmetric **vault key**, sealed to a member's X25519 public
   key with HPKE. Opening a vault means unsealing that key.
5. Each entry derives its own key from the vault key with HKDF, and every
   encrypted field is bound to its entry by associated data.

The server stores ciphertext and public keys only. It cannot derive any of the
above, and none of the steps runs anywhere but the browser.

## Why `secret_key` is Argon2's `K`, not part of the password

`secret_key` is passed as the Argon2 `secret` parameter (RFC 9106 §3.1), never
concatenated with the password. Concatenation would make the two values
interchangeable to the KDF, so an attacker who learns one gains the other's
search space for free; as `K` the secret is a separate input the attacker has to
own outright before password guessing becomes worth anything.

This has a practical consequence in both implementations. Python calls
`argon2.low_level.core()` rather than `hash_secret_raw()`, because only the
low-level entry point exposes `secret`; the browser uses `hash-wasm` for the
same reason, and `argon2-browser` is unusable here since it never surfaces the
parameter.

## The parity vectors

`workspace/vault/tests/crypto_vectors.json` is the contract between the browser
bundle and the Python reference implementation. Every value in it was produced
by the reference from fixed inputs, and the browser test suite replays each one.
An encoding divergence between the two implementations is the most likely way
this module breaks, and its natural symptom is a user who can no longer open a
vault; the vectors turn that into a failing CI job instead.

Regenerate them after any deliberate change to a primitive or to the associated
data catalogue:

```bash
uv run python -m workspace.vault.tests.reference.generate_vectors
```

A regeneration that changes a byte is a breaking change, not a formatting
detail. `test_the_committed_file_matches_a_fresh_generation` fails whenever the
committed file and a fresh run disagree.

Not every vector can be replayed by comparing bytes. Three cannot, for reasons
that belong to the primitives rather than to this code, and each is worth
knowing before writing another implementation:

- **HPKE** draws a fresh ephemeral key on every seal and `@hpke/core` offers no
  way to pin it, so two seals of the same plaintext never match. The browser
  suite asserts interoperability instead - it opens what the reference sealed,
  its own seals reopen, and a different `info` fails.
- **Ed25519 signatures are not deterministic everywhere.** Safari signs with
  added noise rather than following RFC 8032's deterministic construction, so
  its signature bytes legitimately differ from the reference for the same key
  and message, while still verifying. Signatures are therefore verified rather
  than compared on the browser side; the Node suite keeps byte equality, its
  engine being deterministic. Nothing is weaker for it - a hedged signature
  protects against a poor source of randomness - but a test that compares
  signature bytes across engines will fail for no good reason.
- **Canonical CBOR** forbids floats, but `cbor-x` encodes any integer outside
  the 32-bit range as a float64, which is exactly what a millisecond timestamp
  is. Those values are converted to `BigInt` before encoding so the integer
  encoding of the reference comes out. Two further inputs have no encoding both
  sides agree on and are refused rather than guessed: negative integers between
  -2^31-1 and -2^32, and map keys that become one key once NFC-normalised.

## The compatibility corpus

`workspace/vault/tests/fixtures/compat/` holds one directory per format, each
one account written once by the real client in a browser and never rewritten:

- `v2/` is the format-2 corpus, written by the client that ships with the first
  release. Every ciphertext header starts with `0x02` and every HPKE wrap stores
  `"format": 2` in its `hpke_suite`.
- `v1/` is the pre-release format-1 corpus. Format 1 is `superseded`, not
  withdrawn: accounts written under it must keep opening, so it is kept and
  replayed exactly like `v2/`.

The parity vectors prove that the
bundle and the reference agree *today*; they are regenerated from the current
code, so changing a primitive rewrites them and CI stays green while every
existing vault stops opening. The corpus is the other half of that sentence:
fixed bytes, replayed by the Python reference, by the server's verifiers and by
a browser on every commit.

It is append-only. A deliberate format change ships the next directory beside
the published ones and leaves those byte-for-byte alone - the point is to keep
reading what was written before the change, so editing one would erase the only
evidence. A test compares every file to its `SHA256SUMS` and fails on any edit;
another fails on a version no replay reads. Each replay lists the versions it
opens in its `CORPORA` tuple and runs every test once per version.

A new version is written by the browser walk in
`tests/e2e/test_compat_corpus_write.py`, pointed at the new directory by its
`VERSION` constant, and never by the reference:

```bash
E2E=1 VAULT_COMPAT_CORPUS_WRITE=1 uv run python manage.py test workspace.vault.tests.e2e.test_compat_corpus_write
```

The walk stages its output beside the published versions, hashes it into
`SHA256SUMS` and publishes it with a single rename, and it refuses to start
when the target directory already exists.

The corpus carries an entry's notes, which the entry dialog's Notes field
writes, and a `custom:` field, which the UI does not expose yet. It freezes the
format, not the screen: both derive associated-data strings of their own, and a
corpus that stopped at what the form can write would leave the second unguarded.

## The suite manifest

`workspace/vault/crypto_suites.json` names every algorithm and format
identifier the vault knows - wire format, AEAD, HPKE suite, public key,
signature, payload and KDF - and gives each one a state: `current` is what new
data is written under, `superseded` is still read, and an up-to-date client
rewrites it under the current id the next time its owner unlocks (the server
still accepts it on write, so a tab opened before a deploy can finish what it
started), and `test` exists only for the test
suites. The server reads it to refuse what it does not
know, the Python reference reads it directly, and the browser reads only the
copy built into `vault-crypto.js`: the server never serves it, so a server
cannot talk a client into an algorithm.

Making a suite current is a manifest edit plus an implementation of it in each
of the three programs - the bundle, the reference and the server's checks -
and a new corpus directory written under it.

The HPKE axis is keyed by format, with one suite per format today. A second KEM
therefore needs that keying reworked in the bundle and the reference, not just
a new manifest entry. Stored wraps already carry their format and every suite
id, so the rework needs no data migration.

### Retiring an algorithm

1. Mark the id `superseded` and ship. Every client rewrites what it can open and verify the next time its owner unlocks; the server lists what is left (`GET /api/v1/vault/migrations`) and counts it (`manage.py vault_suite_census`).
2. Wait until the census shows zero rows for that id. There is no fixed delay: an account that never comes back keeps the count above zero. The census counts the previous account envelope (see below) exactly like the current one, so an id can be dropped only once nothing is left for it there either: an unconfirmed previous envelope still sealed under the retired id holds the retirement back.
3. Only then remove the id from the manifest. `manage.py migrate` runs the `vault.E001` check first and refuses while any stored row still carries an id the manifest no longer declares.

A superseded **signature** id carries `"resign": true | false`. `false` means the algorithm is considered broken: rows signed under it are never re-signed, because re-signing would turn a forgery into a valid signature. The migration on unlock leaves them as they are, and removing a tag or a folder that one of them carries is refused rather than re-signing it. The reader still opens them like any other row for as long as the manifest declares the id.

## The account envelope

The envelope is the four `AccountIdentity` columns the password protects:
`kdf_algo`, `kdf_params`, `wrapped_kex_priv` and `wrapped_sig_priv`. It seals the
two private keys through which every vault key wrap passes, so an envelope that
cannot be opened loses the whole account, every vault at once. The salt and the
public keys are never rewritten: a new salt would orphan every wrap.

### The previous envelope

Four nullable columns, `previous_kdf_algo`, `previous_kdf_params`,
`previous_wrapped_kex_priv` and `previous_wrapped_sig_priv`, hold **the last
envelope an unlock proved**: one that was opened and passed every check
(recomputed signature key against the served one, attestation of `kex_public`).
The invariant:

- the four columns are all null or all set, and a database constraint holds
  that;
- they are set exactly when the current envelope has not yet been proved. Once
  an unlock opens the current one, the previous is cleared;
- the previous is never replaced by an envelope that no unlock has opened.
  Overwriting it with an unproved one would destroy the only copy known to be
  good.

Only two endpoints write these columns, and nothing else writes the envelope of
an active identity.

### Re-wrapping on unlock

An unlock opens the current envelope. When it is stale, the client rewrites it
under the current suite, at that same unlock, so that an account that never
changes its password does not stay under a retired format or weak parameters
forever. An envelope is stale when its KDF is not `current`, its KDF parameters
differ from the current ones, or either ciphertext carries a `superseded` format
or AEAD.

- **Which key seals.** If only the format or the AEAD is stale, the unwrap key
  that just opened the envelope is reused. If the derivation is stale, the client
  derives once more under the current KDF and parameters (same password, same
  secret key, same salt), at the cost of one extra derivation, once.
- **Sealed before the session commits.** Only non-extractable keys may outlive an
  unlock, and the raw private keys are zeroed when it ends, so the new
  ciphertexts are produced while the raw keys are still in hand: current format
  and AEAD, direct KDF, key version 0, same associated data.
- **Reopened before anything is sent.** The client opens the two new ciphertexts
  with the same key and compares them byte for byte to what it just opened. A
  difference abandons the re-wrap, sends nothing, and does not fail the unlock.
- **Sent after, never awaited.** Once the session is committed, the page shows
  the vault without waiting. A conflict, a network error or a refusal is dropped
  silently, and the next unlock tries again. Opening never depends on the write.

The unlock tries the current envelope first. Only an authentication failure,
which looks like a wrong password, falls back to the previous one. Every other
failure (unsupported algorithm, substituted key, wrong identity) is final: the
previous envelope is not a second chance against a substitution. A wrong
password therefore costs two derivations while a previous envelope exists.

**An unlock opened by the previous envelope writes nothing.** Re-wrapping from it
would overwrite the current envelope, after a password change the new
password's, with one sealed under the old password. The session opens, a banner
says the previous password was used, and the current envelope takes over the
first time it is used.

What leaves the client after an unlock:

| Opened by | Previous set | Current stale | Sent |
|---|---|---|---|
| current | no | no | nothing |
| current | no | yes | rotate |
| current | yes | no | confirm |
| current | yes | yes | confirm, then rotate |
| previous | - | - | nothing |

`confirm` goes before `rotate`, so that the current envelope, just proved,
becomes the previous when the rewrite lands, rather than leaving an older
previous in place.

### The two endpoints

`POST /api/v1/vault/account/rotate` writes an envelope. It takes the four
columns plus `expected_wrapped_kex_priv`, the value of the current envelope the
client read.

- The KDF must be the manifest's `current` one and the parameters must equal its
  current parameters. An envelope is always written under the current suite;
  there is no rotation to a superseded one. Otherwise 400.
- Both ciphertexts must be under the current format and AEAD, direct KDF, key
  version 0. Otherwise 400.
- The write is a single conditional `UPDATE` on the caller's active identity
  where `wrapped_kex_priv` still equals `expected_wrapped_kex_priv`. No row
  written: 409. The envelope changed since the client read it, for instance in
  another tab.
- When the previous is empty, the same `UPDATE` moves the current envelope into
  the previous columns. When it is set, only the current is replaced and the
  previous is left alone. One statement decides both, so no read in between can
  act on a stale state. The answer is 204, with no body: only the read below
  serves the sealed keys. An account that does not exist answers 404, one still
  being set up 409.

`POST /api/v1/vault/account/confirm` takes `wrapped_kex_priv`, the current
envelope the client just opened, and clears the four previous columns where the
current envelope still equals it. If it moved (another tab re-wrapped), nothing
is cleared, since the new current envelope is not the one that was proved. The
answer is 204 whether or not a row changed, because the operation is idempotent.
An account that does not exist answers 404, one still being set up 409.

`GET /api/v1/vault/account` also serves the four `previous_*` values,
null when empty. The field names `previous_wrapped_*` and `expected_wrapped_*`
are redacted from logs and error reports like the `wrapped_*` ones.

### Changing the password

The change is a rotation through the same endpoint, from a dialog in the sidebar.
The client derives with the current password and opens the current envelope
(never the previous: that would rewrite the current envelope from an older one),
derives under the new password, seals both keys, **reopens and compares them**,
zeroes the raw material, and sends `rotate` with the envelope it read. Nothing is
sent when the current password is wrong or the comparison fails. A 409 asks the
user to reload. On success the session locks and asks for the new password, whose
unlock opens the current envelope and sends `confirm`.

The new password must meet the onboarding floor: 12 code points after NFC, a
zxcvbn score of 3 or more, and the breach check.

The cost, accepted: from the rotation until the next unlock, the previous
envelope still opens with the **old** password. Someone holding a copy of the
database, the old password **and** the secret key could open the account in that
window. The secret key is still required, and the screen locks straight after the
rotation, so the window lasts about one unlock. In exchange, a rotation whose new
envelope turns out unusable cannot lock the user out of their account. The same
trade-off applies when parameters are raised: until confirmed, the previous
envelope stays attackable offline at the cost of the old parameters.

A user opened by the previous envelope who has forgotten the current password
cannot choose another through the dialog, which starts from the current
envelope.

### Replacing the recovery key

The secret key only enters the derivation (*Key hierarchy*), so a new one is a
new envelope and nothing else: same salt, same private keys, same vault key
wraps. It is the password change with the other half of the credentials
replaced, and both run the one sequence in `envelope_rotation.js` against the
same `rotate` endpoint. From a dialog in the sidebar, in two steps.

1. **Prepare.** The client draws 32 random bytes for the new key and opens the
   envelope with the password and the current secret key, falling back to the
   previous envelope as an unlock does: a key that still opens the account is
   the one worth replacing. It derives under the same password and the new key,
   seals both private keys, **reopens and compares them**, and zeroes the raw
   material. The new unwrap key is derived from the key as the kit spells it,
   decoded again, so what the keys are sealed under is what the user will type
   back. Nothing is sent.
2. **Replace.** The new key is shown with a new emergency kit. Once the user
   confirms it is saved, the client sends `rotate` with the envelope read in
   step 1, after a `confirm` when that envelope opened as the current one and
   still had a previous.

Showing before sending is deliberate. A page left between the two steps has
changed nothing, and it says that the key it showed opens nothing when the
dialog closes or the vault locks. A reload loses that notice with the page:
nothing then says it. The notice speaks of the key and of nothing else: a lock
that falls between the `confirm` and the `rotate` of step 2 leaves it too, and
that `confirm` did retire the envelope before the current one.
The other way round, a page lost after the rotation would leave the current
envelope under a key nobody ever saw.

A refused or unanswered rotation is not reported before the client has worked
out what it proves:

- **the envelope in place is the one it sent**: the request landed and only its
  answer was lost, and the replacement completes;
- **it was never applied**: no copy is unanswered, because none left or because
  the server itself refused the only one. After a 409 the key shown is
  withdrawn and the user starts again. The message does not vouch for the old
  key: the change made elsewhere may be a replacement of it;
- **a copy is unanswered and the envelope of step 1 is still in place**: the
  outcome is unknown, and is not called a failure. A request that got no
  answer, or a gateway's, may be committed for as long as that envelope is
  there. Reading it back proves nothing, and neither does waiting: nothing
  bounds how long a request can be held on its way. Only the server's answer
  to the rotation settles it, so the dialog keeps the key for another attempt
  and stops saying that nothing has changed;
- **a copy is unanswered and a third envelope is in place**: the rotation is
  over, since it is conditional on the envelope of step 1 and that one never
  comes back. Whether it was applied before the third envelope arrived cannot
  be told, and it matters: a password change made since with the new key seals
  an envelope that the new key opens. So the key is not called void. The user
  is told to keep it with the others, and that the key in use is the one that
  unlocks without the previous-credentials banner: a key that merely unlocks
  may be going through the previous envelope. A conflict met by a second
  attempt is this case, not the first.

The page is told that a rotation is out before it leaves, so a lock or an unlock
during the request claims nothing. If the dialog is closed or locked while the
outcome is unknown, the page keeps the rotation it sent (ciphertext only), says
that it could not check, and checks again at the next unlock by the same rule.
It reads the envelope: its own means the rotation landed, a third one that it is
over and that nothing can be said of the key. With the envelope of step 1 still
in place it sends the rotation again, the one its owner confirmed and
conditional on that same envelope, and the answer decides. A second copy that
gets no answer either, or is throttled, leaves the outcome as unknown as it was:
an unlock does not promise an answer. A rotation found or put in place has the
device forget the key it held when the check began, so that the next unlock is
made with the new one. The exception is a last unlock made with the new key
itself, which the page tells by the envelope that unlock opened and not by the
previous-credentials flag: the old key opens the current envelope right up to
the moment the rotation lands. That unlock chose what the device keeps. A
rotation the page itself put in place locks the session the old key had opened,
as a replacement does: the one the check began in, or one opened since through
the envelope the rotation replaces, which was still the current one while the
copy was on its way. Until it is settled no second replacement starts from
that page: asking for the dialog runs the same check instead, because a page
with two keys in doubt could only answer for the last.

An answer can outlive its dialog. A lock takes the dialog while the request is
out, and the user may have unlocked again by the time it comes. If the new key
itself opened that session, the dialog applies none of its own choices: what the
device remembers is that unlock's, and a session that has proved the key is not
locked. The page says what was found. If that session went through an envelope
from after the rotation - the new key was replaced in turn from another device -
the dialog applies nothing either, and the page says that the account has moved
on; the answer to a copy the page sent itself is read the same way. In every
other case the session locks, as after any replacement, and the device ends up
holding the new key only where the dialog asked for it and nothing was decided
since - a device told to forget while the answer was out stays that way, and a
key it was handed meanwhile is an older one, which it drops. The unlock form
then reads the device again, except over a key being typed at a gate that came
up meanwhile.

On success the key this device remembers is replaced or dropped, the session
locks, and the next unlock opens the current envelope with the new key and sends
`confirm`. The cost is the one a password change accepts: until that `confirm`
is applied, the previous envelope still opens with the **old** secret key. It is
sent once the session is open and never awaited, so an unlock whose `confirm`
failed leaves the old key working, and the next one sends it again. A device
that remembers the old key keeps opening through it during that window, with the
banner, and is asked for the new one afterwards.

### A remembered key that no longer opens

Both dialogs open the account again from its credentials, and use a key the
device remembers without printing it, as the unlock form does. That key may
have been replaced from another device since. It then decodes, opens nothing,
and fails with the very tag a wrong password fails with, so the dialog cannot
tell which of the two is wrong: it says both, in the unlock form's words, and
*Use another key* sets the device's key aside for the one the user types. The
field comes up empty, and the choice holds until the dialog closes.

Setting a key aside leaves the device as it is, because a mistyped password
fails the same way. Only a dialog that went through knows which key was right:

- a **password change** made with another key than the device holds drops the
  device's, compared as the bytes they decode to. The account now opens with
  the key that was typed, and the gate that follows would otherwise offer the
  other one with the new password, where it fails as a wrong password does;
- a **replacement** hands the device the new key or drops the one it held, as
  it does for any device.

A replacement does not change the private keys. An envelope copied before it,
from the database or through the account's own Workspace session, still opens
with the old secret key and the password - and so does one copied after it, for
as long as the server keeps the previous envelope and serves it with the
account. What a replacement ends is the use of a leaked key against the
envelope the server holds once `confirm` has dropped the previous one - and the
master password stays the other half either way.

## The export archive

`vault_archive.js` writes an archive and `tests/reference/archive.py` reads one.
Neither is the other's source: both follow this section, and a change to the
format changes all three together.

An archive is a 50-byte public header followed by a single sealed payload.

| Offset | Length | Field | Value |
|---:|---:|---|---|
| 0 | 7 | magic | `VLTARCH` |
| 7 | 1 | container version | `0x01` |
| 8 | 1 | KDF id | `0x01`, Argon2id |
| 9 | 4 | `m` | big-endian uint32, in KiB |
| 13 | 4 | `t` | big-endian uint32 |
| 17 | 1 | `p` | |
| 18 | 32 | salt | drawn for each export |
| 50 | - | payload | the wire format: a 6-byte header (format version, AEAD id, KDF id, two-byte key version, IV length), the 12-byte IV, then the AES-256-GCM ciphertext |

- **The key.** Argon2id over the NFC-normalised passphrase, with the header's
  salt and parameters and no `secret` - an export has no `secret_key` - then
  HKDF-SHA256 with info `v1|archive-key`. The payload declares that last step:
  KDF id `0x01` (HKDF-SHA256) and key version `0`.
- **The associated data** depends on the payload's format byte, at offset 50,
  and carries no `ad_prefix`: the archive header is used verbatim. Under
  format 2, which the current client writes, it is the payload's 6-byte wire
  header followed by the 50-byte archive header, so every header byte is
  authenticated. Under format 1 it is the 50-byte archive header alone; the
  payload's own header is not covered, so a reader treats that KDF id as
  untrusted. Either way an edited header byte fails as tampering rather than
  as a wrong passphrase.
- **The parameter bounds** are checked before anything is derived: `m` in
  [8192, 1048576], `t` in [1, 10], `p` in [1, 4]. A file declaring 4 GiB is
  refused rather than tried. The bounds may widen and must never narrow:
  narrowing rejects archives already written.
- **One seal per key.** Each export draws a fresh salt, hence a fresh key, so
  the 96-bit IV is used once. An incremental archive that sealed twice under
  one key would leave that bound.
- **The plaintext** is CBOR, and not the canonical form the signed payloads
  use: nothing ever compares an archive's bytes, so strings are stored exactly
  as given, without NFC, and map keys keep their insertion order. Vaults,
  folders, tags and entries carry file-local ids rather than account UUIDs, and
  trashed entries are kept and marked. It is encoded into a buffer the writer
  allocates and wipes, sized so the encoder never grows a buffer of its own.

## The reference implementation

`workspace/vault/tests/reference/` is a second, independent implementation of
the key hierarchy above, in Python. It exists to generate the vectors and to be
compared against, and **application code must never import it**: a server-side
path able to perform these operations would be a server-side path able to
decrypt, which is the property this module is built to deny. It lives under
`tests/` so `coverage` omits it and the module's coverage floor stays honest.

## Bundle budget

`vault-crypto.js` is on the unlock path, so it carries a budget of 75 KB
gzipped, enforced by `workspace/vault/tests/js/vault_bundle.test.js`. Argon2id's
WebAssembly is inlined into it deliberately: one artifact to verify in CI, and
one fewer request at the most sensitive moment of the flow.

The PDF generator and the password strength estimator would each break that
budget on their own, and neither serves unlocking or the entry pages. The PDF
generator serves onboarding and recovery key replacement. It ships as a second
bundle, `vault-onboarding.js`: the onboarding page loads it with its other
scripts, and the vault page fetches it when the recovery key dialog opens. The
estimator serves the dialogs that take a new secret: onboarding, password
rotation and the export's passphrase.
The strength estimator is not the vault's alone - the account password form
shows the same meter - so it lives in the shared `password-strength.js` bundle
under `common`, which the onboarding page loads next to its own. The integrity
test asserts neither has leaked back into the main bundle, and that zxcvbn is
not bundled a second time into the onboarding one.

All three artifacts are built by the shared frontend project and committed to
statics:

```bash
cd scripts/frontend && npm run build:vault && npm run build:vault-onboarding && npm run build:password-strength
```
