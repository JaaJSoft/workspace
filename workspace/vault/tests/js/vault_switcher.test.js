// Managing a vault from the switcher, which is the only place it happens now.
//
// The rules are the ones the listing encoded, and the one worth pinning
// hardest is that nothing here decides what a vault may do - the action
// endpoint does, and a menu built from anything else is a menu that offers a
// request the server is about to refuse.
const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const VAULT = {
  uuid: 'v-1', name: 'Personal', icon: 'lock', color: 'error',
  is_favorite: false, wrapped_key: 'AQ', key_version: 1,
};
const OTHER = {
  uuid: 'v-2', name: 'Work', icon: 'briefcase', color: 'info',
  is_favorite: true, wrapped_key: 'AQ', key_version: 1,
};

const ACTION = {
  rename: { id: 'rename', label: 'Rename', icon: 'pencil', css_class: '' },
  set_appearance: { id: 'set_appearance', label: 'Icon and colour', icon: 'palette', css_class: '' },
  favorite: { id: 'favorite', label: 'Add to favourites', icon: 'star', css_class: '' },
  unfavorite: { id: 'unfavorite', label: 'Remove from favourites', icon: 'star-off', css_class: '' },
  delete: { id: 'delete', label: 'Delete', icon: 'trash-2', css_class: 'text-error' },
};

const EVERY_ACTION = [ACTION.rename, ACTION.set_appearance, ACTION.favorite, ACTION.delete];

function switcher(overrides = {}) {
  const calls = [];
  const bodies = [];
  const ctx = loadScripts(
    [
      'workspace/vault/ui/static/vault/ui/js/vault_reader.js',
      'workspace/vault/ui/static/vault/ui/js/vault_switcher.js',
    ],
    {
      vaultApi: {
        fetchVaultActions: async (uuids) =>
          Object.fromEntries(uuids.map((uuid) => [uuid, EVERY_ACTION])),
        updateVault: async (uuid, body) => {
          calls.push('put:' + uuid);
          bodies.push(body);
          return body;
        },
        createVault: async () => { calls.push('post'); return { uuid: 'v-new' }; },
        deleteVault: async (uuid) => { calls.push('delete:' + uuid); return null; },
        ...overrides.api,
      },
      buildVaultUpdateRequest: async (session, vault, changes) =>
        Object.assign({ uuid: vault.uuid }, changes),
      buildVaultCreateRequest: async (session, draft, uuid) =>
        Object.assign({ uuid: uuid }, draft),
      vaultCrypto: { uuidV7: () => 'v-new' },
      vaultSession: { isUnlocked: () => true, accountUuid: () => 'account-1' },
      localStorage: {
        values: {},
        getItem(key) {
          return Object.prototype.hasOwnProperty.call(this.values, key)
            ? this.values[key]
            : null;
        },
        setItem(key, value) { this.values[key] = String(value); },
      },
    },
  );

  ctx.vaultReader.readVault = async (session, row) => Object.assign({ name: 'Created' }, row);

  // The host component, reduced to what the mixin actually reaches for. The
  // real one is vaultBrowser(); spreading the mixin over a stand-in is what
  // keeps this file about the switcher rather than about the browser.
  const component = Object.assign(
    {
      vaults: [VAULT, OTHER],
      openVault: VAULT,
      vaultUuid: 'v-1',
      busy: false,
      error: '',
      loaded: 0,
      load: async function () { this.loaded += 1; return true; },
      // vaultBrowser's, as the mixin finds it on the host.
      landedAfterReload: async function (landed) {
        if (!(await this.load())) return null;
        return landed();
      },
      flushDeferredReload: async function () {},
      confirm: async () => true,
      goToVault: function (uuid) { this.vaultUuid = uuid; },
      $nextTick: null,
    },
    ctx.vaultSwitcherMixin(),
    overrides.component,
  );
  return { ctx, component, calls, bodies };
}

// --- what a vault may do comes from the endpoint ----------------------------

test('the menu of a vault is whatever the endpoint answered for it', async () => {
  const { component } = switcher();
  await component.loadVaultActions();
  const ids = component.vaultActionsFor(VAULT).map((action) => action.id);
  assert.ok(ids.includes('rename'));
  assert.ok(ids.includes('delete'));
});

