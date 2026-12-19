// Replacing the recovery key: the same private keys, sealed again under a key
// derived from the same password and a new recovery key. No vault is
// re-encrypted, and the server sees nothing but one more envelope.
//
// Two steps, and their order is the point. The new key is drawn, the private
// keys are sealed under it and read back, and the key is put on screen with
// its emergency kit - all before anything is sent. The rotation leaves only
// once the user says the key is saved. A page lost before that has changed
// nothing; a rotation sent first would leave an account whose current key
// nobody ever saw.
//
// The server keeps the envelope this one replaces until an unlock proves the
// new one: that is why a success locks the session and asks for the new key
// straight away, and why the old key goes on opening the account until then.
// The reading, sealing and sending are envelope_rotation.js's, as for the
// password change; this file is the dialog around them.
//
// Never name the root mixin after a secret, for the reason vault_password.js
// gives for its own: CodeQL would flag every localStorage write of the page.

// What a failed attempt at a rotation proves: 'landed' when the envelope in
// place is the one it sealed, 'absent' when it was never applied, and
// otherwise 'unknown' or 'superseded'. Calling either of those a failure
// would have the key's owner throw away what may open the account.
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
// That is 'superseded': over, and nothing may be said of the key.
window.vaultRecoveryKeyOutcome = async function vaultRecoveryKeyOutcome(pending, err, inDoubt) {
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
};

// Whether the page was unlocked, since `began` was read, through an envelope
// from after this rotation: neither the one it replaces nor its own. The key
// was then replaced again from elsewhere while an answer was out. Nothing may
// be said of this rotation's key any more, and that session and what its
// unlock had the device remember are nobody's to undo.
window.vaultRecoveryKeyOvertaken = function vaultRecoveryKeyOvertaken(rotation, began, opened) {
  return opened !== began
    && opened !== rotation.expected
    && opened !== rotation.sealed.wrapped_kex_priv;
};

// Said by the dialog while it is open and by the page afterwards: one text,
// so that the two cannot drift. It does not say that a key which unlocks is
// the key in use: the envelope a rotation replaced still opens with the
// credentials before it, and the vault warns when an unlock went through it.
window.vaultRecoveryKeySupersededText = function vaultRecoveryKeySupersededText() {
  return gettext('Your account was changed from another tab or another device, so this page can no longer tell whether the new recovery key it showed you was put in place. Keep that key and its emergency kit with the old ones. The key in use is the one that unlocks your vault without the warning about a previous password or recovery key.');
};

