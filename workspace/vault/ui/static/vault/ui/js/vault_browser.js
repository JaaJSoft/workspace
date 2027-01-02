// The browser: one vault, opened, with its folders, its tags and its entries.
//
// Three files meet here and the split is deliberate. vault_reader.js turns
// stored rows into readable ones and decides what may be decrypted;
// vault_store.js decides what belongs on screen over data already in the
// clear; this file is the controller between them and the network. Nothing
// here decrypts, and nothing here re-implements a rule the server owns - a
// menu is what POST /api/v1/vault/entries/available-actions answers, never
// what a condition in this file concludes.
//
// The vault is in the URL and the folder is not: the server assigns a vault's
// UUID and it leaks nothing, whereas a folder is named by a ciphertext the
// server has never read. Neither switching vault nor walking the tree loads a
// page: the keys live in vaultSession's closure and a page load would take
// them with it. Each move is a navHistory entry carrying its place (vault
// UUID, view, folder and tag UUIDs, never a name), and a back or forward
// restores that place in this page - see onNavRestore. What a page load used
// to reset for free, loadVault now resets on purpose - see resetNavigation.
// Every page load starts locked, which is why the vault is loaded by
// afterUnlock and never by init.
// Every id runAction can carry out. The registry answers what the caller may
// do; an id it offers that lands on no branch here would be a menu row that
// does nothing when clicked - worse than an absent one, and exactly the drift
// a server-driven menu exists to prevent. So the menu is narrowed to this
// list, and a test holds the list against the registry.
window.VAULT_HANDLED_ENTRY_ACTIONS = [
  'edit',
  'copy_username',
  'copy_password',
  'copy_totp',
  'open_uri',
  'favorite',
  'unfavorite',
  'trash',
  'restore',
  'delete_forever',
  'move',
  'set_tags',
];

// POST /api/v1/vault/entries/available-actions refuses more than this many
// uuids in one call (UuidListSerializer). The cap is deliberate - the answer
// costs linear Python and linear payload per uuid - so a large vault asks in
// slices rather than asking the server to lift it.
window.VAULT_ACTIONS_BATCH_SIZE = 1000;

// POST /api/v1/vault/entries/batch refuses more than this many uuids in one
// call (UuidListSerializer). Nothing caps a selection - Select all ticks
// every listed row - so one past this size is trashed, restored or destroyed
// in slices. Each slice is all-or-nothing on its own; the whole trash in one
// transaction is what the Empty trash button is for, and it names the vault
// rather than its rows.
window.VAULT_PURGE_BATCH_SIZE = 1000;

// The swatches the vault offers. Not ICON_PICKER_COLORS: that list is written
// in full CSS classes, two of which the vault's colour column refuses, and the
// signed metadata holds a bare daisyUI role rather than a class. A role whose
// hue is the same in every theme goes by that hue, as in ICON_PICKER_COLORS.
window.VAULT_COLOR_SWATCHES = [
  { name: pgettext('theme colour', 'Primary'), class: 'text-primary' },
  { name: pgettext('theme colour', 'Secondary'), class: 'text-secondary' },
  { name: pgettext('theme colour', 'Accent'), class: 'text-accent' },
  { name: gettext('Blue'), class: 'text-info' },
  { name: gettext('Green'), class: 'text-success' },
  { name: gettext('Yellow'), class: 'text-warning' },
  { name: gettext('Red'), class: 'text-error' },
  { name: pgettext('theme colour', 'Neutral'), class: 'text-neutral' },
];