test('only one of the two favourite verbs is ever offered', async () => {
  // The registry answers what the caller may do, not what the row is.
  // Choosing between two exclusives from a flag the client already holds is
  // not a rule copied from the server.
  const { component } = switcher({
    api: {
      fetchVaultActions: async (uuids) =>
        Object.fromEntries(uuids.map((uuid) => [uuid, [ACTION.favorite, ACTION.unfavorite]])),
    },
  });
  await component.loadVaultActions();
  assert.deepStrictEqual(
    component.vaultActionsFor(VAULT).map((action) => action.id), ['favorite'],
  );
  assert.deepStrictEqual(
    component.vaultActionsFor(OTHER).map((action) => action.id), ['unfavorite'],
  );
});

test('a vault the endpoint said nothing about offers nothing', async () => {
  const { component } = switcher({ api: { fetchVaultActions: async () => ({}) } });
  await component.loadVaultActions();
  assert.deepStrictEqual(Array.from(component.vaultActionsFor(VAULT)), []);
});

test('a refused action list leaves the page usable', async () => {
  // The names are open and the switcher still switches. Blanking a working
  // page over a lost menu would cost the user more than the menu.
  const { component } = switcher({
    api: { fetchVaultActions: async () => { throw new Error('refused'); } },
  });
  await component.loadVaultActions();
  assert.deepStrictEqual(Array.from(component.vaultActionsFor(VAULT)), []);
  assert.equal(component.error, '');
});

test('an action the menu no longer offers is never carried out', async () => {
  // The menu was built from the endpoint, but it may have been built a while
  // ago: asking again stops a stale menu producing a refused request.
  const { component, calls } = switcher({ api: { fetchVaultActions: async () => ({}) } });
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.delete, VAULT);
  assert.deepStrictEqual(Array.from(calls), []);
});

test('a vault that could not be read offers its deletion and nothing else', async () => {
  // Everything else re-signs the row, which would make whatever was altered
  // look legitimate.
  for (const flag of ['tampered', 'unopenable', 'unreadable', 'unsupported']) {
    const degraded = Object.assign({}, VAULT, { name: '', [flag]: true });
    const { component, calls } = switcher({ component: { vaults: [degraded] } });
    await component.loadVaultActions();
    assert.deepStrictEqual(
      Array.from(component.vaultActionsFor(degraded), (action) => action.id), ['delete'], flag,
    );
    assert.equal(component.canFavoriteVault(degraded), false, flag);

    await component.toggleVaultFavorite(degraded);
    await component.runVaultAction(ACTION.rename, degraded);
    await component.runVaultAction(ACTION.set_appearance, degraded);
    assert.deepStrictEqual(Array.from(calls), [], flag);
    assert.equal(component.vaultDialog, null, flag);
  }
});

// --- switching, which is not a navigation -----------------------------------

test('switching vault reloads without navigating', async () => {
  const { component } = switcher();
  component.switcherOpen = true;
  await component.switchVault(OTHER);
  assert.equal(component.vaultUuid, 'v-2');
  assert.equal(component.loaded, 1);
  assert.equal(component.switcherOpen, false, 'the popover closes behind the choice');
});

test('switching to the vault already open does nothing', async () => {
  const { component } = switcher();
  await component.switchVault(VAULT);
  assert.equal(component.loaded, 0);
});

test('a vault whose signature failed cannot be switched to', async () => {
  // It has no name to show and no contents to read: opening one would swap a
  // working screen for a banner.
  const { component } = switcher();
  await component.switchVault({ uuid: 'v-bad', tampered: true });
  assert.equal(component.loaded, 0);
  assert.equal(component.vaultUuid, 'v-1');
});

test('a vault this build cannot read cannot be switched to either', async () => {
  // Written by a newer build - no name to show and no key this build can
  // unwrap, exactly like the tampered and the unopenable cases above.
  const { component } = switcher();
  await component.switchVault({ uuid: 'v-newer', unsupported: true });
  assert.equal(component.loaded, 0);
  assert.equal(component.vaultUuid, 'v-1');
});

test('a vault written by a newer build reads as a reload away, not as broken', () => {
  const { component } = switcher();
  const newer = { uuid: 'v-newer', unsupported: true, name: '' };
  assert.equal(component.vaultIsDegraded(newer), true);
  assert.equal(component.vaultIsStruckThrough(newer), false);
  assert.equal(component.vaultRowLabel(newer), 'Newer version');
  assert.match(component.vaultRowTitle(newer), /newer version of the app.*Reload the page/);
});