window.vaultRecoveryKeyDialogMixin = function vaultRecoveryKeyDialogMixin() {
  return {
    recoveryKeyDialogOpen: false,
    // '' | 'replaced' | 'discarded' | 'unsettled' | 'superseded' | 'landed'.
    // They survive a lock on purpose: the lock that follows a replacement
    // puts the first on screen, and a lock that took the dialog down is what
    // the next two are for.
    recoveryKeyNotice: '',
    // A new key is on screen, and a kit may have been saved with it, while
    // the account still opens with the old one.
    recoveryKeyShown: false,
    // A rotation that was sent and that nobody can vouch for yet: still out,
    // or unanswered. The two sealed keys and the envelope they replace -
    // ciphertext, so it may wait across a lock for the page to ask what
    // became of it, and to send it again if that is what it takes.
    recoveryKeyUnsettled: null,
    // Whether a copy of that rotation is out right now, the dialog's or this
    // page's own. Its answer will say, and a second copy would only race it.
    recoveryKeyInFlight: false,
    // The stored envelope the last unlock opened, by its wrapped key: what
    // tells whether the new key itself has unlocked this page, or the old one
    // again, while an answer was out. Kept across a lock, where an answer long
    // in coming still has to ask.
    recoveryKeyOpenedBy: null,
    // What the unlock form's key field held as the rotation left.
    recoveryKeyGateHeld: null,

    // One rotation in doubt at a time. A second replacement started over it
    // would leave two keys that may each be the one in place, and a page
    // that can only answer for the last; so the first is settled before
    // another dialog opens, and what became of it is said in its place.
    openRecoveryKeyDialog() {
      if (this.recoveryKeyDialogOpen) return;
      if (this.recoveryKeyUnsettled) {
        this.recoveryKeySettle();
        return;
      }
      this.recoveryKeyNotice = '';
      this.recoveryKeyDialogOpen = true;
    },

    // Cancel, Escape and a lock all end here. A key that was shown and never
    // sent opens nothing, and a kit saved with it reads exactly like a valid
    // one - so the page says it, where the dialog no longer can. A key that
    // was sent with no answer is another matter: it may be the one in place.
    closeRecoveryKeyDialog() {
      if (this.recoveryKeyUnsettled) this.recoveryKeyNotice = 'unsettled';
      else if (this.recoveryKeyShown) this.recoveryKeyNotice = 'discarded';
      this.recoveryKeyShown = false;
      this.recoveryKeyDialogOpen = false;
    },

    recoveryKeyWasShown() {
      this.recoveryKeyShown = true;
    },

    // A method, not template strings: the unlock gate and the open vault
    // both show these, and one of the two copies would drift.
    recoveryKeyWarns() {
      return ['discarded', 'unsettled', 'superseded'].includes(this.recoveryKeyNotice);
    },

    recoveryKeyNoticeText() {
      if (this.recoveryKeyNotice === 'superseded') return window.vaultRecoveryKeySupersededText();
      if (this.recoveryKeyNotice === 'discarded') {
        // Of the key, and no more: a replacement that left after its owner
        // asked for it may have confirmed the envelope in place first, which
        // retires the credentials before it.
        return gettext('Your recovery key was not replaced. The new key you were shown opens nothing - discard it, and any emergency kit saved with it.');
      }
      if (this.recoveryKeyNotice === 'unsettled') {
        return gettext('This page could not check whether your recovery key was replaced. Keep the new key and its emergency kit with the old ones for now: this page checks again at your next unlock.');
      }
      if (this.recoveryKeyNotice === 'landed') {
        return gettext('Your recovery key was replaced after all. Keep the new key and its emergency kit, and unlock with it from now on: that is what retires the old one.');
      }
      return '';
    },

    // What the dialog knows of the rotation it sent: 'sending' from the
    // moment the request leaves, then what vaultRecoveryKeyOutcome made of
    // its answer. Heard on the window, because a lock may have taken the
    // dialog while the request was out and a detached element reaches
    // nothing else.
    recoveryKeyOutcome(outcome, rotation) {
      if (outcome === 'landed') {
        this.recoveryKeyReplaced();
        return;
      }
      // In place, and heard by a page the new key has unlocked since the
      // dialog sent it: nothing of that dialog's choices was applied.
      if (outcome === 'found') {
        this.recoveryKeyFound(rotation, window.vaultSession.rememberedSecret(), this.secretText);
        return;
      }
      if (outcome === 'superseded') {
        this.recoveryKeySuperseded();
        return;
      }
      this.recoveryKeyInFlight = outcome === 'sending';
      if (outcome === 'sending') this.recoveryKeyGateHeld = this.secretText;
      this.recoveryKeyUnsettled = outcome === 'absent' ? null : rotation;
      // An open dialog says it itself. The notice is for a page the dialog
      // has left, where the lock that took it could only assume the key was
      // never sent.
      if (!this.recoveryKeyDialogOpen) {
        this.recoveryKeyNotice = outcome === 'absent' ? 'discarded' : 'unsettled';
      }
    },

    // The gate that follows must not offer the key this page loaded with:
    // the device remembers the new one now, or none.
    recoveryKeyReplaced() {
      this.recoveryKeyShown = false;
      this.recoveryKeyUnsettled = null;
      this.recoveryKeyInFlight = false;
      this.recoveryKeyDialogOpen = false;
      this.recoveryKeyNotice = 'replaced';
      this.recoveryKeyRereadGate(this.recoveryKeyGateHeld);
    },

    // The unlock form reads the device again, after a key changed there
    // outside an unlock. Not over a field that has changed hands since `held`
    // was read, on a gate that came up meanwhile: an answer long in coming
    // would wipe the key its owner is typing there.
    recoveryKeyRereadGate(held) {
      if (window.vaultSession.isUnlocked() || this.secretText === held) this.readRememberedSecret();
    },

    // The rotation is in place and the dialog that knew its key is gone. A
    // device that holds the old key must not go on offering it: the new one
    // would never be proved and the old one never retired. So it is left
    // remembering none - unless the new key itself opened the last session,
    // whose unlock then chose what the device keeps. `offered` is what the
    // device held when the caller began, and `gateHeld` the unlock form's
    // field: a value written since is that of a later unlock, and stays.
    recoveryKeyFound(rotation, offered, gateHeld) {
      this.recoveryKeyShown = false;
      this.recoveryKeyUnsettled = null;
      this.recoveryKeyInFlight = false;
      const openedByNewKey = this.recoveryKeyOpenedBy === rotation.sealed.wrapped_kex_priv;
      if (!openedByNewKey && offered && window.vaultSession.rememberedSecret() === offered) {
        window.vaultSession.forgetDevice();
        this.recoveryKeyRereadGate(gateHeld);
      }
      this.recoveryKeyNotice = 'landed';
    },

    // Nothing is in doubt any more, and nothing is known of the key either.
    // Said under an open dialog too, and the key no longer counts as shown:
    // the close that follows must not call void a key that may be in use.
    recoveryKeySuperseded() {
      this.recoveryKeyUnsettled = null;
      this.recoveryKeyInFlight = false;
      this.recoveryKeyShown = false;
      this.recoveryKeyNotice = 'superseded';
    },

    // Once a session is open: the notices have had their say, and the server
    // is in reach again for the one question left open.
    recoveryKeyUnlocked() {
      this.recoveryKeyOpenedBy = window.vaultSession.openedEnvelope();
      this.recoveryKeyNotice = '';
      if (this.recoveryKeyUnsettled) this.recoveryKeySettle();
    },

    // Asks what became of the rotation in doubt, and says it. The envelope
    // in place ends the doubt when it has moved: to the rotation's own, which
    // landed, or to a third one, which the rotation can never replace and
    // which says nothing of the key. While it is still the envelope the
    // rotation names, only the server's answer to that rotation settles
    // anything - a request held on its way can be committed at any time, and
    // no wait rules that out. So the rotation is sent again: the one its
    // owner confirmed, conditional on that same envelope, and the old key
    // goes on opening the account until the new one unlocks.
    async recoveryKeySettle() {
      const rotation = this.recoveryKeyUnsettled;
      // Emptied first, and set again only after an await: a notice that was
      // dismissed is built again, so asking twice never looks like nothing.
      this.recoveryKeyNotice = '';
      if (this.recoveryKeyInFlight) {
        await null;
        this.recoveryKeyNotice = 'unsettled';
        return;
      }
      this.recoveryKeyInFlight = true;
      // Read before the first await: an unlock made during the check may hand
      // the device another key, or open the page through another envelope.
      const openedBy = this.recoveryKeyOpenedBy;
      const offered = window.vaultSession.rememberedSecret();
      const gateHeld = this.secretText;
      let outcome;
      // Whether this page sent the rotation itself.
      let resent = false;
      try {
        // An unlock may be re-wrapping the envelope this rotation names:
        // read before that lands, it would look untouched.
        await window.vaultSession.envelopeWrites();
        const envelope = await window.vaultApi.fetchEnvelope();
        if (envelope.wrapped_kex_priv === rotation.sealed.wrapped_kex_priv) {
          outcome = 'landed';
        } else if (envelope.wrapped_kex_priv !== rotation.expected) {
          outcome = 'superseded';
        } else {
          resent = true;
          try {
            await window.vaultEnvelopeRotation.commit(rotation, function () { return false; });
            outcome = 'landed';
          } catch (err) {
            outcome = await window.vaultRecoveryKeyOutcome(rotation, err, true);
          }
        }
      } catch (err) {
        outcome = 'unknown';
      }
      this.recoveryKeyInFlight = false;
      if (outcome === 'superseded') {
        this.recoveryKeySuperseded();
        return;
      }
      // Anything short of an answer leaves the question as open as it was.
      if (outcome !== 'landed') {
        this.recoveryKeyNotice = 'unsettled';
        return;
      }
      if (window.vaultRecoveryKeyOvertaken(rotation, openedBy, this.recoveryKeyOpenedBy)) {
        this.recoveryKeySuperseded();
        return;
      }
      this.recoveryKeyFound(rotation, offered, gateHeld);
      // The page just put the new key in place under a session the old one
      // opened: it locks, as after any replacement, so that the next unlock
      // proves the new key. The session the check began in, or one the old
      // key opened since through the envelope this rotation replaced - while
      // the copy was on its way, that envelope was the current one, and
      // nothing warned of it. A session opened through any other is left
      // alone: the new key's own, or a later key's.
      const opened = this.recoveryKeyOpenedBy;
      const byTheOldKey = opened === openedBy || opened === rotation.expected;
      if (resent && byTheOldKey && window.vaultSession.isUnlocked()) {
        window.vaultSession.lock();
      }
    },
  };
};

