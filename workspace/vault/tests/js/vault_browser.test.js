// The browser shell: what it loads when a vault is opened, and what it
// refuses to decrypt while loading it. The second half is the security
// property - a listing that opened a password would put one in component
// state, where the developer tools show it - so the count of decryptions is
// asserted rather than described.
const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const VAULT_UUID = '11111111-1111-7111-8111-111111111111';
const OTHER_UUID = '22222222-2222-7222-8222-222222222222';

function vaultRow(uuid, name) {
  return {
    uuid: uuid,
    owner_account_uuid: 'account-1',
    encrypted_name: 'ct:' + name,
    icon: 'lock',
    color: 'primary',
    is_favorite: false,
    key_version: 1,
    metadata_sig: 'sig',
    wrapped_key: 'AQ',
  };
}

// A vault whose signature the account refuses: readVault strips its name and
// flags it, which is what makes it unfit to land on.
function forgedVaultRow(uuid) {
  return Object.assign(vaultRow(uuid, 'Forged'), { metadata_sig: 'forged' });
}

function entryRow(uuid) {
  return {
    uuid: uuid,
    vault: VAULT_UUID,
    type: 'login',
    folder: null,
    tags: [],
    is_favorite: false,
    encrypted_name: 'ct:name',
    encrypted_notes: '',
    key_version: 1,
    entry_version: 1,
    metadata_sig: 'sig',
    deleted_at: null,
    updated_at: '2026-08-28',
    created_at: '2026-08-01',
    fields: { username: 'ct:username', password: 'ct:password' },
  };
}

// The page hands the controller its server-rendered data through
// <script type="application/json"> blocks, so the stub answers by id exactly
// as the DOM does.
function jsonScripts(data) {
  return {
    getElementById: (id) =>
      Object.prototype.hasOwnProperty.call(data, id)
        ? { textContent: JSON.stringify(data[id]) }
        : null,
    addEventListener() {},
  };
}

// A browser tab as navHistory presents it: entries, a cursor, and a
// nav:restore on every back or forward. A restore nobody prevents on stale
// content counts a reload, which in the vault is a lock.
function tab(url, state = {}) {
  const listeners = [];
  const clone = (value) => JSON.parse(JSON.stringify(value === undefined ? {} : value));
  const t = {
    entries: [{ url: url, state: clone(state) }],
    index: 0,
    pushed: [],
    replaced: [],
    reloads: 0,
    path() { return t.entries[t.index].url; },
    others: {},
    listen(type, fn) {
      if (type === 'nav:restore') listeners.push(fn);
      else (t.others[type] ||= []).push(fn);
    },
    fire(type, event) { (t.others[type] || []).forEach((fn) => fn(event)); },
    go(delta, stale = false) {
      const next = t.index + delta;
      if (next < 0 || next >= t.entries.length) return;
      t.index = next;
      const event = {
        detail: { state: clone(t.entries[t.index].state), stale: stale },
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
      };
      listeners.forEach((fn) => fn(event));
      if (stale && !event.defaultPrevented) t.reloads += 1;
    },
    nav: {
      state: () => clone(t.entries[t.index].state),
      push(url, state) {
        t.entries.splice(t.index + 1);
        t.entries.push({ url: url, state: clone(state) });
        t.index += 1;
        t.pushed.push(url);
      },
      replace(url, state) {
        t.entries[t.index] = { url: url, state: clone(state) };
        t.replaced.push(url);
      },
      canGoBack: () => t.index > 0,
      canGoForward: () => t.index < t.entries.length - 1,
      back: () => t.go(-1),
      forward: () => t.go(1),
    },
  };
  return t;
}

// Lets every load a restore started run to its end: each stub answers in a
// microtask, so one macrotask is enough.
const drain = () => new Promise((resolve) => setTimeout(resolve, 0));

function browser(options = {}) {
  const routed = options.data && 'vault-uuid' in options.data
    ? options.data['vault-uuid']
    : VAULT_UUID;
  const history = options.tab || tab(routed ? '/vault/' + routed : '/vault');
  const opened = [];
  const entryKeys = [];
  const locks = [];
  const copied = [];
  const visited = [];
  const ctx = loadScripts(
    [
      'workspace/vault/ui/static/vault/ui/js/vault_format.js',
      'workspace/vault/ui/static/vault/ui/js/vault_tiles.js',
      'workspace/vault/ui/static/vault/ui/js/vault_prefs.js',
      'workspace/vault/ui/static/vault/ui/js/vault_view_prefs.js',
      'workspace/vault/ui/static/vault/ui/js/vault_unlock.js',
      'workspace/vault/ui/static/vault/ui/js/vault_store.js',
      'workspace/vault/ui/static/vault/ui/js/vault_reader.js',
      'workspace/vault/ui/static/vault/ui/js/entry_write.js',
      'workspace/vault/ui/static/vault/ui/js/folder_write.js',
      'workspace/vault/ui/static/vault/ui/js/tag_write.js',
      'workspace/vault/ui/static/vault/ui/js/clipboard.js',
      'workspace/vault/ui/static/vault/ui/js/vault_resign.js',
      'workspace/vault/ui/static/vault/ui/js/vault_switcher.js',
      'workspace/vault/ui/static/vault/ui/js/vault_generator.js',
      'workspace/vault/ui/static/vault/ui/js/vault_export.js',
      'workspace/vault/ui/static/vault/ui/js/vault_password.js',
      'workspace/vault/ui/static/vault/ui/js/vault_recovery_key.js',
      'workspace/vault/ui/static/vault/ui/js/vault_file_entry.js',
      'workspace/vault/ui/static/vault/ui/js/vault_browser.js',
    ],
    {
      TextEncoder: globalThis.TextEncoder,
      TextDecoder: globalThis.TextDecoder,
      URLSearchParams: globalThis.URLSearchParams,
      AbortController: globalThis.AbortController,
      getUserLocale: () => 'en-US',
      getUserTimeZone: () => 'UTC',
      document: jsonScripts({
        'vault-uuid': VAULT_UUID,
        'entry-types': [{ id: 'login', label: 'Login', icon: 'key-round', fields: [] }],
        ...options.data,
      }),
      location: {
        search: options.search || '',
        get pathname() { return history.path(); },
      },
      localStorage: {
        values: {},
        getItem(key) {
          return Object.prototype.hasOwnProperty.call(this.values, key)
            ? this.values[key]
            : null;
        },
        setItem(key, value) { this.values[key] = String(value); },
        removeItem(key) { delete this.values[key]; },
      },
      addEventListener: (type, fn) => history.listen(type, fn),
      CustomEvent: class { constructor(name) { this.type = name; } },
      dispatchEvent(event) { (this.dispatched ||= []).push(event.type); },
      navHistory: history.nav,
      TAG_CHIP_COLORS: [
        { name: 'None', value: '' },
        { name: 'Red', value: '#ef4444' },
      ],
      URL,
      open: (url) => { visited.push(url); },
      setInterval: () => 1,
      clearInterval() {},
      navigator: {
        clipboard: {
          writeText: async (text) => { copied.push(text); },
          readText: async () => copied[copied.length - 1],
        },
      },
      vaultSession: {
        isUnlocked: () => true,
        unlock: async () => {},
        lock() { locks.push('lock'); },
        onLock() {},
        onTick() {},
        watchForIdle() {},
        secondsUntilLock: () => 300,
        rememberedSecret: () => null,
        forgetDevice() {},
        accountUuid: () => 'account-1',
        openVaultKey: async () => new Uint8Array(32),
        openEntryKey: async (vault, entryUuid) => {
          entryKeys.push(entryUuid);
          return new Uint8Array(32);
        },
        setIdleTimeout() {},
        verifyRecord: async () => {},
        verifyVaultMetadata: async () => {},
        sign: async () => 'signature',
        ...options.session,
      },
      vaultApi: {
        createTag: async () => ({}),
        listVaults: async () =>
          options.vaults || [vaultRow(VAULT_UUID, 'Personal')],
        listFolders: async () => [],
        listTags: async () => [],
        listEntries: async () => [],
        listTrash: async () => [],
        fetchVaultActions: async () => ({}),
        fetchEntryActions: async () => ({}),
        ...options.api,
      },
      vaultCrypto: {
        uuidV7: () => 'entry-uuid',
        fromBase64Url: (value) => (value === 'AQ' ? Uint8Array.of(1) : value),
        mayResign: () => true,
        toBase64Url: (value) => 'b64',
        seal: async () => new Uint8Array(4),
        KDF_HKDF_SHA256: 0x01,
        open: async (key, ciphertext, ad) => {
          opened.push(ad);
          return new TextEncoder().encode('open:' + ad);
        },
        AD: {
          vaultFieldAd: (uuid, field) => 'vault:' + uuid + '|' + field,
          entryFieldAd: (uuid, field) => uuid + '|' + field,
          folderFieldAd: (uuid, field) => 'folder:' + uuid + '|' + field,
          tagFieldAd: (uuid, field) => 'tag:' + uuid + '|' + field,
        },
        vaultMetadataPayload: (fields) => fields,
        entryMetadataPayload: (fields) => fields,
        folderMetadataPayload: (fields) => fields,
        tagMetadataPayload: (fields) => fields,
        ...options.crypto,
      },
    },
  );
  return { component: ctx.vaultBrowser(), opened, entryKeys, locks, copied, visited, ctx, options, history };
}

test('the browser reads the vault it was routed to from the page', () => {
  const { component } = browser();
  component.init();
  assert.equal(component.vaultUuid, VAULT_UUID);
});

test('opening a vault loads its folders, its tags and its entries', async () => {
  const asked = [];
  const { component } = browser({
    api: {
      listFolders: async (uuid) => { asked.push('folders:' + uuid); return []; },
      listTags: async (uuid) => { asked.push('tags:' + uuid); return []; },
      listEntries: async (uuid) => { asked.push('entries:' + uuid); return []; },
      listTrash: async (uuid) => { asked.push('trash:' + uuid); return []; },
    },
  });
  component.init();
  await component.load();
  // The trash is a view over the same vault, so its rows arrive with the
  // rest: switching to it must not cost a round trip.
  assert.deepStrictEqual(Array.from(asked).sort(), [
    'entries:' + VAULT_UUID,
    'folders:' + VAULT_UUID,
    'tags:' + VAULT_UUID,
    'trash:' + VAULT_UUID,
  ]);
});

test('a listing opens a name and a login, and never a password', async () => {
  const rows = [entryRow('e-1'), entryRow('e-2'), entryRow('e-3')];
  const { component, opened, entryKeys } = browser({
    api: { listEntries: async () => rows },
  });
  component.init();
  await component.load();

  assert.equal(component.entries.length, 3);
  // Two per entry, no more: the name and the login. A third would mean a
  // secret was opened to render a row.
  const entryFields = opened.filter((ad) => !String(ad).startsWith('vault:'));
  assert.ok(entryFields.length <= 2 * rows.length, 'opened ' + entryFields.length + ' fields');
  assert.deepStrictEqual(Array.from(entryKeys), ['e-1', 'e-2', 'e-3']);
  assert.ok(!opened.some((ad) => String(ad).endsWith('|password')));
  assert.ok(component.entries.every((entry) => !('password' in entry)));
});

test('an entry whose signature does not verify is counted, never listed', async () => {
  const { component } = browser({
    api: { listEntries: async () => [entryRow('e-1')] },
    session: { verifyRecord: async () => { throw new Error('forged'); } },
  });
  component.init();
  await component.load();
  assert.deepStrictEqual(Array.from(component.entries), []);
  assert.equal(component.tamperedCount, 1);
});

test('load keeps only verified rows in entryRows', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryRow('good'), entryRow('bad')],
    },
    session: {
      verifyRecord: async (payload) => {
        if (payload.entry_uuid === 'bad') throw new Error('forged');
      },
    },
  });
  component.init();
  await component.load();
  assert.deepStrictEqual(Array.from(component.entryRows, (r) => r.uuid), ['good']);
  assert.deepStrictEqual(Array.from(component.unverifiedEntryRows, (r) => r.uuid), ['bad']);
});

test('a lock forgets the rows the reader rejected too', async () => {
  const { component } = browser({
    api: { listEntries: async () => [entryRow('bad')] },
    session: { verifyRecord: async () => { throw new Error('forged'); } },
  });
  component.init();
  await component.load();
  component.onLocked();
  assert.deepStrictEqual(Array.from(component.unverifiedEntryRows), []);
});

test('the switcher lists every vault and marks the one that is open', async () => {
  const { component } = browser({
    api: {
      listVaults: async () => [vaultRow(VAULT_UUID, 'Personal'), vaultRow(OTHER_UUID, 'Work')],
    },
  });
  component.init();
  await component.load();
  assert.deepStrictEqual(
    Array.from(component.vaults, (vault) => vault.uuid),
    [VAULT_UUID, OTHER_UUID],
  );
  assert.equal(component.openVault.uuid, VAULT_UUID);
  assert.equal(component.openVault.name, 'open:vault:' + VAULT_UUID + '|name');
});

test('a vault owned by another account is shown as a membership', async () => {
  const row = Object.assign(vaultRow(VAULT_UUID, 'Shared'), {
    owner_account_uuid: 'account-2',
  });
  const { component } = browser({ api: { listVaults: async () => [row] } });
  component.init();
  await component.load();
  assert.equal(component.isMember(component.openVault), true);
});

test('a vault the account cannot reach leaves the browser with nothing open', async () => {
  // The server never answers 404 for one, so the page is what has to say it:
  // the UUID names a vault this account holds no key for, or none at all.
  const { component } = browser({ api: { listVaults: async () => [] } });
  component.init();
  await component.load();
  assert.equal(component.openVault, null);
  assert.equal(component.missing, true);
});

test('the lock command locks the account without needing a vault', () => {
  const { component, locks } = browser({ search: '?action=lock' });
  component.init();
  assert.deepStrictEqual(Array.from(locks), ['lock']);
});

test('the new-entry command is remembered until a dialog can honour it', () => {
  const { component } = browser({ search: '?action=new' });
  component.init();
  assert.equal(component.pendingNewEntry, true);
});

test('no command means nothing is locked and nothing is pending', () => {
  const { component, locks } = browser();
  component.init();
  assert.deepStrictEqual(Array.from(locks), []);
  assert.equal(component.pendingNewEntry, false);
});

test('a lock drops a creation nobody has confirmed', () => {
  const listeners = [];
  const { component } = browser({ session: { onLock: (cb) => listeners.push(cb) } });
  component.init();
  component.newEntry('login');
  component.newFolder();
  listeners.forEach((callback) => callback());
  assert.strictEqual(component.draft, null);
  assert.strictEqual(component.folderDraft, null);
  assert.strictEqual(component.pendingNewEntry, false);
});

test('the tile size survives a reload, and belongs to this screen alone', () => {
  // The collapse is vaultSidebar's business; what this screen stores for
  // itself is how big its tiles are, on this device rather than on the
  // account.
  const { component, ctx } = browser();
  component.init();
  assert.equal(component.tileSize, 3);
  component.setTileSize(5);
  const second = ctx.vaultBrowser();
  second.init();
  assert.equal(second.tileSize, 5);
  assert.equal(ctx.localStorage.getItem('vault.browser.tileSize'), '5');
});

test('the view mode survives a reload', () => {
  const { component, ctx } = browser();
  component.init();
  assert.equal(component.viewMode, 'list');
  component.setViewMode('mosaic');
  const second = ctx.vaultBrowser();
  second.init();
  assert.equal(second.viewMode, 'mosaic');
  assert.equal(ctx.localStorage.getItem('vault.browser.viewMode'), 'mosaic');
});

test('a tile size off the scale is refused rather than drawn', () => {
  const { component } = browser();
  component.init();
  component.setTileSize(9);
  assert.equal(component.tileSize, 3);
  assert.equal(component.tileMinWidth(), 180);
});

test('the entry types come from the server, never from the client', () => {
  const { component } = browser();
  component.init();
  assert.deepStrictEqual(
    Array.from(component.entryTypes, (type) => type.id),
    ['login'],
  );
});