test('a vault nothing here can repair is struck through and carries no reload hint', () => {
  const { component } = switcher();
  for (const flag of ['tampered', 'unreadable']) {
    const vault = { uuid: 'v-' + flag, [flag]: true, name: '' };
    assert.equal(component.vaultIsStruckThrough(vault), true, flag);
    assert.equal(component.vaultRowLabel(vault), 'Unreadable vault', flag);
    assert.equal(component.vaultRowTitle(vault), null, flag);
  }
  assert.equal(component.vaultIsStruckThrough(VAULT), false);
  assert.equal(component.vaultRowLabel(VAULT), 'Personal');
  assert.equal(component.vaultRowLabel({ uuid: 'v-x', name: '' }), 'Unnamed');
});

test('a vault this account holds no key for waits for a re-share, not struck through', () => {
  const { component } = switcher();
  const keyless = { uuid: 'v-keyless', unopenable: true, name: '' };
  assert.equal(component.vaultIsDegraded(keyless), true);
  assert.equal(component.vaultIsStruckThrough(keyless), false);
  assert.equal(component.vaultRowLabel(keyless), 'Awaiting a key');
  assert.match(component.vaultRowTitle(keyless), /no key for this vault.*share it with you again/);
});

test('the search matches the label a row shows, not only the decrypted name', () => {
  const { component } = switcher();
  const newer = { uuid: 'v-newer', unsupported: true, name: '' };
  component.vaults = [VAULT, OTHER, newer];
  component.switcherSearch = 'newer';
  assert.deepEqual(Array.from(component.switcherVaults()), [newer]);
  component.switcherSearch = 'work';
  assert.deepEqual(Array.from(component.switcherVaults()), [OTHER]);
});

test('the search field appears only past a handful of vaults', () => {
  const { component } = switcher();
  assert.equal(component.switcherNeedsSearch(), false);
  component.vaults = Array.from({ length: 8 }, (_, i) => ({ uuid: 'v' + i, name: 'V' + i }));
  assert.equal(component.switcherNeedsSearch(), true);
});

// --- writes that re-sign ----------------------------------------------------

test('favouriting re-signs the vault rather than asking the server to flip a column', async () => {
  const { component, calls } = switcher();
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.favorite, VAULT);
  assert.deepStrictEqual(Array.from(calls), ['put:v-1']);
  assert.equal(component.loaded, 1);
});

test('renaming opens the dialog rather than writing straight away', async () => {
  const { component, calls } = switcher();
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.rename, VAULT);
  assert.equal(component.vaultDialog.mode, 'rename');
  assert.equal(component.vaultDialog.name, 'Personal');
  assert.deepStrictEqual(Array.from(calls), []);
});

test('the appearance dialog carries the vault colour back as a css class', async () => {
  // The picker's markup works in CSS classes; the signed metadata holds the
  // bare role. Converting at the edges is what lets the shared partial be
  // reused without widening what the server accepts.
  const { component } = switcher();
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.set_appearance, VAULT);
  assert.equal(component.selectedColor, 'text-error');
  assert.equal(component.selectedIcon, 'lock');
});

test('saving the dialog writes the bare role, not the css class', async () => {
  const { component, bodies } = switcher();
  component.openVaultDialog('set_appearance', VAULT);
  component.selectColor('text-warning');
  component.selectIcon('briefcase');
  await component.saveVaultDialog();
  assert.equal(bodies.length, 1);
  assert.equal(bodies[0].color, 'warning', 'the class prefix never reaches the server');
  assert.equal(bodies[0].icon, 'briefcase');
  assert.equal(bodies[0].name, 'Personal');
  assert.equal(component.vaultDialog, null, 'a saved dialog closes');
  assert.equal(component.loaded, 1);
});

test('the rename dialog gives a vault its description', async () => {
  // A vault made by onboarding is created without one, and this dialog is
  // the only screen that can add it afterwards.
  const { component, bodies } = switcher();
  component.openVaultDialog('rename', VAULT);
  assert.equal(component.vaultDialog.description, '');
  component.vaultDialog.description = '  Bank and cards  ';
  await component.saveVaultDialog();
  assert.equal(bodies.length, 1);
  assert.equal(bodies[0].description, 'Bank and cards');
});

test('an untouched description is carried rather than re-sealed', async () => {
  const described = { ...VAULT, description: 'Bank and cards' };
  const { component, bodies } = switcher({ component: { vaults: [described, OTHER] } });
  component.openVaultDialog('rename', described);
  component.vaultDialog.name = 'Money';
  await component.saveVaultDialog();
  assert.equal(bodies[0].name, 'Money');
  assert.equal('description' in bodies[0], false);
});

