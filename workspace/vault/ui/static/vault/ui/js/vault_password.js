// Changing the master password: the same private keys, sealed again under a
// key derived from the new password. No vault is re-encrypted.
//
// The session cannot do it with what it holds - its keys are non-extractable
// on purpose - so the envelope is opened again from the current password.
// Nothing is sent before the new envelope has been opened back here, and the
// server keeps the old one until an unlock proves the new one: that is why a
// success locks the session and asks for the new password straight away. The
// steps themselves are envelope_rotation.js's; this file is the dialog.

// A request that got no answer is not a refusal, and a password typed again
// will not help it.
function passwordChangeFailure(err) {
  return err && err.unanswered
    ? gettext('The vault could not be reached. Check your connection and try again.')
    : gettext('The password could not be changed. Try again.');
}

// What the dialog says of a rotation that did not land, by what
// vaultEnvelopeRotation.outcome found. The envelope a rotation replaces stays
// in the previous slot, so the current password opens the vault either way.
function passwordRotationFailure(outcome, err) {
  if (outcome === 'unknown') {
    return gettext('This page could not check whether your password was changed. Your current password still opens your vault - try the change again.');
  }
  if (outcome === 'superseded' || (err && err.status === 409)) {
    return gettext('Your account changed in another tab. Reload and try again.');
  }
  return passwordChangeFailure(err);
}

// Never name this mixin after a password: CodeQL (js/clear-text-storage)
// treats whatever a call to such a name returns as a secret, and once it is
// spread into the root every localStorage write the vault browser makes is flagged.
window.vaultResealDialogMixin = function vaultResealDialogMixin() {
  return {
    passwordDialogOpen: false,
    passwordChangedNotice: false,

    openPasswordDialog() {
      this.passwordChangedNotice = false;
      this.passwordDialogOpen = true;
    },

    // The notice survives a lock on purpose: the lock that follows a change
    // is what puts it on screen.
    closePasswordDialog() {
      this.passwordDialogOpen = false;
    },

    // Not passwordChanged: the dialog spreads the floor mixin, whose
    // passwordChanged is the debounced breach lookup, and a nested scope would
    // resolve the bare name to whichever one is closer.
    passwordChangeSucceeded() {
      this.passwordDialogOpen = false;
      this.passwordChangedNotice = true;
      // The dialog may have dropped a key this device held and did not use:
      // the gate that follows asks for the key then, instead of offering it.
      this.readRememberedSecret();
    },
  };
};

window.vaultPasswordChange = function vaultPasswordChange() {
  return {
    ...window.vaultPasswordFloorMixin(),
    // secretText and secretRemembered: the key that opens the account.
    ...window.vaultOpeningKeyMixin(),
    currentPassword: '',
    busy: false,
    error: '',
    // Bumped by destroy(): a submit still awaiting when the dialog went away
    // (a lock tears it down) must not report or lock a second time.
    life: 0,
    // Named apart from the root's generator state (generatorOpen,
    // applyGenerated, trackGenerated): the root's serve the standalone
    // generator and the entry form, with another signature, and a bare name
    // here would shadow them.
    passwordGeneratorOpen: false,
    // Whether the field still belongs to the panel: set by Use, dropped the
    // moment a human types, so a later draw never overwrites what they typed.
    followsGenerator: false,

    init() {
      this.readDevice();
    },

    destroy() {
      this.life += 1;
      this.currentPassword = '';
      this.secretText = '';
      this.password = '';
      this.confirmation = '';
      this.passwordGeneratorOpen = false;
      this.followsGenerator = false;
    },

    passwordGeneratorOptions() {
      return { mode: 'passphrase', words: 6 };
    },

    // A generated master password is copied to be filed somewhere the vault
    // is not - no entry holds it, and once the dialog closes nothing hands it
    // back. The default window clears it before a password manager or a
    // notebook is reached; the export passphrase gets the same time for the
    // same reason.
    masterPasswordClipboardPolicy() {
      return { label: gettext('Master password'), seconds: 180 };
    },

    applyGeneratedPassword(value) {
      this.password = value;
      this.confirmation = value;
      this.followsGenerator = true;
      this.passwordEdited();
      this.passwordChanged();
    },

    trackGeneratedPassword(value) {
      if (this.followsGenerator) this.applyGeneratedPassword(value);
    },

    canSubmit() {
      return !this.busy && this.currentPassword.length > 0
        && this.secretText.length > 0 && this.passwordAcceptable();
    },

    async submit() {
      if (!this.canSubmit()) return;
      const life = this.life;
      // Read once, before the first await: destroy() empties the fields, and
      // a flow that read them afterwards would seal the keys under an empty
      // password - and send it.
      const currentPassword = this.currentPassword;
      const secretText = this.secretText;
      const secretRemembered = this.secretRemembered;
      const newPassword = this.password;
      const gone = () => life !== this.life;
      this.busy = true;
      this.error = '';
      try {
        let rotation;
        try {
          rotation = await window.vaultEnvelopeRotation.prepare(
            { password: currentPassword, secretText: secretText },
            { password: newPassword, secretText: secretText },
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
              : gettext('Current password or recovery key is incorrect.');
            return;
          }
          // Not a password problem, and saying so would send the user
          // retyping a password that is right.
          if (err && err.name === 'UnsupportedAlgorithmError') {
            this.error = gettext('This vault was saved by a newer version of the app. Reload the page to update it.');
            return;
          }
          if (err && err.name === 'VaultEnvelopeResealFailed') {
            this.error = gettext('The new password could not be applied.');
            return;
          }
          throw err;
        }
        if (!rotation || gone()) return;
        // What the device holds as the change leaves. A key it is handed while
        // the answer is out was chosen in another window, after this change.
        const held = window.vaultSession.rememberedSecret();
        try {
          if (!(await window.vaultEnvelopeRotation.commit(rotation, gone))) return;
        } catch (err) {
          // A rotation sent and not answered may have landed: the envelope in
          // place says so before the dialog says anything.
          const outcome = await window.vaultEnvelopeRotation.outcome(rotation, err, false);
          if (gone()) return;
          if (outcome !== 'landed') {
            this.error = passwordRotationFailure(outcome, err);
            return;
          }
        }
        if (gone()) return;
        // The account now opens with the key this dialog was given. A device
        // that holds another one would hand it to the gate that follows,
        // where it fails the way a wrong new password does.
        if (window.vaultSession.rememberedSecret() === held && this.deviceHoldsAnotherKey(secretText)) {
          window.vaultSession.forgetDevice();
        }
        this.$dispatch('vault-password-changed');
        window.vaultSession.lock();
      } catch (err) {
        if (!gone()) this.error = passwordChangeFailure(err);
      } finally {
        this.busy = false;
      }
    },
  };
};