test('a lock empties everything the browser had opened', async () => {
  const listeners = [];
  const { component } = browser({
    api: { listEntries: async () => [entryRow('e-1')] },
    session: { onLock: (callback) => listeners.push(callback) },
  });
  component.init();
  await component.load();
  assert.equal(component.entries.length, 1);
  listeners.forEach((callback) => callback());
  assert.deepStrictEqual(Array.from(component.entries), []);
  assert.deepStrictEqual(Array.from(component.folders), []);
  assert.deepStrictEqual(Array.from(component.tags), []);
  assert.equal(component.openVault, null);
  assert.equal(component.state, 'locked');
});

test('a lock drops every draft holding typed-in plaintext', async () => {
  // A tag name is plaintext the user typed, so it goes with the keys. Left
  // behind it also leaves the dialog on screen over a locked vault, with a
  // Create button that returns early and does nothing.
  const listeners = [];
  const { component } = browser({ session: { onLock: (callback) => listeners.push(callback) } });
  component.init();
  component.newTag();
  assert.notEqual(component.tagDraft, null);
  listeners.forEach((callback) => callback());
  assert.equal(component.tagDraft, null);
  assert.equal(component.draft, null);
  assert.equal(component.folderDraft, null);
});

test('a lock drops the export dialog and the passphrase it holds', async () => {
  // The export passphrase is plaintext too, and it is the one secret no draft
  // holds. Left behind, the dialog also sits over a locked vault with an
  // Export button whose first read of the session would fail.
  const listeners = [];
  const { component } = browser({ session: { onLock: (callback) => listeners.push(callback) } });
  component.init();
  component.openExportDialog();
  component.applyGeneratedPassphrase('correcte cheval batterie agrafe sept huit neuf huit');
  assert.equal(component.exportOpen, true);
  listeners.forEach((callback) => callback());
  assert.equal(component.exportOpen, false);
  assert.equal(component.exportPassphrase, '');
});

test('the heading names the folder being looked at', async () => {
  const { component } = browser({
    api: {
      listFolders: async () => [
        {
          uuid: 'f-1',
          vault: VAULT_UUID,
          parent: null,
          position: 0,
          encrypted_name: 'ct',
          metadata_sig: 'sig',
        },
      ],
    },
  });
  component.init();
  await component.load();
  assert.equal(component.heading(), 'All entries');
  component.openFolder('f-1');
  assert.equal(component.heading(), 'open:folder:f-1|name');
  component.setView('trash');
  assert.equal(component.heading(), 'Trash');
});

// --- the listing, its selection and the bar the selection raises -----------

function entryWith(uuid, overrides = {}) {
  return Object.assign(entryRow(uuid), overrides);
}

const ACTION = {
  edit: { id: 'edit', label: 'Edit', icon: 'pencil', bulk: false, css_class: '' },
  // Offered by the registry and not implemented by the browser, which is what
  // several tests here use it for.
  move: { id: 'move', label: 'Move to folder', icon: 'folder', bulk: true, css_class: '' },
  trash: { id: 'trash', label: 'Move to trash', icon: 'trash-2', bulk: true, css_class: 'text-error' },
  favorite: { id: 'favorite', label: 'Add to favourites', icon: 'star', bulk: true, css_class: '' },
  unfavorite: { id: 'unfavorite', label: 'Remove from favourites', icon: 'star-off', bulk: true, css_class: '' },
  copy_password: { id: 'copy_password', label: 'Copy password', icon: 'key-round', bulk: false, css_class: '' },
  copy_totp: { id: 'copy_totp', label: 'Copy authenticator code', icon: 'timer', bulk: false, css_class: '' },
};

// Answers every uuid asked about with the same actions. The reveal buttons are
// drawn from this answer and toggleReveal reads it again, so a test that
// reveals a field has to be offered the copy action that field is gated on.
function offering(...actions) {
  return async (uuids) => Object.fromEntries(
    Array.from(uuids, (uuid) => [uuid, actions])
  );
}

function ids(actions) {
  return Array.from(actions, (action) => action.id);
}

// A lock notifies its listeners synchronously, and one of them takes the
// secret back off the clipboard - which reads it back before wiping it, so
// the wipe lands a few microtasks later than the callback returns.
async function settle(turns = 4) {
  for (let i = 0; i < turns; i += 1) await Promise.resolve();
}

test('the bulk bar offers only what every selected row offers', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1'), entryWith('e-2')],
      fetchEntryActions: async () => ({
        'e-1': [ACTION.edit, ACTION.favorite, ACTION.trash, ACTION.copy_password],
        // No trash on this one: a member whose wrap was revoked mid-listing
        // is the realistic case, and the bar must not offer what one row
        // would refuse.
        'e-2': [ACTION.edit, ACTION.favorite],
      }),
    },
  });
  component.init();
  await component.load();
  component.toggleSelection('e-1');
  component.toggleSelection('e-2');
  assert.deepStrictEqual(ids(component.bulkActions()), ['favorite']);
});

test('a bulk action the registry marks single-row is never offered in bulk', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({
        'e-1': [ACTION.edit, ACTION.copy_password, ACTION.favorite],
      }),
    },
  });
  component.init();
  await component.load();
  component.toggleSelection('e-1');
  assert.deepStrictEqual(ids(component.bulkActions()), ['favorite']);
});

test('favorite goes when every selected row is already one', async () => {
  const both = [ACTION.favorite, ACTION.unfavorite];
  const { component } = browser({
    api: {
      listEntries: async () => [
              entryWith('e-1', { is_favorite: true }),
              entryWith('e-2', { is_favorite: true }),
            ],
      fetchEntryActions: async () => ({ 'e-1': both, 'e-2': both }),
    },
  });
  component.init();
  await component.load();
  component.toggleSelection('e-1');
  component.toggleSelection('e-2');
  assert.deepStrictEqual(ids(component.bulkActions()), ['unfavorite']);
});

test('a mixed selection is offered both favourite verbs', async () => {
  // Intersecting the filtered lists would drop both: one row offers only
  // favorite, the other only unfavorite. The rule is applied to the whole
  // selection, not row by row.
  const both = [ACTION.favorite, ACTION.unfavorite];
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1', { is_favorite: true }), entryWith('e-2')],
      fetchEntryActions: async () => ({ 'e-1': both, 'e-2': both }),
    },
  });
  component.init();
  await component.load();
  component.toggleSelection('e-1');
  component.toggleSelection('e-2');
  assert.deepStrictEqual(ids(component.bulkActions()), ['favorite', 'unfavorite']);
});

test('a single row is offered one favourite verb, decided by the row', async () => {
  const both = [ACTION.favorite, ACTION.unfavorite];
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1', { is_favorite: true })],
      fetchEntryActions: async () => ({ 'e-1': both }),
    },
  });
  component.init();
  await component.load();
  assert.deepStrictEqual(ids(component.actionsFor(component.entries[0])), ['unfavorite']);
});

test('nothing selected raises no bar', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.move] }),
    },
  });
  component.init();
  await component.load();
  assert.deepStrictEqual(ids(component.bulkActions()), []);
});

test('an action list that lands after the vault reloaded is dropped', async () => {
  // Two listings can be in flight at once, and the slower answer must not
  // describe rows that left the screen.
  let resolveFirst;
  let call = 0;
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: () => {
        call += 1;
        if (call === 1) return new Promise((resolve) => { resolveFirst = resolve; });
        return Promise.resolve({ 'e-1': [ACTION.move] });
      },
    },
  });
  component.init();
  const first = component.load();
  await component.load();
  resolveFirst({ 'e-1': [ACTION.edit, ACTION.move, ACTION.trash] });
  await first;
  assert.deepStrictEqual(ids(component.entryActions['e-1'] || []), ['move']);
});

test('clicking a folder enters it and clicking an entry opens the panel', async () => {
  const { component } = browser({
    api: {
      listFolders: async () => [
        { uuid: 'f-1', vault: VAULT_UUID, parent: null, position: 0,
          encrypted_name: 'ct', metadata_sig: 'sig' },
      ],
      listEntries: async () => [entryWith('e-1')],
    },
  });
  component.init();
  await component.load();

  component.openFolderFromRow(component.folders[0]);
  assert.equal(component.folderUuid, 'f-1');
  assert.equal(component.panelEntry, null);

  component.openEntryFromRow(component.entries[0]);
  assert.equal(component.panelEntry.uuid, 'e-1');
  // The panel is not a selection: the checkbox owns that, as in files.
  assert.deepStrictEqual(Array.from(component.selected), []);
});

test('leaving a folder closes the panel it was opened from', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  component.setView('trash');
  assert.equal(component.panelEntry, null);
});

test('a row is labelled and drawn from the type catalogue', () => {
  const { component } = browser();
  component.init();
  assert.equal(component.typeLabel('login'), 'Login');
  assert.equal(component.typeIcon('login'), 'key-round');
});

test('a type no catalogue entry claims still renders a row', () => {
  // `type` is a Python-side choice, so nothing stops a stored row from naming
  // a type no proxy claims. It must cost that row its label, not the listing.
  const { component } = browser();
  component.init();
  assert.equal(component.typeLabel('passport'), 'passport');
  assert.ok(component.typeIcon('passport'));
});

test('an unreadable timestamp shows a dash rather than "Invalid Date"', () => {
  const { component } = browser();
  component.init();
  assert.equal(component.shortDate(''), '-');
  assert.equal(component.shortDate('not a date'), '-');
  assert.ok(component.shortDate('2026-08-28T10:00:00Z').length > 3);
});

// --- the menu, built by the server and by nothing else ---------------------

test('the menu renders the ids the server returned, in the order it returned them', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({
        'e-1': [ACTION.copy_password, ACTION.edit, ACTION.trash],
      }),
    },
  });
  component.init();
  await component.load();
  await component.openMenu({ clientX: 10, clientY: 20 }, component.entries[0]);
  assert.deepStrictEqual(ids(component.menuActions()), ['copy_password', 'edit', 'trash']);
  assert.equal(component.menu.open, true);
});

test('an empty answer renders an empty menu rather than a default one', async () => {
  // An entry the caller cannot reach comes back with an empty list, never a
  // missing key. Falling back to "the usual actions" would put a menu in
  // front of a row the server is about to refuse every request for.
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [] }),
    },
  });
  component.init();
  await component.load();
  await component.openMenu({ clientX: 0, clientY: 0 }, component.entries[0]);
  assert.deepStrictEqual(ids(component.menuActions()), []);
});

test('an answer that lands after the menu moved on is thrown away', async () => {
  let resolveFirst;
  let call = 0;
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1'), entryWith('e-2')],
      fetchEntryActions: (uuids) => {
        call += 1;
        // The listing's own batch, then one refresh per menu opening.
        if (call === 1) return Promise.resolve({ 'e-1': [], 'e-2': [] });
        if (call === 2) return new Promise((resolve) => { resolveFirst = resolve; });
        return Promise.resolve({ 'e-2': [ACTION.edit] });
      },
    },
  });
  component.init();
  await component.load();
  const stale = component.openMenu({ clientX: 0, clientY: 0 }, component.entries[0]);
  await component.openMenu({ clientX: 0, clientY: 0 }, component.entries[1]);
  resolveFirst({ 'e-1': [ACTION.trash, ACTION.move] });
  await stale;
  assert.equal(component.menu.entry.uuid, 'e-2');
  assert.deepStrictEqual(ids(component.menuActions()), ['edit']);
});

test('the menu shuts when the listing under it changes', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
    },
  });
  component.init();
  await component.load();

  await component.openMenu({ clientX: 0, clientY: 0 }, component.entries[0]);
  component.setView('trash');
  assert.equal(component.menu.open, false);

  await component.openMenu({ clientX: 0, clientY: 0 }, component.entries[0]);
  component.closeMenu();
  assert.equal(component.menu.open, false);
});

test('a lock shuts the menu on whatever it was describing', async () => {
  const listeners = [];
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
    },
    session: { onLock: (callback) => listeners.push(callback) },
  });
  component.init();
  await component.load();
  await component.openMenu({ clientX: 0, clientY: 0 }, component.entries[0]);
  listeners.forEach((callback) => callback());
  assert.equal(component.menu.open, false);
  assert.equal(component.menu.entry, null);
});

test('the panel answers what the registry allows for the row it shows', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1'), entryWith('e-2')],
      fetchEntryActions: async () => ({
        'e-1': [ACTION.edit, ACTION.copy_password],
        'e-2': [],
      }),
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  assert.equal(component.panelHasAction('edit'), true);
  assert.equal(component.panelHasAction('trash'), false);
  component.openEntryFromRow(component.entries[1]);
  assert.equal(component.panelHasAction('edit'), false);
});

test('the panel says which fields a row carries without opening one', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  assert.equal(component.panelCarries('password'), true);
  assert.equal(component.panelCarries('totp'), false);
  // Knowing a password is there is not holding it: nothing opened it.
  assert.ok(!('password' in component.panelEntry));
});

test('revealing a field opens exactly that ciphertext', async () => {
  const { component, opened } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
  });
  component.init();
  await component.load();
  const before = opened.length;
  component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  assert.equal(component.isRevealed('password'), true);
  assert.match(component.revealedValue('password'), /password/);
  assert.equal(opened.length, before + 1, 'one field, one decryption');
});

test('revealing twice hides again without a second decryption', async () => {
  const { component, opened } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  const after = opened.length;
  await component.toggleReveal('password');
  assert.equal(component.isRevealed('password'), false);
  assert.equal(opened.length, after);
});

test('taking a reveal back while it is still decrypting leaves nothing on screen', async () => {
  // The first click starts a decryption, the second is the user changing
  // their mind before it lands. Deciding on `revealed` alone cannot see the
  // one in flight, so the value used to arrive after the very gesture meant
  // to hide it - under a button already reading "hide".
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  let opens = 0;
  // Only the reveal is held: the listing opens a username on its way in, and
  // holding that one would deadlock load() itself.
  let holding = false;
  const { component } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
    crypto: {
      open: async () => {
        if (holding) {
          opens += 1;
          await held;
        }
        return new TextEncoder().encode('hunter2');
      },
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  holding = true;

  const first = component.toggleReveal('password');
  const second = component.toggleReveal('password');
  release();
  await first;
  await second;
  await settle();

  assert.equal(component.isRevealed('password'), false, 'the second click took it back');
  assert.deepStrictEqual({ ...component.revealed }, {});
  assert.equal(opens, 1, 'the second click must not start a second decryption');
});

test('a vault falling out of reach takes the revealed value and the key handle with it', async () => {
  // The fifth reset site: load()'s no-vault branch cleared panelEntry alone,
  // so a revoked membership or a deleted vault left a decrypted password in
  // state and a live key handle deriving a fresh code once a second, for a
  // vault the page no longer holds open.
  const { component, options } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp, ACTION.copy_password] }),
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  assert.equal(component.isRevealed('password'), true);
  assert.notEqual(component.totp, null, 'the handle was derived on open');

  options.vaults = [];
  component.vaultUuid = null;
  await component.load();

  assert.equal(component.panelEntry, null);
  assert.deepStrictEqual({ ...component.revealed }, {});
  assert.equal(component.totp, null, 'the handle must not go on deriving');
});

test('closing the panel takes the revealed value with it', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  component.closePanel();
  assert.deepStrictEqual({ ...component.revealed }, {});
});

test('locking the vault takes the revealed value with it', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  component.onLocked();
  await settle();
  assert.deepStrictEqual({ ...component.revealed }, {});
});

test('navigating away takes the revealed value with it', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  component.setView('trash');
  assert.deepStrictEqual({ ...component.revealed }, {});
});

test('opening another entry drops the value revealed for the last one', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryRow('e-1'), entryRow('e-2')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  assert.equal(component.isRevealed('password'), true);
  component.openEntryFromRow(component.entries[1]);
  assert.deepStrictEqual({ ...component.revealed }, {});
});