test('a vault edited from elsewhere while the dialog was open is not written over', async () => {
  // The dialog signs the vault as it is listed now, so the server would
  // accept it, and the name it still shows would replace the one set elsewhere.
  const opened = { ...VAULT, updated_at: '2026-08-28T10:00:00Z' };
  const elsewhere = { ...opened, name: 'Renamed elsewhere', updated_at: '2026-08-28T10:05:00Z' };
  const { component, bodies } = switcher({
    component: {
      vaults: [opened, OTHER],
      flushDeferredReload: async function () { this.vaults = [elsewhere, OTHER]; },
    },
  });
  component.openVaultDialog('set_appearance', opened);
  await component.saveVaultDialog();
  assert.equal(bodies.length, 0);
  assert.match(component.error, /changed since it was opened/);
  assert.equal(component.busy, false);
});

test('a vault a migration pass re-signed while the dialog was open is saved from the reloaded row', async () => {
  // The pass moves the signature, never the date.
  const opened = { ...VAULT, metadata_sig: 'sig', updated_at: '2026-08-28T10:00:00Z' };
  const resigned = { ...opened, metadata_sig: 'sig-after-the-pass' };
  const built = [];
  const { component, ctx } = switcher({
    component: {
      vaults: [opened, OTHER],
      flushDeferredReload: async function () { this.vaults = [resigned, OTHER]; },
    },
  });
  ctx.buildVaultUpdateRequest = async (session, vault, changes) => {
    built.push(vault);
    return Object.assign({ uuid: vault.uuid }, changes);
  };
  component.openVaultDialog('rename', opened);
  component.vaultDialog.name = 'Money';
  await component.saveVaultDialog();
  assert.equal(built.length, 1);
  assert.equal(built[0].metadata_sig, 'sig-after-the-pass');
});

test('a description left as it was is not re-sealed for its surrounding spaces', async () => {
  const padded = { ...VAULT, description: ' Bank ' };
  const { component, bodies } = switcher({ component: { vaults: [padded, OTHER] } });
  component.openVaultDialog('rename', padded);
  component.vaultDialog.name = 'Money';
  await component.saveVaultDialog();
  assert.equal('description' in bodies[0], false);
});

test('the appearance dialog never touches the description', async () => {
  const described = { ...VAULT, description: 'Bank and cards' };
  const { component, bodies } = switcher({ component: { vaults: [described, OTHER] } });
  component.openVaultDialog('set_appearance', described);
  component.vaultDialog.description = '';
  await component.saveVaultDialog();
  assert.equal('description' in bodies[0], false);
});

test('a blank name is never written', async () => {
  const { component, calls } = switcher();
  component.openVaultDialog('rename', VAULT);
  component.vaultDialog.name = '   ';
  await component.saveVaultDialog();
  assert.deepStrictEqual(Array.from(calls), []);
  assert.notEqual(component.vaultDialog, null, 'the dialog stays open to be corrected');
});

// --- deleting, including the one you are standing in ------------------------

test('deleting the open vault moves on rather than reporting it missing', async () => {
  // The vault under your feet is gone, but nothing is out of reach: dropping
  // the pointer first is what sends the reload back through the landing
  // resolution instead of looking up a row nobody will find.
  const { component, calls } = switcher();
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.delete, VAULT);
  assert.deepStrictEqual(Array.from(calls), ['delete:v-1']);
  assert.equal(component.vaultUuid, null, 'the pointer is dropped before the reload');
  assert.equal(component.loaded, 1);
});

test('deleting a vault you are not in leaves the open one alone', async () => {
  const { component } = switcher();
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.delete, OTHER);
  assert.equal(component.vaultUuid, 'v-1');
  assert.equal(component.loaded, 1);
});

test('a refused confirmation deletes nothing', async () => {
  const { component, calls } = switcher({ component: { confirm: async () => false } });
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.delete, VAULT);
  assert.deepStrictEqual(Array.from(calls), []);
});

// --- the lock ---------------------------------------------------------------

test('a lock closes the switcher and drops what it held', () => {
  const { component } = switcher();
  component.switcherOpen = true;
  component.openVaultDialog('rename', VAULT);
  component.vaultActions = { 'v-1': EVERY_ACTION };
  component.onSwitcherLocked();
  assert.equal(component.switcherOpen, false);
  assert.equal(component.vaultDialog, null);
  assert.equal(component.newVault, null);
  assert.deepStrictEqual({ ...component.vaultActions }, {});
  assert.equal(component.vaultMenu.open, false);
});

