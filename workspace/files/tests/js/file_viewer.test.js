'use strict';

// The shell every Files viewer presentation spreads (file_viewer.js): what an
// openFile does once its panel load settles, when another open went out
// meanwhile, and how it offers the favorite star and the page's properties
// panel.

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

function makeShell({ properties = false, favoriteOk = true, favoriteRefusal = 'This item cannot be marked.' } = {}) {
  const video = { currentTime: 0 };
  const panel = {
    blocked: false,
    live: false,
    location: null,
    newTab: null,
    replaceChildren() {},
    querySelector(selector) {
      if (selector === 'video') return video;
      if (selector === '[data-viewer-blocked]') return this.blocked ? {} : null;
      if (selector === '[data-viewer-live]') return this.live ? {} : null;
      if (selector === '[data-viewer-new-tab]' && this.newTab) {
        const url = this.newTab;
        return { getAttribute: (name) => (name === 'data-viewer-new-tab' ? url : null) };
      }
      if (selector === '[data-viewer-format]' && this.format) {
        const format = this.format;
        return { getAttribute: (name) => (name === 'data-viewer-format' ? format : null) };
      }
      if (selector === '[data-viewer-location]' && this.location) {
        const attrs = this.location;
        return { getAttribute: (name) => (name in attrs ? attrs[name] : null) };
      }
      return null;
    },
  };
  const events = [];
  const actionCalls = [];
  const requests = [];
  const alerts = [];
  const ctx = loadScripts(
    [
      'workspace/files/ui/static/files/ui/js/viewer_panel.js',
      'workspace/files/ui/static/files/ui/js/file_viewer.js',
    ],
    {
      CustomEvent: class {
        constructor(type, opts) {
          this.type = type;
          this.detail = opts && opts.detail;
        }
      },
      dispatchEvent(event) {
        events.push(event);
      },
      fileActions: {
        fetchActions(uuids) {
          const answer = deferred();
          actionCalls.push({ uuids: Array.from(uuids), answer });
          return answer.promise;
        },
        async setFavorite(uuids, favorite) {
          requests.push({ uuids: Array.from(uuids), favorite });
          if (!favoriteOk) throw new Error(favoriteRefusal);
          return Array.from(uuids);
        },
      },
      document: {
        getElementById: (id) => (id === 'viewer-panel' ? panel : null),
        querySelector: () => null,
      },
      getCSRFToken: () => 'token',
      AppAlert: { error: (message) => alerts.push(message) },
    },
  );
  const loads = [];
  const shell = {
    ...ctx.fileViewerShellMixin(),
    _propertiesEnabled: properties,
    _present() {},
    _dismiss() {},
    $ajax() {
      const load = deferred();
      loads.push(load);
      return load.promise;
    },
  };
  return { shell, loads, panel, video, events, actionCalls, requests, alerts };
}

// Lets every pending continuation of the shell run.
function flush() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function shown(events, type) {
  return events.filter((e) => e.type === type).map((e) => ({ ...e.detail }));
}

test('a superseded open does not seek the video the newer one shows', async () => {
  const { shell, loads, video } = makeShell();

  const first = shell.openFile('a', 'a.webm', 'video', false, 30);
  const second = shell.openFile('b', 'b.webm', 'video', false, null);
  loads[1].resolve([{}]);
  await second;
  loads[0].resolve([{}]);
  await first;

  assert.equal(shell.fileUuid, 'b');
  assert.equal(video.currentTime, 0);
});

test('a superseded open does not report the newer panel as blocked or not', async () => {
  const { shell, loads, panel } = makeShell();

  const first = shell.openFile('a', 'a.exe', 'binary', false);
  const second = shell.openFile('b', 'b.exe', 'binary', false);
  panel.blocked = true;
  loads[1].resolve([{}]);
  await second;
  assert.equal(shell.viewerBlocked, true);
  // The first file's answer lands once the second one's panel was cleared
  // for a reload: it must not speak for it.
  panel.blocked = false;
  loads[0].resolve([{}]);
  await first;

  assert.equal(shell.viewerBlocked, true);
});

test('an open the viewer was closed under leaves the closed state alone', async () => {
  const { shell, loads, video } = makeShell();

  const opening = shell.openFile('a', 'a.webm', 'video', false, 30);
  shell._onClosed();
  loads[0].resolve([{}]);
  await opening;

  assert.equal(shell.open, false);
  assert.equal(video.currentTime, 0);
});

test('the open that wins applies its start time and blocked state', async () => {
  const { shell, loads, panel, video } = makeShell();
  panel.blocked = true;

  const opening = shell.openFile('a', 'a.webm', 'video', false, 30);
  loads[0].resolve([{}]);
  await opening;

  assert.equal(video.currentTime, 30);
  assert.equal(shell.viewerBlocked, true);
});

function locationMarker(labels, url = '/files/f?open=a', space = 'personal') {
  return {
    'data-viewer-location': JSON.stringify(labels),
    'data-viewer-location-url': url,
    'data-viewer-location-space': space,
  };
}

test('the header reads the folder off the merged panel', async () => {
  const { shell, loads, panel } = makeShell();
  panel.location = locationMarker(['My Files', 'Photos', 'Brittany']);

  const opening = shell.openFile('a', 'a.jpg', 'image', false);
  assert.equal(shell.fileLocation, null);
  loads[0].resolve([{}]);
  await opening;

  assert.deepStrictEqual({ ...shell.fileLocation, labels: Array.from(shell.fileLocation.labels) }, {
    labels: ['My Files', 'Photos', 'Brittany'],
    url: '/files/f?open=a',
    space: 'personal',
  });
  assert.equal(shell.locationLabel(), 'My Files / Photos / Brittany');
  assert.equal(shell.locationTitle(), 'Show in Files: My Files / Photos / Brittany');
});