test('a reload triggered by a row action takes the revealed value with it', async () => {
  // loadContents runs on every reload, and a mutating row action (favourite,
  // trash, a folder or tag save) ends with one just like a manual refresh
  // does. Every row is rebuilt, so nothing decrypted against the old ones may
  // carry over: the revealed password is dropped and the user has to ask
  // again. The panel itself stays on its row - it is the same entry, and
  // closing it under a favourite click was never the point - so the code is
  // derived afresh from the row this pass verified, never from the old handle.
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: offering(ACTION.favorite, ACTION.copy_totp, ACTION.copy_password),
      patchEntry: async (uuid, body) => body,
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('password');
  assert.equal(component.isRevealed('password'), true);
  assert.notEqual(component.totp, null, 'the totp handle was derived on open');

  const derived = component.totp;
  await component.runAction(ACTION.favorite, component.entries[0]);

  assert.deepStrictEqual(
    { ...component.revealed }, {}, 'the revealed password did not survive'
  );
  assert.equal(component.panelEntry.uuid, 'e-1', 'the panel stayed on its row');
  assert.notEqual(component.totp, derived, 'the old handle was dropped');
  assert.notEqual(component.totp, null, 'and a fresh one derived');
});

test('a decryption that lands after the vault locked is dropped, not shown', async () => {
  // The same shape as the stale-menu-answer tests above: the promise is held
  // open by hand so the assertion can land the panel somewhere else before
  // the decryption resolves. Only the password's own decryption is held open -
  // the listing's own opens (name, username) must resolve normally or load()
  // itself never returns.
  let resolveOpen;
  const { component } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_password),
    },
    crypto: {
      open: (key, ciphertext, ad) => {
        if (!String(ad).endsWith('|password')) {
          return Promise.resolve(new TextEncoder().encode('open:' + ad));
        }
        return new Promise((resolve) => {
          resolveOpen = () => resolve(new TextEncoder().encode('open:' + ad));
        });
      },
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  const reveal = component.toggleReveal('password');
  // toggleReveal awaits openEntryKey before it ever reaches V.open, so
  // resolveOpen is not assigned yet on this same tick - give it the queued
  // microtasks it needs before locking and letting the decryption through.
  await settle();
  component.onLocked();
  resolveOpen();
  await reveal;
  await settle();
  assert.deepStrictEqual({ ...component.revealed }, {});
});

test('the reveal button is gated on the same action id as the copy button', async () => {
  const { component, opened } = browser({
    api: {
      listEntries: async () => [entryRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [] }),
    },
  });
  component.init();
  await component.load();
  component.openEntryFromRow(component.entries[0]);
  assert.equal(component.panelHasAction('copy_password'), false);
  // Hiding the button is not the gate: the map the template read is a round
  // trip old, so the handler asks again rather than trusting the click.
  const before = opened.length;
  await component.toggleReveal('password');
  assert.deepStrictEqual({ ...component.revealed }, {}, 'nothing was revealed');
  assert.equal(opened.length, before, 'and nothing was decrypted');
});

// --- the authenticator code, held as a key handle rather than a secret -----

function totpRow(uuid) {
  const row = entryRow(uuid);
  row.fields = Object.assign({}, row.fields, { totp: 'ct:totp' });
  return row;
}

const TOTP_CRYPTO = {
  parseOtpauth: () => ({ secret: new Uint8Array(20), hash: 'SHA-1', algorithm: 'SHA1', digits: 6, period: 30 }),
  importTotpKey: async () => ({ opaque: true }),
  totpCode: async () => '123456',
  totpSecondsRemaining: () => 17,
};

test('the key row reveals the key, never the uri it is stored as', async () => {
  const uri = 'otpauth://totp/Bank?secret=JBSWY3DPEHPK3PXP&algorithm=SHA1&digits=6&period=30';
  const secret = new Uint8Array([0x48, 0x65, 0x6c, 0x6c, 0x6f]);
  const parsed = [];
  const encoded = [];
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_totp),
    },
    crypto: {
      ...TOTP_CRYPTO,
      open: async (key, ciphertext, ad) => new TextEncoder().encode(
        String(ad).endsWith('|totp') ? uri : 'open:' + ad
      ),
      parseOtpauth: (text) => {
        parsed.push(text);
        return { secret: secret, hash: 'SHA-1', algorithm: 'SHA1', digits: 6, period: 30 };
      },
      base32Encode: (bytes) => { encoded.push(bytes); return 'JBSWY3DPEHPK3PXP'; },
    },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('totp');
  // The row is labelled with what a user retypes into a phone, so what it
  // shows is the secret alone - the parameters around it are the
  // derivation's, not the reader's.
  assert.equal(component.revealedValue('totp'), 'JBSWY3DPEHPK3PXP');
  assert.equal(parsed[parsed.length - 1], uri, 'the stored uri is what was parsed');
  assert.equal(encoded[encoded.length - 1], secret, 'and its secret is what was shown');
});

test('a key that cannot be parsed says so rather than showing the uri', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: offering(ACTION.copy_totp),
    },
    crypto: {
      ...TOTP_CRYPTO,
      parseOtpauth: () => { throw new Error('authenticator key is not a uri'); },
    },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  await component.toggleReveal('totp');
  assert.deepStrictEqual({ ...component.revealed }, {}, 'nothing half-read reaches the row');
  assert.match(component.error, /could not be revealed/i);
});

test('opening an entry with a key shows its code and its validity', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.totp.code, '123456');
  assert.equal(component.totp.secondsLeft, 17);
});

test('a reload does not close a panel opened while it was in flight', async () => {
  // saveEntry closes its dialog and only then reloads, so the listing is
  // still being rebuilt for a whole round trip afterwards. A row clicked in
  // that window used to open a panel that loadContents then closed under the
  // user - the failure both authenticator walks hit on CI and neither hit
  // locally, because only a slow listing makes the window wide enough.
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  let live = 0;
  const { component } = browser({
    api: {
      listEntries: async () => {
        live += 1;
        if (live === 2) await held;
        return [totpRow('e-1')];
      },
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();

  const reloading = component.load();
  await settle();
  await component.openEntryFromRow(component.entries[0]);
  assert.notEqual(component.panelEntry, null, 'the click opened a panel');

  release();
  await reloading;
  await settle(20);

  assert.notEqual(component.panelEntry, null, 'the reload must not close it');
  assert.equal(component.panelCarries('totp'), true, 'and it describes the fresh row');
  assert.notEqual(component.totp, null, 'whose code is derived');
});

test('a row opened while its action list is still in flight still derives a code', async () => {
  // The listing lands a round trip before the actions do, so there is a
  // window where the rows are on screen and the map startTotp reads is still
  // the one from before. A row opened in it was gated on an answer nobody
  // had yet, and nothing asked again once the answer arrived - the panel kept
  // the key line with no code under it until the row was reopened.
  let reached;
  const entered = new Promise((resolve) => { reached = resolve; });
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => {
        reached();
        await held;
        return { 'e-1': [ACTION.copy_totp] };
      },
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  const loading = component.load();
  await entered;

  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.totp, null, 'nothing is derived on an unanswered gate');

  release();
  await loading;
  await settle();
  assert.notEqual(component.totp, null, 'the code is derived once the gate answers');
  assert.equal(component.totp.code, '123456');
});

test('the panel holds a key handle, never the secret', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: {
      ...TOTP_CRYPTO,
      // The default `open` stub echoes the associated data back, which never
      // contains the words this test looks for - so a plaintext leak into
      // component state would pass unnoticed. A real otpauth uri closes that
      // gap.
      open: async () => new TextEncoder().encode(
        'otpauth://totp/Example:alice?secret=JBSWY3DPEHPK3PXP&issuer=Example',
      ),
    },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  const held = JSON.stringify(component.totp);
  assert.ok(!held.includes('otpauth'), 'the uri must not survive in state');
  assert.ok(!held.includes('secret'), 'nothing secret-shaped survives in state');
});

test('a key that does not parse is reported without taking the entry down', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: {
      ...TOTP_CRYPTO,
      parseOtpauth: () => { throw new Error('unsupported algorithm MD5'); },
    },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.totp.unreadable, true);
  assert.equal(component.error, '', 'the rest of the entry is unaffected');
});

test('an entry without a key has no totp state at all', async () => {
  const { component } = browser({
    api: { listEntries: async () => [entryRow('e-1')] },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.totp, null);
});

test('a trashed row does not decrypt its authenticator key when its panel opens', async () => {
  // CopyTotpAction is unavailable once trashed (available_when_trashed is
  // False), so the registry withholds copy_totp for this row - and opening
  // the panel must not decrypt the key just because the row still carries
  // the field.
  const { component, opened } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [Object.assign(totpRow('e-1'), { deleted_at: '2026-08-28T09:00:00Z' })],
      fetchEntryActions: async () => ({ 'e-1': [] }),
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();
  component.setView('trash');
  const before = opened.length;
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.totp, null, 'no code is derived for a row copy_totp was withheld from');
  assert.equal(opened.length, before, 'the key was never decrypted');
});

test('locking the vault drops the key handle', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  component.onLocked();
  await settle();
  assert.equal(component.totp, null);
});

test('copying the code never puts the key on the clipboard', async () => {
  const { component, copied } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: TOTP_CRYPTO,
  });
  component.init();
  await component.load();
  await component.runAction({ id: 'copy_totp' }, component.entries[0]);
  assert.deepStrictEqual(copied, ['123456']);
});

test('the countdown rides the session tick and never resets the lock deadline', async () => {
  // A second setInterval could outlive the component, and pushing the
  // deadline back from a tick would make an open panel with a code counting
  // down keep the vault unlocked forever. Neither is acceptable, so this
  // pins both: the callback comes from vaultSession.onTick, and running it
  // many times never calls noteActivity.
  const tickCallbacks = [];
  let noted = 0;
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: TOTP_CRYPTO,
    session: {
      onTick: (callback) => tickCallbacks.push(callback),
      noteActivity: () => { noted += 1; },
    },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  assert.ok(tickCallbacks.length > 0, 'the refresh must subscribe through onTick');
  for (let i = 0; i < 50; i += 1) {
    tickCallbacks.forEach((callback) => callback());
  }
  await settle();
  assert.equal(noted, 0, 'refreshing the code must never touch the lock deadline');
});

test('closing the panel while a key is still decrypting leaves no code behind', async () => {
  // The success-path staleness check has to be an identity comparison
  // (`this.panelEntry !== entry`), not `this.panelEntry && ...uuid !== ...`:
  // a closed panel sets panelEntry to null, and the `&&` form would short-
  // circuit past that and resurrect the code under a panel showing nothing.
  let resolveOpen;
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: {
      ...TOTP_CRYPTO,
      open: (key, ciphertext, ad) => {
        if (String(ad).endsWith('|totp')) {
          return new Promise((resolve) => {
            resolveOpen = () => resolve(new TextEncoder().encode('open:' + ad));
          });
        }
        return Promise.resolve(new TextEncoder().encode('open:' + ad));
      },
    },
  });
  component.init();
  await component.load();
  const opening = component.openEntryFromRow(component.entries[0]);
  await settle();
  component.closePanel();
  resolveOpen();
  await opening;
  assert.equal(component.totp, null, 'the code must not appear once the panel closed');
});

test('a key that fails to parse after the panel moved on reports nothing for the entry that left', async () => {
  // The same race on the catch path: an unreadable-key report landing after
  // the panel switched to another entry must not overwrite that entry's
  // state with the previous row's failure.
  let resolveOpen;
  const { component } = browser({
    api: {
      listEntries: async () => [totpRow('e-1'), entryRow('e-2')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_totp] }),
    },
    crypto: {
      ...TOTP_CRYPTO,
      parseOtpauth: () => { throw new Error('unsupported algorithm MD5'); },
      open: (key, ciphertext, ad) => {
        if (String(ad).endsWith('|totp')) {
          return new Promise((resolve) => {
            resolveOpen = () => resolve(new TextEncoder().encode('open:' + ad));
          });
        }
        return Promise.resolve(new TextEncoder().encode('open:' + ad));
      },
    },
  });
  component.init();
  await component.load();
  const opening = component.openEntryFromRow(component.entries[0]);
  await settle();
  await component.openEntryFromRow(component.entries[1]);
  resolveOpen();
  await opening;
  assert.equal(
    component.totp, null,
    'no unreadable state must land under the entry that left the screen',
  );
});

// --- the notes of the open entry -------------------------------------------

function notedRow(uuid) {
  return Object.assign(entryRow(uuid), { encrypted_notes: 'ct:notes' });
}