// --- creation, including the race the endpoint answers 409 to ---------------

test('a created vault is the one you end up in', async () => {
  const { component } = switcher();
  component.openCreateDialog();
  component.newVault.name = 'Cards';
  await component.createVault();
  assert.equal(component.vaultUuid, 'v-new');
  assert.equal(component.newVault, null, 'the dialog closes behind it');
});

test('a vault recovered from a 409 is opened like any other', async () => {
  // The answer was lost, not the write: the vault exists. Confirming that and
  // then leaving the user where they were is the thing the happy path calls
  // wondering where it went.
  let attempts = 0;
  const { component } = switcher({
    api: {
      createVault: async () => {
        attempts += 1;
        const err = new Error('taken');
        err.status = 409;
        throw err;
      },
    },
  });
  component.vaults = [VAULT, OTHER, { uuid: 'v-new', name: 'Cards' }];
  component.openCreateDialog();
  component.newVault.name = 'Cards';
  await component.createVault();
  assert.equal(attempts, 1);
  assert.equal(component.newVault, null, 'the dialog closes: the vault is there');
  assert.equal(component.vaultUuid, 'v-new');
  assert.equal(component.error, '');
});

test('a 409 for a uuid that is nobody else here reports the failure', async () => {
  const { component } = switcher({
    api: {
      createVault: async () => {
        const err = new Error('taken');
        err.status = 409;
        throw err;
      },
    },
  });
  component.openCreateDialog();
  component.newVault.name = 'Cards';
  await component.createVault();
  assert.match(component.error, /could not be created/);
  assert.equal(component.vaultUuid, 'v-1', 'and leaves the open vault alone');
});

test('a vault signed under an algorithm marked broken is left untouched, and the user is told', async () => {
  const { ctx, component, calls } = switcher();
  ctx.buildVaultUpdateRequest = async () => {
    const error = new Error('blocked');
    error.name = 'VaultResignBlocked';
    throw error;
  };
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.favorite, VAULT);
  assert.deepStrictEqual(Array.from(calls), []);
  assert.equal(component.error, 'This vault could not be verified. It was left untouched.');
});

test('every vault write runs a held reload first and signs the row it brought back', async () => {
  // The reload replaces the vault rows; the write must sign the fresh one.
  const fresh = Object.assign({}, VAULT, { encrypted_description: 'rewritten' });
  const signedFrom = [];
  const { ctx, component } = switcher({
    component: {
      flushDeferredReload: async function () {
        signedFrom.push('reload');
        this.vaults = [fresh, OTHER];
      },
    },
  });
  ctx.buildVaultUpdateRequest = async (session, vault, changes) => {
    signedFrom.push(vault);
    return Object.assign({ uuid: vault.uuid }, changes);
  };
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.favorite, VAULT);
  component.vaults = [VAULT, OTHER];
  component.openVaultDialog('rename', VAULT);
  component.vaultDialog.name = 'Renamed';
  await component.saveVaultDialog();
  component.vaults = [VAULT, OTHER];
  await component.favouriteAfterCreate(VAULT);
  assert.deepStrictEqual(signedFrom, ['reload', fresh, 'reload', fresh, 'reload', fresh]);
});

// --- writes that never answer -----------------------------------------------

function unanswered() {
  const err = new Error('the vault did not answer');
  err.name = 'VaultApiError';
  err.status = 0;
  err.unanswered = true;
  return err;
}

// The vaults the next reload lists, as the server holds them after the write.
function reloadingTo(vaults) {
  return {
    load: async function () { this.loaded += 1; this.vaults = vaults; return true; },
  };
}

test('an unanswered deletion of the open vault that landed moves on like an answered one', async () => {
  const { component } = switcher({
    api: { deleteVault: async () => { throw unanswered(); } },
    component: reloadingTo([OTHER]),
  });
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.delete, VAULT);
  assert.equal(component.vaultUuid, null);
  assert.equal(component.error, '');
  assert.equal(component.loaded, 2, 'reloaded once to look, once to land elsewhere');
});

test('an unanswered deletion of a vault still listed leaves its outcome open', async () => {
  const { component } = switcher({
    api: { deleteVault: async () => { throw unanswered(); } },
    component: reloadingTo([VAULT, OTHER]),
  });
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.delete, VAULT);
  assert.equal(component.vaultUuid, 'v-1');
  assert.match(component.error, /whether the vault was deleted is not known yet/);
});

