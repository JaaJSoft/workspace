// A rotation its owner asks for: the same two private keys, sealed again under
// other credentials. A password change and a recovery key replacement are both
// this, and differ only in which half of the credentials is new.
//
// account_envelope.js opens and seals; this file is the order those steps run
// in around the network, written once because every line of it is a way to
// lose an account. Two calls, so a caller can put a screen between them:
// prepare() reads and seals and sends nothing, commit() sends.
//
// Every raw buffer is born and zeroed in here. Credentials come in as text and
// what goes out is ciphertext.
window.vaultEnvelopeRotation = (function () {
  // The opening key does not decode: nothing was derived, and the caller has
  // a field to put back on screen.
  function UnreadableKeyError(cause) {
    const error = new Error('the recovery key does not decode');
    error.name = 'VaultRecoveryKeyUnreadable';
    error.cause = cause;
    return error;
  }

  // The keys could not be sealed under the new credentials, or did not read
  // back as themselves. Either way nothing may be sent.
  function ResealError(cause) {
    const error = new Error('the keys could not be sealed under the new credentials');
    error.name = 'VaultEnvelopeResealFailed';
    error.cause = cause;
    return error;
  }

  function zero(buffer) {
    if (buffer && typeof buffer.fill === 'function') buffer.fill(0);
  }

  // opening and sealing are { password, secretText }. cancelled() is asked
  // after every await: a caller that went away (a lock tears a dialog down)
  // must not have its keys held through another derivation.
  //
  // Resolves to { sealed, expected, confirmFirst }, or to null once cancelled.
  // Rejects with VaultRecoveryKeyUnreadable, VaultEnvelopeWrongPassword,
  // UnsupportedAlgorithmError, VaultEnvelopeResealFailed, or whatever else
  // broke, untouched.
  async function prepare(opening, sealing, cancelled) {
    const V = window.vaultCrypto;
    const E = window.vaultEnvelope;
    let openingBytes = null;
    let sealingBytes = null;
    let oldKey = null;
    let newKey = null;
    let keys = null;
    try {
      // The unlock's confirm and re-wrap run in the background: read before
      // they land, the envelope is already stale when the rotation names it,
      // and the server answers a 409 that blames another tab.
      await window.vaultSession.envelopeWrites();
      if (cancelled()) return null;
      const envelope = await window.vaultApi.fetchEnvelope();
      if (cancelled()) return null;
      try {
        openingBytes = V.crockfordDecode(opening.secretText);
      } catch (err) {
        throw UnreadableKeyError(err);
      }
      // Decoded from text even when the key is new: what the keys are sealed
      // under is then, by construction, what its owner will type back.
      sealingBytes = sealing.secretText === opening.secretText
        ? openingBytes
        : V.crockfordDecode(sealing.secretText);
      const salt = V.fromBase64Url(envelope.kdf_salt);
      // The previous envelope is tried too: credentials that still open the
      // account are still its owner's to replace. The rotation then replaces
      // only the current envelope, and the server keeps an occupied previous
      // slot as it is.
      let opened;
      ({ opened, unwrapKey: oldKey, keys } = await E.openWithFallback(
        envelope, opening.password, openingBytes, salt
      ));
      if (cancelled()) return null;
      const current = V.CURRENT_SUITE.kdf;
      newKey = await E.deriveUnwrapKey(
        { kdf_algo: current.algo, kdf_params: current.params }, sealing.password, sealingBytes, salt
      );
      if (cancelled()) return null;
      let sealed;
      try {
        sealed = await E.sealAndReread(newKey, keys, envelope.uuid);
      } catch (err) {
        if (cancelled()) return null;
        throw ResealError(err);
      }
      if (cancelled()) return null;
      return {
        sealed: sealed,
        expected: envelope.wrapped_kex_priv,
        // Opening the current envelope just proved it, as an unlock would: it
        // is what the previous slot should keep through this rotation. Left
        // unconfirmed (the unlock's confirm lost to a throttle or a closed
        // tab), the slot would keep credentials the user changed away from
        // two rotations ago.
        confirmFirst: opened === 'current' && E.previousOf(envelope) !== null,
      };
    } finally {
      // Nothing raw outlives this call, whichever way it ends: only the two
      // sealed ciphertexts are needed from here on.
      [openingBytes, sealingBytes, oldKey, newKey, keys && keys.kexPriv, keys && keys.sigSeed]
        .forEach(zero);
    }
  }

  // Resolves to true once the rotation was accepted, to false when cancelled()
  // said so before it left. Rejects with the API's error, status attached: a
  // refused confirm stops here rather than rotate away the envelope being
  // replaced and keep an older one.
  //
  // An error from the rotation itself carries rotationSent: from that request
  // on a write may have happened, whatever came back, and a caller that
  // reports what became of it needs to tell it from a confirm that failed
  // with nothing sent.
  async function commit(rotation, cancelled) {
    if (cancelled()) return false;
    if (rotation.confirmFirst) {
      await window.vaultApi.confirmEnvelope(rotation.expected);
      if (cancelled()) return false;
    }
    try {
      await window.vaultApi.rotateEnvelope(
        window.vaultEnvelope.rotateBody(rotation.sealed, rotation.expected)
      );
    } catch (err) {
      if (err && typeof err === 'object') err.rotationSent = true;
      throw err;
    }
    return true;
  }

  // What a failed attempt at a rotation proves: 'landed' when the envelope in
  // place is the one it sealed, 'absent' when it was never applied, and
  // otherwise 'unknown' or 'superseded'. Calling either of those a failure
  // would have the owner throw away credentials that may open the account.
  //
  // Never applied means that no copy is unanswered: none left, or the server
  // itself refused the only one. A copy that got no answer, or a gateway's, may
  // be committed for as long as the envelope it names is in place - no read
  // rules that out, and no delay either, since nothing bounds how long a
  // request is held on its way. That is 'unknown', and only the server's answer
  // to the rotation settles it.
  //
  // With a third envelope in place the rotation can no longer be committed: it
  // is conditional on the envelope it read, which never comes back. Whether it
  // was, before that envelope arrived, is beyond telling - a password change
  // made since with the new key seals a third envelope that this key opens.
  // That is 'superseded': over, and nothing may be said of the credentials.
  async function outcome(pending, err, inDoubt) {
    const sent = !!(err && err.rotationSent);
    if (!sent && !inDoubt) return 'absent';
    const status = err && err.status;
    // The server itself refused the only copy there is.
    const refused = !inDoubt && sent && status >= 400 && status < 500;
    let envelope;
    try {
      envelope = await window.vaultApi.fetchEnvelope();
    } catch (readError) {
      // A conflict is the one refusal that speaks of the envelope: it is no
      // longer the one named, and may be this rotation's own, applied by a copy
      // the transport sent twice. Every other refusal stands without the read.
      return refused && status !== 409 ? 'absent' : 'unknown';
    }
    if (envelope.wrapped_kex_priv === pending.sealed.wrapped_kex_priv) return 'landed';
    if (refused) return 'absent';
    return envelope.wrapped_kex_priv === pending.expected ? 'unknown' : 'superseded';
  }

  return { prepare: prepare, commit: commit, outcome: outcome };
})();