test('a superseded open does not name the folder of the newer file', async () => {
  const { shell, loads, panel } = makeShell();

  const first = shell.openFile('a', 'a.jpg', 'image', false);
  const second = shell.openFile('b', 'b.jpg', 'image', false);
  panel.location = locationMarker(['My Files', 'B']);
  loads[1].resolve([{}]);
  await second;
  panel.location = locationMarker(['My Files', 'A']);
  loads[0].resolve([{}]);
  await first;

  assert.equal(shell.locationLabel(), 'My Files / B');
});

test('a panel without a marker, or a closed viewer, names no folder', async () => {
  const { shell, loads, panel } = makeShell();

  const opening = shell.openFile('a', 'a.jpg', 'image', false);
  loads[0].resolve([{}]);
  await opening;
  assert.equal(shell.fileLocation, null);
  assert.equal(shell.locationLabel(), '');

  panel.location = locationMarker(['My Files']);
  const again = shell.openFile('b', 'b.jpg', 'image', false);
  loads[1].resolve([{}]);
  await again;
  shell._onClosed();
  assert.equal(shell.fileLocation, null);
});

test('a deep path keeps its root and the two folders nearest the file', async () => {
  const { shell, loads, panel } = makeShell();
  panel.location = locationMarker(['Family', 'Events', '2019', 'Wedding', 'Cake'], '', 'shared');

  const opening = shell.openFile('a', 'a.jpg', 'image', false);
  loads[0].resolve([{}]);
  await opening;

  assert.equal(shell.locationLabel(), 'Family / … / Wedding / Cake');
  assert.equal(shell.locationTitle(), 'Family / Events / 2019 / Wedding / Cake');
});

test('without properties the shell offers no properties, whatever the registry says', async () => {
  const { shell, actionCalls, events } = makeShell();

  shell.openFile('a', 'a.jpg', 'image', false);
  actionCalls[0].answer.resolve({ a: [{ id: 'properties' }] });
  await flush();

  assert.equal(shell.canShowProperties, false);
  shell.toggleProperties();
  assert.deepEqual(shown(events, 'open-properties'), []);
  assert.deepEqual(shown(events, 'viewer-file-shown'), []);
});

test('the star reads its state from the registry', async () => {
  const { shell, actionCalls } = makeShell();

  shell.openFile('a', 'a.jpg', 'image', false);
  assert.equal(shell.canFavorite, false);
  actionCalls[0].answer.resolve({
    a: [{ id: 'toggle_favorite', state: { is_favorite: true } }],
  });
  await flush();

  assert.equal(shell.canFavorite, true);
  assert.equal(shell.isFavorite, true);
});

test('a file the registry gives no favorite action gets no star', async () => {
  const { shell, actionCalls, requests } = makeShell();

  shell.openFile('a', 'a.jpg', 'image', false);
  actionCalls[0].answer.resolve({ a: [{ id: 'view' }] });
  await flush();
  await shell.toggleFavorite();

  assert.equal(shell.canFavorite, false);
  assert.deepEqual(requests, []);
});

test('starring the file tells the page, unstarring too', async () => {
  const { shell, actionCalls, requests, events } = makeShell();
  shell.openFile('a', 'a.jpg', 'image', false);
  actionCalls[0].answer.resolve({
    a: [{ id: 'toggle_favorite', state: { is_favorite: false } }],
  });
  await flush();

  await shell.toggleFavorite();
  assert.equal(shell.isFavorite, true);
  await shell.toggleFavorite();
  assert.equal(shell.isFavorite, false);

  assert.deepEqual(requests.map((r) => ({ ...r, uuids: [...r.uuids] })), [
    { uuids: ['a'], favorite: true },
    { uuids: ['a'], favorite: false },
  ]);
  assert.deepEqual(shown(events, 'file-favorite-changed'), [
    { uuid: 'a', isFavorite: true },
    { uuid: 'a', isFavorite: false },
  ]);
});

test('a refused star keeps its state and says why', async () => {
  const { shell, actionCalls, events, alerts } = makeShell({ favoriteOk: false });
  shell.openFile('a', 'a.jpg', 'image', false);
  actionCalls[0].answer.resolve({
    a: [{ id: 'toggle_favorite', state: { is_favorite: false } }],
  });
  await flush();

  await shell.toggleFavorite();

  assert.equal(shell.isFavorite, false);
  assert.deepEqual(shown(events, 'file-favorite-changed'), []);
  assert.deepEqual(Array.from(alerts), ['This item cannot be marked.']);
});

test('a star refused without a reason says so in the words of the viewer', async () => {
  const { shell, actionCalls, alerts } = makeShell({ favoriteOk: false, favoriteRefusal: '' });
  shell.openFile('a', 'a.jpg', 'image', false);
  actionCalls[0].answer.resolve({
    a: [{ id: 'toggle_favorite', state: { is_favorite: false } }],
  });
  await flush();

  await shell.toggleFavorite();

  assert.deepEqual(Array.from(alerts), ['Failed to update favorites']);
});