window.vaultRecoveryKeyChange = function vaultRecoveryKeyChange() {
  return {
    // secretText and secretRemembered: the key that opens the account.
    ...window.vaultOpeningKeyMixin(),
    // 'credentials', then 'kit' once a new key is sealed and waiting.
    step: 'credentials',
    currentPassword: '',
    // The new key, as crockfordEncode drew it. On screen from the kit step
    // until the dialog goes away, and nowhere else.
    nextSecretText: '',
    // The rotation prepare() built and replace() sends: the two sealed keys
    // and the envelope they replace. Ciphertext only - nothing raw waits here.
    pending: null,
    acknowledged: false,
    remember: false,
    // A rotation is out, or was sent and nobody could say what became of it:
    // the step can no longer tell its reader that nothing has changed.
    outcomeUnknown: false,
    busy: false,
    error: '',
    // Its own line: what `error` says of a rotation in doubt must outlive a
    // download, whether the kit comes out or not.
    kitError: '',
    // Bumped by destroy(): a step still awaiting when the dialog went away
    // (a lock tears it down) must not report into a dialog that is gone.
    life: 0,

    init() {
      this.readDevice();
      // A device that held the old key holds the new one unless told not to.
      this.remember = this.secretRemembered;
      // Fetched while the password is typed and the keys are derived, so the
      // kit is one click away when the key appears. A failure waits for that
      // click, which tries again and reports.
      window.vaultEmergencyKit.load(this.$root.dataset.kitBundle).catch(function () {});
    },

    destroy() {
      this.life += 1;
      this.currentPassword = '';
      this.secretText = '';
      this.nextSecretText = '';
      this.pending = null;
    },

    groupedSecret() {
      return window.vaultEmergencyKit.grouped(this.nextSecretText);
    },

    canPrepare() {
      return !this.busy && this.currentPassword.length > 0 && this.secretText.length > 0;
    },

    // Whether Cancel, Escape and the close button may take the dialog now.
    // The first step sends nothing, so it can be left while it prepares: a
    // key prepared for a dialog that is gone is never shown. The second waits
    // for the rotation that is out.
    closable() {
      return !this.busy || this.step === 'credentials';
    },

    // Everything up to the request: open with the current key, seal under a
    // new one, read it back. Sends nothing.
    async prepare() {
      if (!this.canPrepare()) return;
      const V = window.vaultCrypto;
      const life = this.life;
      // Read once, before the first await: destroy() empties the fields, and
      // a flow that read them afterwards would seal the keys under an empty
      // password.
      const currentPassword = this.currentPassword;
      const secretText = this.secretText;
      const secretRemembered = this.secretRemembered;
      const gone = () => life !== this.life;
      this.busy = true;
      this.error = '';
      try {
        const drawn = V.randomBytes(32);
        const nextSecretText = V.crockfordEncode(drawn);
        drawn.fill(0);
        let rotation;
        try {
          // The new key goes in as the kit spells it, not as the bytes it was
          // drawn as: the keys are sealed under what the user will type back.
          rotation = await window.vaultEnvelopeRotation.prepare(
            { password: currentPassword, secretText: secretText },
            { password: currentPassword, secretText: window.vaultEmergencyKit.grouped(nextSecretText) },
            gone
          );
        } catch (err) {
          if (gone()) return;
          if (err && err.name === 'VaultRecoveryKeyUnreadable') {
            this.error = gettext('Your recovery key could not be read. Dashes and case do not matter - check it against your emergency kit.');
            // A remembered key that does not decode is no use hidden: the
            // field comes back, empty, for the emergency kit.
            this.setDeviceKeyAside();
            return;
          }
          if (err && err.name === 'VaultEnvelopeWrongPassword') {
            // The same tag fails for a wrong password and a wrong recovery
            // key, and a key this device remembers may have been replaced
            // from elsewhere: neither message picks one of the two.
            this.error = secretRemembered
              ? window.vaultRememberedKeyRefusedText()
              : gettext('Master password or recovery key is incorrect.');
            return;
          }
          if (err && err.name === 'UnsupportedAlgorithmError') {
            this.error = gettext('This vault was saved by a newer version of the app. Reload the page to update it.');
            return;
          }
          if (err && err.name === 'VaultEnvelopeResealFailed') {
            this.error = gettext('The new recovery key could not be applied.');
            return;
          }
          throw err;
        }
        if (!rotation || gone()) return;
        this.pending = rotation;
        this.nextSecretText = nextSecretText;
        this.currentPassword = '';
        if (!secretRemembered) this.secretText = '';
        this.acknowledged = false;
        this.step = 'kit';
        this.$dispatch('vault-recovery-key-shown');
      } catch (err) {
        if (!gone()) this.error = gettext('Your recovery key could not be replaced. Try again.');
      } finally {
        this.busy = false;
      }
    },

    async downloadKit() {
      const life = this.life;
      const pending = this.pending;
      const kit = { email: this.$root.dataset.email, secretText: this.nextSecretText };
      // The bundle may still be loading when the key it was asked for is
      // withdrawn: a kit of that key would read exactly like a valid one.
      const stale = () => life !== this.life || pending !== this.pending;
      this.kitError = '';
      try {
        await window.vaultEmergencyKit.load(this.$root.dataset.kitBundle);
        if (stale()) return;
        window.vaultEmergencyKit.download(kit);
      } catch (err) {
        if (stale()) return;
        this.kitError = gettext('The emergency kit could not be produced. Write the key down instead, or try again.');
      }
    },

    canReplace() {
      return !this.busy && this.acknowledged && this.pending !== null;
    },

    // On the window, which a detached element still reaches: a lock during
    // the request takes the dialog, not the rotation.
    tellPage(outcome, pending) {
      window.dispatchEvent(new CustomEvent('vault-recovery-key-outcome', {
        detail: { outcome: outcome, rotation: pending },
      }));
    },

    // This rotation is over and the key on screen has no more to wait for:
    // back to the first step, where another attempt draws another one.
    withdraw() {
      this.pending = null;
      this.nextSecretText = '';
      this.acknowledged = false;
      this.outcomeUnknown = false;
      this.kitError = '';
      this.readDevice();
      this.step = 'credentials';
    },

    // The button that had the focus leaves with the second step, and the trap
    // does not bring focus back into the dialog by itself. Asked for once the
    // step's fields are usable again: a disabled field refuses the focus.
    focusFirstStep(dialog) {
      this.$nextTick(() => {
        const field = dialog.querySelector('[data-step-focus]');
        if (field) field.focus();
      });
    },

    async replace() {
      if (!this.canReplace()) return;
      // Read while the button that asked is still in the dialog: $root looks
      // up from it, and finds nothing once its step has left the page.
      const dialog = this.$root;
      const life = this.life;
      const pending = this.pending;
      const remember = this.remember;
      const remembered = this.groupedSecret();
      // What the device holds as the rotation leaves, and the envelope that
      // opened the session it leaves from.
      const held = window.vaultSession.rememberedSecret();
      const openedBy = this.recoveryKeyOpenedBy;
      const gone = () => life !== this.life;
      // An earlier attempt whose outcome is still open.
      const inDoubt = this.outcomeUnknown;
      this.busy = true;
      this.error = '';
      try {
        // In flight from here. Until the server's word is in, a lock that
        // takes the dialog must not be read as proof that nothing was sent,
        // and the step must not go on saying that nothing has changed.
        this.outcomeUnknown = true;
        this.tellPage('sending', pending);
        try {
          if (!(await window.vaultEnvelopeRotation.commit(pending, gone))) {
            // The dialog went away before this rotation left.
            this.tellPage(inDoubt ? 'unknown' : 'absent', pending);
            return;
          }
        } catch (err) {
          const outcome = await window.vaultRecoveryKeyOutcome(pending, err, inDoubt);
          if (outcome !== 'landed') {
            this.tellPage(outcome, pending);
            if (gone()) return;
            this.outcomeUnknown = outcome === 'unknown';
            if (outcome === 'unknown') {
              this.error = gettext('This page could not check whether your recovery key was replaced. Keep this key and try again.');
            } else if (outcome === 'superseded') {
              this.withdraw();
              this.error = window.vaultRecoveryKeySupersededText();
            } else if (err && err.status === 409) {
              this.withdraw();
              this.error = gettext('Your account changed in another tab or on another device, so this attempt replaced nothing and left your recovery key as it was. The key shown here opens nothing - discard it, and try again for a new one.');
            } else if (err && err.status === 429) {
              // Its own wording: the limit is counted by the hour, and "try
              // again" would send the user straight back into it.
              this.error = gettext('Too many changes to this account in the last hour, so nothing was replaced yet. Try again later.');
            } else {
              this.error = gettext('Your recovery key could not be replaced. Try again.');
            }
            return;
          }
        }
        // Past this point the account opens with the new key, whether or not
        // this dialog is still on screen. So nothing below asks gone().
        if (this.recoveryKeyOpenedBy === pending.sealed.wrapped_kex_priv) {
          // The answer was so long in coming that a lock took this dialog and
          // the new key itself has unlocked the page since - which the page
          // records, and this dialog reads through the scope it was mounted
          // in. That unlock chose what the device remembers and its session
          // has proved the key: the page says what was found, and no more.
          this.tellPage('found', pending);
          return;
        }
        if (window.vaultRecoveryKeyOvertaken(pending, openedBy, this.recoveryKeyOpenedBy)) {
          this.tellPage('superseded', pending);
          return;
        }
        // The new key is remembered only where the dialog asked for it and
        // nothing was decided since: a device told to forget while the answer
        // was out stays that way. Anything else it holds by now is a key from
        // before this replacement.
        if (remember && window.vaultSession.rememberedSecret() === held) {
          window.vaultSession.rememberDevice(remembered);
        } else {
          window.vaultSession.forgetDevice();
        }
        this.tellPage('landed', pending);
        window.vaultSession.lock();
      } catch (err) {
        if (!gone()) this.error = gettext('Your recovery key could not be replaced. Try again.');
      } finally {
        this.busy = false;
        if (!gone() && this.step === 'credentials') this.focusFirstStep(dialog);
      }
    },
  };
};
