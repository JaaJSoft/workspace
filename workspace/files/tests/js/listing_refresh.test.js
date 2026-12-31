'use strict';

// Every component that changed what the listing shows re-renders it in
// place: the address bar's URL into #folder-browser, through the
// component's own $ajax so its ajax:* listeners see the request. A listing
// that has loaded pages past its first asks for them again (?until=).

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

const PATH = '/files/0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';
const SEARCH = '?sort=name';
const LISTING = [[PATH + SEARCH, { target: 'folder-browser' }]];

// Photos loads the share modal without folder_nav.js, on a page with no listing.
// *cursor* is the one the listing's last loaded page ends on, when more follow;
// *end* the one of its last row, once every page is in.
function loadPage({ listing = true, folderNav = true, cursor = '', end = '', body = false } = {}) {
  const listeners = {};
  const more = { dataset: { ...(cursor && { cursor }), ...(end && { end }) } };
  // No request is rendering either part again: neither carries aria-busy.
  const getAttribute = () => null;
  const browser = {
    id: 'folder-browser',
    dataset: {},
    getAttribute,
    // '#listing-more', or '#listing-more[data-x]' when it carries data-x.
    querySelector: (selector) => {
      const attribute = selector.match(/^#listing-more(?:\[data-(\w+)\])?$/);
      if (!attribute) return null;
      return !attribute[1] || attribute[1] in more.dataset ? more : null;
    },
  };
  const elements = { 'folder-browser': browser, 'listing-body': body ? { id: 'listing-body', getAttribute } : null };
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/latest_only.js',
      'workspace/core/static/core/js/user_settings.js',
      ...(folderNav ? ['workspace/files/ui/static/files/ui/js/folder_nav.js'] : []),
      'workspace/files/ui/static/files/ui/js/file_operations.js',
      'workspace/files/ui/static/files/ui/js/file_actions.js',
      'workspace/files/ui/static/files/ui/js/preferences.js',
      'workspace/files/ui/static/files/ui/js/browser.js',
      'workspace/files/ui/static/files/ui/js/table.js',
      'workspace/files/ui/static/files/ui/js/pinned.js',
      'workspace/files/ui/static/files/ui/js/share_modal.js',
      'workspace/files/ui/static/files/ui/js/storage.js',
    ],
    {
      document: {
        getElementById: (id) => (listing ? elements[id] || null : null),
        addEventListener: () => {},
        querySelector: () => null,
        querySelectorAll: () => [],
      },
      addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
      dispatchEvent: (event) => { (listeners[event.type] || []).forEach((fn) => fn(event)); return true; },
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
      Event: class { constructor(type) { this.type = type; } },
      matchMedia: () => ({ matches: false, addEventListener: () => {} }),
      sidebarPreference: { initial: () => false, save: () => {} },
      navHistory: { canGoBack: () => false, canGoForward: () => false },
      location: { href: `http://x${PATH}${SEARCH}`, pathname: PATH, search: SEARCH },
      URL,
      URLSearchParams,
      getCSRFToken: () => 'token',
      fetch: async () => ({ ok: true, json: async () => ({}) }),
      setTimeout: (fn) => { fn(); return 1; },
      clearTimeout: () => {},
      AppAlert: { success() {}, error() {}, show() {} },
      tagsMixin: () => ({}),
      propertiesPanelMixin: () => ({}),
    },
  );
  ctx.__listeners = listeners;
  ctx.__browser = browser;
  return ctx;
}