test('the properties button waits for the registry, then follows its answer', async () => {
  const { shell, actionCalls, events } = makeShell({ properties: true });

  shell.openFile('a', 'a.jpg', 'image', false);
  assert.equal(shell.canShowProperties, false);
  assert.deepEqual(actionCalls[0].uuids, ['a']);
  actionCalls[0].answer.resolve({ a: [{ id: 'view' }, { id: 'properties' }] });
  await flush();

  assert.equal(shell.canShowProperties, true);
  assert.deepEqual(shown(events, 'viewer-file-shown'), [{ uuid: 'a', properties: true }]);

  shell.toggleProperties();
  assert.deepEqual(shown(events, 'open-properties'), [{ uuid: 'a', nodeType: 'file' }]);
});

test('a file the registry refuses gets no properties button', async () => {
  const { shell, actionCalls, events } = makeShell({ properties: true });

  shell.openFile('a', 'a.jpg', 'image', false);
  actionCalls[0].answer.resolve(null);
  await flush();

  assert.equal(shell.canShowProperties, false);
  shell.toggleProperties();
  assert.deepEqual(shown(events, 'open-properties'), []);
  assert.deepEqual(shown(events, 'viewer-file-shown'), [{ uuid: 'a', properties: false }]);
});

test('an answer about a file the gallery left behind is dropped', async () => {
  const { shell, actionCalls, events } = makeShell({ properties: true });

  shell.openFile('a', 'a.jpg', 'image', false);
  shell.openFile('b', 'b.jpg', 'image', false);
  actionCalls[1].answer.resolve({ b: [] });
  actionCalls[0].answer.resolve({ a: [{ id: 'properties' }] });
  await flush();

  assert.equal(shell.canShowProperties, false);
  assert.deepEqual(shown(events, 'viewer-file-shown'), [{ uuid: 'b', properties: false }]);
});

// The modal presentation (fileViewerModal): its items are not Files rows, so
// the gallery, the endpoints, the registry and the history are its options.
// *more* maps a gallery id to the pages its listing still holds, each a list
// of items: while one is left the gallery ends with a [data-gallery-more]
// element whose load() appends it, a new element each time, as a swap does.
function makeModal(options = {}, { items = {}, more = {}, location = 'http://x/chat/c' } = {}) {
  const panel = {
    locked: false,
    replaceChildren() {},
    querySelector(selector) {
      return selector === '[data-viewer-locked]' && this.locked ? {} : null;
    },
  };
  const actionCalls = [];
  const history = [];
  const listeners = {};
  const loadsMore = [];
  // id -> [{uuid, name, type}], each a gallery container holding its items.
  const containers = {};
  // id -> the elements of that gallery in page order, for a test to put one
  // standing for unloaded items among them (letGo below).
  const lists = {};
  const row = (item) => ({
    offsetParent: {},
    dataset: {},
    hasAttribute: () => false,
    getAttribute(attr) {
      return {
        'data-attachment-uuid': item.uuid,
        'data-attachment-name': item.name,
        'data-attachment-type': item.type,
      }[attr] ?? null;
    },
  });
  for (const [id, list] of Object.entries(items)) {
    const rows = [];
    lists[id] = rows;
    const add = (item) => rows.push(row(item));
    list.forEach(add);
    const pages = [...(more[id] || [])];
    let sentinel = null;
    const renew = () => {
      sentinel = pages.length
        ? {
          offsetParent: {},
          dataset: {},
          hasAttribute: (name) => name === 'data-gallery-more',
          async load() {
            loadsMore.push(id);
            pages.shift().forEach(add);
            renew();
          },
        }
        : null;
    };
    renew();
    containers[id] = {
      querySelectorAll: () => (sentinel ? [...rows, sentinel] : rows),
      querySelector(selector) {
        const uuid = /="([^"]+)"/.exec(selector)[1];
        return rows.find((r) => r.getAttribute('data-attachment-uuid') === uuid) || null;
      },
    };
  }
  const win = { href: location };
  // The editor in the panel: `hold` is what it pushes into viewer-leaving
  // while it holds unsaved changes, null when it holds none.
  const editor = { hold: null };
  const ctx = loadScripts(
    [
      'workspace/files/ui/static/files/ui/js/viewer_panel.js',
      'workspace/files/ui/static/files/ui/js/file_viewer.js',
    ],
    {
      CustomEvent: class {
        constructor(type, opts) {
          this.type = type;
          this.detail = opts && opts.detail;
        }
      },
      dispatchEvent(event) {
        if (event.type === 'viewer-leaving' && editor.hold) event.detail.holds.push(editor.hold);
      },
      addEventListener(type, handler) {
        listeners[type] = handler;
      },
      removeEventListener() {},
      attachSwipeNavigation: () => () => {},
      fileActions: {
        fetchActions(uuids) {
          actionCalls.push(Array.from(uuids));
          return new Promise(() => {});
        },
      },
      document: {
        getElementById: (id) => (id === 'viewer-panel' ? panel : containers[id] || null),
        querySelectorAll: () => [],
      },
      navHistory: {
        push: (url) => { history.push(['push', String(url)]); win.href = String(url); },
        replace: (url) => { history.push(['replace', String(url)]); win.href = String(url); },
        returnTo: (url) => { history.push(['returnTo', String(url)]); win.href = String(url); },
      },
      isValidUuid: () => true,
      Alpine: { $data: (el) => el },
      URL,
      URLSearchParams,
    },
  );
  Object.defineProperty(ctx, 'location', { get: () => new URL(win.href) });
  const dialog = {
    open: false,
    showModal() { this.open = true; },
    close() { this.open = false; },
  };
  const loads = [];
  const modal = {
    ...ctx.fileViewerModal(options),
    $refs: { dialog },
    $ajax(url) {
      loads.push(url);
      return new Promise(() => {});
    },
  };
  modal.init();
  const opener = (detail) => listeners[options.event]({ detail });
  const restore = (href) => { win.href = href; return listeners['nav:restore'](); };
  return { modal, panel, dialog, loads, loadsMore, actionCalls, history, opener, restore, listeners, lists, row, editor };
}