test("opening the panel opens the entry's notes", async () => {
  const { component } = browser({
    api: { listEntries: async () => [notedRow('e-1')] },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.panelNotes, 'open:e-1|notes');
});

test('notes opened for one entry never land under another', async () => {
  let resolveOpen;
  const { component } = browser({
    api: {
      listEntries: async () => [notedRow('e-1'), entryRow('e-2')],
    },
    crypto: {
      open: (key, ciphertext, ad) => {
        if (String(ad).endsWith('|notes')) {
          return new Promise((resolve) => {
            resolveOpen = () => resolve(new TextEncoder().encode('open:' + ad));
          });
        }
        return Promise.resolve(new TextEncoder().encode('open:' + ad));
      },
    },
  });
  component.init();
  await component.load();
  const opening = component.openEntryFromRow(component.entries[0]);
  await settle();
  await component.openEntryFromRow(component.entries[1]);
  resolveOpen();
  await opening;
  assert.equal(component.panelNotes, '');
});

test('closing the panel or locking drops the notes', async () => {
  const { component } = browser({
    api: { listEntries: async () => [notedRow('e-1')] },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  component.resetPanel();
  assert.equal(component.panelNotes, '');
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.panelNotes, 'open:e-1|notes');
  component.onLocked();
  assert.equal(component.panelNotes, '');
});

test('a notes load pending across a close and reopen of the same entry is dropped', async () => {
  // Reopening restores the same entry object, so only the load counter tells
  // the first, stale answer from the second.
  const rejects = [];
  const { component } = browser({
    api: { listEntries: async () => [notedRow('e-1')] },
    crypto: {
      open: (key, ciphertext, ad) => {
        if (String(ad).endsWith('|notes') && !rejects.length) {
          return new Promise((resolve, reject) => { rejects.push(reject); });
        }
        return Promise.resolve(new TextEncoder().encode('open:' + ad));
      },
    },
  });
  component.init();
  await component.load();
  const first = component.openEntryFromRow(component.entries[0]);
  await settle();
  component.resetPanel();
  await component.openEntryFromRow(component.entries[0]);
  rejects[0](new Error('bad tag'));
  await first;
  assert.equal(component.error, '');
  assert.equal(component.panelNotes, 'open:e-1|notes');
});

test('an entry without notes opens nothing', async () => {
  const { component, opened } = browser({
    api: { listEntries: async () => [entryRow('e-1')] },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.panelNotes, '');
  assert.ok(!opened.some((ad) => String(ad).endsWith('|notes')));
});

test("notes that cannot be opened say so in their own words", async () => {
  const { component } = browser({
    api: { listEntries: async () => [notedRow('e-1')] },
    crypto: {
      open: async (key, ciphertext, ad) => {
        if (String(ad).endsWith('|notes')) throw new Error('bad tag');
        return new TextEncoder().encode('open:' + ad);
      },
    },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  assert.equal(component.error, "This entry's notes could not be opened.");
});

test('a reload keeps the notes of the entry whose panel survives it', async () => {
  const { component } = browser({
    api: { listEntries: async () => [notedRow('e-1')] },
  });
  component.init();
  await component.load();
  await component.openEntryFromRow(component.entries[0]);
  await component.load();
  assert.equal(component.panelEntry.uuid, 'e-1');
  assert.equal(component.panelNotes, 'open:e-1|notes');
});

// --- the entry form, driven by the type registry ---------------------------

const LOGIN_TYPE = {
  id: 'login',
  label: 'Login',
  icon: 'key-round',
  fields: [
    { field_id: 'username', label: 'Username', secret: false, generator: false, kind: 'text' },
    { field_id: 'password', label: 'Password', secret: true, generator: true, kind: 'text' },
    { field_id: 'totp', label: 'Authenticator key', secret: true, generator: false, kind: 'totp' },
    { field_id: 'uri', label: 'Website', secret: false, generator: false, kind: 'text' },
  ],
};

function typed(options = {}) {
  return browser({ data: { 'entry-types': [LOGIN_TYPE] }, ...options });
}

test('the form renders one input per declared field, minus the authenticator key', () => {
  // The TOTP field is a shared secret, not a value to type into a box, and
  // what it needs is the next issue's. Rendering it here would offer to
  // overwrite one with whatever was typed.
  const { component } = typed();
  component.init();
  component.newEntry('login');
  assert.deepStrictEqual(
    Array.from(component.formFields(), (field) => field.field_id),
    ['username', 'password', 'uri'],
  );
});

test('a new entry starts empty, with a fresh uuid and the current folder', async () => {
  const { component } = typed();
  component.init();
  await component.load();
  component.openFolder('f-1');
  component.newEntry('login');
  assert.equal(component.draft.name, '');
  assert.equal(component.draft.folder, 'f-1');
  assert.equal(component.draft.uuid, 'entry-uuid');
  assert.deepStrictEqual({ ...component.draft.values }, {});
});

test('editing loads the row and opens only the fields the form shows', async () => {
  const { component } = typed({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
    },
    session: {
      openEntryKey: async () => new Uint8Array(32),
    },
  });
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  assert.equal(component.draft.uuid, 'e-1');
  assert.equal(component.draft.name, 'open:e-1|name');
  // The row carries a username and a password; both are form fields, so both
  // are opened - and nothing else is.
  assert.deepStrictEqual(Object.keys({ ...component.draft.values }).sort(), [
    'password',
    'username',
  ]);
});

test('editing an entry opens its notes into the draft', async () => {
  const { component } = typed({
    api: {
      listEntries: async () => [entryWith('e-1', { encrypted_notes: 'ct:notes' })],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
    },
    session: { openEntryKey: async () => new Uint8Array(32) },
  });
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  assert.equal(component.draft.notes, 'open:e-1|notes');
  assert.equal(component.draft.notesOpened, true);
});

test('notes that will not open leave the rest of the entry editable', async () => {
  const { component } = typed({
    api: {
      listEntries: async () => [entryWith('e-1', { encrypted_notes: 'ct:notes' })],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
    },
    session: { openEntryKey: async () => new Uint8Array(32) },
    crypto: {
      open: async (key, ciphertext, ad) => {
        if (String(ad).endsWith('|notes')) throw new Error('bad tag');
        return new TextEncoder().encode('open:' + ad);
      },
    },
  });
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  assert.notEqual(component.draft, null);
  assert.equal(component.draft.notesOpened, false);
  assert.equal(component.draft.encryptedNotes, 'ct:notes');
  assert.equal(component.error, '');
});

test('a new entry starts with opened, empty notes', () => {
  const { component } = typed();
  component.init();
  component.newEntry('login');
  assert.equal(component.draft.notes, '');
  assert.equal(component.draft.notesOpened, true);
});

test('editing an entry carries the fields the dialog does not edit', async () => {
  const row = entryWith('e-1', {
    fields: { username: 'ct:username', totp: 'ct:totp' },
  });
  const { component } = typed({
    api: { listEntries: async () => [row] },
  });
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  assert.deepStrictEqual({ ...component.draft.carriedFields }, { totp: 'ct:totp' });
  assert.ok(!('totp' in component.draft.values), 'the key is never opened for the form');
});

// A save reads what an edit carries from the stored row, so a hand-built
// edit draft needs its row in the listing.
function listingOf(row) {
  return async () => [row];
}

const TOTP_FIELD = { totp: 'ct:totp' };

test('a pasted authenticator key is normalized before it is sealed', async () => {
  const written = [];
  const normalized = [];
  const { component } = browser({
    api: {
      listEntries: listingOf(entryWith('e-1')),
      updateEntry: async (uuid, body) => { written.push(body); return {}; },
    },
    crypto: {
      normalizeTotpInput: (text, options) => {
        normalized.push({ text: text, label: options.label });
        return 'otpauth://totp/Bank?secret=JBSWY3DPEHPK3PXP';
      },
      // Seals to its own plaintext so the test can read which value was sealed
      // into which slot without a real cipher.
      seal: async (key, plaintext) => plaintext,
      toBase64Url: (value) => new TextDecoder().decode(value),
    },
  });
  component.init();
  await component.load();
  component.draft = {
    uuid: 'e-1', type: 'login', folder: null, tags: [], favorite: false,
    name: 'Bank', notes: '', values: {}, carriedFields: {}, keyVersion: 1,
    hasTotp: false, totpInput: 'JBSWY3DPEHPK3PXP', totpRemoved: false,
    entryVersion: 1, isNew: false, storedSig: 'sig', openedAt: '2026-08-28',
  };
  await component.saveEntry();
  assert.equal(written.length, 1);
  // What is sealed is the uri, never the raw thing the user pasted.
  assert.equal(written[0].fields.totp, 'otpauth://totp/Bank?secret=JBSWY3DPEHPK3PXP');
  // The label handed to the normalizer is the entry's name, so the uri an
  // export emits names the account it belongs to.
  assert.deepStrictEqual(normalized, [{ text: 'JBSWY3DPEHPK3PXP', label: 'Bank' }]);
});

test('removing the key drops it from the write instead of carrying it', async () => {
  const written = [];
  const { component } = browser({
    api: {
      listEntries: listingOf(entryWith('e-1', { fields: TOTP_FIELD })),
      updateEntry: async (uuid, body) => { written.push(body); return {}; },
    },
  });
  component.init();
  await component.load();
  component.draft = {
    uuid: 'e-1', type: 'login', folder: null, tags: [], favorite: false,
    name: 'Bank', notes: '', values: {},
    carriedFields: { totp: 'ct:totp' }, keyVersion: 1,
    hasTotp: true, totpInput: null, totpRemoved: true,
    entryVersion: 1, isNew: false, storedSig: 'sig', openedAt: '2026-08-28',
  };
  await component.saveEntry();
  assert.ok(!('totp' in written[0].fields), 'a removed key must not be carried');
});

test('an untouched key is carried through an edit', async () => {
  const written = [];
  const { component } = browser({
    api: {
      listEntries: listingOf(entryWith('e-1', { fields: TOTP_FIELD })),
      updateEntry: async (uuid, body) => { written.push(body); return {}; },
    },
  });
  component.init();
  await component.load();
  component.draft = {
    uuid: 'e-1', type: 'login', folder: null, tags: [], favorite: false,
    name: 'Renamed', notes: '', values: {},
    carriedFields: { totp: 'ct:totp' }, keyVersion: 1,
    hasTotp: true, totpInput: null, totpRemoved: false,
    entryVersion: 1, isNew: false, storedSig: 'sig', openedAt: '2026-08-28',
  };
  await component.saveEntry();
  assert.equal(written[0].fields.totp, 'ct:totp');
});

test('a type that declares no authenticator key is not offered one', () => {
  // formFields() filters on the type's schema; this control did not ask at
  // all, so any future type would be offered a key its schema never declares
  // - and the write path would seal it.
  const { component } = browser();
  component.init();
  component.newEntry('login');
  assert.equal(component.totpFieldState(), 'unsupported');
});

test('the three states of the key control are exclusive', () => {
  const { component } = typed();
  component.init();
  component.draft = { type: 'login', hasTotp: false, totpInput: null, totpRemoved: false };
  assert.equal(component.totpFieldState(), 'none');
  component.draft = { type: 'login', hasTotp: true, totpInput: null, totpRemoved: false };
  assert.equal(component.totpFieldState(), 'set');
  component.startTotpEntry();
  assert.equal(component.totpFieldState(), 'editing');
  component.cancelTotpEntry();
  assert.equal(component.totpFieldState(), 'set');
  component.removeTotp();
  assert.equal(component.totpFieldState(), 'none');
});

test('cancelling an add after a remove does not bring the key back', async () => {
  // Cancel returns to whatever state Add was clicked from. Clearing the
  // removal on the way in made it return to `set` instead, and the save that
  // followed carried the ciphertext through as if Remove had never happened.
  const written = [];
  const { component } = typed({
    api: {
      listEntries: listingOf(entryWith('e-1', { fields: TOTP_FIELD })),
      updateEntry: async (uuid, body) => { written.push(body); return {}; },
    },
  });
  component.init();
  await component.load();
  component.draft = {
    uuid: 'e-1', type: 'login', folder: null, tags: [], favorite: false,
    name: 'Bank', notes: '', values: {},
    carriedFields: { totp: 'ct:totp' }, keyVersion: 1,
    hasTotp: true, totpInput: null, totpRemoved: false,
    entryVersion: 1, isNew: false, storedSig: 'sig', openedAt: '2026-08-28',
  };
  assert.equal(component.totpFieldState(), 'set');
  component.removeTotp();
  assert.equal(component.totpFieldState(), 'none');
  component.startTotpEntry();
  assert.equal(component.totpFieldState(), 'editing');
  component.cancelTotpEntry();
  assert.equal(component.totpFieldState(), 'none', 'the removal survives the cancel');
  await component.saveEntry();
  assert.ok(!('totp' in written[0].fields), 'and the write still drops the key');
});

test('typing a key after a remove seals the new one', async () => {
  const written = [];
  const { component } = typed({
    api: {
      listEntries: listingOf(entryWith('e-1', { fields: TOTP_FIELD })),
      updateEntry: async (uuid, body) => { written.push(body); return {}; },
    },
    crypto: {
      normalizeTotpInput: (text) => 'otpauth://totp/Bank?secret=' + text,
      // Seals to its own plaintext, so the test reads which value was sealed.
      seal: async (key, plaintext) => plaintext,
      toBase64Url: (value) => new TextDecoder().decode(value),
    },
  });
  component.init();
  await component.load();
  component.draft = {
    uuid: 'e-1', type: 'login', folder: null, tags: [], favorite: false,
    name: 'Bank', notes: '', values: {},
    carriedFields: { totp: 'ct:totp' }, keyVersion: 1,
    hasTotp: true, totpInput: null, totpRemoved: false,
    entryVersion: 1, isNew: false, storedSig: 'sig', openedAt: '2026-08-28',
  };
  component.removeTotp();
  component.startTotpEntry();
  component.draft.totpInput = 'JBSWY3DPEHPK3PXP';
  await component.saveEntry();
  assert.equal(
    written[0].fields.totp, 'otpauth://totp/Bank?secret=JBSWY3DPEHPK3PXP',
    'a typed key wins over the removal that preceded it'
  );
});

test('a malformed key is refused with a message rather than saved', async () => {
  const written = [];
  const { component } = browser({
    api: {
      listEntries: listingOf(entryWith('e-1')),
      updateEntry: async (uuid, body) => { written.push(body); return {}; },
    },
    crypto: {
      normalizeTotpInput: () => { throw new Error('illegal base32 character !'); },
    },
  });
  component.init();
  await component.load();
  component.draft = {
    uuid: 'e-1', type: 'login', folder: null, tags: [], favorite: false,
    name: 'Bank', notes: '', values: {}, carriedFields: {}, keyVersion: 1,
    hasTotp: false, totpInput: 'nope!', totpRemoved: false,
    entryVersion: 1, isNew: false, storedSig: 'sig', openedAt: '2026-08-28',
  };
  await component.saveEntry();
  assert.equal(written.length, 0, 'nothing is written');
  assert.match(component.error, /authenticator/i);
  assert.ok(component.draft, 'the dialog stays open on the value the user typed');
});

test('saving a new entry posts, saving an edit puts', async () => {
  const calls = [];
  const { component } = typed({
    api: {
      listEntries: async () => [entryWith('e-1')],
      createEntry: async (body) => { calls.push(['post', body]); return {}; },
      updateEntry: async (uuid, body) => { calls.push(['put:' + uuid, body]); return {}; },
    },
  });
  component.init();
  await component.load();

  component.newEntry('login');
  component.draft.name = 'Fresh';
  await component.saveEntry();
  assert.equal(calls[0][0], 'post');
  // A new entry names itself and its vault; an edit is addressed by its URL.
  assert.equal(calls[0][1].uuid, 'entry-uuid');
  assert.equal(calls[0][1].vault, VAULT_UUID);

  await component.editEntry(component.entries[0]);
  await component.saveEntry();
  assert.equal(calls[1][0], 'put:e-1');
  assert.equal('uuid' in calls[1][1], false);
  assert.equal('vault' in calls[1][1], false);
});

test('the saved body carries every signed field', async () => {
  const calls = [];
  const { component } = typed({
    api: { createEntry: async (body) => { calls.push(body); return {}; } },
  });
  component.init();
  await component.load();
  component.newEntry('login');
  component.draft.name = 'Fresh';
  component.draft.values.username = 'jc';
  await component.saveEntry();
  const body = calls[0];
  assert.deepStrictEqual(Object.keys(body).sort(), [
    'encrypted_name',
    'encrypted_notes',
    'fields',
    'is_favorite',
    'metadata_sig',
    'tags',
    'type',
    'uuid',
    'vault',
  ].concat(['folder']).sort());
});

test('an entry with no name is never written', async () => {
  // The name is the only thing a listing shows; one without is a row the user
  // cannot tell from another.
  const calls = [];
  const { component } = typed({
    api: { createEntry: async (body) => { calls.push(body); return {}; } },
  });
  component.init();
  await component.load();
  component.newEntry('login');
  component.draft.name = '   ';
  await component.saveEntry();
  assert.deepStrictEqual(Array.from(calls), []);
});

test('a lock closes the form and writes nothing', async () => {
  const listeners = [];
  const { component } = typed({ session: { onLock: (cb) => listeners.push(cb) } });
  component.init();
  await component.load();
  component.newEntry('login');
  listeners.forEach((callback) => callback());
  assert.strictEqual(component.draft, null);
});

// --- copying a secret ------------------------------------------------------

test('copying a password opens that field and nothing else', async () => {
  const { component, opened, copied } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_password] }),
    },
  });
  component.init();
  await component.load();
  const beforeCopy = opened.length;
  await component.runAction(ACTION.copy_password, component.entries[0]);
  assert.deepStrictEqual(opened.slice(beforeCopy), ['e-1|password']);
  assert.deepStrictEqual(Array.from(copied), ['open:e-1|password']);
  // Opened, handed over, dropped: it never lands in component state.
  assert.ok(!('password' in component.entries[0]));
});

test('an action the registry did not offer is refused even from a stale menu', async () => {
  const { component, copied } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
    },
  });
  component.init();
  await component.load();
  await component.runAction(ACTION.copy_password, component.entries[0]);
  assert.deepStrictEqual(Array.from(copied), []);
});

test('a stored address that is not a web address is never opened', async () => {
  // The destination comes out of the vault, so a javascript: or data: value
  // saved there would be a saved address that runs as code on this page.
  const { component, visited } = browser({
    api: {
      listEntries: async () => [
              Object.assign(entryWith('e-1'), {
                fields: { uri: 'ct' },
              }),
            ],
      fetchEntryActions: async () => ({ 'e-1': [{ id: 'open_uri', bulk: false }] }),
    },
    crypto: {
      open: async () => new TextEncoder().encode('javascript:alert(1)'),
    },
  });
  component.init();
  await component.load();
  await component.runAction({ id: 'open_uri' }, component.entries[0]);
  assert.deepStrictEqual(Array.from(visited), []);
  assert.match(component.error, /web address/i);
});

test('the address opened is the one that was checked', async () => {
  // Handed over as written, `https:example.org` would resolve against this page.
  for (const [stored, opened] of [
    ['https://example.org/a?b=1', 'https://example.org/a?b=1'],
    ['HTTP://example.org', 'http://example.org/'],
    ['https:example.org', 'https://example.org/'],
  ]) {
    const { component, visited } = browser({
      api: {
        listEntries: async () => [Object.assign(entryWith('e-1'), { fields: { uri: 'ct' } })],
        fetchEntryActions: async () => ({ 'e-1': [{ id: 'open_uri', bulk: false }] }),
      },
      crypto: { open: async () => new TextEncoder().encode(stored) },
    });
    component.init();
    await component.load();
    await component.runAction({ id: 'open_uri' }, component.entries[0]);
    assert.deepStrictEqual(Array.from(visited), [opened]);
  }
});

test('a lock takes the secret back off the clipboard', async () => {
  const listeners = [];
  const { component, copied } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.copy_password] }),
    },
    session: { onLock: (callback) => listeners.push(callback) },
  });
  component.init();
  await component.load();
  await component.runAction(ACTION.copy_password, component.entries[0]);
  listeners.forEach((callback) => callback());
  await settle();
  // The last write wins, and it is the empty one.
  assert.equal(copied[copied.length - 1], '');
});