window.vaultBrowser = (function () {
  // Which vault to come back to, per device. It never leaves the browser: the
  // server resolves no vault, and a stored setting would tell it which one is
  // in use.
  const LAST_VAULT_KEY = 'vault.lastVault';
  const devicePrefs = window.vaultDevicePrefs;

  // Its own title and a red button, so an irreversible question does not read
  // like a reversible one.
  const DESTRUCTIVE = {
    title: gettext('This cannot be undone'),
    okLabel: gettext('Delete permanently'),
    okClass: 'btn-error',
    icon: 'trash-2',
    iconClass: 'bg-error/10 text-error',
  };

  // Which actions stop and ask. The trash is not among them: asking about a
  // thing a restore undoes is what teaches people to click through the
  // question that matters.
  const CONFIRMS = {
    delete_forever: (count) =>
      interpolate(
        ngettext(
          'Permanently delete this entry?',
          'Permanently delete these %(count)s entries?',
          count,
        ),
        { count },
        true,
      ),
  };

  const ROOT = { view: 'all', folder: null, tag: null };

  // The vault's part of a history entry: { uuid, view, folder, tag, depth }.
  // Null on an entry this page has written nothing into yet.
  function placeOf(state) {
    const place = state && state.vault;
    return place && typeof place === 'object' ? place : null;
  }

  function readJson(elementId) {
    const element = document.getElementById(elementId);
    if (!element) return null;
    try {
      return JSON.parse(element.textContent);
    } catch (err) {
      return null;
    }
  }

  return function vaultBrowser() {
    // Kept as well as spread: the component overrides `apply` and still needs
    // the store's own, and a spread copies the function rather than leaving a
    // way back to it.
    const store = window.vaultStore();
    // Aborted by the lock, then replaced: withdraws the questions asked since
    // the one before.
    let untilLock = new AbortController();

    return {
      ...window.vaultUnlockMixin(),
      ...window.vaultPrefsMixin(),
      ...window.vaultViewPrefsMixin(),
      ...window.vaultSwitcherMixin(),
      ...window.vaultGeneratorMixin(),
      ...window.vaultExportMixin(),
      ...window.vaultResealDialogMixin(),
      ...window.vaultRecoveryKeyDialogMixin(),
      ...window.vaultFileEntryMixin(),
      ...store,

      // The vault this page was routed to. Null on /vault, where the vault to
      // open is resolved once the account is unlocked.
      vaultUuid: null,
      // Every vault the account can open, for the switcher.
      vaults: [],
      // The one being browsed, with its name opened, or null.
      openVault: null,
      // The stored rows behind `entries`, still sealed. A field opened on
      // demand is opened from one of these.
      entryRows: [],
      unverifiedEntryRows: [],
      // The routed UUID names no vault this account can reach. Never a 404
      // from the server - that would say it exists in another account - so
      // saying it is the page's job.
      missing: false,
      // Set after three passes in a row that left some rows unmigrated.
      migrationWarning: false,
      migrationGeneration: 0,
      // The session was opened by the envelope a password change or a new
      // recovery key replaced: the new one has not been used yet, and the old
      // one still works.
      unlockedWithPrevious: false,
      // The field schema of each entry type, rendered by the server from the
      // Python registry. The New menu is built from it rather than from a
      // list written here, so adding a type stays one class.
      entryTypes: [],
      // A palette command asked for an entry before the vault was open. It
      // is honoured once the listing lands, because the form needs a vault to
      // write into.
      pendingNewEntry: false,
      // The entry being written, or null. It holds plaintext - it is a form -
      // so a lock drops it with everything else.
      draft: null,
      // The folder being created, or null. A folder carries a name and
      // nothing else the user picks, so its dialog is one input.
      folderDraft: null,
      // The tag being written, or null. A tag is created from the sidebar
      // section that lists them, because that is where its absence is felt.
      tagDraft: null,
      busy: false,
      // A mirror of vaultClipboard's own state, because Alpine tracks
      // property reads and cannot see into another module's closure.
      clipboard: { active: false, label: '', secondsLeft: 0, note: '' },
      loading: false,
      // What the server says may be done with each entry, keyed by uuid. It
      // is never computed here: a rule copied into the client is a rule that
      // drifts from the endpoint enforcing it.
      entryActions: {},
      // A refresh landing on a slow listing must not let the slower answer
      // describe rows that have left the screen.
      actionsGeneration: 0,
      // The row whose properties are on screen. Distinct from the selection:
      // the checkbox owns that, the row body opens this.
      panelEntry: null,
      // Slots whose decryption is in flight, so a second click can take the
      // gesture back before the value ever lands.
      revealing: {},
      // Plaintexts the user asked to see, keyed by entry and field so a value
      // can never be shown under another row. There is no timer: the clipboard
      // needs one because it is invisible and machine-wide, whereas this is on
      // screen and one click undoes it. It is dropped when the panel closes,
      // when another entry is selected, and when the vault locks.
      revealed: {},
      // A reload a migration pass asked for while a secret was revealed; see
      // flushDeferredReload.
      reloadDeferred: false,
      // The authenticator key, held as a handle rather than as a secret: the
      // HMAC key is imported non-extractable, so what sits here is something
      // javascript cannot read back. `code` is a six-digit derivative that
      // expires within the period, which is why it may live in state at all.
      totp: null,
      // The open entry's notes in clear. Opened with the panel and dropped with
      // it, like every other plaintext the panel holds; '' when the entry has
      // none or they have not been opened yet.
      panelNotes: '',
      panelNotesLoad: 0,
      // The context menu: which row it belongs to and where it was raised.
      menu: { open: false, entry: null, x: 0, y: 0 },
      // The folder menu is its own, and its rows are written rather than
      // fetched: the action endpoints answer for entries and vaults, which
      // carry per-row rules - a trashed entry, a field a type does not have,
      // a role floor. A folder carries none: whoever can open the vault can
      // write any folder in it, so there is nothing to ask.
      folderMenu: { open: false, folder: null, x: 0, y: 0 },
      // The menu the empty space carries. It addresses the listing rather
      // than a row, so the endpoint has nothing to say about it either:
      // creating an entry is not something done to an existing one.
      backgroundMenu: { open: false, x: 0, y: 0 },
      // Only the newest opening may write its answer; see openMenu.
      menuGeneration: 0,
      // Vault entries behind the one on screen, kept in each entry. Not
      // navHistory.canGoBack(): that also counts the page the user came from,
      // and Back must not leave the vault for it.
      navDepth: 0,
      // Vault entries ahead, counted from the moves this page load saw. A
      // reload starts it at zero, so Forward can be under-offered, never
      // offered onto a page that is not the vault.
      navAhead: 0,

      init: function () {
        this.vaultUuid = readJson('vault-uuid');
        this.entryTypes = readJson('entry-types') || [];
        this.icons = window.ICON_PICKER_ICONS || [];
        this.colors = window.VAULT_COLOR_SWATCHES || [];
        this.restoreViewPrefs();
        this.loadPrefs();
        this.initUnlock();
        this.readCommand();
        const self = this;
        const landed = placeOf(window.navHistory.state());
        this.navDepth = landed ? landed.depth || 0 : 0;
        window.addEventListener('nav:restore', function (event) {
          self.onNavRestore(event);
        });
        // Back from the bfcache: the page was left by a navigation, and a
        // link drops every entry that lay ahead of it.
        window.addEventListener('pageshow', function (event) {
          if (event.persisted) self.navAhead = 0;
        });
        window.vaultClipboard.onChange(function (state) {
          self.clipboard = state;
        });
        window.vaultSession.onTick(function () { self.refreshTotp(); });
      },

      // A palette command is a plain link, so the only thing it can carry is
      // a query string. Locking needs no vault; creating an entry needs the
      // dialog, which arrives with the entry form.
      readCommand: function () {
        const action = new URLSearchParams(window.location.search).get('action');
        if (action === 'lock') {
          window.vaultSession.lock();
          return;
        }
        if (action === 'new') this.pendingNewEntry = true;
      },

      afterUnlock: async function () {
        this.passwordChangedNotice = false;
        this.recoveryKeyUnlocked();
        this.unlockedWithPrevious = window.vaultSession.openedWithPrevious();
        await this.load();
        this.startMigration();
      },

      // Never awaited: the vault is on screen first, and nothing here may
      // delay it or surface as an error. A pass that rewrote rows reloads the
      // listing, because a later re-sign builds from the rows this page holds
      // and must sign what is actually stored.
      startMigration: function () {
        const self = this;
        const mine = this.migrationGeneration;
        window.vaultMigration.run(window.vaultSession).then(function (result) {
          // 'busy' is the answer of a second caller; the pass that is running
          // reports for itself. A result from before a lock belongs to keys
          // that are gone, even if the user has unlocked again since.
          if (result.outcome === 'busy' || mine !== self.migrationGeneration) return;
          if (!window.vaultSession.isUnlocked()) return;
          self.migrationWarning = result.warn;
          if (!result.wrote) return;
          // A reveal still decrypting lands in `revealed` after the reload
          // would have cleared it, so it holds the reload just the same.
          const showing = Object.keys(self.revealed).length
            || Object.keys(self.revealing).length;
          if (showing) self.reloadDeferred = true;
          else self.load();
        }, function () { /* a migration never surfaces as an error */ });
      },

      // A reload takes back a revealed secret. A pass that rewrote rows while
      // a secret was revealed, or while a reveal was still decrypting,
      // therefore waits for a gesture that takes the secret back anyway:
      // closing the panel or opening another entry. Any write that re-signs a
      // row runs it first: it must sign the ciphertexts the server now holds,
      // not the ones the migration replaced.
      flushDeferredReload: async function () {
        if (!this.reloadDeferred) return;
        this.reloadDeferred = false;
        await this.load();
      },

      onLocked: function () {
        untilLock.abort();
        untilLock = new AbortController();
        this.migrationWarning = false;
        this.unlockedWithPrevious = false;
        this.migrationGeneration += 1;
        // Before resetPanel, which would otherwise run it: the rows it would
        // fetch belong to keys that are leaving.
        this.reloadDeferred = false;
        // A secret on the clipboard outlives the keys that opened it, so a
        // lock takes it back rather than leaving it for the next person at
        // this machine.
        window.vaultClipboard.cancel();
        this.setData({});
        this.vaults = [];
        this.entryRows = [];
        this.unverifiedEntryRows = [];
        this.openVault = null;
        this.error = '';
        this.entryActions = {};
        // Emptying the map is not enough: a request that left before the lock
        // lands after it, and by then the user may have unlocked again - so
        // isUnlocked() says yes and the pre-lock answer republishes itself.
        // The generation is the only guard that can see the cycle.
        this.actionsGeneration += 1;
        this.resetPanel();
        this.closeMenu();
        this.pendingNewEntry = false;
        // The drafts hold typed-in plaintext, so they go with the keys - and
        // so does the password a generator panel drew, which no draft holds.
        this.clearGenerators();
        // Same reason, one step further out: the export dialog holds a
        // passphrase and, while it runs, a tree of decrypted entries.
        this.clearExport();
        // And the password change holds the current and the new password.
        this.closePasswordDialog();
        // The recovery key dialog holds the password too, then the new key.
        this.closeRecoveryKeyDialog();
        // The notice names a folder, opened from its ciphertext.
        this.clearFileEntry();
        this.draft = null;
        this.folderDraft = null;
        this.tagDraft = null;
        this.onSwitcherLocked();
      },

      // Resolves to true once the listing describes what the server holds,
      // and to false when it could not be read or a lock cut it short.
      load: async function () {
        // Whatever reload was being held, this is it.
        this.reloadDeferred = false;
        this.loading = true;
        this.error = '';
        // Every row is about to be rebuilt, and a menu left open would go on
        // describing an object that has left the listing.
        this.closeMenu();
        try {
          await this.loadVault();
          if (this.openVault) {
            await this.loadContents();
          } else {
            // Nothing to browse, so nothing the sidebar may go on showing: its
            // tags and its trash count belong to a vault that is out of reach
            // or gone, and leaving them there offers a way into neither.
            this.clearContents();
          }
          await this.loadVaultActions();
          // The palette command reaches the page before there is a vault to
          // write into, so it waits here for one.
          if (this.openVault && this.pendingNewEntry) {
            this.pendingNewEntry = false;
            const first = this.entryTypes[0];
            if (first) this.newEntry(first.id);
          }
          return true;
        } catch (err) {
          // A lock caught the rows mid-flight. There is nothing to report:
          // the user is looking at the password form, and a message here
          // would blame the listing for an idle timeout.
          if (err && err.reason === 'locked') return;
          this.error = gettext('This vault could not be loaded. Try again.');
          return false;
        } finally {
          this.loading = false;
        }
      },

      // A write left unanswered may have landed, and only the server can say.
      // The listing is read again and `landed` asked of it. Only a yes settles
      // anything: the request may still be on its way and land after the
      // read, so a no is as open as a listing that could not be read.
      landedAfterReload: async function (landed) {
        return (await this.load()) && landed();
      },

      loadVault: async function () {
        const leaving = this.openVault ? String(this.openVault.uuid) : null;
        const rows = await window.vaultApi.listVaults();
        const vaults = [];
        for (const row of rows) {
          vaults.push(await window.vaultReader.readVault(window.vaultSession, row));
        }
        if (!window.vaultSession.isUnlocked()) return;
        this.vaults = vaults;
        if (this.vaultUuid) {
          const uuid = String(this.vaultUuid);
          this.openVault = vaults.find((vault) => String(vault.uuid) === uuid) || null;
          // Asked for by UUID and not found: that vault is out of reach, which
          // is worth saying. Arriving with no UUID at all is not.
          this.missing = this.openVault === null;
        } else {
          this.openVault = this.resolveLandingVault(vaults);
          this.missing = false;
        }
        // A different vault than the one on screen: its folders and the trail
        // through them belong to the vault being left, and every UUID in them
        // is meaningless here. A plain refresh keeps them, which is the point
        // of comparing rather than resetting on every load.
        const arriving = this.openVault ? String(this.openVault.uuid) : null;
        if (arriving !== leaving) {
          // Emptying the trash names the open vault: a row of the other one
          // left on screen would have the user agree to something else.
          this.clearContents();
          this.resetNavigation();
          this.clearFileEntry();
          // A draft is seeded with the folder, the tags and the key version
          // of the vault it was opened in, and saves into whichever is open.
          this.closeEntryDialog();
          this.closeFolderDialog();
          this.closeTagDialog();
          // A reload, or a back onto another vault, lands where the entry was.
          const landed = placeOf(window.navHistory.state());
          if (landed && String(landed.uuid) === arriving) this.apply(landed);
        }
        if (this.openVault) {
          this.vaultUuid = this.openVault.uuid;
          devicePrefs.write(LAST_VAULT_KEY, arriving);
          this.syncEntry();
        } else if (!this.vaultUuid) {
          this.forgetVault();
        }
      },

      // The first moment the choice can be made: before the unlock every name
      // is a ciphertext and no key exists, so neither the server nor the page
      // could have made it earlier.
      resolveLandingVault: function (vaults) {
        const openable = vaults.filter(function (vault) {
          return !window.vaultReader.isDegraded(vault);
        });
        if (!openable.length) return null;
        const remembered = String(devicePrefs.read(LAST_VAULT_KEY) || '');
        return (
          openable.find((vault) => String(vault.uuid) === remembered) ||
          openable.find((vault) => vault.is_favorite) ||
          openable[0]
        );
      },

      // The account has nothing left to open. Naming a deleted vault in the
      // address bar would hand out a link that opens a banner, and a device
      // pointing at one costs the next visit a fallback it need not make.
      forgetVault: function () {
        devicePrefs.remove(LAST_VAULT_KEY);
        window.navHistory.replace('/vault', this.navEntry());
      },

      // Another vault is a move like a folder is: Back returns to the vault
      // and the place it left. Never a page load, which would take the keys.
      goToVault: function (uuid) {
        if (String(uuid) === String(this.vaultUuid)) return;
        this.vaultUuid = uuid;
        this.navDepth += 1;
        this.navAhead = 0;
        window.navHistory.push(this.vaultPath(), this.navEntry(ROOT));
      },

      vaultPath: function () {
        return this.vaultUuid ? '/vault/' + this.vaultUuid : '/vault';
      },

      // Identifiers only: an entry outlives the lock and the page load.
      navEntry: function (place) {
        const at = place || this.place();
        return {
          vault: {
            uuid: this.vaultUuid ? String(this.vaultUuid) : null,
            view: at.view,
            folder: at.folder,
            tag: at.tag,
            depth: this.navDepth,
          },
        };
      },

      // Names the open vault on the entry on screen: the landing one, or one
      // whose vault was resolved to another. An entry that already names it
      // was written by a move or is being restored, and is left alone.
      syncEntry: function () {
        const path = this.vaultPath();
        const entry = placeOf(window.navHistory.state());
        if (
          entry
          && String(entry.uuid) === String(this.vaultUuid)
          && window.location.pathname === path
        ) return;
        window.navHistory.replace(path, this.navEntry());
      },

      // Told apart from `missing` on purpose: one is an account with nothing in
      // it, the other is a vault that exists for somebody else.
      hasNoVault: function () {
        return !this.loading && !this.openVault && !this.missing && this.vaults.length === 0;
      },

      // The account holds vaults and not one of them opened: every signature
      // was refused or no key here unwraps them. Nothing was routed to, so
      // `missing` says nothing, and the listing is empty for a reason the
      // empty state would get wrong - hence a state of its own.
      hasNoOpenableVault: function () {
        return !this.loading && !this.openVault && !this.missing && this.vaults.length > 0;
      },

      // Why none opened, for the sentence that says so. A vault written by a
      // newer build is not a failed verification: telling the two apart is
      // what points the user at a reload rather than at a forgery.
      // 'newer' when every vault needs a newer build, 'mixed' when some do,
      // 'refused' when none do, null when something opened.
      noOpenableVaultReason: function () {
        if (!this.hasNoOpenableVault()) return null;
        const newer = this.vaults.filter(function (vault) { return vault.unsupported; }).length;
        if (newer === 0) return 'refused';
        return newer === this.vaults.length ? 'newer' : 'mixed';
      },

      // Every row the server holds for this vault, the ones the reader
      // rejected included. What a call acts on server-side (an action list, a
      // trash purge) is counted on these; anything that re-signs or opens a
      // row uses entryRows, which holds only the verified ones.
      storedRows: function () {
        return this.entryRows.concat(this.unverifiedEntryRows);
      },

      rowFor: function (uuid) {
        return this.entryRows.find(function (row) { return row.uuid === uuid; }) || null;
      },

      // Takes the rows of a vault off the page, with what was asked about
      // them: an answer still on its way no longer has a row to describe.
      clearContents: function () {
        this.setData({});
        this.entryRows = [];
        this.unverifiedEntryRows = [];
        this.entryActions = {};
        this.actionsGeneration += 1;
        this.resetPanel();
      },

      loadContents: async function () {
        const vault = this.openVault;
        const session = window.vaultSession;
        const { rows, listedUuids, folders, tags, entries } = await window.vaultReader.readContents(session, vault);
        // Neither await is atomic with the lock: an idle timeout can fire in
        // between, and by then onLocked has already emptied the store.
        // Assigning anyway would put opened names back into a locked page.
        if (!session.isUnlocked()) return;
        // Nor with a second load: two backs in a row each open a vault, and
        // the slower listing must not land under the other vault's name.
        if (this.openVault !== vault) return;
        // Kept beside the opened rows: opening one field later needs the
        // ciphertexts, and an opened row deliberately carries none. Only rows
        // the reader verified: the others are kept apart so a removal can
        // refuse to touch them rather than re-sign them.
        const verified = new Set(entries.verifiedRows.map(function (row) { return row.uuid; }));
        this.entryRows = entries.verifiedRows;
        this.unverifiedEntryRows = rows.filter(function (row) { return !verified.has(row.uuid); });
        this.setData({
          listedUuids: listedUuids,
          folders: folders.rows,
          tags: tags.rows,
          entries: entries.rows,
          // Only entries are counted: a folder or a tag that fails to verify
          // is a broken listing, not a row hidden from the user, and the
          // banner speaks about entries.
          tamperedCount: entries.tamperedCount,
          unsupportedCount: entries.unsupportedCount,
        });
        // Every row is rebuilt from the fresh listing, so whatever the panel
        // had decrypted belongs to a row this pass no longer vouches for - a
        // mutating action elsewhere (favourite, trash, a folder or tag save)
        // reloads through here just like a manual refresh does.
        //
        // The panel itself survives when its row does: a reload runs for a
        // whole round trip, and a row clicked inside that window must not have
        // its panel closed under the user when the listing lands.
        const open = this.panelEntry;
        this.resetPanel();
        if (open) {
          const fresh = this.entries.find(function (entry) {
            return entry.uuid === open.uuid;
          });
          // Gone from the listing - trashed away, deleted elsewhere - is the
          // one case where the panel has nothing left to describe.
          if (fresh) this.panelEntry = fresh;
        }
        await this.loadEntryActions();
        // The reset above dropped the notes with the rest, and the surviving
        // row is the same entry: a reload must not leave its panel empty.
        if (this.panelEntry && !this.panelNotes) await this.loadPanelNotes(this.panelEntry);
      },

      loadEntryActions: async function () {
        this.actionsGeneration += 1;
        const generation = this.actionsGeneration;
        // The stored rows, not the opened ones. A row whose signature did not
        // verify never reaches `entries`, and asking only about those would
        // leave the trash button reasoning about a subset of what it destroys
        // - a trash holding nothing else would look empty of anything the
        // server allows, and there is no per-row menu to fall back on.
        const uuids = this.storedRows().map(function (row) { return row.uuid; });
        if (!uuids.length) {
          this.entryActions = {};
          return;
        }
        const slices = [];
        for (let i = 0; i < uuids.length; i += window.VAULT_ACTIONS_BATCH_SIZE) {
          slices.push(uuids.slice(i, i + window.VAULT_ACTIONS_BATCH_SIZE));
        }
        // allSettled, not all: a slice lost to the network must not cost the
        // slices that answered their menus. Each answer is published as it
        // lands, so the first entries are usable while the rest is in flight.
        await Promise.allSettled(slices.map(async (slice) => {
          const part = await window.vaultApi.fetchEntryActions(slice);
          // An empty answer would republish an identical map, and Alpine
          // re-renders the listing on the assignment rather than on a change.
          if (!part) return;
          // Both guards belong inside the slice: with several requests in
          // flight there are several places a stale answer comes back through.
          if (generation !== this.actionsGeneration) return;
          if (!window.vaultSession.isUnlocked()) return;
          // The live map, read after the await - never an accumulator holding
          // this pass alone. A reload runs on every mutating action and asks
          // again for rows that already have answers; publishing only what
          // has come back so far would strip every row past the first slice
          // until its own slice lands, and a panel open on one of them would
          // lose its buttons mid-refresh. It also keeps the single row an
          // opened menu filled in for itself.
          //
          // Merging is only safe because the endpoint answers every UUID it
          // was sent, empty list included: a row whose access was revoked
          // comes back as [] and overwrites what it had. Were a key allowed
          // to be missing, a stale list would survive here forever.
          this.entryActions = Object.assign({}, this.entryActions, part);
        }));
        if (generation !== this.actionsGeneration) return;
        if (!window.vaultSession.isUnlocked()) return;
        // The rows reach the screen a round trip before this answer does, and
        // startTotp is gated on it: a row opened in between was refused by a
        // map that had no entry for it yet, and no other pass would ask again.
        if (this.panelEntry && !this.totp) await this.startTotp(this.panelEntry);
      },

      refresh: function () {
        return this.load();
      },

      // ---- the shell -------------------------------------------------------

      isMember: function (vault) {
        return Boolean(
          vault && vault.owner_account_uuid !== window.vaultSession.accountUuid()
        );
      },

      // ---- actions ---------------------------------------------------------

      // Both favourite verbs come back from the registry: it answers what the
      // caller may do, not what the row is. Choosing between two exclusives
      // from a flag the client already holds is not a rule copied from the
      // server.
      actionsFor: function (entry) {
        const actions = (entry && this.entryActions[entry.uuid]) || [];
        const favorite = entry && entry.favorite;
        return actions.filter(function (action) {
          if (!window.VAULT_HANDLED_ENTRY_ACTIONS.includes(action.id)) return false;
          if (action.id === 'favorite') return !favorite;
          if (action.id === 'unfavorite') return !!favorite;
          return true;
        });
      },

      hasAction: function (entry, actionId) {
        return this.actionsFor(entry).some(function (action) {
          return action.id === actionId;
        });
      },

      // What the whole selection can be told to do: the actions the registry
      // marks as working on a batch, kept only where every selected row was
      // offered them. The unfiltered lists are intersected on purpose - the
      // favourite verbs are then decided over the selection as a whole, which
      // intersecting the filtered lists could not do (one row offers only
      // `favorite`, another only `unfavorite`, and the answer would be
      // neither).
      bulkActions: function () {
        const rows = this.selectedEntries();
        if (!rows.length) return [];
        const lists = rows.map((entry) =>
          (this.entryActions[entry.uuid] || []).filter((action) =>
            window.VAULT_HANDLED_ENTRY_ACTIONS.includes(action.id),
          ),
        );
        const shared = lists[0].filter(
          (action) =>
            action.bulk &&
            lists.every((list) => list.some((other) => other.id === action.id)),
        );
        const allFavorite = rows.every((entry) => entry.favorite);
        const noneFavorite = rows.every((entry) => !entry.favorite);
        return shared.filter(function (action) {
          if (action.id === 'favorite') return !allFavorite;
          if (action.id === 'unfavorite') return !noneFavorite;
          return true;
        });
      },

      // ---- the menu --------------------------------------------------------

      // Opened on the row it names, and refilled from the endpoint as it
      // opens: what the listing fetched may be minutes old, and a menu is the
      // moment a stale answer turns into a request the server refuses.
      openMenu: async function (event, entry) {
        if (event && event.preventDefault) event.preventDefault();
        this.menuGeneration += 1;
        const generation = this.menuGeneration;
        this.menu = {
          open: true,
          entry: entry,
          x: (event && event.clientX) || 0,
          y: (event && event.clientY) || 0,
        };
        let answer;
        try {
          answer = await window.vaultApi.fetchEntryActions([entry.uuid]);
        } catch (err) {
          // The cached list is what the menu already shows; leaving it beats
          // blanking a menu the user just opened.
          return;
        }
        if (generation !== this.menuGeneration) return;
        if (!window.vaultSession.isUnlocked()) return;
        this.entryActions = Object.assign({}, this.entryActions, answer);
      },

      menuActions: function () {
        return this.actionsFor(this.menu.entry);
      },

      openFolderMenu: function (event, folder) {
        if (event && event.preventDefault) event.preventDefault();
        this.closeMenu();
        this.folderMenu = {
          open: true,
          folder: folder,
          x: (event && event.clientX) || 0,
          y: (event && event.clientY) || 0,
        };
      },

      closeFolderMenu: function () {
        this.folderMenu = { open: false, folder: null, x: 0, y: 0 };
      },

      openBackgroundMenu: function (event) {
        if (event && event.preventDefault) event.preventDefault();
        this.closeMenu();
        this.backgroundMenu = {
          open: true,
          x: (event && event.clientX) || 0,
          y: (event && event.clientY) || 0,
        };
      },

      closeBackgroundMenu: function () {
        this.backgroundMenu = { open: false, x: 0, y: 0 };
      },

      closeMenu: function () {
        this.folderMenu = { open: false, folder: null, x: 0, y: 0 };
        this.backgroundMenu = { open: false, x: 0, y: 0 };
        // The generation moves too: a request in flight for the menu just
        // closed must not reopen anything when it lands.
        this.menuGeneration += 1;
        this.menu = { open: false, entry: null, x: 0, y: 0 };
      },

      // ---- the panel -------------------------------------------------------

      panelHasAction: function (actionId) {
        return this.hasAction(this.panelEntry, actionId);
      },

      // Which fields the row carries, learnt from the listing without opening
      // one: it is what tells a login with an authenticator key from one
      // without, and it is the whole reason the reader collects field ids.
      panelCarries: function (fieldId) {
        const entry = this.panelEntry;
        return Boolean(entry && (entry.fieldIds || []).includes(fieldId));
      },

      isRevealed: function (fieldId) {
        if (!this.panelEntry) return false;
        // `in`, not `hasOwnProperty.call`: the latter reads through the
        // reactive proxy's getOwnPropertyDescriptor trap, which Alpine does
        // not instrument, so a slot appearing in `revealed` would update
        // this method's return value without ever re-running the template
        // that calls it.
        return (this.panelEntry.uuid + '|' + fieldId) in this.revealed;
      },

      revealedValue: function (fieldId) {
        if (!this.panelEntry) return '';
        return this.revealed[this.panelEntry.uuid + '|' + fieldId] || '';
      },

      // The stored totp field is a whole otpauth:// uri, and the row showing
      // it is labelled with what a user retypes into a phone: the key. The
      // uri's parameters are what the derivation reads, not what a human
      // copies off a screen, so the reveal shows the secret alone.
      shownValue: function (fieldId, value) {
        if (fieldId !== 'totp') return value;
        return window.vaultCrypto.base32Encode(
          window.vaultCrypto.parseOtpauth(value).secret
        );
      },

      // The one other moment a secret is decrypted, alongside copyField: this
      // one keeps the plaintext in component state instead of handing it off,
      // because the point is to show it rather than move it. The panel may
      // have moved to another entry, or the vault may have locked, while the
      // decryption was in flight - the entry captured before the await is
      // checked against panelEntry again after it, so a slow answer can never
      // land under a different row's name.
      toggleReveal: async function (fieldId) {
        const entry = this.panelEntry;
        if (!entry) return;
        // The same gate the button is drawn behind, read again here: the map
        // the template consulted is a round trip old, and a row trashed in
        // that window must not open its password because the menu had not
        // caught up when the click landed.
        if (!this.hasAction(entry, 'copy_' + fieldId)) return;
        const slot = entry.uuid + '|' + fieldId;
        if (Object.prototype.hasOwnProperty.call(this.revealed, slot)) {
          delete this.revealed[slot];
          return;
        }
        // A second click while the first decryption is still in flight is the
        // gesture taken back, not a second reveal. `revealed` cannot see one
        // in flight, so without this the value lands after the click meant to
        // hide it, under a button already reading "hide".
        if (Object.prototype.hasOwnProperty.call(this.revealing, slot)) {
          delete this.revealing[slot];
          return;
        }
        this.revealing[slot] = true;
        const row = this.rowFor(entry.uuid);
        if (!row || !this.openVault) {
          delete this.revealing[slot];
          return;
        }
        try {
          const value = await window.vaultReader.openField(
            window.vaultSession, this.openVault, row, fieldId
          );
          if (this.panelEntry !== entry) return;
          // Taken back while this was in flight: the slot is gone, and so is
          // the only reason to show what just arrived.
          if (!Object.prototype.hasOwnProperty.call(this.revealing, slot)) return;
          delete this.revealing[slot];
          this.revealed[slot] = this.shownValue(fieldId, value);
        } catch (err) {
          delete this.revealing[slot];
          if (err && err.reason === 'locked') return;
          if (this.panelEntry !== entry) return;
          this.error = gettext('That value could not be revealed.');
        }
      },

      // The notes are shown whenever the panel is, so unlike a secret field
      // they are opened with it. A slow answer must not land under another
      // row's name, nor in a panel closed and reopened on the same entry while
      // it was pending: panelEntry alone cannot tell the second case, since
      // reopening restores the same object, so each load takes a number that
      // resetPanel and the next load move past.
      loadPanelNotes: async function (entry) {
        const load = ++this.panelNotesLoad;
        this.panelNotes = '';
        if (!entry) return;
        const row = this.rowFor(entry.uuid);
        if (!row || !row.encrypted_notes || !this.openVault) return;
        const current = () => this.panelNotesLoad === load && this.panelEntry === entry;
        try {
          const notes = await window.vaultReader.openField(
            window.vaultSession, this.openVault, row, 'notes'
          );
          if (!current()) return;
          this.panelNotes = notes;
        } catch (err) {
          if (err && err.reason === 'locked') return;
          if (!current()) return;
          this.error = gettext("This entry's notes could not be opened.");
        }
      },

      // Opens the key once, derives the HMAC handle from it and lets the
      // base32 bytes go: what stays in state afterward is the non-extractable
      // key plus the six-digit derivative, never the shared secret itself.
      startTotp: async function (entry) {
        this.totp = null;
        if (!entry || !(entry.fieldIds || []).includes('totp')) return;
        // The same gate the copy button reads: a trashed row's key is not
        // decrypted just because the panel opened, only because copy_totp is
        // still on offer for it.
        if (!this.hasAction(entry, 'copy_totp')) return;
        const row = this.rowFor(entry.uuid);
        if (!row || !this.openVault) return;
        let key;
        let parsed;
        try {
          const uri = await window.vaultReader.openField(
            window.vaultSession, this.openVault, row, 'totp'
          );
          parsed = window.vaultCrypto.parseOtpauth(uri);
          key = await window.vaultCrypto.importTotpKey(parsed);
        } catch (err) {
          if (err && err.reason === 'locked') return;
          // The panel may have moved to another entry, or closed, while this
          // was in flight - a slow failure must not land under a row that is
          // no longer the one on screen.
          if (this.panelEntry !== entry) return;
          // Localised like a failed signature: this line says it cannot be
          // read, and the rest of the entry is shown as usual.
          this.totp = { entryUuid: entry.uuid, unreadable: true };
          return;
        }
        // Same check on the success path: an identity comparison, not a uuid
        // one, so a panel closed mid-flight (panelEntry null) is caught too.
        if (this.panelEntry !== entry) return;
        this.totp = {
          entryUuid: entry.uuid,
          key: key,
          digits: parsed.digits,
          period: parsed.period,
          code: '',
          secondsLeft: 0,
          unreadable: false,
        };
        await this.refreshTotp();
      },

      // Driven by the session's own tick, which already beats once a second
      // for the lock countdown. A second interval could outlive the component;
      // this one dies with the session. It does not push the lock back either:
      // only real DOM events call noteActivity.
      refreshTotp: async function () {
        const totp = this.totp;
        if (!totp || totp.unreadable || !totp.key) return;
        const now = Date.now() / 1000;
        const code = await window.vaultCrypto.totpCode(totp.key, totp, now);
        if (this.totp !== totp) return;
        totp.code = code;
        totp.secondsLeft = window.vaultCrypto.totpSecondsRemaining(totp, now);
      },

      // Reached from the row menu as well as from the panel, so it opens and
      // derives on its own rather than reading panel state. It copies the
      // derived code: copyField would copy the stored value, which is the key.
      copyTotp: async function (entry) {
        const row = this.rowFor(entry.uuid);
        if (!row || !this.openVault) return;
        try {
          const uri = await window.vaultReader.openField(
            window.vaultSession, this.openVault, row, 'totp'
          );
          const parsed = window.vaultCrypto.parseOtpauth(uri);
          const key = await window.vaultCrypto.importTotpKey(parsed);
          const code = await window.vaultCrypto.totpCode(key, parsed, Date.now() / 1000);
          await window.vaultClipboard.copy(gettext('Authenticator code'), code, { transient: true });
        } catch (err) {
          if (err && err.reason === 'locked') return;
          this.error = gettext('That authenticator code could not be copied.');
        }
      },

      // ---- gestures --------------------------------------------------------

      // The gesture of the file browser: the checkbox selects, the row body
      // opens. A row that both selected and opened would make every attempt
      // to pick two rows navigate away from the first.
      openFolderFromRow: function (folder) {
        this.openFolder(folder.uuid);
      },

      openEntryFromRow: function (entry) {
        this.panelEntry = entry;
        this.revealed = {};
        this.revealing = {};
        this.flushDeferredReload();
        return Promise.all([this.startTotp(entry), this.loadPanelNotes(entry)]);
      },

      // The one place that takes the panel and everything it decrypted down
      // together - a partial reset would leave a revealed value or a totp key
      // handle attached to a row the screen no longer shows one for.
      resetPanel: function () {
        this.panelEntry = null;
        this.revealed = {};
        this.revealing = {};
        this.totp = null;
        this.panelNotes = '';
        this.panelNotesLoad += 1;
        this.flushDeferredReload();
      },

      closePanel: function () {
        this.resetPanel();
      },

      // Every navigation the store knows about lands here - forward, back,
      // up, a view, a tag - so this is the one place that has to take the
      // panel with it. The row it describes has left the screen.
      apply: function (place) {
        store.apply.call(this, place);
        this.resetPanel();
        this.closeMenu();
        this.fileNotice = '';
      },

      // A move to the place on screen records nothing: Back would stay put.
      navigate: function (place) {
        const here = this.place();
        const moved = place.view !== here.view
          || place.folder !== here.folder
          || place.tag !== here.tag;
        this.apply(place);
        if (!moved) return;
        this.navDepth += 1;
        this.navAhead = 0;
        window.navHistory.push(this.vaultPath(), this.navEntry());
      },

      canGoBack: function () {
        return this.navDepth > 0;
      },

      canGoForward: function () {
        return this.navAhead > 0;
      },

      goBack: function () {
        if (this.canGoBack()) window.navHistory.back();
      },

      goForward: function () {
        if (this.canGoForward()) window.navHistory.forward();
      },

      // Every entry of this page is a vault place, restored from the entry
      // alone: there is no server content to fetch again, and the reload
      // navHistory falls back to would lock the vault.
      onNavRestore: function (event) {
        if (event.detail.stale) event.preventDefault();
        const place = placeOf(event.detail.state);
        const depth = place ? place.depth || 0 : 0;
        this.navAhead = Math.max(0, this.navAhead + this.navDepth - depth);
        this.navDepth = depth;
        if (place && place.uuid && String(place.uuid) !== String(this.vaultUuid)) {
          // loadVault lands on the entry's place once that vault is open, or
          // after the unlock when the keys are not there yet.
          this.vaultUuid = place.uuid;
          if (window.vaultSession.isUnlocked()) this.load();
          return;
        }
        this.apply(place || ROOT);
      },

      // Every menu item and every panel button comes through here. The action
      // was offered by the endpoint, but the menu it came from may be old, so
      // the offer is checked again before anything runs - a stale menu must
      // not produce a request the server is about to refuse.
      runAction: async function (action, entry) {
        this.closeMenu();
        if (!entry || !this.hasAction(entry, action.id)) return;
        if (action.id === 'edit') return this.editEntry(entry);
        if (action.id === 'copy_totp') return this.copyTotp(entry);
        const copies = {
          copy_username: [gettext('Username'), 'username', false],
          copy_password: [gettext('Password'), 'password', true],
        }[action.id];
        if (copies) return this.copyField(entry, copies[0], copies[1], copies[2]);
        if (action.id === 'open_uri') return this.openUri(entry);
        if (action.id === 'move') return this.openMoveDialog([entry]);
        if (action.id === 'set_tags') return this.openTagsDialog([entry]);
        if (CONFIRMS[action.id]) {
          const confirmed = await this.confirm(CONFIRMS[action.id](1), DESTRUCTIVE);
          if (!confirmed) return;
        }
        await this.applyTo(action.id, [entry]);
      },

      // The selection bar. The offer was already narrowed to what every
      // selected row supports, and the question is asked once for the batch -
      // one confirmation per row would train the user to click through them.
      runBulkAction: async function (action) {
        const rows = this.selectedEntries();
        if (!rows.length) return;
        const offered = this.bulkActions().some(function (candidate) {
          return candidate.id === action.id;
        });
        if (!offered) return;
        if (action.id === 'move') return this.openMoveDialog(rows);
        if (action.id === 'set_tags') return this.openTagsDialog(rows);
        if (CONFIRMS[action.id]) {
          const confirmed = await this.confirm(
            CONFIRMS[action.id](rows.length), DESTRUCTIVE
          );
          if (!confirmed) return;
        }
        await this.applyTo(action.id, rows);
      },

      // Whether the whole trash may be destroyed: every row in it was
      // offered delete_forever by the server. The registry decides, never a
      // role worked out here - the client's job is to hide what it would be
      // refused, not to reason about why.
      //
      // The whole trash, not visibleEntries(): that one is narrowed by the
      // search box and the type filter, and a button that destroys forty
      // rows after asking about three is the worst kind of correct.
      //
      // Counted on the stored rows for the same reason trashedRowCount is: a
      // row that failed to verify is still a row the call destroys, and a
      // trash holding only those would otherwise disable the one control that
      // can clear it - they are exactly the rows a user wants gone, and no
      // menu of their own ever renders.
      canEmptyTrash: function () {
        if (this.view !== 'trash' || !this.openVault) return false;
        const rows = this.storedRows().filter(function (row) { return !!row.deleted_at; });
        if (!rows.length) return false;
        const self = this;
        return rows.every(function (row) {
          return self.hasAction(row, 'delete_forever');
        });
      },

      // One request for a trash of any size. The selection bar's batch is
      // capped because it names its rows; this one names the vault, so the
      // client never slices - and a slice failing alone would be exactly the
      // half-emptied trash the endpoint exists to prevent.
      // Counted on the stored rows, not on the opened ones: a row whose
      // signature did not verify never reaches `entries` - it only raises the
      // tampered banner - and the server destroys it with the rest. Asking
      // about three entries and destroying five would hide exactly the rows a
      // user has most reason to keep.
      trashedRowCount: function () {
        return this.storedRows().filter(function (row) {
          return !!row.deleted_at;
        }).length;
      },

      emptyTrash: async function () {
        if (!this.canEmptyTrash()) return;
        // Read before the question: a switch still loading can open another
        // vault while it is on screen.
        const vaultUuid = this.openVault.uuid;
        const count = this.trashedRowCount();
        const unreadable = count - this.trashCount();
        const question = interpolate(
          ngettext(
            'Permanently delete the entry in the trash?',
            'Permanently delete the %(count)s entries in the trash?',
            count,
          ),
          { count },
          true,
        );
        // The singular is reachable: a trash may hold one row and that row
        // may be one this device cannot read.
        let note = '';
        if (unreadable > 0) {
          note = ' ' + (count === 1
            ? gettext('It cannot be read on this device.')
            : interpolate(
              ngettext(
                '%(count)s of them cannot be read on this device.',
                '%(count)s of them cannot be read on this device.',
                unreadable,
              ),
              { count: unreadable },
              true,
            ));
        }
        const confirmed = await this.confirm(question + note, DESTRUCTIVE);
        if (!confirmed) return;
        this.busy = true;
        let failure = null;
        try {
          await window.vaultApi.emptyTrash(vaultUuid);
        } catch (err) {
          if (err && err.reason === 'locked') return;
          failure = err;
        } finally {
          this.busy = false;
        }
        await this.load();
        if (failure && failure.unanswered) {
          this.error = gettext('The vault did not answer, so whether the trash was emptied is not known yet. Reload the page in a moment to check.');
        } else if (failure) {
          this.error = gettext('The trash could not be emptied. The list above is up to date.');
        }
      },

      // One trash action over a selection of any size, a slice at a time. A
      // slice lands whole or not at all; a refusal past the first leaves the
      // earlier ones applied, and the rejection names them as `applied`.
      batchInSlices: async function (action, uuids) {
        const cap = window.VAULT_PURGE_BATCH_SIZE;
        const applied = [];
        for (let i = 0; i < uuids.length; i += cap) {
          const slice = uuids.slice(i, i + cap);
          try {
            await window.vaultApi.batchEntries(action, slice);
          } catch (err) {
            if (err && typeof err === 'object') err.applied = applied;
            throw err;
          }
          applied.push(...slice);
        }
      },

      // One row or many, the same path. It stops at the first refusal rather
      // than pressing on: a batch that half-happened and said nothing is
      // worse than one that stopped and said where.
      //
      // The trash sits outside the signature, so trashing, restoring and
      // destroying go through the batch endpoint whatever the count: one way
      // to do each rather than two that could answer differently. A
      // favourite is a re-signature, written row by row.
      applyTo: async function (actionId, rows) {
        const self = this;
        const call = {
          // Not a flag the server flips: is_favorite is inside the signed
          // payload, so changing it is a re-signature of the whole record.
          favorite: function (uuid) { return self.setFavorite(uuid, true); },
          unfavorite: function (uuid) { return self.setFavorite(uuid, false); },
        }[actionId];
        // The sets the server changes whole or not at all.
        const batched = {
          trash: 'trash',
          restore: 'restore',
          delete_forever: 'delete',
        }[actionId];
        if (!call && !batched) return;
        this.busy = true;
        let failure = null;
        try {
          if (batched) {
            await this.batchInSlices(
              batched, rows.map(function (row) { return row.uuid; })
            );
          } else {
            for (const row of rows) {
              await call(row.uuid);
            }
          }
        } catch (err) {
          if (err && err.reason === 'locked') return;
          failure = err;
        } finally {
          this.busy = false;
        }
        // The reload comes first and the message after it: reloading is what
        // makes the listing describe what actually happened, and it clears
        // the error line on its way in.
        await this.load();
        if (failure && failure.name === 'VaultResignBlocked') {
          this.error =
            gettext('An entry could not be verified. It was left untouched, and so were the ones after it.');
        } else if (failure && failure.unanswered) {
          this.error = gettext('The vault did not answer, so which entries changed is not known yet. Reload the page in a moment to check.');
        } else if (failure) {
          this.error =
            gettext('Some entries could not be changed. The list above is up to date.');
        }
      },

      // The row as the server stores it, not as the listing decrypted it: the
      // signature covers the ciphertexts, so they are what has to be signed
      // again.
      setFavorite: async function (uuid, value) {
        await this.flushDeferredReload();
        const row = this.rowFor(uuid);
        if (!row || !this.openVault) return;
        const body = await window.buildEntryResignRequest(
          window.vaultSession,
          this.openVault,
          row,
          { is_favorite: value },
        );
        await window.vaultApi.patchEntry(uuid, body);
      },

      // The bare global, not window.AppDialog: dialogs.js declares it with a
      // top-level `const`, which lives in the global lexical scope and never
      // becomes a property of window. Every other module calls it bare; so
      // does this. Missing altogether, nothing can be asked and the answer is
      // no: what comes through here destroys something.
      //
      // AppDialog.confirm takes an options object rather than a string, and
      // handing it one leaves every field on its default - the user is then
      // asked "Are you sure?" about an entry they are about to destroy.
      //
      // A yes is only worth something in the session it was asked in. The
      // signal is read again after the answer because a lock can land between
      // the click and this line.
      confirm: async function (message, options) {
        if (typeof AppDialog === 'undefined') {
          this.error = gettext('The confirmation could not be shown, so nothing was done. Reload the page and try again.');
          return false;
        }
        const signal = untilLock.signal;
        const confirmed = await AppDialog.confirm(
          Object.assign({ message: message, signal: signal }, options || {})
        );
        return confirmed && !signal.aborted;
      },

      // The one moment a secret is decrypted. It is opened, handed to the
      // platform and dropped: nothing on this side keeps a reference, which
      // is why the value never becomes component state on the way through.
      copyField: async function (entry, label, fieldId, transient) {
        const row = this.rowFor(entry.uuid);
        if (!row || !this.openVault) return;
        try {
          const value = await window.vaultReader.openField(
            window.vaultSession, this.openVault, row, fieldId
          );
          if (!value) return;
          await window.vaultClipboard.copy(label, value, { transient: transient });
        } catch (err) {
          if (err && err.reason === 'locked') return;
          this.error = gettext('That value could not be copied.');
        }
      },

      // Opened rather than rendered as a link: the address is a field of the
      // entry, and a link sitting in the page would leak it to a referrer
      // header and to anything reading the DOM.
      openUri: async function (entry) {
        const row = this.rowFor(entry.uuid);
        if (!row || !this.openVault) return;
        let uri;
        try {
          uri = await window.vaultReader.openField(
            window.vaultSession, this.openVault, row, 'uri'
          );
        } catch (err) {
          if (err && err.reason === 'locked') return;
          this.error = gettext('That website could not be opened.');
          return;
        }
        // A stored value decides the destination, so the scheme is checked
        // here: javascript: and data: are the two that turn a saved address
        // into code running on this page.
        let address = null;
        try {
          address = new URL(uri);
        } catch (err) { /* no address: refused below */ }
        if (!address || !['http:', 'https:'].includes(address.protocol)) {
          this.error = gettext('That entry does not hold a web address.');
          return;
        }
        window.open(address.href, '_blank', 'noopener,noreferrer');
      },

      cancelCopy: function () {
        return window.vaultClipboard.cancel();
      },

      // ---- writing ---------------------------------------------------------

      // What the form shows: the type's own schema, minus the authenticator
      // key. A TOTP secret is a shared key rather than a value to type into a
      // box, and offering a text input for one is offering to overwrite it
      // with whatever was typed.
      formFields: function () {
        const type = this.draft && this.typeFor(this.draft.type);
        return (type ? type.fields : []).filter(function (field) {
          return field.kind !== 'totp';
        });
      },

      // The authenticator key is not a value to type over. The dialog shows
      // whether one is set and offers two deliberate gestures; the ciphertext
      // travels untouched until one of them is used.
      totpFieldState: function () {
        if (!this.draft) return 'none';
        // The same schema formFields() reads. Without it a type that declares
        // no authenticator key is still offered one, and saveEntry seals a
        // field the type does not have.
        const type = this.typeFor(this.draft.type);
        const declared = (type ? type.fields : []).some(function (field) {
          return field.kind === 'totp';
        });
        if (!declared) return 'unsupported';
        if (this.draft.totpInput !== null && this.draft.totpInput !== undefined) {
          return 'editing';
        }
        return this.draft.hasTotp && !this.draft.totpRemoved ? 'set' : 'none';
      },

      // No reset of totpRemoved: `editing` already wins over it while there is
      // an input, and clearing it here made Cancel fall back to `set` on an
      // entry whose key had just been removed - bringing the key back.
      startTotpEntry: function () {
        this.draft.totpInput = '';
      },

      cancelTotpEntry: function () {
        this.draft.totpInput = null;
      },

      removeTotp: function () {
        this.draft.totpInput = null;
        this.draft.totpRemoved = true;
      },

      newEntry: function (typeId) {
        this.closeMenu();
        // A dialog shows the page's error line: one left by an earlier action
        // is not about what it is opening.
        this.error = '';
        this.draft = {
          uuid: window.vaultCrypto.uuidV7(),
          // Created where the user is looking: a filtered listing is a claim
          // about where the row belongs, so it seeds the folder and the tag.
          folder: this.view === 'all' && !this.tagFilter ? this.folderUuid : null,
          tags: this.tagFilter ? [this.tagFilter] : [],
          type: typeId,
          favorite: false,
          name: '',
          notes: '',
          notesOpened: true,
          values: {},
          carriedFields: {},
          keyVersion: (this.openVault && this.openVault.key_version) || 1,
          hasTotp: false,
          totpInput: null,
          totpRemoved: false,
          entryVersion: 1,
          isNew: true,
        };
      },

      // The row on screen holds a name and a login, never a secret, so the
      // form opens what it is about to let the user edit - and only that.
      editEntry: async function (entry) {
        this.closeMenu();
        this.error = '';
        const row = this.rowFor(entry.uuid);
        if (!row || !this.openVault) return;
        const values = {};
        let notes = '';
        let notesOpened = true;
        const type = this.typeFor(entry.type);
        try {
          for (const field of type ? type.fields : []) {
            if (field.kind === 'totp') continue;
            if (!(entry.fieldIds || []).includes(field.field_id)) continue;
            values[field.field_id] = await window.vaultReader.openField(
              window.vaultSession, this.openVault, row, field.field_id
            );
          }
        } catch (err) {
          if (err && err.reason === 'locked') return;
          this.error = gettext('That entry could not be opened for editing.');
          return;
        }
        // Notes that will not open do not cost the rest of the entry its
        // form: the draft carries their ciphertext untouched and the textarea
        // stays read-only, so a save can neither drop nor overwrite them.
        try {
          notes = await window.vaultReader.openField(
            window.vaultSession, this.openVault, row, 'notes'
          );
        } catch (err) {
          if (err && err.reason === 'locked') return;
          notesOpened = false;
        }
        if (!window.vaultSession.isUnlocked()) return;
        this.draft = Object.assign({
          uuid: entry.uuid,
          type: entry.type,
          folder: entry.folder,
          tags: [...entry.tags],
          favorite: entry.favorite,
          name: entry.name,
          notes: notes,
          notesOpened: notesOpened,
          values: values,
          hasTotp: (entry.fieldIds || []).includes('totp'),
          totpInput: null,
          totpRemoved: false,
          isNew: false,
          openedAt: row.updated_at,
        }, this.storedEntryParts(row, entry.type));
      },

      // What an edit takes from the stored row rather than from the form. The
      // save reads it again from the row the server now holds: a migration
      // pass can rewrite these ciphertexts while the dialog is open, and a
      // draft that kept the ones it opened with would put them back.
      storedEntryParts: function (row, typeId) {
        const type = this.typeFor(typeId);
        const editable = new Set(
          (type ? type.fields : [])
            .filter(function (field) { return field.kind !== 'totp'; })
            .map(function (field) { return field.field_id; }),
        );
        // Everything the dialog does not edit - the authenticator key, and any
        // field a future type declares - travels as its ciphertext. Rebuilding
        // the record from the form alone would delete it.
        const carriedFields = {};
        Object.keys(row.fields || {}).forEach(function (fieldId) {
          if (!editable.has(fieldId)) carriedFields[fieldId] = row.fields[fieldId];
        });
        return {
          // The row's own ciphertext, carried rather than opened: the write is
          // a full signed replacement, so a draft that dropped it would sign
          // an entry whose notes are gone.
          encryptedNotes: row.encrypted_notes || '',
          carriedFields: carriedFields,
          keyVersion: row.key_version || 1,
          entryVersion: row.entry_version || 1,
          // The signature the save replaces, so the write can refuse to
          // re-sign a row under an algorithm marked broken.
          storedSig: row.metadata_sig,
        };
      },

      closeEntryDialog: function () {
        // With the draft, or the next dialog opens with a panel already
        // mounted and draws a password for an entry nobody asked one for.
        this.generatorField = null;
        this.generatorFollows = null;
        this.draft = null;
      },

      toggleDraftTag: function (uuid) {
        const tags = this.draft.tags;
        this.draft.tags = tags.includes(uuid)
          ? tags.filter(function (value) { return value !== uuid; })
          : [...tags, uuid];
      },

      saveEntry: async function () {
        const draft = this.draft;
        if (!draft || !this.openVault) return;
        const name = (draft.name || '').trim();
        // The name is the only thing a listing shows: a row without one is a
        // row the user cannot tell from another.
        if (!name) return;
        await this.flushDeferredReload();
        let stored = {};
        if (!draft.isNew) {
          const row = this.rowFor(draft.uuid);
          // The save signs the row as it is listed now, which a reload may
          // have refreshed behind the dialog. A signature a migration pass
          // left is expected there; an edit from elsewhere is not, and the
          // form would write over it. The pass never moves updated_at, an
          // edit always does.
          if (!row || row.updated_at !== draft.openedAt) {
            this.error = gettext('This entry changed since it was opened. Close it and open it again.');
            return;
          }
          stored = this.storedEntryParts(row, draft.type);
        }
        // Three outcomes, and only one of them seals: a typed key becomes the
        // uri that will be stored, a removed one is dropped from both maps so
        // the write deletes it, and an untouched one stays in carriedFields.
        const values = Object.assign({}, draft.values);
        const carriedFields = Object.assign({}, stored.carriedFields || draft.carriedFields);
        if (draft.totpInput !== null && draft.totpInput !== undefined
            && String(draft.totpInput).trim()) {
          try {
            values.totp = window.vaultCrypto.normalizeTotpInput(
              draft.totpInput, { label: name }
            );
          } catch (err) {
            this.error = gettext(
              'That authenticator key could not be read. Paste the key or the otpauth:// address the service showed you.',
            );
            return;
          }
          delete carriedFields.totp;
        } else if (draft.totpRemoved) {
          delete carriedFields.totp;
          delete values.totp;
        }
        this.busy = true;
        let body = null;
        const closeDraft = () => {
          this.generatorField = null;
          this.generatorFollows = null;
          this.draft = null;
        };
        try {
          body = await window.buildEntryWriteRequest(
            window.vaultSession,
            this.openVault,
            Object.assign({}, draft, stored, {
              name: name, values: values, carriedFields: carriedFields,
            }),
          );
          if (draft.isNew) {
            await window.vaultApi.createEntry(body);
          } else {
            await window.vaultApi.updateEntry(draft.uuid, body);
          }
          closeDraft();
          await this.load();
        } catch (err) {
          if (err && err.reason === 'locked') return;
          if (err && err.name === 'VaultResignBlocked') {
            this.error = gettext('This entry could not be verified. It was left untouched.');
            return;
          }
          if (err && err.unanswered) {
            // The signature is what the server stores as it was sent: finding
            // it on the row is finding this write.
            const saved = await this.landedAfterReload(() => {
              const row = this.rowFor(draft.uuid);
              return !!row && row.metadata_sig === body.metadata_sig;
            });
            if (!window.vaultSession.isUnlocked()) return;
            if (saved) {
              closeDraft();
              return;
            }
            this.error = gettext('The vault did not answer, so whether the entry was saved is not known yet. Reload the page in a moment to check before saving again.');
            return;
          }
          this.error = gettext('That entry could not be saved. Try again.');
        } finally {
          this.busy = false;
        }
      },

      // Dropping a tag or a folder rewrites entries the user did not name, so
      // both go through vaultResign - which re-signs first and removes after.
      // The server cannot do the repair: producing one of those signatures
      // means forging the account's.
      deleteTag: async function (tag) {
        const confirmed = await this.confirm(
          interpolate(
            gettext('Remove the tag "%(name)s" from every entry that carries it?'),
            { name: tag.name },
            true,
          ),
          {
            title: gettext('Delete tag'),
            okLabel: gettext('Delete'),
            okClass: 'btn-error',
            icon: 'trash-2',
            iconClass: 'bg-error/10 text-error',
          }
        );
        if (!confirmed) return;
        await this.flushDeferredReload();
        this.busy = true;
        let failure = null;
        try {
          await window.vaultResign.deleteTagSafely(
            this.openVault, tag.uuid, this.entryRows, this.unverifiedEntryRows
          );
        } catch (err) {
          if (err && err.reason === 'locked') return;
          if (err && err.name === 'VaultResignBlocked') {
            this.error =
              gettext('This tag is on an entry that could not be verified. It was left untouched.');
            return;
          }
          failure = err;
        } finally {
          this.busy = false;
        }
        // The removal and the re-signed entries land in one transaction, so
        // the tag gone from the server's listing is the whole of it.
        const removed = await this.landedAfterReload(() => !this.listedUuids.includes(tag.uuid));
        if (!failure || removed || !window.vaultSession.isUnlocked()) return;
        if (failure.unanswered) {
          this.error =
            gettext('The vault did not answer, so whether the tag was removed is not known yet. Reload the page in a moment to check.');
        } else {
          this.error =
            gettext('The tag was not removed. Every entry it touched is unchanged - nothing was left half-written.');
        }
      },

      deleteFolder: async function (folder) {
        const confirmed = await this.confirm(
          interpolate(
            gettext('Delete the folder "%(name)s"? Its entries move to the vault root.'),
            { name: folder.name },
            true,
          ),
          {
            title: gettext('Delete folder'),
            okLabel: gettext('Delete'),
            okClass: 'btn-error',
            icon: 'trash-2',
            iconClass: 'bg-error/10 text-error',
          }
        );
        if (!confirmed) return;
        await this.flushDeferredReload();
        this.busy = true;
        let failure = null;
        try {
          await window.vaultResign.deleteFolderSafely(
            this.openVault, folder.uuid, this.folders, this.entryRows,
            this.unverifiedEntryRows
          );
        } catch (err) {
          if (err && err.reason === 'locked') return;
          if (err && err.name === 'VaultResignBlocked') {
            this.error =
              gettext('This folder holds an entry that could not be verified. It was left untouched.');
            return;
          }
          failure = err;
        } finally {
          this.busy = false;
        }
        // One transaction, as for a tag.
        const removed = await this.landedAfterReload(() => !this.listedUuids.includes(folder.uuid));
        if (!failure || removed || !window.vaultSession.isUnlocked()) return;
        if (failure.unanswered) {
          this.error =
            gettext('The vault did not answer, so whether the folder was deleted is not known yet. Reload the page in a moment to check.');
        } else {
          this.error =
            gettext('The folder was not deleted. Its entries and subfolders are unchanged - nothing was left half-moved.');
        }
      },

      renameFolder: function (folder) {
        this.closeMenu();
        this.error = '';
        // Everything the signature covers travels with the draft: a rename
        // re-signs the whole record, so dropping the parent or the position
        // here would move the folder to the root as a side effect of
        // renaming it.
        this.folderDraft = {
          uuid: folder.uuid,
          parent: folder.parent || null,
          name: folder.name,
          position: folder.position || 0,
          storedSig: folder.metadata_sig,
          openedAt: folder.updated_at,
          existing: true,
        };
      },

      newFolder: function () {
        this.closeMenu();
        this.error = '';
        const parent = this.view === 'all' && !this.tagFilter ? this.folderUuid : null;
        this.folderDraft = {
          uuid: window.vaultCrypto.uuidV7(),
          parent: parent,
          name: '',
          // position orders siblings, so it counts siblings: the whole-tree
          // count would put every new folder last in its own level and grow
          // without meaning.
          position: this.folders.filter((row) => row.parent === parent).length,
        };
      },

      newTag: function () {
        this.closeMenu();
        this.error = '';
        this.tagDraft = {
          uuid: window.vaultCrypto.uuidV7(),
          name: '',
          color: window.TAG_CHIP_COLORS[1].value,
        };
      },

      closeTagDialog: function () {
        this.tagDraft = null;
      },

      saveTag: async function () {
        const draft = this.tagDraft;
        if (!draft || !this.openVault) return;
        const name = (draft.name || '').trim();
        if (!name) return;
        this.busy = true;
        let body = null;
        try {
          body = await window.buildTagWriteRequest(
            window.vaultSession,
            this.openVault,
            Object.assign({}, draft, { name: name }),
          );
          await window.vaultApi.createTag(body);
          this.tagDraft = null;
          await this.load();
        } catch (err) {
          if (err && err.reason === 'locked') return;
          if (err && err.unanswered) {
            // By signature, not by uuid: a draft edited since an earlier
            // attempt landed is not the tag that attempt created.
            const created = await this.landedAfterReload(() => {
              const tag = this.tagById(draft.uuid);
              return !!tag && tag.metadata_sig === body.metadata_sig;
            });
            if (!window.vaultSession.isUnlocked()) return;
            if (created) {
              this.tagDraft = null;
              return;
            }
            this.error = gettext('The vault did not answer, so whether the tag was created is not known yet. Reload the page in a moment to check before trying again.');
            return;
          }
          this.error = gettext('That tag could not be created. Try again.');
        } finally {
          this.busy = false;
        }
      },

      closeFolderDialog: function () {
        this.folderDraft = null;
      },

      saveFolder: async function () {
        const draft = this.folderDraft;
        if (!draft || !this.openVault) return;
        const name = (draft.name || '').trim();
        if (!name) return;
        await this.flushDeferredReload();
        // The signature a migration pass left on the row, not the one the
        // dialog opened with: the pass re-signs every row it rewrites. Its
        // place in the tree is read again too: a rename sends the name alone,
        // and the signature has to cover the parent and the position stored.
        let storedSig = draft.storedSig;
        let stored = {};
        if (draft.existing) {
          const folder = this.folders.find(function (row) { return row.uuid === draft.uuid; });
          // Renamed or moved from elsewhere since the dialog opened: the name
          // typed here would write over it. See saveEntry.
          if (!folder || folder.updated_at !== draft.openedAt) {
            this.error = gettext('This folder changed since it was opened. Close it and open it again.');
            return;
          }
          storedSig = folder.metadata_sig;
          stored = { parent: folder.parent || null, position: folder.position || 0 };
        }
        this.busy = true;
        let body = null;
        try {
          if (draft.existing) window.vaultResign.assertMayResign({ metadata_sig: storedSig });
          body = await window.buildFolderWriteRequest(
            window.vaultSession,
            this.openVault,
            Object.assign({}, draft, stored, { name: name }),
          );
          if (draft.existing) {
            await window.vaultApi.updateFolder(draft.uuid, {
              encrypted_name: body.encrypted_name,
              expected_sig: storedSig,
              metadata_sig: body.metadata_sig,
            });
          } else {
            await window.vaultApi.createFolder(body);
          }
          this.folderDraft = null;
          await this.load();
        } catch (err) {
          if (err && err.reason === 'locked') return;
          if (err && err.name === 'VaultResignBlocked') {
            this.error = gettext('This folder could not be verified. It was left untouched.');
            return;
          }
          if (err && err.unanswered) {
            const saved = await this.landedAfterReload(() => {
              const folder = this.folderById(draft.uuid);
              return !!folder && folder.metadata_sig === body.metadata_sig;
            });
            if (!window.vaultSession.isUnlocked()) return;
            if (saved) {
              this.folderDraft = null;
              return;
            }
            this.error = gettext('The vault did not answer, so whether the folder was saved is not known yet. Reload the page in a moment to check before trying again.');
            return;
          }
          this.error = draft.existing
            ? gettext('That folder could not be renamed. Try again.')
            : gettext('That folder could not be created. Try again.');
        } finally {
          this.busy = false;
        }
      },

      heading: function () {
        if (this.view === 'trash') return gettext('Trash');
        if (this.view === 'favorites') return gettext('Favorites');
        if (this.tagFilter) {
          const tag = this.tagById(this.tagFilter);
          return tag ? tag.name : gettext('Tag');
        }
        const folder = this.folderById(this.folderUuid);
        return folder ? folder.name : gettext('All entries');
      },

      // The type registry is the server's; the browser only looks a row's type
      // up in what it was handed. A row whose type no proxy claims - possible,
      // since `type` is a Python-side choice - still gets a row rather than
      // an exception.
      typeFor: function (typeId) {
        return this.entryTypes.find(function (type) {
          return type.id === typeId;
        }) || null;
      },

      entryDialogTitle: function () {
        if (!this.draft) return '';
        if (!this.draft.isNew) return gettext('Edit entry');
        const type = this.typeFor(this.draft.type);
        return type && type.new_label ? type.new_label : gettext('New entry');
      },

      folderDialogTitle: function () {
        return this.folderDraft && this.folderDraft.existing
          ? gettext('Rename folder')
          : gettext('New folder');
      },

      typeLabel: function (typeId) {
        const type = this.typeFor(typeId);
        return type ? type.label : typeId;
      },

      typeIcon: function (typeId) {
        const type = this.typeFor(typeId);
        return type ? type.icon : 'file-question';
      },

      shortDate: function (value) {
        return window.vaultFormat.shortDate(value);
      },

      vaultName: function () {
        return this.openVault ? this.openVault.name : '';
      },

      trail: function () {
        return this.breadcrumbs(this.vaultName());
      },
    };
  };
})();