// Takes the items from `from` to `to` out of a gallery's page and leaves one
// element standing for them, as a Photos timeline does with the rows far
// from the screen: its load() puts them back in its place. `counted: false`
// makes it one that cannot tell how many items it stands for; `empty` one
// whose read brings nothing; `perRead` one whose read brings that many, its
// first ones, and leaves it standing for the rest.
function letGo({ lists, row }, id, from, to, { counted = true, empty = false, perRead = Infinity } = {}) {
  const rows = lists[id];
  const uuidOf = (el) => el.getAttribute('data-attachment-uuid');
  const start = rows.findIndex((el) => uuidOf(el) === from);
  const gone = rows.slice(start, rows.findIndex((el) => uuidOf(el) === to) + 1);
  const stub = {
    offsetParent: {},
    dataset: counted ? { galleryCount: String(gone.length) } : {},
    loads: 0,
    getAttribute: () => null,
    hasAttribute: (name) => name === 'data-gallery-more' || (counted && name === 'data-gallery-count'),
    async load() {
      stub.loads += 1;
      if (empty) return;
      const back = gone.splice(0, perRead).map((el) => row({ uuid: uuidOf(el), name: `${uuidOf(el)}.png` }));
      rows.splice(rows.indexOf(stub), gone.length ? 0 : 1, ...back);
      if (counted) stub.dataset.galleryCount = String(gone.length);
    },
  };
  rows.splice(start, gone.length, stub);
  return stub;
}

const LETTERS = ['a', 'b', 'c', 'd', 'e'].map((uuid) => ({ uuid, name: `${uuid}.png` }));

test('the modal opens on its own event and fills the endpoints with the uuid', () => {
  const { modal, dialog, loads } = makeModal({
    event: 'open-chat-attachment-viewer',
    viewerUrl: '/chat/view-attachment/{uuid}',
    downloadUrl: '/api/v1/chat/attachments/{uuid}',
  });
  modal.openFile('a', 'a.png', 'image/png', false);

  assert.equal(dialog.open, true);
  assert.deepEqual(Array.from(loads), ['/chat/view-attachment/a']);
  assert.equal(modal.downloadUrl, '/api/v1/chat/attachments/a');
});

test('the opener names the endpoints of the item it opens', () => {
  const { modal, loads, opener } = makeModal({
    event: 'open-task-attachment-viewer',
    viewerUrl: '/projects/view-attachment/{uuid}',
  });

  opener({ uuid: 'f', name: 'logo.png', type: 'image', viewerUrl: '/files/view/f', downloadUrl: '/dl/f' });

  assert.equal(modal.fileName, 'logo.png');
  assert.deepEqual(Array.from(loads), ['/files/view/f']);
  assert.equal(modal.downloadUrl, '/dl/f');
});

test('an item that is not a Files file asks the registry nothing', () => {
  const { modal, actionCalls, opener } = makeModal({ event: 'open' });

  opener({ uuid: 'a', name: 'a.png', type: 'image/png' });

  assert.equal(modal.filesItem, false);
  assert.equal(modal.canFavorite, false);
  assert.deepEqual(actionCalls, []);
});

test('an opener saying isFile brings the registry in for its item only', () => {
  const { modal, actionCalls, opener } = makeModal(
    { event: 'open', gallery: 'messages' },
    { items: { messages: [{ uuid: 'f', name: 'f.png' }, { uuid: 'g', name: 'g.png' }] } },
  );

  opener({ uuid: 'f', name: 'f.png', type: 'image', isFile: true });
  assert.equal(modal.filesItem, true);
  modal.navigateNext();

  assert.equal(modal.fileUuid, 'g');
  assert.equal(modal.filesItem, false);
  assert.deepEqual(actionCalls.map((uuids) => Array.from(uuids)), [['f']]);
});

test('the gallery is the element the opener names, else the default one', () => {
  const { modal, opener } = makeModal(
    { event: 'open', gallery: 'messages' },
    {
      items: {
        messages: [{ uuid: 'a', name: 'a.png' }, { uuid: 'b', name: 'b.png' }],
        thread: [{ uuid: 't1', name: 't1.png' }, { uuid: 't2', name: 't2.png' }],
      },
    },
  );

  opener({ uuid: 't1', name: 't1.png', galleryId: 'thread' });
  modal.navigateNext();
  assert.equal(modal.fileName, 't2.png');
  modal.navigateNext();
  assert.equal(modal.fileUuid, 't2');

  opener({ uuid: 'a', name: 'a.png' });
  modal.navigateNext();
  assert.equal(modal.fileName, 'b.png');
});

test('past the last file loaded, stepping reads the listing further first', async () => {
  const { modal, loadsMore, opener } = makeModal(
    { event: 'open', gallery: 'listing' },
    {
      items: { listing: [{ uuid: 'a', name: 'a.png' }] },
      more: { listing: [[], [{ uuid: 'b', name: 'b.png' }]] },
    },
  );

  opener({ uuid: 'a', name: 'a.png' });
  assert.equal(modal._hasNext(), true);
  await modal.navigateNext();

  assert.equal(modal.fileUuid, 'b');
  assert.deepEqual(Array.from(loadsMore), ['listing', 'listing']);
  assert.equal(modal._hasNext(), false);
});