// --- the trash -------------------------------------------------------------

const TRASH_ACTIONS = {
  restore: { id: 'restore', label: 'Restore', icon: 'undo-2', bulk: true, css_class: '' },
  delete_forever: {
    id: 'delete_forever', label: 'Delete permanently', icon: 'trash-2',
    bulk: true, css_class: 'text-error',
  },
};

function trashed(uuid) {
  return Object.assign(entryRow(uuid), { deleted_at: '2026-08-28T09:00:00Z' });
}

test('the trash lists only the rows the server marked deleted', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      listTrash: async () => [trashed('e-2')],
    },
  });
  component.init();
  await component.load();
  component.setView('trash');
  assert.deepStrictEqual(
    Array.from(component.visibleEntries(), (entry) => entry.uuid),
    ['e-2'],
  );
  // A folder is never in the trash: deleting one is immediate and composite.
  assert.deepStrictEqual(Array.from(component.visibleFolders()), []);
});

test('restoring sends no signature and asks for nothing', async () => {
  // deleted_at is outside the signed payload, so there is nothing to re-sign
  // and nothing to verify - which is also what makes it idempotent.
  const calls = [];
  const { component } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [trashed('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [TRASH_ACTIONS.restore] }),
      batchEntries: async (action, uuids) => { calls.push([action, ...uuids]); return []; },
    },
  });
  component.init();
  await component.load();
  component.setView('trash');
  await component.runAction(TRASH_ACTIONS.restore, component.entries[0]);
  assert.deepStrictEqual(calls, [['restore', 'e-1']]);
});

test('destroying an entry asks first, and a refusal writes nothing', async () => {
  const calls = [];
  const { component } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [trashed('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [TRASH_ACTIONS.delete_forever] }),
      batchEntries: async (action, uuids) => { calls.push([action, ...uuids]); return null; },
    },
  });
  component.init();
  await component.load();
  component.setView('trash');

  component.confirm = async () => false;
  await component.runAction(TRASH_ACTIONS.delete_forever, component.entries[0]);
  assert.deepStrictEqual(calls, []);

  component.confirm = async () => true;
  await component.runAction(TRASH_ACTIONS.delete_forever, component.entries[0]);
  assert.deepStrictEqual(calls, [['delete', 'e-1']]);
});

test('trashing an entry is a trash action, not a rewrite', async () => {
  const calls = [];
  const resigned = () => { throw new Error('the trash must not re-sign'); };
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.trash] }),
      batchEntries: async (action, uuids) => { calls.push([action, ...uuids]); return []; },
      updateEntry: resigned,
      patchEntry: resigned,
    },
  });
  component.init();
  await component.load();
  await component.runAction(ACTION.trash, component.entries[0]);
  assert.deepStrictEqual(calls, [['trash', 'e-1']]);
});

test('a bulk action runs over every selected row', async () => {
  const calls = [];
  let asked = 0;
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1'), entryWith('e-2')],
      fetchEntryActions: async () => ({
        'e-1': [ACTION.trash],
        'e-2': [ACTION.trash],
      }),
      batchEntries: async (action, uuids) => { calls.push(...uuids); return []; },
    },
  });
  component.init();
  await component.load();
  component.confirm = async () => { asked += 1; return true; };
  component.toggleSelection('e-1');
  component.toggleSelection('e-2');
  await component.runBulkAction(ACTION.trash);
  assert.deepStrictEqual(Array.from(calls).sort(), ['e-1', 'e-2']);
  // The trash is reversible, so it does not stop and ask. Asking about a
  // reversible thing is what teaches people to click through the question
  // that matters.
  assert.equal(asked, 0);
});

test('destroying a batch asks once, and sends one request', async () => {
  // Two claims in one walk: the question is put to the user once for the
  // whole selection - one confirmation per row trains people to click
  // through them - and the selection leaves as a single request, because a
  // loop of N can half-happen and then has nothing true to report.
  const calls = [];
  let requests = 0;
  let asked = 0;
  const { component } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [trashed('e-1'), trashed('e-2')],
      fetchEntryActions: async () => ({
        'e-1': [TRASH_ACTIONS.delete_forever],
        'e-2': [TRASH_ACTIONS.delete_forever],
      }),
      batchEntries: async (action, uuids) => {
        requests += 1;
        calls.push(...uuids);
        return null;
      },
    },
  });
  component.init();
  await component.load();
  component.setView('trash');
  component.confirm = async () => { asked += 1; return true; };
  component.toggleSelection('e-1');
  component.toggleSelection('e-2');
  await component.runBulkAction(TRASH_ACTIONS.delete_forever);
  assert.deepStrictEqual(Array.from(calls).sort(), ['e-1', 'e-2']);
  assert.equal(requests, 1);
  assert.equal(asked, 1);
});

test('a bulk action stops at the first refusal rather than half-finishing quietly', async () => {
  // A favourite is written row by row, so this is where a batch can stop
  // half-way: the rows after the refused one are left as they were.
  const calls = [];
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1'), entryWith('e-2')],
      fetchEntryActions: async () => ({
        'e-1': [ACTION.favorite],
        'e-2': [ACTION.favorite],
      }),
      patchEntry: async (uuid) => {
        calls.push(uuid);
        throw new Error('refused');
      },
    },
  });
  component.init();
  await component.load();
  component.toggleSelection('e-1');
  component.toggleSelection('e-2');
  await component.runBulkAction(ACTION.favorite);
  assert.deepStrictEqual(Array.from(calls), ['e-1']);
  assert.match(component.error, /could not/i);
});

test('a refused trash of a selection says so, and is sent once', async () => {
  // The batch lands whole or not at all, so there is no row to carry on with.
  let requests = 0;
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1'), entryWith('e-2')],
      fetchEntryActions: async () => ({
        'e-1': [ACTION.trash],
        'e-2': [ACTION.trash],
      }),
      batchEntries: async () => { requests += 1; throw new Error('refused'); },
    },
  });
  component.init();
  await component.load();
  component.toggleSelection('e-1');
  component.toggleSelection('e-2');
  await component.runBulkAction(ACTION.trash);
  assert.equal(requests, 1);
  assert.match(component.error, /could not/i);
});

// --- dropping a tag or a folder from the browser ---------------------------

test('deleting a tag sends the re-signed carriers in the one removal request', async () => {
  const calls = [];
  const { component } = browser({
    api: {
      listTags: async () => [
        { uuid: 't-1', vault: VAULT_UUID, encrypted_name: 'ct', color: '#3b82f6', metadata_sig: 'sig' },
      ],
      listEntries: async () => [entryWith('e-1', { tags: ['t-1'] })],
      patchEntry: async (uuid) => { calls.push('patch:' + uuid); return {}; },
      deleteTags: async (uuids, entries) => {
        calls.push('delete:' + uuids.join('|') + ':' + entries.map((e) => e.uuid).join(','));
        return null;
      },
    },
  });
  component.init();
  await component.load();
  component.confirm = async () => true;
  await component.deleteTag(component.tags[0]);
  assert.deepStrictEqual(Array.from(calls), ['delete:t-1:e-1']);
});

test('a refused confirmation deletes nothing and re-signs nothing', async () => {
  const calls = [];
  const { component } = browser({
    api: {
      listTags: async () => [
        { uuid: 't-1', vault: VAULT_UUID, encrypted_name: 'ct', color: '#3b82f6', metadata_sig: 'sig' },
      ],
      listEntries: async () => [entryWith('e-1', { tags: ['t-1'] })],
      patchEntry: async (uuid) => { calls.push('patch:' + uuid); return {}; },
      deleteTags: async (uuids) => { calls.push('delete:' + uuids.join('|')); return null; },
    },
  });
  component.init();
  await component.load();
  component.confirm = async () => false;
  await component.deleteTag(component.tags[0]);
  assert.deepStrictEqual(Array.from(calls), []);
});

test('a folder deletion carries its entries, trashed ones included', async () => {
  const bodies = [];
  const { component } = browser({
    api: {
      listFolders: async () => [
        { uuid: 'f-1', vault: VAULT_UUID, parent: null, position: 0,
          encrypted_name: 'ct', metadata_sig: 'sig' },
      ],
      listEntries: async () => [entryWith('e-1', { folder: 'f-1' })],
      listTrash: async () => [entryWith('e-2', { folder: 'f-1', deleted_at: '2026-08-01' })],
      deleteFolders: async (uuids, entries) => {
        bodies.push([Array.from(uuids), entries]);
        return null;
      },
    },
  });
  component.init();
  await component.load();
  component.confirm = async () => true;
  await component.deleteFolder(component.folders[0]);
  assert.deepStrictEqual(bodies[0][0], ['f-1']);
  assert.deepStrictEqual(Array.from(bodies[0][1], (item) => item.uuid).sort(), [
    'e-1',
    'e-2',
  ]);
});

test('a confirmation carries its own question rather than the default one', async () => {
  // AppDialog.confirm destructures its argument. Handed a string it leaves
  // every field on its default, and the user is asked "Are you sure?" about
  // an entry they are about to destroy.
  const asked = [];
  const { component, ctx } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [trashed('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [TRASH_ACTIONS.delete_forever] }),
      batchEntries: async () => null,
    },
  });
  ctx.AppDialog = {
    confirm: async (options) => { asked.push(options); return true; },
  };
  component.init();
  await component.load();
  component.setView('trash');
  await component.runAction(TRASH_ACTIONS.delete_forever, component.entries[0]);
  assert.equal(asked.length, 1);
  assert.match(asked[0].message, /permanently delete this entry/i);
  assert.equal(asked[0].okClass, 'btn-error');
});

test('a dialog that says no stops the action', async () => {
  const purged = [];
  const { component, ctx } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [trashed('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [TRASH_ACTIONS.delete_forever] }),
      batchEntries: async (action, uuids) => { purged.push(...uuids); return null; },
    },
  });
  ctx.AppDialog = { confirm: async () => false };
  component.init();
  await component.load();
  component.setView('trash');
  await component.runAction(TRASH_ACTIONS.delete_forever, component.entries[0]);
  assert.deepStrictEqual(Array.from(purged), []);
});

// A trash of one, its question left open until the test answers it.
async function askedInTrash() {
  const sent = [];
  const questions = [];
  const { component, ctx } = browser({
    api: {
      listTrash: async () => [trashed('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [TRASH_ACTIONS.delete_forever] }),
      batchEntries: async (action, uuids) => { sent.push(...uuids); return null; },
      emptyTrash: async (uuid) => { sent.push(uuid); return null; },
    },
  });
  ctx.AppDialog = {
    confirm: (options) => new Promise((resolve) => {
      questions.push({ signal: options.signal, answer: resolve });
    }),
  };
  component.init();
  await component.load();
  component.setView('trash');
  return { component, ctx, sent, questions };
}

const DESTRUCTIONS = {
  'one entry': (component) =>
    component.runAction(TRASH_ACTIONS.delete_forever, component.entries[0]),
  'the whole trash': (component) => component.emptyTrash(),
};

test('a lock withdraws the question, and a yes that still comes destroys nothing', async () => {
  for (const [name, destroy] of Object.entries(DESTRUCTIONS)) {
    const { component, sent, questions } = await askedInTrash();
    const running = destroy(component);
    assert.equal(questions[0].signal.aborted, false, name);

    component.onLocked();
    assert.equal(questions[0].signal.aborted, true, name);
    // The session stub stays open, as after a second unlock: a yes from
    // before the lock is worth nothing in the session that follows.
    questions[0].answer(true);
    await running;

    assert.deepStrictEqual(sent, [], name);
    assert.equal(component.error, '', name);
  }
});

test('a question asked after an unlock is answered as usual', async () => {
  const { component, sent, questions } = await askedInTrash();
  component.onLocked();
  await component.load();
  component.setView('trash');

  const running = component.emptyTrash();
  questions[0].answer(true);
  await running;

  assert.deepStrictEqual(sent, [VAULT_UUID]);
});

test('without the dialog script nothing is destroyed, and the page says why', async () => {
  for (const [name, destroy] of Object.entries(DESTRUCTIONS)) {
    const { component, ctx, sent } = await askedInTrash();
    delete ctx.AppDialog;
    await destroy(component);
    assert.deepStrictEqual(sent, [], name);
    assert.match(component.error, /nothing was done/, name);
  }
});

// --- a row that does not verify -------------------------------------------

test('an entry whose signature fails is counted and never rendered', async () => {
  const opens = [];
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1'), entryWith('e-2')],
    },
    session: {
      verifyRecord: async (payload, sig) => {
        if (payload.entry_uuid === 'e-1') throw new Error('forged');
      },
    },
    crypto: {
      open: async (key, ciphertext, ad) => {
        opens.push(ad);
        return new TextEncoder().encode('open:' + ad);
      },
    },
  });
  component.init();
  await component.load();

  assert.deepStrictEqual(
    Array.from(component.visibleEntries(), (entry) => entry.uuid),
    ['e-2'],
  );
  assert.equal(component.tamperedCount, 1);
  // Not one field of the failed row was opened - not even its name, and
  // certainly not under a second associated-data string to see if that one
  // checks out.
  assert.ok(!opens.some((ad) => String(ad).startsWith('e-1|')));
});

test('a failed row is invisible to every listing, not just the current one', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      listTrash: async () => [Object.assign(entryWith('e-2'), { deleted_at: '2026-08-01' })],
    },
    session: { verifyRecord: async () => { throw new Error('forged'); } },
  });
  component.init();
  await component.load();
  for (const view of ['all', 'favorites', 'trash']) {
    component.setView(view);
    assert.deepStrictEqual(Array.from(component.visibleEntries()), [], view);
  }
  assert.equal(component.tamperedCount, 2);
});

test('a lock in the middle of a listing is not reported as tampering', async () => {
  // The two fail the same way, and the tamper message is the one the user is
  // told to act on rather than retry. An idle timeout must never wear it.
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
    },
    session: {
      verifyRecord: async () => {
        const error = new Error('locked');
        error.reason = 'locked';
        throw error;
      },
    },
  });
  component.init();
  await component.load();
  assert.equal(component.tamperedCount, 0);
  assert.equal(component.error, '');
});

test('a new folder is positioned among its siblings, not among all folders', async () => {
  // position orders siblings. Counting the whole tree would put every new
  // folder last in its own level and grow without meaning.
  const { component } = browser({
    api: {
      listFolders: async () => [
        { uuid: 'f-1', vault: VAULT_UUID, parent: null, position: 0,
          encrypted_name: 'ct', metadata_sig: 'sig' },
        { uuid: 'f-2', vault: VAULT_UUID, parent: 'f-1', position: 0,
          encrypted_name: 'ct', metadata_sig: 'sig' },
        { uuid: 'f-3', vault: VAULT_UUID, parent: 'f-1', position: 1,
          encrypted_name: 'ct', metadata_sig: 'sig' },
      ],
    },
  });
  component.init();
  await component.load();
  component.openFolder('f-1');
  component.newFolder();
  assert.equal(component.folderDraft.parent, 'f-1');
  assert.equal(component.folderDraft.position, 2);
});

test('a refresh shuts a menu that was still open', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
    },
  });
  component.init();
  await component.load();
  await component.openMenu({ clientX: 0, clientY: 0 }, component.entries[0]);
  assert.equal(component.menu.open, true);
  await component.refresh();
  assert.equal(component.menu.open, false);
});

test('a field that will not open leaves the form shut and says so', async () => {
  // An unhandled rejection out of a click handler would leave no dialog and
  // no message - the user would press Edit and watch nothing happen.
  // The listing opens the name and the login too, so the failure starts only
  // once the row is listed: a row that cannot be opened at load is rejected.
  let listed = false;
  const { component } = typed({
    api: {
      listEntries: async () => [entryWith('e-1')],
    },
    crypto: {
      open: async (key, ciphertext, ad) => {
        if (listed) throw new Error('cannot open');
        return new TextEncoder().encode('open:' + ad);
      },
    },
  });
  component.init();
  await component.load();
  listed = true;
  await component.editEntry({
    uuid: 'e-1', type: 'login', fieldIds: ['username'], tags: [],
  });
  assert.strictEqual(component.draft, null);
  assert.match(component.error, /could not be opened/i);
});