// The options object is built inside the vm: compare it as plain JSON.
function recordAjax(component) {
  const calls = [];
  component.$ajax = (url, options) => {
    calls.push([url, JSON.parse(JSON.stringify(options))]);
    return Promise.resolve();
  };
  return calls;
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

test('the browser refreshes the listing the address bar shows', () => {
  const browser = loadPage().fileBrowser();
  const calls = recordAjax(browser);
  browser.refreshFolderBrowser();
  assert.deepEqual(calls, LISTING);
});

test('a refresh asks again for every page the listing had loaded', () => {
  const browser = loadPage({ cursor: 'abc' }).fileBrowser();
  const calls = recordAjax(browser);
  browser.refreshFolderBrowser();
  assert.deepEqual(calls, [[`${PATH}${SEARCH}&until=abc`, { target: 'folder-browser' }]]);
});

test('a refresh once every page is in asks again for all of them', () => {
  const browser = loadPage({ end: 'zzz' }).fileBrowser();
  const calls = recordAjax(browser);
  browser.refreshFolderBrowser();
  assert.deepEqual(calls, [[`${PATH}${SEARCH}&until=zzz`, { target: 'folder-browser' }]]);
});

test('a refresh naming the nodes it changed leaves them to the listing', () => {
  const ctx = loadPage({ body: true });
  const told = [];
  ctx.addEventListener('refresh-listing', (event) => told.push(event.detail));
  const browser = ctx.fileBrowser();
  const calls = recordAjax(browser);

  browser.refreshFolderBrowser(['n1']);
  browser.refreshFolderBrowser();

  assert.deepEqual(calls, []);
  assert.deepEqual(JSON.parse(JSON.stringify(told)), [{ uuids: ['n1'] }, {}]);
});

test('the table renders its rows again, as many as it had loaded', () => {
  const ctx = loadPage({ cursor: 'abc' });
  const table = ctx.fileTableControls();
  table._root = ctx.__browser;
  const calls = recordAjax(table);
  table.reloadListing();
  assert.deepEqual(calls, [
    [`${PATH}${SEARCH}&until=abc`, { targets: ['listing-body', 'listing-footer'], focus: false }],
  ]);
});

test('the table renders every row again once every page is in', () => {
  const ctx = loadPage({ end: 'zzz' });
  const table = ctx.fileTableControls();
  table._root = ctx.__browser;
  const calls = recordAjax(table);
  table.reloadListing();
  assert.deepEqual(calls, [
    [`${PATH}${SEARCH}&until=zzz`, { targets: ['listing-body', 'listing-footer'], focus: false }],
  ]);
});

test('switching the view mode re-renders the listing once it is saved', async () => {
  const toggle = loadPage().viewToggle();
  toggle.init();
  const calls = recordAjax(toggle);
  await toggle.setViewMode('mosaic');
  assert.deepEqual(calls, LISTING);
});

test('a preference rendered server-side re-renders the listing once it is saved', async () => {
  const popover = loadPage().filePreferences();
  await popover.init();
  const calls = recordAjax(popover);
  popover.update('breadcrumbCollapse', 2);
  await settle();
  assert.deepEqual(calls, LISTING);
});

test('pinning a dropped folder refreshes the listing', async () => {
  const ctx = loadPage();
  ctx.fileActions.setPinned = async (uuids) => uuids;
  const section = ctx.pinnedFoldersSection();
  const calls = recordAjax(section);
  await section.onDrop({
    dataTransfer: { getData: () => JSON.stringify({ uuid: 'folder-uuid' }) },
  });
  assert.deepEqual(calls, LISTING);
});

test('saving the shares refreshes the listing so its shared badge updates', async () => {
  const modal = loadPage().shareModal();
  modal.fileUuid = 'file-uuid';
  modal.pendingAdds = [{ type: 'user', target: { id: 3, username: 'ann' }, permission: 'ro' }];
  modal.loadShares = async () => {};
  modal.closeModal = () => {};
  const calls = recordAjax(modal);
  await modal.save();
  assert.deepEqual(calls, LISTING);
});

test('saving the shares from a page without a listing fetches nothing', async () => {
  const modal = loadPage({ listing: false, folderNav: false }).shareModal();
  modal.fileUuid = 'file-uuid';
  modal.pendingAdds = [{ type: 'user', target: { id: 3, username: 'ann' }, permission: 'ro' }];
  modal.loadShares = async () => {};
  let closed = false;
  modal.closeModal = () => { closed = true; };
  const calls = recordAjax(modal);
  await modal.save();
  assert.deepEqual(calls, []);
  assert.equal(closed, true);
});

test('emptying space from the storage dialog refreshes the listing behind it', () => {
  const dialog = loadPage().storageAnalysis();
  dialog.reload = () => {};
  const calls = recordAjax(dialog);
  dialog.afterMutation();
  assert.deepEqual(calls, LISTING);
});

test('the storage dialog refreshes nothing on a page without a listing', () => {
  const dialog = loadPage({ listing: false }).storageAnalysis();
  dialog.reload = () => {};
  const calls = recordAjax(dialog);
  dialog.afterMutation();
  assert.deepEqual(calls, []);
});