test('the last file of a listing read whole steps nowhere and reads nothing', async () => {
  const { modal, loadsMore, opener } = makeModal(
    { event: 'open', gallery: 'listing' },
    { items: { listing: [{ uuid: 'a', name: 'a.png' }, { uuid: 'b', name: 'b.png' }] } },
  );

  opener({ uuid: 'b', name: 'b.png' });
  await modal.navigateNext();

  assert.equal(modal.fileUuid, 'b');
  assert.deepEqual(Array.from(loadsMore), []);
});

test('a page that fails to load leaves the viewer on its file', async () => {
  const { modal, opener } = makeModal(
    { event: 'open', gallery: 'listing' },
    {
      items: { listing: [{ uuid: 'a', name: 'a.png' }] },
      more: { listing: [[{ uuid: 'b', name: 'b.png' }]] },
    },
  );
  const sentinel = modal._galleryMore();
  let calls = 0;
  sentinel.load = async () => { calls += 1; };

  opener({ uuid: 'a', name: 'a.png' });
  await modal.navigateNext();

  assert.equal(modal.fileUuid, 'a');
  assert.equal(calls, 1);
});

// The sentinel's next page, held until the returned function lets it land.
function holdNextPage(modal) {
  const sentinel = modal._galleryMore();
  const load = sentinel.load.bind(sentinel);
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  sentinel.load = async () => { await held; return load(); };
  return release;
}

test('editing started while the next page loads keeps the viewer on its file', async () => {
  const { modal, opener } = makeModal(
    { event: 'open', gallery: 'listing' },
    {
      items: { listing: [{ uuid: 'a', name: 'a.png' }] },
      more: { listing: [[{ uuid: 'b', name: 'b.png' }]] },
    },
  );
  opener({ uuid: 'a', name: 'a.png' });
  const release = holdNextPage(modal);

  const stepping = modal.navigateNext();
  modal.panelEditing = true;
  release();
  await stepping;

  assert.equal(modal.fileUuid, 'a');
  assert.equal(modal.panelEditing, true);
});

test('a step back while the next page loads is not undone by it', async () => {
  const { modal, opener } = makeModal(
    { event: 'open', gallery: 'listing' },
    {
      items: { listing: [{ uuid: 'a', name: 'a.png' }, { uuid: 'b', name: 'b.png' }] },
      more: { listing: [[{ uuid: 'c', name: 'c.png' }]] },
    },
  );
  opener({ uuid: 'b', name: 'b.png' });
  const release = holdNextPage(modal);

  const stepping = modal.navigateNext();
  modal.navigatePrev();
  release();
  await stepping;

  assert.equal(modal.fileUuid, 'a');
});

test('items the page let go count in the pager, where they stand', () => {
  const made = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });
  letGo(made, 'timeline', 'b', 'd');

  made.opener({ uuid: 'e', name: 'e.png' });

  assert.equal(made.modal._currentIndex(), 4);
  assert.equal(made.modal._totalViewable(), 5);
  // Every item is accounted for: the count is not open-ended.
  assert.equal(made.modal._galleryMore(), null);
});

test('stepping back into items the page let go reads them first', async () => {
  const made = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });
  const stub = letGo(made, 'timeline', 'b', 'd');
  made.opener({ uuid: 'e', name: 'e.png' });
  assert.equal(made.modal._hasPrev(), true);

  await made.modal.navigatePrev();

  assert.equal(made.modal.fileUuid, 'd');
  assert.equal(stub.loads, 1);
});

test('stepping forward does not skip the items the page let go', async () => {
  const made = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });
  letGo(made, 'timeline', 'b', 'd');
  made.opener({ uuid: 'a', name: 'a.png' });

  await made.modal.navigateNext();

  assert.equal(made.modal.fileUuid, 'b');
});

test('items let go whose read brings nothing leave the viewer on its file', async () => {
  for (const [from, step] of [['e', 'navigatePrev'], ['a', 'navigateNext']]) {
    const made = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });
    const stub = letGo(made, 'timeline', 'b', 'd', { empty: true });
    made.opener({ uuid: from, name: `${from}.png` });

    await made.modal[step]();

    assert.equal(made.modal.fileUuid, from, step);
    assert.equal(stub.loads, 1, step);
  }
});

test('going back, items that come a few at a time are read until the nearest is in', async () => {
  // One read brings the first items an element stands for, and the step
  // back wants its last: the element is read again while it gives some.
  const made = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });
  const stub = letGo(made, 'timeline', 'b', 'd', { perRead: 1 });
  made.opener({ uuid: 'e', name: 'e.png' });

  await made.modal.navigatePrev();

  assert.equal(made.modal.fileUuid, 'd');
  assert.equal(stub.loads, 3);
});

test('each read the viewer waited on is one more for the pager to follow', async () => {
  // The pager reads the page, which tells Alpine nothing: a read that
  // took an element away, bringing no item, still has to redraw it.
  const made = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });
  letGo(made, 'timeline', 'b', 'd', { empty: true });
  made.opener({ uuid: 'e', name: 'e.png' });
  assert.equal(made.modal._galleryReads, 0);

  await made.modal.navigatePrev();

  assert.equal(made.modal._galleryReads, 1);
});