test('renaming a folder updates it, and keeps where it sits in the tree', async () => {
  // The signature covers the parent and the position too: a rename sends the
  // name alone, and signs the place the folder is stored at. Signing any
  // other would be refused, and sending one would move the folder.
  const written = [];
  const created = [];
  const signed = [];
  const { component } = browser({
    session: { sign: async (payload) => { signed.push(payload); return 'signature'; } },
    api: {
      listFolders: async () => [
        {
          uuid: 'f-1',
          vault: VAULT_UUID,
          parent: 'f-parent',
          position: 3,
          encrypted_name: 'ct',
          metadata_sig: 'sig',
        },
      ],
      updateFolder: async (uuid, body) => { written.push([uuid, body]); return body; },
      createFolder: async (body) => { created.push(body); return body; },
    },
  });
  component.init();
  await component.load();
  component.renameFolder(component.folders[0]);
  assert.equal(component.folderDraft.existing, true);
  component.folderDraft.name = 'Bills';
  await component.saveFolder();
  assert.equal(created.length, 0, 'a rename must not create a second folder');
  assert.equal(written.length, 1);
  assert.equal(written[0][0], 'f-1');
  assert.deepStrictEqual(
    Object.keys(written[0][1]).sort(), ['encrypted_name', 'expected_sig', 'metadata_sig'],
  );
  assert.equal(written[0][1].expected_sig, 'sig');
  assert.equal(signed.length, 1);
  assert.equal(signed[0].parent_uuid, 'f-parent');
  assert.equal(signed[0].position, 3);
  assert.equal(signed[0].encrypted_name, written[0][1].encrypted_name);
});

// A folder as the listing answers it, and a browser renaming it while the
// listing changes behind the open dialog.
function renamingUnderAReload(reloaded) {
  const written = [];
  let folder = {
    uuid: 'f-1', vault: VAULT_UUID, parent: null, position: 0,
    encrypted_name: 'ct', metadata_sig: 'sig', updated_at: '2026-08-28T10:00:00Z',
  };
  const { component } = browser({
    api: {
      listFolders: async () => [folder],
      updateFolder: async (uuid, body) => { written.push(body); return body; },
    },
  });
  return {
    component,
    written,
    async run() {
      component.init();
      await component.load();
      component.renameFolder(component.folders[0]);
      component.folderDraft.name = 'Bills';
      folder = Object.assign({}, folder, reloaded);
      await component.load();
      // The reload closes nothing: the draft is the same one the dialog opened.
      await component.saveFolder();
    },
  };
}

test('a folder a migration pass re-signed behind the dialog is renamed against its new signature', async () => {
  // The pass rewrites the ciphertext and the signature and never moves the
  // date: nothing the user sees changed, and the save must not be refused.
  const { run, written, component } = renamingUnderAReload({ metadata_sig: 'sig-after-the-pass' });
  await run();
  assert.equal(written.length, 1);
  assert.equal(written[0].expected_sig, 'sig-after-the-pass');
  assert.equal(component.error, '');
});

test('a folder edited from elsewhere behind the dialog is not written over', async () => {
  // The save names the signature the listing holds now, so the server would
  // accept it: the name typed here would replace the one set elsewhere.
  const { run, written, component } = renamingUnderAReload({
    encrypted_name: 'ct:renamed-elsewhere',
    metadata_sig: 'sig-elsewhere',
    updated_at: '2026-08-28T10:05:00Z',
  });
  await run();
  assert.equal(written.length, 0);
  assert.match(component.error, /changed since it was opened/);
});

test('an entry edited from elsewhere behind the dialog is not written over', async () => {
  const written = [];
  let row = entryWith('e-1');
  const { component } = browser({
    api: {
      listEntries: async () => [row],
      updateEntry: async (uuid, body) => { written.push(body); return {}; },
    },
  });
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  component.draft.name = 'Typed here';
  row = Object.assign({}, row, { metadata_sig: 'sig-elsewhere', updated_at: '2026-08-29' });
  await component.load();
  await component.saveEntry();
  assert.equal(written.length, 0);
  assert.match(component.error, /changed since it was opened/);
});

test('an entry a migration pass re-signed behind the dialog is saved against its new signature', async () => {
  const built = [];
  let row = entryWith('e-1');
  const { component, ctx } = browser({
    api: {
      listEntries: async () => [row],
      updateEntry: async () => ({}),
    },
  });
  ctx.buildEntryWriteRequest = async (session, vault, draft) => { built.push(draft); return {}; };
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  component.draft.name = 'Typed here';
  row = Object.assign({}, row, { metadata_sig: 'sig-after-the-pass' });
  await component.load();
  await component.saveEntry();
  assert.equal(built.length, 1);
  assert.equal(built[0].storedSig, 'sig-after-the-pass');
});

test('a new folder is still created rather than updated', async () => {
  const written = [];
  const created = [];
  const { component } = browser({
    api: {
      updateFolder: async (uuid, body) => { written.push(body); return body; },
      createFolder: async (body) => { created.push(body); return body; },
    },
  });
  component.init();
  await component.load();
  component.newFolder();
  component.folderDraft.name = 'Travel';
  await component.saveFolder();
  assert.equal(written.length, 0);
  assert.equal(created.length, 1);
});

test('an action the client cannot carry out is never put in the menu', async () => {
  // A server ahead of this page offers an id nothing here can run. A row
  // that does nothing when clicked is worse than one that is not there.
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({
        'e-1': [
          { id: 'edit', label: 'Edit', icon: 'pen', category: 'edit' },
          { id: 'move', label: 'Move to folder', icon: 'folder', category: 'organize', bulk: true },
          { id: 'archive', label: 'Archive', icon: 'archive', category: 'organize', bulk: true },
        ],
      }),
    },
  });
  component.init();
  await component.load();
  assert.deepStrictEqual(
    component.actionsFor(component.entries[0]).map((a) => a.id),
    ['edit', 'move']
  );
  component.selected = ['e-1'];
  assert.deepStrictEqual(component.bulkActions().map((a) => a.id), ['move']);
});

test('favouriting an entry re-signs the record instead of asking for a flag', async () => {
  // is_favorite is inside the signed payload, so there is no endpoint that
  // flips it: the whole record is signed again, and the flag travels with
  // that signature and nothing else of the entry.
  const written = [];
  const signed = [];
  const { component } = browser({
    session: { sign: async (payload) => { signed.push(payload); return 'signature'; } },
    api: {
      listEntries: async () => [entryWith('e-1')],
      fetchEntryActions: async () => ({
        'e-1': [{ id: 'favorite', label: 'Add to favourites', icon: 'star', category: 'organize', bulk: true }],
      }),
      patchEntry: async (uuid, body) => { written.push([uuid, body]); return body; },
      updateEntry: async () => { throw new Error('a favourite must not replace the whole entry'); },
    },
  });
  component.init();
  await component.load();
  await component.runAction({ id: 'favorite' }, component.entries[0]);
  assert.equal(written.length, 1);
  assert.equal(written[0][0], 'e-1');
  assert.deepStrictEqual(
    { ...written[0][1] },
    {
      is_favorite: true,
      expected_sig: component.rowFor('e-1').metadata_sig,
      metadata_sig: 'signature',
    },
  );
  assert.equal(signed[0].is_favorite, true);
  assert.equal(signed[0].encrypted_name, 'ct:name');
  assert.deepStrictEqual(
    { ...signed[0].fields }, { username: 'ct:username', password: 'ct:password' },
  );
});

test('the bulk bar unfavourites every selected row', async () => {
  const written = [];
  const { component } = browser({
    api: {
      listEntries: async () => [
              { ...entryWith('e-1'), is_favorite: true },
              { ...entryWith('e-2'), is_favorite: true },
            ],
      fetchEntryActions: async () => ({
        'e-1': [{ id: 'unfavorite', label: 'Remove', icon: 'star-off', category: 'organize', bulk: true }],
        'e-2': [{ id: 'unfavorite', label: 'Remove', icon: 'star-off', category: 'organize', bulk: true }],
      }),
      patchEntry: async (uuid, body) => { written.push([uuid, body.is_favorite]); return body; },
    },
  });
  component.init();
  await component.load();
  component.selected = ['e-1', 'e-2'];
  await component.runBulkAction({ id: 'unfavorite' });
  assert.deepStrictEqual(Array.from(written), [['e-1', false], ['e-2', false]]);
});

test('a tag is created with its name sealed and the record signed', async () => {
  // The section that lists tags was the only place one could be missing from,
  // and until now the only place they could not be made.
  const posted = [];
  const { component } = browser({
    api: { createTag: async (body) => { posted.push(body); return body; } },
  });
  component.init();
  await component.load();
  component.newTag();
  assert.equal(component.tagDraft.color, '#ef4444', 'a real colour, not "None"');
  component.tagDraft.name = '  Banking  ';
  await component.saveTag();
  assert.equal(posted.length, 1);
  assert.equal(posted[0].vault, VAULT_UUID);
  assert.equal(posted[0].color, '#ef4444');
  assert.equal(posted[0].metadata_sig, 'signature');
  assert.equal(posted[0].encrypted_name, 'b64');
  assert.equal(component.tagDraft, null);
});

test('a tag with no colour is written as neutral, not as an empty string', async () => {
  // The palette's "None" is '', which the column's vocabulary does not
  // include: the write would come back 400.
  const posted = [];
  const { component } = browser({
    api: { createTag: async (body) => { posted.push(body); return body; } },
  });
  component.init();
  await component.load();
  component.newTag();
  component.tagDraft.name = 'Plain';
  component.tagDraft.color = '';
  await component.saveTag();
  assert.equal(posted[0].color, 'neutral');
});

test('a nameless tag is never written', async () => {
  const posted = [];
  const { component } = browser({
    api: { createTag: async (body) => { posted.push(body); return body; } },
  });
  component.init();
  await component.load();
  component.newTag();
  component.tagDraft.name = '   ';
  await component.saveTag();
  assert.equal(posted.length, 0);
  assert.notEqual(component.tagDraft, null, 'the dialog stays open to be corrected');
});

// --- landing on /vault, with no uuid in the page ----------------------------
//
// The listing used to answer here. Without it the controller has to choose,
// and it can only choose after the unlock: before that every name is a
// ciphertext and no key exists.

const FAV_UUID = '01a051b9-0000-7000-8000-0000000000fa';

function favouriteRow() {
  return Object.assign(vaultRow(FAV_UUID, 'Work'), { is_favorite: true });
}

test('with no uuid the browser opens the vault last seen on this device', async () => {
  const { component, ctx } = browser({
    data: { 'vault-uuid': null },
    vaults: [favouriteRow(), vaultRow(VAULT_UUID, 'Personal')],
  });
  ctx.localStorage.setItem('vault.lastVault', VAULT_UUID);
  component.init();
  await component.load();
  assert.equal(component.openVault && component.openVault.uuid, VAULT_UUID);
  assert.equal(component.missing, false);
});

test('a remembered vault that no longer exists falls back to the favourite', async () => {
  const { component, ctx } = browser({
    data: { 'vault-uuid': null },
    vaults: [vaultRow(VAULT_UUID, 'Personal'), favouriteRow()],
  });
  ctx.localStorage.setItem('vault.lastVault', 'a-vault-deleted-elsewhere');
  component.init();
  await component.load();
  // Nothing is out of reach - the pointer was stale, which is not a failure
  // worth a banner.
  assert.equal(component.openVault && component.openVault.uuid, FAV_UUID);
  assert.equal(component.missing, false);
});

test('with nothing remembered and no favourite it opens the first vault', async () => {
  const { component } = browser({
    data: { 'vault-uuid': null },
    vaults: [vaultRow('v-9', 'Only'), vaultRow('v-10', 'Second')],
  });
  component.init();
  await component.load();
  assert.equal(component.openVault && component.openVault.uuid, 'v-9');
});

test('an account with no vault lands on the empty state, not on an error', async () => {
  const { component } = browser({ data: { 'vault-uuid': null }, vaults: [] });
  component.init();
  await component.load();
  assert.equal(component.openVault, null);
  assert.equal(component.missing, false, 'no vault is not the same as one out of reach');
  assert.equal(component.error, '');
});

test('a uuid in the page still wins over what the device remembers', async () => {
  const { component, ctx } = browser({
    vaults: [vaultRow(VAULT_UUID, 'Personal'), favouriteRow()],
  });
  ctx.localStorage.setItem('vault.lastVault', FAV_UUID);
  component.init();
  await component.load();
  assert.equal(component.openVault.uuid, VAULT_UUID);
});

test('opening a vault records it as the one to come back to', async () => {
  const { component, ctx } = browser();
  component.init();
  await component.load();
  assert.equal(ctx.localStorage.getItem('vault.lastVault'), VAULT_UUID);
});

test('the uuid reaches the address bar without a navigation', async () => {
  // A rewrite of the entry, never a redirect: a page load would take the
  // closure that holds the keys with it, and the master password with them.
  const { component, history } = browser({ data: { 'vault-uuid': null } });
  component.init();
  await component.load();
  assert.deepStrictEqual(Array.from(history.replaced), ['/vault/' + VAULT_UUID]);
});

test('a vault whose signature is refused is never the one landed on', async () => {
  const { component } = browser({
    data: { 'vault-uuid': null },
    vaults: [forgedVaultRow('v-bad'), vaultRow('v-ok', 'Readable')],
    session: {
      verifyVaultMetadata: async (payload, sig) => {
        if (sig === 'forged') throw new Error('bad signature');
      },
    },
  });
  component.init();
  await component.load();
  assert.equal(component.openVault && component.openVault.uuid, 'v-ok');
});

test('a uuid that names no reachable vault still reports it as missing', async () => {
  // The distinction the landing path must not blur: asked for by name and not
  // found is worth saying; arriving with no name at all is not.
  const { component } = browser({ vaults: [] });
  component.init();
  await component.load();
  assert.equal(component.openVault, null);
  assert.equal(component.missing, true);
});

// --- an account with nothing in it ------------------------------------------

test('with no vault the page offers to create one rather than reporting a failure', async () => {
  const { component } = browser({ data: { 'vault-uuid': null }, vaults: [] });
  component.init();
  await component.load();
  assert.equal(component.hasNoVault(), true);
});

test('a vault out of reach is not the same as having none', async () => {
  // Told apart because the sentences differ: one says somebody else holds it,
  // the other says there is nothing here yet.
  const { component } = browser({ vaults: [] });
  component.init();
  await component.load();
  assert.equal(component.hasNoVault(), false);
  assert.equal(component.missing, true);
});

test('an account whose every vault is refused says so rather than showing nothing', async () => {
  // Landing resolves to none of them, so nothing was routed to and `missing`
  // stays quiet. Without a state of its own the pane would be blank with no
  // sentence in it, which reads as a broken page rather than as broken vaults.
  const { component } = browser({
    data: { 'vault-uuid': null },
    vaults: [forgedVaultRow('v-bad'), forgedVaultRow('v-worse')],
    session: {
      verifyVaultMetadata: async (payload, sig) => {
        if (sig === 'forged') throw new Error('bad signature');
      },
    },
  });
  component.init();
  await component.load();
  assert.equal(component.openVault, null);
  assert.equal(component.missing, false);
  assert.equal(component.hasNoVault(), false);
  assert.equal(component.hasNoOpenableVault(), true);
});

test('vaults written by a newer build are reported as needing a reload, never as refused', async () => {
  // readVault flags a vault whose metadata names an unknown algorithm as
  // unsupported; that is the one state a reload can fix.
  const newerBuild = { name: 'UnsupportedAlgorithmError', axis: 'signature' };
  const refused = forgedVaultRow('v-bad');
  const newer = Object.assign(vaultRow('v-new', 'Newer'), { metadata_sig: 'newer' });
  const newest = Object.assign(vaultRow('v-newest', 'Newest'), { metadata_sig: 'newer' });
  const session = {
    verifyVaultMetadata: async (payload, sig) => {
      if (sig === 'forged') throw new Error('bad signature');
      if (sig === 'newer') throw newerBuild;
    },
  };
  for (const [vaults, reason] of [
    [[newer, newest], 'newer'],
    [[newer, refused], 'mixed'],
    [[refused, forgedVaultRow('v-worse')], 'refused'],
    [[newer, vaultRow('v-ok', 'Readable')], null],
  ]) {
    const { component } = browser({ data: { 'vault-uuid': null }, vaults, session });
    component.init();
    await component.load();
    assert.equal(component.noOpenableVaultReason(), reason, vaults.map((v) => v.uuid).join());
  }
});

