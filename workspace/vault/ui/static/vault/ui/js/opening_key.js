// The recovery key a dialog opens the account with. Two dialogs open it again
// from the credentials, the session's own keys being non-extractable on
// purpose: the password change and the recovery key replacement. Both spread
// this, and both include opening_key_field.html.
//
// A key this device remembers is used without being printed, as on the unlock
// form. It may also be a key replaced since from another device: it then opens
// nothing, and fails with the very tag a wrong password fails with. So a
// dialog never picks one of the two causes - it names both, in the unlock
// form's words (vaultRememberedKeyRefusedText), and its owner can set the
// device's key aside for one they type.
window.vaultOpeningKeyMixin = function vaultOpeningKeyMixin() {
  return {
    secretText: '',
    // Whether secretText came from this device. Decided when the device is
    // read and when its key is set aside, never from secretText itself, which
    // x-model rewrites on every keystroke.
    secretRemembered: false,
    // The device's key was set aside for one to type. It stays aside until the
    // dialog goes away: the device still holds it, and a dialog that read it
    // again would undo its owner's choice.
    deviceKeySetAside: false,

    readDevice() {
      if (this.deviceKeySetAside) return;
      const remembered = window.vaultSession.rememberedSecret();
      this.secretText = remembered || '';
      this.secretRemembered = !!remembered;
    },

    // The field comes back empty: a remembered key is never printed. What the
    // device holds stays as it is - a mistyped password fails the same way,
    // and only a dialog that went through knows which key was the right one.
    setDeviceKeyAside() {
      this.secretText = '';
      this.secretRemembered = false;
      this.deviceKeySetAside = true;
    },

    typeAnotherKey() {
      // Read while the button that asked is still in the dialog: $root looks
      // up from it, and it leaves with the line it sits on.
      const dialog = this.$root;
      this.setDeviceKeyAside();
      this.$nextTick(() => {
        const field = dialog.querySelector('[data-opening-key]');
        if (field) field.focus();
      });
    },

    // Whether this device holds a key other than the one given, compared as
    // the bytes they decode to: dashes, case and look-alike letters are the
    // same key. A stored value that does not decode is another key.
    deviceHoldsAnotherKey(secretText) {
      const held = window.vaultSession.rememberedSecret();
      if (!held) return false;
      const V = window.vaultCrypto;
      let heldBytes = null;
      let givenBytes = null;
      try {
        heldBytes = V.crockfordDecode(held);
        givenBytes = V.crockfordDecode(secretText);
        return !V.equalBytes(heldBytes, givenBytes);
      } catch (err) {
        return true;
      } finally {
        if (heldBytes) heldBytes.fill(0);
        if (givenBytes) givenBytes.fill(0);
      }
    },
  };
};