test('items still to load before the first one are stepped into, and leave the count open', async () => {
  const made = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });
  const above = letGo(made, 'timeline', 'a', 'b', { counted: false });
  made.opener({ uuid: 'c', name: 'c.png' });

  assert.equal(made.modal._galleryMore(), above);
  assert.equal(made.modal._currentIndex(), 0);
  assert.equal(made.modal._hasPrev(), true);
  await made.modal.navigatePrev();

  assert.equal(made.modal.fileUuid, 'b');
  assert.equal(made.modal._galleryMore(), null);
});

test('the first and the last item of a gallery held whole lead nowhere', () => {
  const { modal, opener } = makeModal({ event: 'open', gallery: 'timeline' }, { items: { timeline: LETTERS } });

  opener({ uuid: 'a', name: 'a.png' });
  assert.deepEqual([modal._hasPrev(), modal._hasNext()], [false, true]);

  opener({ uuid: 'e', name: 'e.png' });
  assert.deepEqual([modal._hasPrev(), modal._hasNext()], [true, false]);
});

test('a modal without a gallery steps nowhere', () => {
  const { modal, opener } = makeModal({ event: 'open' });

  opener({ uuid: 'a', name: 'a.png' });

  assert.equal(modal._totalViewable(), 0);
  modal.navigateNext();
  assert.equal(modal.fileUuid, 'a');
});

test('without history, opening and closing write none', () => {
  const { modal, dialog, history, opener, listeners } = makeModal({ event: 'open' });

  opener({ uuid: 'a', name: 'a.png' });
  modal.close();

  assert.equal(dialog.open, false);
  assert.equal(modal.open, false);
  assert.deepEqual(history, []);
  assert.equal(listeners['nav:restore'], undefined);
});

test('with history, opening adds an entry, stepping rewrites it, closing steps back', () => {
  const { modal, history, opener } = makeModal(
    { event: 'open', gallery: 'messages', history: true },
    { items: { messages: [{ uuid: 'a', name: 'a.png' }, { uuid: 'b', name: 'b.png' }] } },
  );

  opener({ uuid: 'a', name: 'a.png' });
  modal.navigateNext();
  modal.close();

  assert.deepEqual(history.map((entry) => Array.from(entry)), [
    ['push', 'http://x/chat/c?open=a'],
    ['replace', 'http://x/chat/c?open=b'],
    ['returnTo', 'http://x/chat/c'],
  ]);
});

test('back closes the modal, forward reopens what the opener showed', async () => {
  const { modal, dialog, loads, opener, restore } = makeModal({
    event: 'open',
    viewerUrl: '/projects/view-attachment/{uuid}',
    history: true,
  });
  modal.$ajax = async (url) => {
    loads.push(url);
    return [{}];
  };
  opener({ uuid: 'a', name: 'a.png', type: 'image/png', downloadUrl: '/dl/a' });
  await flush();

  await restore('http://x/chat/c');
  assert.equal(dialog.open, false);
  assert.equal(modal.open, false);

  await restore('http://x/chat/c?open=a');
  assert.equal(dialog.open, true);
  assert.equal(modal.fileName, 'a.png');
  assert.equal(modal.downloadUrl, '/dl/a');
  assert.deepEqual(Array.from(loads), ['/projects/view-attachment/a', '/projects/view-attachment/a']);
});

test('the dialog closing itself (Escape, backdrop) goes through close', () => {
  const { modal, dialog, history, opener } = makeModal({ event: 'open', history: true });
  opener({ uuid: 'a', name: 'a.png' });

  dialog.close();
  modal._onDialogClose();

  assert.equal(modal.open, false);
  assert.deepEqual(history.map((entry) => Array.from(entry)).at(-1), ['returnTo', 'http://x/chat/c']);
});

test('a close event landing after a reopen leaves the new item open', () => {
  const { modal, dialog, opener } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.png' });
  modal.close();
  opener({ uuid: 'b', name: 'b.png' });

  modal._onDialogClose();

  assert.equal(dialog.open, true);
  assert.equal(modal.fileUuid, 'b');
});

test('a Files file offers a new tab once the registry allows it', async () => {
  const { shell, loads, panel, actionCalls } = makeShell();
  panel.newTab = '/api/v1/files/a/content';

  const opening = shell.openFile('a', 'a.pdf', 'pdf', false);
  loads[0].resolve([{}]);
  await opening;
  assert.equal(shell.newTabHref(), null);

  actionCalls[0].answer.resolve({ a: [{ id: 'open_new_tab' }] });
  await flush();
  assert.equal(shell.newTabHref(), '/api/v1/files/a/content');
});

test('a Files file the registry keeps out of a tab offers none', async () => {
  const { shell, loads, panel, actionCalls } = makeShell();
  panel.newTab = '/api/v1/files/a/content';

  const opening = shell.openFile('a', 'a.pdf', 'pdf', false);
  loads[0].resolve([{}]);
  await opening;
  actionCalls[0].answer.resolve({ a: [{ id: 'toggle_favorite' }] });
  await flush();

  assert.equal(shell.newTabHref(), null);
});

test('an attachment offers the new tab its panel names, with no registry', async () => {
  const { shell, loads, panel, actionCalls } = makeShell();
  shell._filesItems = false;
  panel.newTab = '/api/v1/chat/attachments/a';

  const opening = shell.openFile('a', 'a.pdf', 'pdf', false);
  loads[0].resolve([{}]);
  await opening;

  assert.equal(actionCalls.length, 0);
  assert.equal(shell.newTabHref(), '/api/v1/chat/attachments/a');
});