test('one readable vault among refused ones is opened, not reported unopenable', async () => {
  const { component } = browser({
    data: { 'vault-uuid': null },
    vaults: [forgedVaultRow('v-bad'), vaultRow('v-ok', 'Readable')],
    session: {
      verifyVaultMetadata: async (payload, sig) => {
        if (sig === 'forged') throw new Error('bad signature');
      },
    },
  });
  component.init();
  await component.load();
  assert.equal(component.hasNoOpenableVault(), false);
});

test('an empty account is offered a vault, not told none opened', async () => {
  const { component } = browser({ data: { 'vault-uuid': null }, vaults: [] });
  component.init();
  await component.load();
  assert.equal(component.hasNoOpenableVault(), false);
  assert.equal(component.hasNoVault(), true);
});

test('a vault that opens is never mistaken for an empty account', async () => {
  const { component } = browser();
  component.init();
  await component.load();
  assert.equal(component.hasNoVault(), false);
});

test('losing the last vault empties the sidebar with the listing', async () => {
  // Caught by looking at the screen, not by a test: the empty state hid the
  // table while the sidebar went on offering the tags and the trash count of
  // the vault that had just been deleted.
  const { component, options } = browser({
    api: {
      listTags: async () => [
        { uuid: 't-1', vault: VAULT_UUID, name: 'ct:Infra', color: '#ef4444',
          metadata_sig: 'sig' },
      ],
    },
  });
  component.init();
  await component.load();
  assert.ok(component.tags.length > 0, 'the vault opened with a tag on screen');

  // The vault is deleted elsewhere, and the reload finds nothing left.
  options.vaults = [];
  component.vaultUuid = null;
  await component.load();
  assert.equal(component.hasNoVault(), true);
  assert.deepStrictEqual(Array.from(component.tags), []);
  assert.deepStrictEqual(Array.from(component.folders), []);
  assert.deepStrictEqual(Array.from(component.entries), []);
  assert.deepStrictEqual(Array.from(component.entryRows), []);
});

test('losing the last vault takes its name out of the address bar', async () => {
  const { component, ctx, options, history } = browser({ data: { 'vault-uuid': null } });
  component.init();
  await component.load();
  assert.deepStrictEqual(Array.from(history.replaced), ['/vault/' + VAULT_UUID]);

  options.vaults = [];
  component.vaultUuid = null;
  await component.load();
  assert.equal(history.replaced[history.replaced.length - 1], '/vault');
  // And the device stops pointing at a vault nobody can open.
  assert.equal(ctx.localStorage.getItem('vault.lastVault'), null);
});

test('switching vault leaves behind the folder the last one was walked into', async () => {
  // Switching used to be a page navigation, which reset the tree for free.
  // It is a load now, so a folder UUID belonging to the vault being left
  // would go on filtering the vault being opened - and folder UUIDs are per
  // vault, so nothing matches and a full vault reads as empty.
  const FOLDER_IN_FIRST = 'folder-1111-7111-8111-111111111111';
  const { component } = browser({
    vaults: [vaultRow(VAULT_UUID, 'Personal'), vaultRow(OTHER_UUID, 'Work')],
    api: {
      listEntries: async (uuid) => {
        return uuid === OTHER_UUID
          ? [Object.assign(entryRow('entry-in-second'), { vault: OTHER_UUID })]
          : [];
      },
    },
  });
  component.init();
  await component.load();

  component.openFolder(FOLDER_IN_FIRST);
  assert.equal(component.folderUuid, FOLDER_IN_FIRST);

  await component.switchVault({ uuid: OTHER_UUID });

  assert.equal(component.folderUuid, null, 'the folder went with the vault it belonged to');
  assert.equal(component.view, 'all');
  assert.equal(component.tagFilter, null);
  assert.equal(
    component.visibleEntries().length,
    1,
    'the opened vault shows its root entry instead of reading as empty',
  );
});

test('a vault whose content fails to load shows nothing of the one left', async () => {
  // Empty trash acts on the open vault: with the rows of the other one still
  // listed, it would destroy a trash the user never saw.
  const trashed = Object.assign(entryRow('entry-in-first'), { deleted_at: '2026-09-20T00:00:00Z' });
  const { component } = browser({
    vaults: [vaultRow(VAULT_UUID, 'Personal'), vaultRow(OTHER_UUID, 'Work')],
    api: {
      listTrash: async (uuid) => {
        if (uuid === OTHER_UUID) throw new Error('500');
        return [trashed];
      },
      fetchEntryActions: async (uuids) =>
        Object.fromEntries(uuids.map((uuid) => [uuid, [{ id: 'delete_forever', bulk: true }]])),
    },
  });
  component.init();
  await component.load();
  component.setView('trash');
  assert.equal(component.canEmptyTrash(), true);

  await component.switchVault({ uuid: OTHER_UUID });
  component.setView('trash');

  assert.equal(component.openVault.uuid, OTHER_UUID);
  assert.notEqual(component.error, '');
  assert.equal(component.trashedRowCount(), 0);
  assert.equal(component.visibleEntries().length, 0);
  assert.equal(component.canEmptyTrash(), false);
});

// --- browser history ---------------------------------------------------------

const FOLDER_A = 'folder-aaaa-7111-8111-111111111111';
const FOLDER_B = 'folder-bbbb-7111-8111-111111111111';

async function openedBrowser(options) {
  const opened = browser(options);
  opened.component.init();
  await opened.component.load();
  return opened;
}

test('every move is a browser history entry carrying identifiers only', async () => {
  const { component, history } = await openedBrowser();

  component.openFolder(FOLDER_A);
  component.setView('trash');

  assert.deepStrictEqual(Array.from(history.pushed), [
    '/vault/' + VAULT_UUID,
    '/vault/' + VAULT_UUID,
  ]);
  // Nothing but identifiers: an entry outlives the lock, so an opened name
  // must never be in one.
  assert.deepStrictEqual(history.nav.state(), {
    vault: { uuid: VAULT_UUID, view: 'trash', folder: null, tag: null, depth: 2 },
  });
});

test('the browser back button walks the vault without reloading it', async () => {
  // The page used to keep a trail of its own and rewrite a single entry, so
  // the browser's back left the vault - and a page load locks it.
  const { component, history } = await openedBrowser();
  component.openFolder(FOLDER_A);
  component.openFolder(FOLDER_B);

  // Stale, as an entry from before a reload is: preventing is what stops
  // navHistory reloading the page.
  history.go(-1, true);
  assert.equal(component.folderUuid, FOLDER_A);
  history.go(-1, true);
  assert.equal(component.folderUuid, null);
  assert.equal(component.view, 'all');
  history.go(1, true);
  assert.equal(component.folderUuid, FOLDER_A);
  assert.equal(history.reloads, 0);
});

test('a move to where the listing already is records nothing', async () => {
  const { component, history } = await openedBrowser();
  component.openFolder(FOLDER_A);
  component.openFolder(FOLDER_A);
  assert.equal(history.pushed.length, 1);
});

test('back is offered over vault entries only, not over the page before', async () => {
  // Arrived from another page of the app: navHistory can go back, and the
  // vault's own Back must not, because that step leaves the vault.
  const arrival = tab('/files/');
  arrival.nav.push('/vault/' + VAULT_UUID, {});
  const { component, history } = await openedBrowser({ tab: arrival });
  assert.equal(history.nav.canGoBack(), true);
  assert.equal(component.canGoBack(), false);

  component.openFolder(FOLDER_A);
  assert.equal(component.canGoBack(), true);
  component.goBack();
  assert.equal(component.folderUuid, null);
  assert.equal(component.canGoBack(), false);
  component.goBack();
  assert.equal(history.path(), '/vault/' + VAULT_UUID, 'Back stayed in the vault');
});

test('forward is offered while a vault entry lies ahead', async () => {
  const { component, history } = await openedBrowser();
  assert.equal(component.canGoForward(), false);
  component.openFolder(FOLDER_A);
  component.openFolder(FOLDER_B);

  component.goBack();
  component.goBack();
  assert.equal(component.canGoForward(), true);
  component.goForward();
  assert.equal(component.folderUuid, FOLDER_A);
  assert.equal(component.canGoForward(), true);
  component.goForward();
  assert.equal(component.folderUuid, FOLDER_B);
  assert.equal(component.canGoForward(), false);

  // Going somewhere else after a back drops what was ahead, as the browser does.
  component.goBack();
  component.setView('favorites');
  assert.equal(component.canGoForward(), false);
  assert.equal(history.nav.canGoForward(), false);
});

test('forward is no longer offered once the page comes back from the bfcache', async () => {
  // It was left by a navigation, and a link drops everything that lay ahead:
  // Forward would step out of the vault onto the page the link opened.
  const { component, history } = await openedBrowser();
  component.openFolder(FOLDER_A);
  component.goBack();
  assert.equal(component.canGoForward(), true);

  history.fire('pageshow', { persisted: false });
  assert.equal(component.canGoForward(), true, 'a fresh show changes nothing');
  history.fire('pageshow', { persisted: true });
  assert.equal(component.canGoForward(), false);
});

test('an entry the page wrote nothing into restores the vault root', async () => {
  const { component, history } = await openedBrowser({ tab: tab('/vault/' + VAULT_UUID) });
  // The landing entry, as a page that never unlocked leaves it.
  history.entries[0].state = {};
  component.openFolder(FOLDER_A);
  history.go(-1, true);
  assert.equal(component.folderUuid, null);
  assert.equal(component.view, 'all');
  assert.equal(component.canGoBack(), false);
  assert.equal(history.reloads, 0);
});

test('a reloaded page lands where its entry was, behind the same entries', async () => {
  const kept = { vault: { uuid: VAULT_UUID, view: 'all', folder: FOLDER_B, tag: null, depth: 2 } };
  const { component, history } = await openedBrowser({ tab: tab('/vault/' + VAULT_UUID, kept) });
  assert.equal(component.folderUuid, FOLDER_B);
  assert.equal(component.canGoBack(), true);
  assert.deepStrictEqual(Array.from(history.replaced), [], 'the entry already said all of it');
});

test('back after switching vault reopens the vault and the folder it left', async () => {
  const { component, history } = await openedBrowser({
    vaults: [vaultRow(VAULT_UUID, 'Personal'), vaultRow(OTHER_UUID, 'Work')],
  });
  component.openFolder(FOLDER_A);
  await component.switchVault({ uuid: OTHER_UUID });
  assert.equal(history.path(), '/vault/' + OTHER_UUID);
  assert.equal(component.canGoBack(), true);
  const written = history.replaced.length;

  component.goBack();
  await drain();

  assert.equal(String(component.openVault.uuid), VAULT_UUID);
  assert.equal(component.folderUuid, FOLDER_A);
  assert.equal(history.replaced.length, written, 'restoring wrote no history');
  assert.equal(history.reloads, 0);
});

test('a draft does not follow a back into another vault', async () => {
  // It is seeded with the folder and key version of the vault it was opened
  // in, and would save into whichever vault is open by then.
  const { component } = await openedBrowser({
    vaults: [vaultRow(VAULT_UUID, 'Personal'), vaultRow(OTHER_UUID, 'Work')],
  });
  await component.switchVault({ uuid: OTHER_UUID });
  component.newEntry('login');
  component.goBack();
  await drain();
  assert.equal(String(component.openVault.uuid), VAULT_UUID);
  assert.equal(component.draft, null);
});

test('a slower listing of the vault left never lands under the next one', async () => {
  let gated = false;
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const { component } = await openedBrowser({
    vaults: [vaultRow(VAULT_UUID, 'Personal'), vaultRow(OTHER_UUID, 'Work')],
    api: {
      listEntries: async (uuid) => {
        if (uuid === VAULT_UUID) {
          if (gated) await gate;
          return [entryRow('entry-in-first')];
        }
        return [Object.assign(entryRow('entry-in-second'), { vault: OTHER_UUID })];
      },
    },
  });
  await component.switchVault({ uuid: OTHER_UUID });
  gated = true;

  component.goBack();
  await drain();
  component.goForward();
  await drain();
  assert.equal(String(component.openVault.uuid), OTHER_UUID);
  release();
  await drain();

  assert.deepStrictEqual(
    Array.from(component.entries.map((entry) => entry.uuid)),
    ['entry-in-second'],
  );
});

test('refreshing the vault you are standing in keeps the folder you walked to', async () => {
  // The counterpart of the reset above: it keys off the vault changing, not
  // off a load happening. Resetting on every load would send the refresh
  // button back to the root of the tree.
  const FOLDER = 'folder-1111-7111-8111-111111111111';
  const { component } = browser();
  component.init();
  await component.load();

  component.openFolder(FOLDER);
  await component.load();

  assert.equal(component.folderUuid, FOLDER);
  assert.equal(component.canGoBack(), true);
});

test('locking takes back the password the generator drew', async () => {
  // A generated password is a plaintext held outside any entry - the panel
  // owns it, and the standalone one is not attached to a draft at all. It has
  // to go with the keys, like the drafts on the line above it in onLocked.
  const { component } = browser();
  component.init();
  component.openGenerator('password');
  component.openGeneratorDialog();

  component.onLocked();

  assert.equal(component.generatorField, null);
  assert.equal(component.generatorOpen, false);
});

test('locking closes the password change and its passwords with it', async () => {
  const { component } = browser();
  component.init();
  component.openPasswordDialog();

  component.onLocked();

  assert.equal(component.passwordDialogOpen, false);
});

test('a change leaves its notice on the unlock form until the next unlock', async () => {
  let previous = true;
  const { component } = browser({
    session: { openedWithPrevious: () => previous, openedEnvelope: () => (previous ? 'previous-kex' : 'current-kex') },
  });
  component.init();
  component.load = async () => {};
  component.startMigration = () => {};
  component.openPasswordDialog();

  component.passwordChangeSucceeded();
  component.onLocked();
  assert.equal(component.passwordChangedNotice, true);

  await component.afterUnlock();
  assert.equal(component.passwordChangedNotice, false);
  assert.equal(component.unlockedWithPrevious, true);

  component.onLocked();
  assert.equal(component.unlockedWithPrevious, false);
  previous = false;
  await component.afterUnlock();
  assert.equal(component.unlockedWithPrevious, false);
});

test('closing the entry dialog forgets which field had its generator open', async () => {
  // generatorField outlives the dialog otherwise, and the next entry opened -
  // an edit of an existing one included - mounts the panel unasked, drawing a
  // plaintext password nobody requested.
  const { component } = browser();
  component.init();
  component.newEntry('login');
  component.openGenerator('password');
  component.closeEntryDialog();
  assert.equal(component.generatorField, null);
});

// --- rows the reader rejected, seen from the browser ------------------------

const ALL_ACTIONS = (ids) => Object.fromEntries(ids.map((id) => [id, [{ id: 'delete_forever', bulk: true }]]));

test('the trash counts, offers and asks about rows the reader rejected', async () => {
  const asked = [];
  const requested = [];
  const { component } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [entryWith('ok', { deleted_at: '2026-09-01' }), entryWith('bad', { deleted_at: '2026-09-01' })],
      fetchEntryActions: async (uuids) => { requested.push(...uuids); return ALL_ACTIONS(uuids); },
    },
    session: {
      verifyRecord: async (payload) => {
        if (payload.entry_uuid === 'bad') throw new Error('forged');
      },
    },
  });
  component.init();
  await component.load();
  component.view = 'trash';
  component.confirm = async (message) => { asked.push(message); return false; };
  assert.deepStrictEqual(Array.from(requested).sort(), ['bad', 'ok']);
  assert.equal(component.trashedRowCount(), 2);
  assert.equal(component.canEmptyTrash(), true);
  await component.emptyTrash();
  assert.match(asked[0], /Permanently delete the 2 entries in the trash\?/);
  assert.match(asked[0], /1 of them cannot be read on this device\./);
});

