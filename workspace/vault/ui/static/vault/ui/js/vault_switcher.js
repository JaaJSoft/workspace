// Managing a vault from the sidebar, which is the only place it happens.
//
// A mixin rather than its own component: the switcher lives in a sidebar whose
// scope is the page's component, and choosing a vault reloads that page's
// contents, so the state has to be on that component.
//
// Nothing here decides what a vault may do.
// `POST /api/v1/vault/vaults/available-actions` answers that, and a menu
// built from anything else is a menu offering a request the server is about
// to refuse.
//
// Methods, never getters: object spread copies values, so a `get` here would
// be evaluated once at composition and frozen.
window.vaultSwitcherMixin = function vaultSwitcherMixin() {
  // Past a handful, a list stops being something you read and becomes
  // something you search. The threshold is a judgement rather than a
  // measurement - worth revisiting when sharing lands and an account can be
  // handed vaults it never created.
  const SEARCH_THRESHOLD = 6;

  return {
    switcherOpen: false,
    switcherSearch: '',
    vaultActions: {},
    vaultActionsGeneration: 0,
    vaultMenu: { open: false, vault: null, x: 0, y: 0 },
    vaultDialog: null,
    newVault: null,
    // The uuid a create attempt minted, kept so a retry of that same attempt
    // reuses it and a 409 can prove the lost answer had landed. It belongs to
    // the draft that produced it and never outlives it: handed to a later
    // draft, the 409 would open the earlier vault under a name just typed.
    pendingVaultUuid: null,
    icons: [],
    colors: [],
    selectedIcon: 'lock',
    selectedColor: 'text-primary',

    // ---- the popover ------------------------------------------------------

    toggleSwitcher: function () {
      this.switcherOpen = !this.switcherOpen;
      if (!this.switcherOpen) this.switcherSearch = '';
    },

    closeSwitcher: function () {
      this.switcherOpen = false;
      this.switcherSearch = '';
    },

    switcherNeedsSearch: function () {
      return this.vaults.length > SEARCH_THRESHOLD;
    },

    switcherVaults: function () {
      const needle = this.switcherSearch.trim().toLowerCase();
      if (!needle) return this.vaults;
      const self = this;
      // The label, not the name: a vault this build cannot read has no name,
      // and the search must find what the row shows.
      return this.vaults.filter(function (vault) {
        return self.vaultRowLabel(vault).toLowerCase().includes(needle);
      });
    },

    vaultIsDegraded: function (vault) {
      return window.vaultReader.isDegraded(vault);
    },

    // Struck through: a vault nothing on this account can repair. One written
    // by a newer build opens after a reload, and one this account holds no key
    // for opens once a member shares it again, so neither is.
    vaultIsStruckThrough: function (vault) {
      return this.vaultIsDegraded(vault) && !vault.unsupported && !vault.unopenable;
    },

    // Short enough for the switcher's width; the full instruction is the
    // row's tooltip.
    vaultRowLabel: function (vault) {
      if (vault.unsupported) return gettext('Newer version');
      if (vault.unopenable) return gettext('Awaiting a key');
      if (this.vaultIsDegraded(vault)) return gettext('Unreadable vault');
      return vault.name || gettext('Unnamed');
    },

    vaultRowTitle: function (vault) {
      if (vault.unsupported) {
        return gettext('Saved by a newer version of the app. Reload the page to read it.');
      }
      if (vault.unopenable) {
        return gettext('Your account holds no key for this vault any more. A member who can still open it has to share it with you again.');
      }
      return null;
    },

    switchVault: async function (vault) {
      if (!vault || String(vault.uuid) === String(this.vaultUuid)) return;
      // No name to show and no contents to read: opening one would swap a
      // working screen for a banner.
      if (this.vaultIsDegraded(vault)) return;
      this.closeSwitcher();
      this.goToVault(vault.uuid);
      await this.load();
    },

    // ---- what each vault may do -------------------------------------------

    loadVaultActions: async function () {
      this.vaultActionsGeneration += 1;
      const generation = this.vaultActionsGeneration;
      const uuids = this.vaults.map(function (vault) { return vault.uuid; });
      if (!uuids.length) {
        this.vaultActions = {};
        return;
      }
      let answer;
      try {
        answer = await window.vaultApi.fetchVaultActions(uuids);
      } catch (err) {
        // The names are open and the switcher still switches. Blanking a
        // working page over a lost menu would cost the user more than the menu.
        if (generation === this.vaultActionsGeneration) this.vaultActions = {};
        return;
      }
      if (generation !== this.vaultActionsGeneration) return;
      if (!window.vaultSession.isUnlocked()) return;
      this.vaultActions = answer;
    },

    // Both favourite verbs come back: the registry answers what the caller may
    // do, not what the row is. Choosing between two exclusives from a flag the
    // client already holds is not a rule copied from the server.
    //
    // Nor is narrowing a degraded vault to its deletion: only this browser
    // knows the row did not verify, and every other action re-signs it.
    vaultActionsFor: function (vault) {
      const actions = (vault && this.vaultActions[vault.uuid]) || [];
      const favorite = vault && vault.is_favorite;
      const degraded = this.vaultIsDegraded(vault);
      return actions.filter(function (action) {
        if (degraded) return action.id === 'delete';
        if (action.id === 'favorite') return !favorite;
        if (action.id === 'unfavorite') return !!favorite;
        return true;
      });
    },

    canFavoriteVault: function (vault) {
      return this.vaultActionsFor(vault).some(function (action) {
        return action.id === 'favorite' || action.id === 'unfavorite';
      });
    },

    toggleVaultFavorite: function (vault) {
      const wanted = vault.is_favorite ? 'unfavorite' : 'favorite';
      return this.runVaultAction({ id: wanted }, vault);
    },

    // ---- the per-vault menu -----------------------------------------------

    openVaultMenu: function (event, vault) {
      if (event && event.preventDefault) event.preventDefault();
      if (event && event.stopPropagation) event.stopPropagation();
      this.vaultMenu = {
        open: true,
        vault: vault,
        x: (event && event.clientX) || 0,
        y: (event && event.clientY) || 0,
      };
    },

    closeVaultMenu: function () {
      this.vaultMenu = { open: false, vault: null, x: 0, y: 0 };
    },

    runVaultAction: async function (action, vault) {
      // The menu was built from the endpoint, but it may have been built a
      // while ago: asking again here costs nothing and stops a stale menu
      // producing a request the server is about to refuse.
      const offered = this.vaultActionsFor(vault).some(function (candidate) {
        return candidate.id === action.id;
      });
      if (!offered) return;

      if (action.id === 'delete') {
        const confirmed = await this.confirm(
          gettext('Delete this vault and everything in it?'),
          {
            title: gettext('This cannot be undone'),
            okLabel: gettext('Delete the vault'),
            okClass: 'btn-error',
            icon: 'trash-2',
            iconClass: 'bg-error/10 text-error',
          }
        );
        if (!confirmed) return;
        try {
          await window.vaultApi.deleteVault(vault.uuid);
          // Standing in the vault that just went: clearing the pointer sends
          // the reload back through the landing resolution instead of looking
          // up a row nobody will find, which would read as "out of reach".
          if (String(vault.uuid) === String(this.vaultUuid)) this.vaultUuid = null;
          await this.load();
        } catch (err) {
          if (err && err.reason === 'locked') return;
          if (err && err.unanswered) {
            await this.settleUnansweredDeletion(vault);
            return;
          }
          this.error = gettext('The vault could not be deleted. Try again.');
        }
        return;
      }

      if (action.id === 'rename' || action.id === 'set_appearance') {
        this.openVaultDialog(action.id, vault);
        return;
      }

      const changes = {
        favorite: { is_favorite: true },
        unfavorite: { is_favorite: false },
      }[action.id];
      if (!changes) return;

      let body = null;
      try {
        body = await window.buildVaultUpdateRequest(
          window.vaultSession, await this.reloadedVault(vault), changes
        );
        await window.vaultApi.updateVault(vault.uuid, body);
        await this.load();
      } catch (err) {
        if (err && err.reason === 'locked') return;
        if (err && err.name === 'VaultResignBlocked') {
          this.error = gettext('This vault could not be verified. It was left untouched.');
          return;
        }
        if (err && err.unanswered) {
          await this.settleUnansweredUpdate(vault, body);
          return;
        }
        this.error = gettext('That change could not be saved. Try again.');
      }
    },

    // The signature is stored as it was sent: a vault carrying it after the
    // reload is the update landing. Resolves to whether it did.
    settleUnansweredUpdate: async function (vault, body) {
      const saved = await this.landedAfterReload(() => {
        const row = this.vaults.find((item) => String(item.uuid) === String(vault.uuid));
        return !!row && row.metadata_sig === body.metadata_sig;
      });
      if (saved || !window.vaultSession.isUnlocked()) return saved;
      this.error = gettext('The vault did not answer, so whether the change was saved is not known yet. Reload the page in a moment to check.');
      return false;
    },

    settleUnansweredDeletion: async function (vault) {
      const gone = await this.landedAfterReload(() => !this.vaults.some(
        (item) => String(item.uuid) === String(vault.uuid)
      ));
      if (!window.vaultSession.isUnlocked()) return;
      if (gone) {
        // Standing in it: the reload just read it as out of reach. Cleared,
        // the next one lands where a deletion that answered would have.
        if (String(vault.uuid) === String(this.vaultUuid)) {
          this.vaultUuid = null;
          await this.load();
        }
        return;
      }
      this.error = gettext('No answer came back, so whether the vault was deleted is not known yet. Reload the page in a moment to check.');
    },

    // Every vault write re-signs the row, so a reload held back by a
    // migration pass runs first, and the write signs the row it brought back
    // rather than the one the menu or the dialog was opened on.
    reloadedVault: async function (vault) {
      await this.flushDeferredReload();
      return this.vaults.find(function (row) {
        return String(row.uuid) === String(vault.uuid);
      }) || vault;
    },

    // ---- rename and appearance --------------------------------------------

    vaultDialogTitle: function () {
      return this.vaultDialog && this.vaultDialog.mode === 'rename'
        ? gettext('Name and description')
        : gettext('Icon and colour');
    },

    openVaultDialog: function (mode, vault) {
      this.closeVaultMenu();
      this.error = '';
      this.vaultDialog = {
        vault: vault, mode: mode, name: vault.name, description: vault.description || '',
      };
      // The picker's markup works in CSS classes; the signed metadata holds
      // the bare role. Converting at the edges is what lets the shared partial
      // be reused without widening what the server accepts.
      this.selectedIcon = vault.icon || 'lock';
      this.selectedColor = 'text-' + (vault.color || 'primary');
    },

    closeVaultDialog: function () {
      this.vaultDialog = null;
    },

    // Named as the shared icon-picker markup expects, so
    // ui/partials/icon_picker.html renders against this component unchanged.
    selectIcon: function (icon) {
      this.selectedIcon = icon;
    },

    selectColor: function (colorClass) {
      this.selectedColor = colorClass;
    },

    saveVaultDialog: async function () {
      const dialog = this.vaultDialog;
      if (!dialog) return;
      const name = (dialog.name || '').trim();
      // A vault with no name is one the user cannot tell from another.
      if (!name) return;
      this.busy = true;
      let body = null;
      try {
        const vault = await this.reloadedVault(dialog.vault);
        // Reloaded for the signature a migration pass may have left. Edited
        // from elsewhere since the dialog opened, its date moved, and what
        // this dialog shows would write over that edit.
        if (vault.updated_at !== dialog.vault.updated_at) {
          this.error = gettext('This vault changed since it was opened. Close it and open it again.');
          return;
        }
        const changes = {
          name: name,
          icon: this.selectedIcon,
          color: String(this.selectedColor).replace(/^text-/, ''),
        };
        // Only a description the user changed is re-sealed: the appearance
        // dialog never shows one, and an untouched one is carried as it is.
        // Compared with what the dialog opened on, not with the reloaded row:
        // a description another device wrote in the meantime is not one this
        // user edited, and sending the stale copy back would revert it.
        const opened = dialog.vault.description || '';
        if (dialog.mode === 'rename' && dialog.description !== opened) {
          changes.description = (dialog.description || '').trim();
        }
        body = await window.buildVaultUpdateRequest(window.vaultSession, vault, changes);
        await window.vaultApi.updateVault(dialog.vault.uuid, body);
        this.closeVaultDialog();
        await this.load();
      } catch (err) {
        if (err && err.reason === 'locked') return;
        if (err && err.name === 'VaultResignBlocked') {
          this.error = gettext('This vault could not be verified. It was left untouched.');
          return;
        }
        if (err && err.unanswered) {
          if (await this.settleUnansweredUpdate(dialog.vault, body)) this.closeVaultDialog();
          return;
        }
        this.error = gettext('That change could not be saved. Try again.');
      } finally {
        this.busy = false;
      }
    },

    // ---- creating ----------------------------------------------------------

    openCreateDialog: function () {
      this.closeSwitcher();
      this.newVault = { name: '', description: '', favorite: false };
      // The picker is shared with the appearance dialog and owns the
      // selection; the draft reads it back at submit. It works in CSS classes,
      // the signed metadata in bare roles - hence the two conversions, at the
      // edges.
      this.selectedIcon = 'lock';
      this.selectedColor = 'text-primary';
    },

    closeCreateDialog: function () {
      this.newVault = null;
      this.pendingVaultUuid = null;
    },

    createVault: async function () {
      if (!window.vaultSession.isUnlocked() || !this.newVault) return;
      const draft = this.newVault;
      const name = (draft.name || '').trim();
      if (!name) return;
      this.busy = true;
      this.error = '';
      if (!this.pendingVaultUuid) {
        this.pendingVaultUuid = window.vaultCrypto.uuidV7();
      }
      try {
        const body = await window.buildVaultCreateRequest(
          window.vaultSession,
          Object.assign({}, draft, {
            name: name,
            icon: this.selectedIcon,
            color: String(this.selectedColor).replace(/^text-/, ''),
          }),
          this.pendingVaultUuid
        );
        const row = await window.vaultApi.createVault(body);
        const created = await window.vaultReader.readVault(window.vaultSession, row);
        if (draft.favorite) await this.favouriteAfterCreate(created);
        // Three awaits sit between the check at the top of this function and
        // here, so a lock can have emptied the list already. Nothing carries
        // over it: the lock drops the draft with the keys, and the vault was
        // written, so the reload after the next unlock is what shows it.
        if (!window.vaultSession.isUnlocked()) return;
        this.closeCreateDialog();
        // Straight into it: a vault created and then not opened would leave
        // the user on the one they were already in, wondering where it went.
        this.goToVault(created.uuid);
        await this.load();
      } catch (err) {
        // The vault is written; only the local half was cut short. Saying it
        // could not be created would be false, and the reload that follows the
        // next unlock is where it turns up.
        if (err && err.reason === 'locked') return;
        // A request left unanswered may have written the vault, as the one
        // whose answer a 409 says was lost did: the same reload tells.
        if (err.status === 409 || err.unanswered) {
          // The 409 says the UUID is taken, not that it is taken by us: it
          // comes from a globally unique primary key, so a row on another
          // account answers the same. Reading the reload back is what turns
          // the assumption that this is the vault a lost answer already wrote
          // into something checked.
          try {
            const read = await this.load();
            if (!window.vaultSession.isUnlocked()) return;
            const pending = this.pendingVaultUuid;
            const created = read
              ? this.vaults.find(function (v) { return v.uuid === pending; })
              : null;
            if (!created) {
              // Only a 409 checked against a fresh listing is a refusal. A
              // request nobody answered may still land after the read.
              this.error = err.status === 409 && read
                ? gettext('The vault could not be created. Try again.')
                : gettext('This page could not tell whether the vault was created. Reload the page in a moment to check.');
              return;
            }
            if (draft.favorite && !created.is_favorite) await this.favouriteAfterCreate(created);
            this.closeCreateDialog();
            // Opened like one created cleanly. Confirming a vault exists and
            // then leaving the user where they were is the same puzzle by
            // another route.
            this.goToVault(pending);
            await this.load();
          } catch (reloadErr) {
            this.error = gettext('Your vault was created, but it could not be opened.');
          }
        } else {
          this.error = gettext('The vault could not be created. Try again.');
        }
      } finally {
        this.busy = false;
      }
    },

    // The create endpoint sets is_favorite itself and refuses a signature over
    // anything else, so the checkbox is honoured by a second write. Its failure
    // is not the creation's: the vault exists, and saying it could not be
    // created would send the user to make another one - so this swallows, and
    // the reload that follows reads back whichever way the flag landed.
    favouriteAfterCreate: async function (vault) {
      try {
        const body = await window.buildVaultUpdateRequest(
          window.vaultSession, await this.reloadedVault(vault), { is_favorite: true }
        );
        await window.vaultApi.updateVault(vault.uuid, body);
      } catch (err) {
        /* the vault stands; only the flag did not land */
      }
    },

    // ---- the lock ----------------------------------------------------------

    onSwitcherLocked: function () {
      this.closeSwitcher();
      this.closeVaultMenu();
      this.vaultActions = {};
      this.vaultDialog = null;
      this.newVault = null;
      this.pendingVaultUuid = null;
    },
  };
};