test('no marker, a blocked file or a closed viewer offers no new tab', async () => {
  const { shell, loads, panel, actionCalls } = makeShell();

  const plain = shell.openFile('a', 'a.txt', 'text', false);
  loads[0].resolve([{}]);
  await plain;
  actionCalls[0].answer.resolve({ a: [{ id: 'open_new_tab' }] });
  await flush();
  assert.equal(shell.newTabHref(), null);

  panel.newTab = '/api/v1/files/b/content';
  panel.blocked = true;
  const blocked = shell.openFile('b', 'b.pdf', 'pdf', false);
  loads[1].resolve([{}]);
  await blocked;
  actionCalls[1].answer.resolve({ b: [{ id: 'open_new_tab' }] });
  await flush();
  assert.equal(shell.newTabHref(), null);

  panel.blocked = false;
  panel.newTab = '/api/v1/files/c/content';
  const shownFile = shell.openFile('c', 'c.pdf', 'pdf', false);
  loads[2].resolve([{}]);
  await shownFile;
  actionCalls[2].answer.resolve({ c: [{ id: 'open_new_tab' }] });
  await flush();
  assert.equal(shell.newTabHref(), '/api/v1/files/c/content');
  shell._onClosed();
  assert.equal(shell.newTabHref(), null);
});

test('a panel that follows its file by itself says so, until another is shown', async () => {
  const { shell, loads, panel } = makeShell();

  panel.live = true;
  const office = shell.openFile('a', 'a.docx', 'docx', false);
  loads[0].resolve([{}]);
  await office;
  assert.equal(shell.panelLive, true);

  panel.live = false;
  const image = shell.openFile('b', 'b.png', 'image', false);
  assert.equal(shell.panelLive, false);
  loads[1].resolve([{}]);
  await image;
  assert.equal(shell.panelLive, false);

  shell.panelLive = true;
  shell._onClosed();
  assert.equal(shell.panelLive, false);
});

test('news of the open file loads its panel again, news of another does not', () => {
  const { loads, opener, listeners } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.txt', type: 'text' });
  assert.equal(loads.length, 1);

  listeners['sse:files.file.updated']({ detail: { uuid: 'b' } });
  assert.equal(loads.length, 1);

  listeners['sse:files.file.updated']({ detail: { uuid: 'a' } });
  assert.equal(loads.length, 2);

  // A lock has no identifier of its own: its event names the file.
  listeners['sse:files.lock.released']({ detail: { file: 'a' } });
  assert.equal(loads.length, 3);
});

test('a panel that follows its file by itself is not loaded again on new content', () => {
  const { modal, loads, opener, listeners } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.docx', type: 'docx' });
  modal.panelLive = true;

  listeners['sse:files.file.updated']({ detail: { uuid: 'a' } });

  assert.equal(loads.length, 1);
});

test('a lock let go loads even such a panel again: opened read-only, it can now edit', () => {
  const { modal, loads, opener, listeners } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.docx', type: 'docx' });
  modal.panelLive = true;

  listeners['sse:files.lock.released']({ detail: { file: 'a' } });

  assert.equal(loads.length, 2);
});

function galleryRow(attrs, dataset) {
  return { getAttribute: (name) => (name in attrs ? attrs[name] : null), dataset };
}

test('a filmstrip item reads its thumbnail, icon and sensitivity off its row', () => {
  const { shell } = makeShell();
  const filesRow = galleryRow(
    { 'data-uuid': 'a', 'data-display-name': 'notes.md', 'data-file-type': 'markdown' },
    { viewer: 'markdown', thumbnail: '', icon: 'file-text', sensitiveLevel: '0' },
  );
  const tile = galleryRow(
    { 'data-uuid': 'b', 'data-display-name': 'beach.jpg', 'data-file-type': 'jpeg' },
    { viewer: 'image', thumbnail: '/t/b?size=128', sensitive: '2' },
  );
  const video = galleryRow(
    { 'data-uuid': 'c', 'data-display-name': 'clip.mp4', 'data-file-type': 'mp4' },
    { viewer: 'video', thumbnail: '' },
  );

  const fromRow = shell._item(filesRow);
  assert.deepStrictEqual(
    [fromRow.thumbnail, fromRow.icon, fromRow.sensitive],
    ['', 'file-text', 0],
  );
  const fromTile = shell._item(tile);
  assert.deepStrictEqual(
    [fromTile.thumbnail, fromTile.icon, fromTile.sensitive],
    ['/t/b?size=128', 'image', 2],
  );
  assert.equal(shell._item(video).icon, 'video');
});

test('the filmstrip shows the files around the one on screen, none for a lone file', () => {
  const { shell } = makeShell();
  const uuids = Array.from({ length: 40 }, (_, i) => `f${i}`);
  shell._getViewableFiles = () => uuids.map((uuid) => ({ uuid }));

  shell.fileUuid = 'f20';
  const around = Array.from(shell.filmstripItems(), (item) => item.uuid);
  assert.equal(around.length, 25);
  assert.equal(around[0], 'f8');
  assert.equal(around[24], 'f32');

  shell.fileUuid = 'f1';
  assert.equal(shell.filmstripItems()[0].uuid, 'f0');

  shell.fileUuid = 'elsewhere';
  assert.equal(shell.filmstripItems().length, 0);

  shell._getViewableFiles = () => [{ uuid: 'f0' }];
  shell.fileUuid = 'f0';
  assert.equal(shell.filmstripItems().length, 0);
});

// An editor holding unsaved changes: each question it asks is answered by
// the test, through the deferred it leaves in `asked`.
function unsavedEditor(editor) {
  const asked = [];
  editor.hold = () => {
    const answer = deferred();
    asked.push(answer);
    return answer.promise;
  };
  return asked;
}

