// The preferences the vault carries on the account, as opposed to the ones
// vault_view_prefs.js keeps on the device.
//
// A mixin rather than a partial's own component: the panel it backs is
// included in a sidebar whose scope is the page's component, so the state has
// to be on that component.
//
// Methods, never getters: object spread copies values, so a `get` here would
// be evaluated once at composition and frozen.
window.vaultPrefsMixin = function vaultPrefsMixin() {
  const DEFAULTS = {
    lockAfterMinutes: 5,
    defaultSort: 'default',
    // null: the trash keeps its entries until it is emptied by hand.
    trashRetentionDays: null,
  };
  const DAY_MS = 24 * 60 * 60 * 1000;

  function readJson(elementId) {
    const element = document.getElementById(elementId);
    if (!element) return null;
    try {
      return JSON.parse(element.textContent);
    } catch (err) {
      return null;
    }
  }

  return {
    prefs: Object.assign({}, DEFAULTS),
    // Two choices in flight could reach the server in the other order, and
    // the one that destroys entries would win over "Never".
    savingTrashRetention: false,

    loadPrefs: function () {
      const stored = readJson('vault-prefs') || {};
      this.prefs = {
        lockAfterMinutes: Number(stored.lock_after_minutes) || DEFAULTS.lockAfterMinutes,
        defaultSort: stored.default_sort || DEFAULTS.defaultSort,
        trashRetentionDays: Number(stored.trash_retention_days) || DEFAULTS.trashRetentionDays,
      };
      this.sortField = this.prefs.defaultSort;
      window.vaultSession.setIdleTimeout(this.prefs.lockAfterMinutes);
    },
    updatePref: async function (key, value) {
      const previous = Object.assign({}, this.prefs);
      if (key === 'default_sort') {
        this.prefs.defaultSort = value;
        this.sortField = value;
      }
      if (key === 'lock_after_minutes') {
        this.prefs.lockAfterMinutes = value;
        window.vaultSession.setIdleTimeout(value);
      }
      try {
        await window.saveUserSetting('vault', key, value);
      } catch (err) {
        this.prefs = previous;
        this.sortField = previous.defaultSort;
        window.vaultSession.setIdleTimeout(previous.lockAfterMinutes);
        this.error = gettext('That preference could not be saved. Try again.');
      }
    },
    // `days`, or null for never.
    updateTrashRetention: async function (days) {
      const previous = this.prefs.trashRetentionDays;
      this.prefs.trashRetentionDays = days;
      this.savingTrashRetention = true;
      try {
        if (days && !(await this.confirmTrashRetention(days))) {
          this.prefs.trashRetentionDays = previous;
          return;
        }
        await window.saveUserSetting('vault', 'trash_retention_days', days);
      } catch (err) {
        this.prefs.trashRetentionDays = previous;
        this.error = gettext('That preference could not be saved. Try again.');
      } finally {
        this.savingTrashRetention = false;
      }
    },
    // Asks only when the choice condemns entries that are in the trash now,
    // in any vault the user owns and not just the open one.
    confirmTrashRetention: async function (days) {
      const owned = this.vaults.filter((vault) => !this.isMember(vault));
      if (!owned.length) return true;
      const count = await window.vaultApi.countTrashedBefore(
        window.userTzDayKey(new Date(Date.now() - days * DAY_MS)),
        owned.map((vault) => vault.uuid),
      );
      if (!count) return true;
      // Locked while counting: the question would open over the unlock form.
      if (!window.vaultSession.isUnlocked()) return false;
      return this.confirm(
        interpolate(
          ngettext(
            '%(count)s entry has already been in the trash that long. It will be permanently deleted shortly.',
            '%(count)s entries have already been in the trash that long. They will be permanently deleted shortly.',
            count,
          ),
          { count },
          true,
        ),
        {
          title: gettext('This cannot be undone'),
          okLabel: gettext('Empty automatically'),
          okClass: 'btn-error',
          icon: 'trash-2',
          iconClass: 'bg-error/10 text-error',
        },
      );
    },
    // When the purge may take a trashed entry, or null when none will: the
    // owner's retention is the one that applies, and a member does not know it.
    trashExpiry: function (entry) {
      const days = this.prefs.trashRetentionDays;
      if (!days || !entry.trashed || this.isMember(this.openVault)) return null;
      return new Date(new Date(entry.deletedAt).getTime() + days * DAY_MS);
    },
    trashCountdown: function (entry) {
      const expiry = this.trashExpiry(entry);
      if (!expiry) return '';
      const count = Math.ceil((expiry.getTime() - Date.now()) / DAY_MS);
      if (count <= 1) return gettext('Last day');
      return interpolate(
        ngettext('%(count)s day left', '%(count)s days left', count), { count }, true
      );
    },
    forgetDevice: function () {
      return this.forgetSecret();
    },
  };
};