test('a trash holding only rejected rows can still be emptied', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [],
      listTrash: async () => [entryWith('bad', { deleted_at: '2026-09-01' })],
      fetchEntryActions: async (uuids) => ALL_ACTIONS(uuids),
    },
    session: { verifyRecord: async () => { throw new Error('forged'); } },
  });
  component.init();
  await component.load();
  component.view = 'trash';
  assert.equal(component.canEmptyTrash(), true);
});

// --- tag and folder removal through the component ---------------------------

function removalBrowser(extraApi = {}) {
  const calls = [];
  const made = browser({
    api: {
      listTags: async () => [
        { uuid: 't-1', vault: VAULT_UUID, encrypted_name: 'ct', color: '#3b82f6', metadata_sig: 'sig' },
      ],
      listFolders: async () => [
        { uuid: 'f-1', vault: VAULT_UUID, parent: null, position: 0, encrypted_name: 'ct', metadata_sig: 'sig' },
      ],
      listEntries: async () => [entryWith('good', { tags: ['t-1'], folder: 'f-1' }), entryWith('bad', { tags: ['t-1'], folder: 'f-1' })],
      patchEntry: async (uuid) => { calls.push('patch:' + uuid); return {}; },
      deleteTags: async (uuids) => { calls.push('delete-tags:' + uuids.join('|')); return null; },
      deleteFolders: async (uuids) => { calls.push('delete-folders:' + uuids.join('|')); return null; },
      ...extraApi,
    },
    session: {
      verifyRecord: async (payload) => {
        if (payload.entry_uuid === 'bad') throw new Error('forged');
      },
    },
  });
  made.calls = calls;
  return made;
}

test('a tag carried by a rejected entry is not deleted, and nothing is re-signed', async () => {
  const { component, calls } = removalBrowser();
  component.init();
  await component.load();
  component.confirm = async () => true;
  await component.deleteTag(component.tags[0]);
  assert.deepStrictEqual(Array.from(calls), []);
  assert.match(component.error, /could not be verified/);
  assert.equal(component.busy, false);
});

test('a folder holding a rejected entry is not deleted, and nothing is re-signed', async () => {
  const { component, calls } = removalBrowser();
  component.init();
  await component.load();
  component.confirm = async () => true;
  await component.deleteFolder(component.folders[0]);
  assert.deepStrictEqual(Array.from(calls), []);
  assert.match(component.error, /could not be verified/);
  assert.equal(component.busy, false);
});

test('losing the last vault forgets the rows the reader rejected too', async () => {
  const { component, options } = browser({
    api: { listEntries: async () => [entryRow('bad')] },
    session: { verifyRecord: async () => { throw new Error('forged'); } },
  });
  component.init();
  await component.load();
  assert.equal(component.unverifiedEntryRows.length, 1);
  options.vaults = [];
  component.vaultUuid = null;
  await component.load();
  assert.deepStrictEqual(Array.from(component.unverifiedEntryRows), []);
});

// --- a signature algorithm marked broken ------------------------------------

// 'CQ' decodes to a first byte naming suite 9, the one this stub refuses.
const BROKEN_SUITE = {
  fromBase64Url: (value) => (value === 'AQ' ? Uint8Array.of(1) : value === 'CQ' ? Uint8Array.of(9) : value),
  mayResign: (id) => id !== 9,
};

test('renaming a folder signed under a broken algorithm writes nothing and says why', async () => {
  const written = [];
  const { component } = browser({
    crypto: BROKEN_SUITE,
    api: {
      listFolders: async () => [
        { uuid: 'f-1', vault: VAULT_UUID, parent: null, position: 0,
          encrypted_name: 'ct', metadata_sig: 'CQ' },
      ],
      updateFolder: async (uuid, body) => { written.push(body); return body; },
    },
  });
  component.init();
  await component.load();
  component.renameFolder(component.folders[0]);
  component.folderDraft.name = 'Bills';
  await component.saveFolder();
  assert.equal(written.length, 0);
  assert.equal(component.error, 'This folder could not be verified. It was left untouched.');
});

test('editing an entry signed under a broken algorithm writes nothing and says why', async () => {
  const written = [];
  const { component } = typed({
    crypto: BROKEN_SUITE,
    api: {
      listEntries: async () => [entryWith('e-1', { metadata_sig: 'CQ' })],
      fetchEntryActions: async () => ({ 'e-1': [ACTION.edit] }),
      updateEntry: async (uuid, body) => { written.push(body); return body; },
    },
  });
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  await component.saveEntry();
  assert.equal(written.length, 0);
  assert.equal(component.error, 'This entry could not be verified. It was left untouched.');
});

test('favouriting an entry signed under a broken algorithm writes nothing and says why', async () => {
  const written = [];
  const { component } = browser({
    crypto: BROKEN_SUITE,
    api: {
      listEntries: async () => [entryWith('e-1', { metadata_sig: 'CQ' })],
      patchEntry: async (uuid, body) => { written.push(body); return body; },
    },
  });
  component.init();
  await component.load();
  await component.applyTo('favorite', [component.entries[0]]);
  assert.equal(written.length, 0);
  assert.equal(
    component.error,
    'An entry could not be verified. It was left untouched, and so were the ones after it.',
  );
});

test('storage the browser refuses costs the device preferences, never the page', async () => {
  const { component, ctx } = browser({
    data: { 'vault-uuid': null },
    vaults: [vaultRow(VAULT_UUID, 'Personal'), favouriteRow()],
  });
  // What private browsing and a blocked-storage setting do to every call.
  const refuse = () => { throw new Error('SecurityError'); };
  Object.assign(ctx.localStorage, { getItem: refuse, setItem: refuse, removeItem: refuse });
  component.init();
  await component.load();
  assert.equal(component.openVault && component.openVault.uuid, FAV_UUID);
  assert.equal(component.viewMode, 'list');
  assert.equal(component.tileSize, 3);
  component.setViewMode('mosaic');
  component.setTileSize(5);
  assert.equal(component.viewMode, 'mosaic');
  assert.equal(component.tileSize, 5);
});

// --- writes that never answer -------------------------------------------------
//
// A write the deadline cut short may still have been applied. The listing is
// read again and the write looked for in it, so the user is never told a save
// failed that landed, nor asked to repeat one the server already holds.

function unanswered() {
  const err = new Error('the vault did not answer');
  err.name = 'VaultApiError';
  err.status = 0;
  err.unanswered = true;
  return err;
}

// A server whose entries the test edits, and which applies a write before its
// answer is lost when `lands` says so.
function unansweredEntryServer({ lands, rows = [] }) {
  const stored = rows.slice();
  const write = async (body) => {
    if (lands) {
      const at = stored.findIndex((row) => row.uuid === body.uuid);
      const row = entryWith(body.uuid, { metadata_sig: body.metadata_sig });
      if (at === -1) stored.push(row); else stored[at] = row;
    }
    throw unanswered();
  };
  return {
    listEntries: async () => stored.slice(),
    createEntry: write,
    updateEntry: async (uuid, body) => write({ ...body, uuid }),
  };
}

async function unansweredNewEntry(api) {
  const { component, ctx } = typed({ api });
  ctx.buildEntryWriteRequest = async (session, vault, draft) => ({ uuid: draft.uuid, metadata_sig: 'sig-new' });
  component.init();
  await component.load();
  component.newEntry('login');
  component.draft.name = 'Fresh';
  await component.saveEntry();
  return component;
}

test('a new entry left unanswered that landed closes like a save', async () => {
  const component = await unansweredNewEntry(unansweredEntryServer({ lands: true }));
  assert.equal(component.draft, null);
  assert.equal(component.error, '');
  assert.equal(component.busy, false);
});

test('a new entry left unanswered and not found keeps the form, its outcome open', async () => {
  // Not found on the read is not "not saved": the request may still land.
  const component = await unansweredNewEntry(unansweredEntryServer({ lands: false }));
  assert.notEqual(component.draft, null);
  assert.equal(component.draft.name, 'Fresh');
  assert.match(component.error, /whether the entry was saved is not known yet/);
  assert.equal(component.busy, false);
});

test('an edit left unanswered is found by the signature it sent', async () => {
  const { component, ctx } = typed({
    api: unansweredEntryServer({ lands: true, rows: [entryWith('e-1')] }),
  });
  ctx.buildEntryWriteRequest = async (session, vault, draft) => ({ uuid: draft.uuid, metadata_sig: 'sig-new' });
  component.init();
  await component.load();
  await component.editEntry(component.entries[0]);
  component.draft.name = 'Renamed';
  await component.saveEntry();
  assert.equal(component.draft, null);
  assert.equal(component.error, '');
});

test('an unanswered save whose listing cannot be read either says the outcome is unknown', async () => {
  let reads = 0;
  const component = await unansweredNewEntry({
    listEntries: async () => {
      reads += 1;
      if (reads > 1) throw unanswered();
      return [];
    },
    createEntry: async () => { throw unanswered(); },
  });
  assert.notEqual(component.draft, null);
  assert.match(component.error, /whether the entry was saved is not known/);
});

test('a refused save is still a refusal, with no reload', async () => {
  let reads = 0;
  const component = await unansweredNewEntry({
    listEntries: async () => { reads += 1; return []; },
    createEntry: async () => { const err = new Error('refused'); err.status = 400; throw err; },
  });
  assert.equal(component.error, 'That entry could not be saved. Try again.');
  assert.equal(reads, 1);
});

function tagServer({ lands }) {
  let tags = [
    { uuid: 't-1', vault: VAULT_UUID, encrypted_name: 'ct', color: '#3b82f6', metadata_sig: 'sig' },
  ];
  return {
    listTags: async () => tags.slice(),
    deleteTags: async () => {
      if (lands) tags = [];
      throw unanswered();
    },
    createTag: async (body) => {
      if (lands) tags.push({ ...body, color: body.color });
      throw unanswered();
    },
  };
}

async function unansweredTagDeletion(api) {
  const { component } = browser({ api });
  component.init();
  await component.load();
  component.confirm = async () => true;
  await component.deleteTag(component.tags[0]);
  return component;
}

test('an unanswered tag removal that landed reports nothing wrong', async () => {
  const component = await unansweredTagDeletion(tagServer({ lands: true }));
  assert.equal(component.tags.length, 0);
  assert.equal(component.error, '');
});

test('an unanswered tag removal still listed leaves its outcome open', async () => {
  const component = await unansweredTagDeletion(tagServer({ lands: false }));
  assert.equal(component.tags.length, 1);
  assert.match(component.error, /whether the tag was removed is not known yet/);
});

test('an unanswered tag removal that cannot be checked says so', async () => {
  let reads = 0;
  const component = await unansweredTagDeletion({
    ...tagServer({ lands: false }),
    listTags: async () => {
      reads += 1;
      if (reads > 1) throw unanswered();
      return [{ uuid: 't-1', vault: VAULT_UUID, encrypted_name: 'ct', color: '#3b82f6', metadata_sig: 'sig' }];
    },
  });
  assert.match(component.error, /whether the tag was removed is not known/);
});

test('an unanswered tag creation that landed closes the dialog', async () => {
  const { component } = browser({ api: tagServer({ lands: true }) });
  component.init();
  await component.load();
  component.newTag();
  component.tagDraft.name = 'Banking';
  await component.saveTag();
  assert.equal(component.tagDraft, null);
  assert.equal(component.error, '');
});

function folderServer({ lands }) {
  let folders = [
    { uuid: 'f-1', vault: VAULT_UUID, parent: null, position: 0, encrypted_name: 'ct', metadata_sig: 'sig' },
  ];
  return {
    listFolders: async () => folders.slice(),
    updateFolder: async (uuid, body) => {
      if (lands) folders = folders.map((folder) => (folder.uuid === uuid
        ? { ...folder, metadata_sig: body.metadata_sig, updated_at: 'later' }
        : folder));
      throw unanswered();
    },
    deleteFolders: async () => {
      if (lands) folders = [];
      throw unanswered();
    },
  };
}

test('an unanswered folder rename that landed closes the dialog', async () => {
  const { component, ctx } = browser({ api: folderServer({ lands: true }) });
  ctx.buildFolderWriteRequest = async () => ({ encrypted_name: 'ct2', metadata_sig: 'sig-new' });
  component.init();
  await component.load();
  component.renameFolder(component.folders[0]);
  component.folderDraft.name = 'Travel';
  await component.saveFolder();
  assert.equal(component.folderDraft, null);
  assert.equal(component.error, '');
});

test('an unanswered folder rename not found keeps the dialog', async () => {
  const { component, ctx } = browser({ api: folderServer({ lands: false }) });
  ctx.buildFolderWriteRequest = async () => ({ encrypted_name: 'ct2', metadata_sig: 'sig-new' });
  component.init();
  await component.load();
  component.renameFolder(component.folders[0]);
  component.folderDraft.name = 'Travel';
  await component.saveFolder();
  assert.notEqual(component.folderDraft, null);
  assert.match(component.error, /whether the folder was saved is not known yet/);
});

test('an unanswered folder deletion that landed reports nothing wrong', async () => {
  const { component } = browser({ api: folderServer({ lands: true }) });
  component.init();
  await component.load();
  component.confirm = async () => true;
  await component.deleteFolder(component.folders[0]);
  assert.equal(component.folders.length, 0);
  assert.equal(component.error, '');
});

test('an unanswered folder deletion still listed leaves its outcome open', async () => {
  const { component } = browser({ api: folderServer({ lands: false }) });
  component.init();
  await component.load();
  component.confirm = async () => true;
  await component.deleteFolder(component.folders[0]);
  assert.match(component.error, /whether the folder was deleted is not known yet/);
});

test('an unanswered trash batch says what changed is not known yet', async () => {
  const { component } = browser({
    api: {
      listEntries: async () => [entryWith('e-1')],
      batchEntries: async () => { throw unanswered(); },
    },
  });
  component.init();
  await component.load();
  await component.applyTo('trash', [component.rowFor('e-1')]);
  assert.match(component.error, /which entries changed is not known yet/);
});

test('opening a dialog drops an error an earlier action left', async () => {
  // The dialogs show the page's error line, and one about another action
  // would read as being about the dialog just opened.
  const { component } = typed();
  component.init();
  await component.load();
  for (const open of [() => component.newEntry('login'), () => component.newTag(), () => component.newFolder()]) {
    component.error = 'That tag could not be created. Try again.';
    open();
    assert.equal(component.error, '');
  }
});

test('a tag the server still lists is not taken for removed because it no longer opens', async () => {
  // A row this page cannot read is left out of the opened listing: judged
  // there, a removal that never landed would read as done.
  let reloads = 0;
  const { component } = browser({
    api: {
      ...tagServer({ lands: false }),
      deleteTags: async () => { throw unanswered(); },
    },
    session: {
      verifyRecord: async () => {
        if (reloads > 0) throw new Error('no longer verifies');
      },
    },
  });
  component.init();
  await component.load();
  reloads += 1;
  component.confirm = async () => true;
  await component.deleteTag(component.tags[0]);
  assert.equal(component.tags.length, 0, 'the row no longer opens');
  assert.match(component.error, /whether the tag was removed is not known yet/);
});

test('a tag an earlier attempt created is not taken for an edited draft', async () => {
  // The first attempt landed as "Bank"; the draft was renamed and sent again.
  let sent = 0;
  const { component, ctx } = browser({ api: tagServer({ lands: true }) });
  ctx.buildTagWriteRequest = async (session, vault, draft) => {
    sent += 1;
    return { uuid: draft.uuid, vault: VAULT_UUID, encrypted_name: 'ct', color: draft.color, metadata_sig: 'sig-' + sent };
  };
  component.init();
  await component.load();
  component.newTag();
  component.tagDraft.name = 'Bank';
  component.tagDraft.uuid = 't-2';
  const api = ctx.vaultApi;
  const created = api.createTag;
  let first = true;
  api.createTag = async (body) => {
    if (first) { first = false; return created(body); }
    throw unanswered();
  };
  await component.saveTag();
  assert.equal(component.tagDraft, null, 'the first attempt is found by its own signature');

  component.newTag();
  component.tagDraft.uuid = 't-2';
  component.tagDraft.name = 'Banking';
  await component.saveTag();
  assert.notEqual(component.tagDraft, null);
  assert.match(component.error, /whether the tag was created is not known yet/);
});