test('closing over unsaved changes asks the editor, and staying keeps the file open', async () => {
  const { modal, dialog, history, opener, editor } = makeModal({ event: 'open', history: true });
  opener({ uuid: 'a', name: 'a.txt' });
  const asked = unsavedEditor(editor);

  const closing = modal.close();
  assert.equal(asked.length, 1);
  assert.equal(modal.open, true);
  asked[0].resolve(false);

  assert.equal(await closing, false);
  assert.equal(modal.open, true);
  assert.equal(dialog.open, true);
  assert.deepEqual(history.map((entry) => entry[0]), ['push']);
});

test('the viewer closes once the editor lets its changes go', async () => {
  const { modal, history, opener, editor } = makeModal({ event: 'open', history: true });
  opener({ uuid: 'a', name: 'a.txt' });
  const asked = unsavedEditor(editor);

  const closing = modal.close();
  asked[0].resolve(true);

  assert.equal(await closing, true);
  assert.equal(modal.open, false);
  assert.deepEqual(Array.from(history.at(-1)), ['returnTo', 'http://x/chat/c']);
});

test('a second close while the editor asks asks nothing more', async () => {
  const { modal, opener, editor } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.txt' });
  const asked = unsavedEditor(editor);

  const first = modal.close();
  const second = modal.close();
  assert.equal(await second, false);
  assert.equal(asked.length, 1);
  asked[0].resolve(true);
  await first;

  assert.equal(modal.open, false);
});

test('stepping to the next file waits for the editor, and staying stays', async () => {
  const { modal, opener, editor } = makeModal(
    { event: 'open', gallery: 'messages' },
    { items: { messages: LETTERS } },
  );
  opener({ uuid: 'a', name: 'a.png' });
  const asked = unsavedEditor(editor);

  const staying = modal.navigateNext();
  asked[0].resolve(false);
  await staying;
  assert.equal(modal.fileUuid, 'a');

  const going = modal.navigateNext();
  asked[1].resolve(true);
  await going;
  assert.equal(modal.fileUuid, 'b');
});

test('a filmstrip pick waits for the editor too', async () => {
  const { modal, opener, editor } = makeModal(
    { event: 'open', gallery: 'messages' },
    { items: { messages: LETTERS } },
  );
  opener({ uuid: 'a', name: 'a.png' });
  const asked = unsavedEditor(editor);

  const picking = modal.showFile('c', 'c.png', 'image');
  asked[0].resolve(false);
  await picking;

  assert.equal(modal.fileUuid, 'a');
});

test('back over unsaved changes the editor keeps puts the file back in the address', async () => {
  const { modal, history, opener, restore, editor } = makeModal({ event: 'open', history: true });
  opener({ uuid: 'a', name: 'a.txt' });
  const asked = unsavedEditor(editor);

  const back = restore('http://x/chat/c');
  asked[0].resolve(false);
  await back;

  assert.equal(modal.open, true);
  assert.deepEqual(Array.from(history.at(-1)), ['push', 'http://x/chat/c?open=a']);
});

test('the dialog the browser closed anyway comes back when the editor keeps its file', async () => {
  const { modal, dialog, opener, editor } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.txt' });
  const asked = unsavedEditor(editor);

  dialog.close();
  modal._onDialogClose();
  asked[0].resolve(false);
  await flush();

  assert.equal(modal.open, true);
  assert.equal(dialog.open, true);
});

test('a stream back up loads a file read-only under a lock again, and no other', () => {
  const { modal, panel, loads, opener, listeners } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.txt', type: 'text' });
  modal.viewerLoading = false;

  listeners['sse:reconnect']();
  assert.equal(loads.length, 1);

  panel.locked = true;
  listeners['sse:reconnect']();
  assert.equal(loads.length, 2);

  modal.open = false;
  listeners['sse:reconnect']();
  assert.equal(loads.length, 2);
});

test('a stream back up starts a load over as it was asked: its answer may predate a release', () => {
  const { modal, loads, listeners } = makeModal({ event: 'open' });
  const opened = [];
  modal.openFile('a', 'a.webm', 'video', false, 30, true);
  const openFile = modal.openFile;
  modal.openFile = function (...args) {
    opened.push(args);
    return openFile.apply(this, args);
  };

  listeners['sse:reconnect']();

  assert.equal(loads.length, 2);
  assert.notEqual(loads[1], loads[0], 'alpine-ajax would hand it the answer on its way');
  assert.deepEqual(opened, [['a', 'a.webm', 'video', false, 30, true]]);
});

test('news of the file is not loaded over an editor holding unsaved changes', () => {
  const { loads, opener, listeners, editor } = makeModal({ event: 'open' });
  opener({ uuid: 'a', name: 'a.txt', type: 'text' });
  unsavedEditor(editor);

  listeners['sse:files.file.updated']({ detail: { uuid: 'a' } });
  listeners['sse:files.lock.released']({ detail: { file: 'a' } });

  assert.equal(loads.length, 1);
});

test('the header names the format the panel gives, the type until then', async () => {
  const { shell, loads, panel } = makeShell();
  panel.format = 'LOG';

  const opening = shell.openFile('a', 'timeline.log', 'csv', false);
  assert.equal(shell.fileFormat, 'csv');
  loads[0].resolve([{}]);
  await opening;
  assert.equal(shell.fileFormat, 'LOG');

  shell._onClosed();
  assert.equal(shell.fileFormat, '');
});