test('an unanswered deletion whose reload fails says the outcome is unknown', async () => {
  const { component } = switcher({
    api: { deleteVault: async () => { throw unanswered(); } },
    component: { load: async function () { this.loaded += 1; return false; } },
  });
  await component.loadVaultActions();
  await component.runVaultAction(ACTION.delete, VAULT);
  assert.match(component.error, /whether the vault was deleted is not known/);
});

test('an unanswered favourite that landed is found by its signature', async () => {
  const h = switcher({
    api: { updateVault: async () => { throw unanswered(); } },
    component: reloadingTo([{ ...VAULT, is_favorite: true, metadata_sig: 'sig-new' }, OTHER]),
  });
  h.ctx.buildVaultUpdateRequest = async (session, vault, changes) => ({ ...changes, metadata_sig: 'sig-new' });
  await h.component.loadVaultActions();
  await h.component.runVaultAction(ACTION.favorite, VAULT);
  assert.equal(h.component.error, '');
});

test('an unanswered dialog save that landed closes the dialog', async () => {
  const h = switcher({
    api: { updateVault: async () => { throw unanswered(); } },
    component: reloadingTo([{ ...VAULT, name: 'Renamed', metadata_sig: 'sig-new' }, OTHER]),
  });
  h.ctx.buildVaultUpdateRequest = async (session, vault, changes) => ({ ...changes, metadata_sig: 'sig-new' });
  await h.component.loadVaultActions();
  await h.component.runVaultAction(ACTION.rename, VAULT);
  h.component.vaultDialog.name = 'Renamed';
  await h.component.saveVaultDialog();
  assert.equal(h.component.vaultDialog, null);
  assert.equal(h.component.error, '');
});

test('an unanswered dialog save not found keeps the dialog, its outcome open', async () => {
  const h = switcher({
    api: { updateVault: async () => { throw unanswered(); } },
    component: reloadingTo([VAULT, OTHER]),
  });
  h.ctx.buildVaultUpdateRequest = async (session, vault, changes) => ({ ...changes, metadata_sig: 'sig-new' });
  await h.component.loadVaultActions();
  await h.component.runVaultAction(ACTION.rename, VAULT);
  h.component.vaultDialog.name = 'Renamed';
  await h.component.saveVaultDialog();
  assert.notEqual(h.component.vaultDialog, null);
  assert.match(h.component.error, /whether the change was saved is not known yet/);
});

test('an unanswered creation that landed is opened like any other', async () => {
  const { component } = switcher({
    api: { createVault: async () => { throw unanswered(); } },
    component: reloadingTo([VAULT, OTHER, { uuid: 'v-new', name: 'Cards' }]),
  });
  component.openCreateDialog();
  component.newVault.name = 'Cards';
  await component.createVault();
  assert.equal(component.newVault, null);
  assert.equal(component.vaultUuid, 'v-new');
  assert.equal(component.error, '');
});

test('an unanswered creation whose listing cannot be read keeps the draft, its outcome open', async () => {
  const { component } = switcher({
    api: { createVault: async () => { throw unanswered(); } },
    component: { load: async function () { this.loaded += 1; return false; } },
  });
  component.openCreateDialog();
  component.newVault.name = 'Cards';
  await component.createVault();
  assert.notEqual(component.newVault, null);
  assert.equal(component.pendingVaultUuid, 'v-new', 'a retry sends the same vault');
  assert.match(component.error, /could not tell whether the vault was created/);
});

test('a 409 whose listing cannot be read is not called a refusal', async () => {
  const { component } = switcher({
    api: { createVault: async () => { throw Object.assign(new Error('taken'), { status: 409 }); } },
    component: { load: async function () { this.loaded += 1; return false; } },
  });
  component.openCreateDialog();
  component.newVault.name = 'Cards';
  await component.createVault();
  assert.match(component.error, /could not tell whether the vault was created/);
});

test('a creation recovered after no answer is still made a favourite when asked', async () => {
  const h = switcher({
    api: { createVault: async () => { throw unanswered(); } },
    component: reloadingTo([VAULT, OTHER, { uuid: 'v-new', name: 'Cards', is_favorite: false }]),
  });
  h.component.openCreateDialog();
  h.component.newVault.name = 'Cards';
  h.component.newVault.favorite = true;
  await h.component.createVault();
  assert.deepStrictEqual(Array.from(h.calls), ['put:v-new']);
  assert.equal(h.bodies[0].is_favorite, true);
  assert.equal(h.component.vaultUuid, 'v-new');
});
