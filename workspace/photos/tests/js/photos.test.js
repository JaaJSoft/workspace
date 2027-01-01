const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

function load({ mobile = false, collapsed = false, observers = [], ...extra } = {}) {
  const saved = [];
  const dispatched = [];
  class FakeObserver {
    constructor(callback, options) {
      this.callback = callback;
      this.options = options;
      this.observed = [];
      this.disconnected = false;
      observers.push(this);
    }
    observe(el) { this.observed.push(el); }
    disconnect() { this.disconnected = true; }
  }
  const ctx = loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/text.js',
      'workspace/common/static/ui/js/api_errors.js',
      'workspace/core/static/core/js/user_settings.js',
      // The real mixin: photos.js spreads it, and the menu drives it.
      'workspace/files/ui/static/files/ui/js/properties_panel.js',
      'workspace/photos/ui/static/photos/ui/js/faces.js',
      'workspace/photos/ui/static/photos/ui/js/import.js',
      'workspace/photos/ui/static/photos/ui/js/hidden.js',
      'workspace/photos/ui/static/photos/ui/js/capture_details.js',
      'workspace/photos/ui/static/photos/ui/js/timeline_sentinel.js',
      'workspace/photos/ui/static/photos/ui/js/timeline_window.js',
      'workspace/photos/ui/static/photos/ui/js/photos.js',
      'workspace/files/ui/static/files/ui/js/file_operations.js',
    ],
    {
      sidebarPreference: sidebarPreferenceStub({ initial: collapsed, save: (m, v) => saved.push([m, v]), narrow: mobile }),
      matchMedia: () => ({ matches: mobile }),
      document: { getElementById: () => null, querySelector: () => null },
      IntersectionObserver: FakeObserver,
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
      dispatchEvent: (event) => dispatched.push(event),
      tagsMixin: () => ({
        toggleFileTag: async () => {},
        loadTags() { this.tagsLoaded = (this.tagsLoaded || 0) + 1; },
      }),
      location: new URL('http://testserver/photos'),
      URL,
      URLSearchParams,
      navHistory: { push() {}, replace() {}, returnTo() {}, state: () => ({}) },
      ...extra,
      // file_operations.js registers its store on load.
      document: {
        addEventListener() {},
        ...(extra.document || { getElementById: () => null, querySelector: () => null }),
      },
    },
  );
  return { ctx, saved, dispatched, observers };
}

// Answers every batch operation as finished, failing the items in *failed*;
// returns the [kind, uuids] of each operation asked for.
function withOperations(ctx, failed = []) {
  const asked = [];
  const store = ctx.createFileOperations({
    request: async (url, { method, body }) => {
      if (method !== 'POST') return { ok: true, status: 204, body: null };
      const uuids = body.items.map((item) => item.uuid);
      asked.push([body.kind, uuids]);
      const errors = uuids.filter((uuid) => failed.includes(uuid)).map((uuid) => ({
        uuid, name: uuid, reason: 'not_allowed', message: 'Not allowed.',
      }));
      const counts = { done: uuids.length - errors.length };
      if (errors.length) counts.failed = errors.length;
      return {
        ok: true,
        status: 202,
        body: { uuid: 'op', kind: body.kind, status: 'completed', total: uuids.length, processed: uuids.length, counts, errors },
      };
    },
  });
  ctx.Alpine = { store: () => store };
  return asked;
}

// Records each favorite request; refuses the uuids in *refused*. A selection
// is starred whole or not at all: one refused uuid rejects.
function favoriteActions(requests, refused = []) {
  return {
    async setFavorite(uuids, favorite) {
      requests.push([Array.from(uuids), favorite]);
      if (Array.from(uuids).some((uuid) => refused.includes(uuid))) throw new Error('This item cannot be marked.');
      return Array.from(uuids);
    },
  };
}

test('the stored preference collapses the sidebar on desktop only', () => {
  assert.equal(load({ collapsed: true }).ctx.photosApp().sidebarCollapsed(), true);
  assert.equal(load({ collapsed: true, mobile: true }).ctx.photosApp().sidebarCollapsed(), false);
});

test('toggling saves the preference under the photos module', () => {
  const { ctx, saved } = load();
  const app = ctx.photosApp();
  app.toggleCollapse();
  assert.equal(app.collapsed, true);
  assert.deepEqual(saved.map((s) => Array.from(s)), [['photos', true]]);
});

test('toggling is a no-op on a phone', () => {
  const { ctx, saved } = load({ mobile: true });
  const app = ctx.photosApp();
  app.toggleCollapse();
  assert.equal(app.collapsed, false);
  assert.equal(saved.length, 0);
});

test('a response missing one of the page targets keeps the live element', () => {
  const { ctx } = load();
  const app = ctx.photosApp();
  for (const id of ['photos-nav', 'photos-content', 'timeline-grid', 'timeline-more']) {
    let prevented = false;
    app.keepMissingTarget({ detail: { target: { id } }, preventDefault() { prevented = true; } });
    assert.equal(prevented, true, id);
  }
  let prevented = false;
  app.keepMissingTarget({ detail: { target: { id: 'viewer-panel' } }, preventDefault() { prevented = true; } });
  assert.equal(prevented, false);
});

test('a tile opens the Files viewer with its uuid, name and type', () => {
  const { ctx, dispatched } = load();
  ctx.photosApp().openPhoto({ dataset: { uuid: 'u1', displayName: 'beach.jpg', fileType: 'jpeg' } });
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].type, 'open-file-viewer');
  assert.deepEqual({ ...dispatched[0].detail }, { uuid: 'u1', name: 'beach.jpg', type: 'jpeg', at: null, slideshow: false });
});

test('the album play button opens the first tile shown with the slideshow', () => {
  const tile = (uuid, shown) => ({ offsetParent: shown ? {} : null, dataset: { uuid, displayName: uuid + '.jpg', fileType: 'jpeg' } });
  let selector = null;
  const { ctx, dispatched } = load({
    document: {
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: (s) => { selector = s; return [tile('hidden', false), tile('first', true), tile('second', true)]; },
    },
  });
  ctx.photosApp().playSlideshow();
  assert.equal(selector, '#photos-content [data-uuid][data-node-type="file"][data-viewable="1"]');
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].detail.uuid, 'first');
  assert.equal(dispatched[0].detail.slideshow, true);
});

test('the album play button does nothing on an album with nothing to show', () => {
  const { ctx, dispatched } = load({
    document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
  });
  ctx.photosApp().playSlideshow();
  assert.equal(dispatched.length, 0);
});

test('a video a search found opens at the moment that matched', () => {
  const { ctx, dispatched } = load();
  ctx.photosApp().openPhoto({ dataset: { uuid: 'v1', displayName: 'pool.mp4', fileType: 'mp4', at: '12.500' } });
  assert.equal(dispatched[0].detail.at, 12.5);
});

function sentinel(ctx, ajax) {
  const el = { closest: () => 'scroll-root' };
  const s = ctx.timelineSentinel('/photos/timeline?cursor=c');
  s.$el = el;
  s.$ajax = ajax;
  return s;
}

test('the sentinel watches itself against the scroll container', () => {
  const { ctx, observers } = load();
  const s = sentinel(ctx, () => Promise.resolve());
  s.init();
  assert.equal(observers.length, 1);
  assert.equal(observers[0].options.root, 'scroll-root');
  assert.equal(observers[0].observed[0], s.$el);
  s.destroy();
  assert.equal(observers[0].disconnected, true);
});

test('coming into view loads the next page into both targets, once', async () => {
  const { ctx, observers } = load();
  const calls = [];
  let finish;
  const s = sentinel(ctx, (url, opts) => {
    calls.push([url, opts]);
    return new Promise((resolve) => { finish = resolve; });
  });
  s.init();
  observers[0].callback([{ isIntersecting: true }]);
  observers[0].callback([{ isIntersecting: true }]);
  await new Promise((r) => setImmediate(r));
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], '/photos/timeline?cursor=c');
  assert.deepEqual(Array.from(calls[0][1].targets), ['timeline-grid', 'timeline-more']);
  assert.equal(s.loading, true);
  finish();
  await new Promise((r) => setImmediate(r));
  assert.equal(s.loading, false);
});

test('a failed load leaves the button usable for a retry', async () => {
  const { ctx } = load();
  const s = sentinel(ctx, () => Promise.reject(new Error('offline')));
  await s.load();
  assert.equal(s.loading, false);
});

// The sentinel above the grid with what _prepend reads: the topmost tile,
// #timeline-newer raising ajax:merge, and the scroller. `$ajax` runs
// `arrive` while the answer is on its way, then merges the page, which
// pushes the topmost tile down by `pushed`.
function newerSentinel({ pushed = 0, arrive = () => {} } = {}) {
  const anchor = { top: 100, isConnected: true, getBoundingClientRect() { return { top: this.top }; } };
  const listeners = {};
  const run = {
    addEventListener: (type, fn) => { listeners[type] = fn; },
    removeEventListener: (type) => { delete listeners[type]; },
  };
  const scrolls = [];
  const root = { scrollBy: (options) => scrolls.push(options.top) };
  const { ctx, observers } = load({
    document: {
      getElementById: (id) => (id === 'timeline-newer' ? run : null),
      querySelector: (selector) => (selector === '#timeline-grid [data-uuid]' ? anchor : null),
    },
  });
  const calls = [];
  const s = ctx.timelineSentinel('/photos/timeline?newer=c', true);
  s.$el = { closest: (selector) => (selector === '#photos-content' ? root : null) };
  s.$ajax = async (url, opts) => {
    calls.push([url, opts]);
    arrive(anchor);
    if (listeners['ajax:merge']) listeners['ajax:merge']();
    anchor.top += pushed;
  };
  return { s, observers, calls, scrolls, listeners };
}

test('the sentinel above the grid puts the newer page on top without moving what is on screen', async () => {
  const { s, observers, calls, scrolls, listeners } = newerSentinel({ pushed: 540 });
  s.init();
  assert.equal(observers[0].options.rootMargin, '800px 0px 0px 0px');

  observers[0].callback([{ isIntersecting: true }]);
  await new Promise((r) => setImmediate(r));

  assert.equal(calls[0][0], '/photos/timeline?newer=c');
  assert.deepEqual(Array.from(calls[0][1].targets), ['timeline-newer', 'timeline-less']);
  assert.deepEqual(scrolls, [540]);
  assert.equal(listeners['ajax:merge'], undefined);
});

test('a scroll made while the newer page is on its way is not undone', async () => {
  // The viewer scrolls 200px down before the answer lands: the tile is
  // measured at the merge, so only the 540px the page pushed are taken up.
  const { s, scrolls } = newerSentinel({ pushed: 540, arrive: (anchor) => { anchor.top -= 200; } });

  await s.load();

  assert.deepEqual(scrolls, [540]);
});

test('the two sentinels never load at once', async () => {
  // The one below swaps #timeline-grid, which would drop the one above's
  // pending #timeline-newer.
  const { ctx } = load();
  const calls = [];
  const finish = {};
  const ajax = (name) => (url) => {
    calls.push(name);
    return new Promise((resolve) => { finish[name] = resolve; });
  };
  const above = ctx.timelineSentinel('/photos/timeline?newer=c', true);
  above.$el = { closest: () => ({ scrollBy() {} }) };
  above.$ajax = ajax('above');
  const below = sentinel(ctx, ajax('below'));

  const loads = [above.load(), below.load()];
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(calls, ['above']);

  finish.above();
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(calls, ['above', 'below']);
  finish.below();
  await Promise.all(loads);
});

test('a load waiting its turn is dropped once its sentinel is gone', async () => {
  const { ctx } = load();
  const calls = [];
  let finish;
  const first = sentinel(ctx, () => { calls.push('first'); return new Promise((r) => { finish = r; }); });
  const waiting = sentinel(ctx, () => { calls.push('waiting'); return Promise.resolve(); });

  const loads = [first.load(), waiting.load()];
  await new Promise((r) => setImmediate(r));
  waiting.destroy();
  finish();
  await Promise.all(loads);

  assert.deepEqual(calls, ['first']);
  assert.equal(waiting.loading, false);
});

test('leaving the view does not load', () => {
  const { ctx, observers } = load();
  let called = false;
  const s = sentinel(ctx, () => { called = true; return Promise.resolve(); });
  s.init();
  observers[0].callback([{ isIntersecting: false }]);
  assert.equal(called, false);
});

// ── Context menu and actions ─────────────────────────────

function tile(dataset = {}) {
  return {
    dataset: {
      uuid: 'u1',
      displayName: 'beach.jpg',
      fileType: 'jpeg',
      mediaType: 'photo',
      filesUrl: '/files/p1?open=u1',
      favorite: '0',
      ...dataset,
    },
  };
}

// A tile as a row of #timeline-grid: it carries its place in the listing.
const TILE_ATTRIBUTES = ['data-uuid', 'data-cursor'];

function gridTile(dataset = {}) {
  return { ...tile(dataset), hasAttribute: (name) => TILE_ATTRIBUTES.includes(name), matches: () => false };
}

function fetchActionsReturning(payload) {
  const calls = [];
  return {
    calls,
    fileActions: {
      fetchActions(uuids) {
        calls.push(Array.from(uuids));
        return Promise.resolve(payload);
      },
    },
  };
}

const flush = () => new Promise((r) => setImmediate(r));

test('the menu keeps only the actions that mean something on a photo', async () => {
  const { fileActions, calls } = fetchActionsReturning({
    u1: [
      { id: 'view' }, { id: 'open_new_tab' }, { id: 'download' }, { id: 'toggle_favorite' },
      { id: 'toggle_pin' }, { id: 'cut' }, { id: 'share' }, { id: 'properties' }, { id: 'delete' },
    ],
  });
  const app = load({ fileActions }).ctx.photosApp();

  app.openCtxMenu({ clientX: 100, clientY: 100 }, tile());
  assert.equal(app.ctxMenu.actions, null);
  await flush();

  assert.deepEqual(calls, [['u1']]);
  assert.deepEqual(
    Array.from(app.ctxMenu.actions, (a) => a.id),
    ['view', 'download', 'toggle_favorite', 'share', 'properties', 'delete'],
  );
  assert.equal(app.ctxMenu.photo.filesUrl, '/files/p1?open=u1');
});

test('a slow answer for a previous photo does not fill the current menu', async () => {
  const pending = {};
  const fileActions = {
    fetchActions: (uuids) => new Promise((resolve) => { pending[uuids[0]] = resolve; }),
  };
  const app = load({ fileActions }).ctx.photosApp();

  app.openCtxMenu({ clientX: 1, clientY: 1 }, tile({ uuid: 'old' }));
  app.openCtxMenu({ clientX: 1, clientY: 1 }, tile({ uuid: 'new' }));
  pending.old({ old: [{ id: 'delete' }] });
  await flush();

  assert.equal(app.ctxMenu.actions, null);
  pending.new({ new: [{ id: 'view' }] });
  await flush();
  assert.deepEqual(Array.from(app.ctxMenu.actions, (a) => a.id), ['view']);
});

function pageJson(values) {
  return {
    getElementById: (id) => (id in values ? { textContent: JSON.stringify(values[id]) } : null),
    querySelector: () => null,
  };
}

const ALL_PHOTO_ACTIONS = [
  'view', 'download', 'copy_link', 'toggle_favorite', 'share', 'properties', 'rename', 'delete',
].map((id) => ({ id }));

test('the menu groups a photo of the library, taking it away last', async () => {
  const { fileActions } = fetchActionsReturning({ u1: ALL_PHOTO_ACTIONS });
  const document = pageJson({ 'photos-faces-enabled': true, 'photos-embedded-media': ['photo'] });
  const app = load({ fileActions, document }).ctx.photosApp();
  app.albumUuid = 'al1';
  app.albumActions = ['set_cover', 'remove_items'];

  app.openCtxMenu({ clientX: 1, clientY: 1 }, tile({ removable: '1' }));
  assert.deepEqual(Array.from(app.ctxMenuRows()), []);
  await flush();

  assert.deepEqual(app.ctxMenuRows().map((group) => Array.from(group)), [
    ['open', 'similar', 'faces'],
    ['toggle_favorite', 'add_to_album', 'share', 'download'],
    ['album_cover', 'remove_from_album'],
    ['open_in_files', 'copy_link', 'rename', 'properties'],
    ['hide', 'delete'],
  ]);
  // A rule opens every group but the first, and nothing else.
  assert.equal(app.ctxRule('open'), '');
  assert.equal(app.ctxRule('similar'), '');
  assert.match(app.ctxRule('toggle_favorite'), /border-t/);
  assert.match(app.ctxRule('hide'), /border-t/);
  assert.equal(app.ctxRule('delete'), '');
});

test('a group left empty takes its rule with it', async () => {
  const { fileActions } = fetchActionsReturning({ u1: [{ id: 'view' }, { id: 'delete' }] });
  const app = load({ fileActions }).ctx.photosApp();
  app.hiddenView = true;

  app.openCtxMenu({ clientX: 1, clientY: 1 }, tile({ filesUrl: '', mediaType: 'video' }));
  await flush();

  assert.deepEqual(app.ctxMenuRows().map((group) => Array.from(group)), [
    ['open'],
    ['unhide', 'delete'],
  ]);
  assert.equal(app.ctxShows('add_to_album'), false);
  assert.equal(app.ctxShows('hide'), false);
  assert.match(app.ctxRule('unhide'), /border-t/);
});

test('a photo only the album serves opens and downloads through the album', () => {
  const app = load({ fileActions: fetchActionsReturning({}).fileActions }).ctx.photosApp();

  app.openCtxMenu({ clientX: 1, clientY: 1 }, tile({
    albumScoped: '1', filesUrl: '', downloadUrl: '/api/v1/photos/albums/al1/items/u1/download',
  }));

  assert.deepEqual(app.ctxMenuRows().map((group) => Array.from(group)), [['open'], ['download']]);
  assert.equal(app.ctxDownloadUrl(), '/api/v1/photos/albums/al1/items/u1/download');
});

test('the menu of a person offers its cover and the way out of it', async () => {
  const { fileActions } = fetchActionsReturning({ u1: [{ id: 'view' }] });
  const document = pageJson({ 'photos-cluster-data': { uuid: 'c1' } });
  const app = load({ fileActions, document }).ctx.photosApp();

  app.openCtxMenu({ clientX: 1, clientY: 1 }, tile());
  await flush();

  assert.deepEqual(Array.from(app.ctxMenuRows()[2]), ['person_cover', 'not_this_person']);
  assert.equal(app.ctxDownloadUrl(), '/api/v1/files/u1/download');
});

test('the selection menu follows the same groups, then Clear', () => {
  const app = load().ctx.photosApp();
  app.selectionActions = [{ id: 'toggle_favorite', add: true }, { id: 'download' }, { id: 'delete' }];
  app.selection = ['a', 'b'];

  assert.deepEqual(app.selectionMenuRows().map((group) => Array.from(group)), [
    ['toggle_favorite', 'add_to_album', 'download'],
    ['hide', 'delete'],
    ['clear'],
  ]);
  assert.equal(app.selectionRule('toggle_favorite'), '');
  assert.match(app.selectionRule('hide'), /border-t/);
  assert.match(app.selectionRule('clear'), /border-t/);

  app.selectionActions = null;
  assert.deepEqual(app.selectionMenuRows().map((group) => Array.from(group)), [
    ['add_to_album'], ['hide'], ['clear'],
  ]);
});

test('the "..." button anchors the menu under itself, ending at its right edge', () => {
  const { fileActions } = fetchActionsReturning({});
  const app = load({ fileActions }).ctx.photosApp();
  const button = { getBoundingClientRect: () => ({ right: 1270, bottom: 880 }) };

  // A keyboard press reports no cursor position.
  app.openCtxMenu({ clientX: 0, clientY: 0 }, tile(), button);

  assert.equal(app.ctxMenu.x, 1270 - 224);
  assert.equal(app.ctxMenu.y, 880 + 4);
});

test('properties opens the Files panel and loads the tags once', () => {
  const requests = [];
  const app = load().ctx.photosApp();
  app.$el = { addEventListener() {} };
  app.$ajax = (url, opts) => requests.push([url, { ...opts }]);
  app.ctxMenu = { open: true, photo: { uuid: 'u1', name: 'beach.jpg' } };

  app.runCtxAction({ id: 'properties' });
  app.closePropertiesPanel();
  app.openPropertiesPanel('u2', 'file');

  assert.equal(app.ctxMenu.open, false);
  assert.equal(app.showPropertiesPanel, true);
  assert.equal(app.propertiesUuid, 'u2');
  assert.equal(app.tagsLoaded, 1);
  assert.deepEqual(requests.map((r) => r[0]), ['/files/properties/u1', '/files/properties/u2']);
});

test('share hands the photo to the Files share modal', () => {
  const { ctx, dispatched } = load();
  const app = ctx.photosApp();
  const photo = { uuid: 'u1', name: 'beach.jpg', type: 'jpeg' };

  app.ctxMenu = { open: true, photo };
  app.runCtxAction({ id: 'share' });

  assert.deepEqual(
    dispatched.map((e) => [e.type, { ...e.detail }]),
    [['open-share-modal', { uuid: 'u1', name: 'beach.jpg', nodeType: 'file' }]],
  );
});

test('favoriting flips the tile star once the server agrees', async () => {
  const requests = [];
  const shown = tile();
  const app = load({
    fileActions: favoriteActions(requests),
    document: { getElementById: () => null, querySelector: () => shown },
  }).ctx.photosApp();

  await app.toggleFavorite('u1', false);
  assert.equal(shown.dataset.favorite, '1');
  await app.toggleFavorite('u1', true);
  assert.equal(shown.dataset.favorite, '0');
  assert.deepEqual(requests, [[['u1'], true], [['u1'], false]]);
});

test('marking a photo sensitive goes through the files helper, then blurs its tile', async () => {
  const requests = [];
  const shown = tile();
  const app = load({
    fileActions: { async setSensitive(uuids, sensitive) { requests.push([Array.from(uuids), sensitive]); return uuids; } },
    document: { getElementById: () => null, querySelector: () => shown },
  }).ctx.photosApp();

  assert.equal(await app.markSensitive(['u1'], true), true);
  assert.notEqual(shown.dataset.sensitive, '0');
  assert.equal(await app.markSensitive(['u1'], false), true);
  assert.equal(shown.dataset.sensitive, '0');
  assert.deepEqual(requests, [[['u1'], true], [['u1'], false]]);
});

test('a long selection refused part way blurs only the photos the server took', async () => {
  // Every tile blurred, the page would show as marked what the server left.
  const tiles = { u1: tile(), u2: tile() };
  tiles.u1.dataset.sensitive = '0';
  tiles.u2.dataset.sensitive = '0';
  const errors = [];
  const app = load({
    fileActions: {
      async setSensitive() { throw Object.assign(new Error('No.'), { done: ['u1'] }); },
    },
    AppAlert: { error: (m) => errors.push(m) },
    document: {
      getElementById: () => null,
      querySelector: (selector) => (selector.includes('u1') ? tiles.u1 : tiles.u2),
    },
  }).ctx.photosApp();

  assert.equal(await app.markSensitive(['u1', 'u2'], true), false);
  assert.notEqual(tiles.u1.dataset.sensitive, '0');
  assert.equal(tiles.u2.dataset.sensitive, '0');
  assert.equal(errors.length, 1);
});

test('a sensitive mark the server refuses leaves the tile alone and says so', async () => {
  const errors = [];
  const shown = tile();
  shown.dataset.sensitive = '0';
  const app = load({
    fileActions: { async setSensitive() { throw new Error('One or more files cannot be marked sensitive.'); } },
    AppAlert: { error: (m) => errors.push(m) },
    document: { getElementById: () => null, querySelector: () => shown },
  }).ctx.photosApp();

  assert.equal(await app.markSensitive(['u1'], true), false);
  assert.equal(shown.dataset.sensitive, '0');
  assert.deepEqual(errors, ['One or more files cannot be marked sensitive.']);
});

test('a sensitive mark refused without a reason says it failed', async () => {
  const errors = [];
  const app = load({
    fileActions: { async setSensitive() { throw new Error(''); } },
    AppAlert: { error: (m) => errors.push(m) },
    document: { getElementById: () => null, querySelector: () => tile() },
  }).ctx.photosApp();

  await app.markSensitive(['u1'], true);

  assert.deepEqual(errors, ['Failed to update the photos']);
});

test('a refused favorite leaves the star alone', async () => {
  const errors = [];
  const shown = tile();
  const app = load({
    fileActions: favoriteActions([], ['u1']),
    AppAlert: { error: (m) => errors.push(m) },
    document: { getElementById: () => null, querySelector: () => shown },
  }).ctx.photosApp();

  await app.toggleFavorite('u1', false);

  assert.equal(shown.dataset.favorite, '0');
  assert.equal(errors.length, 1);
});

// Starred from its tile or from the viewer, a photo of the selection is asked
// about again: nothing else would, the selection being the same.
test('starring a selected photo brings the selection bar up to date', async () => {
  const star = {
    tile: (app) => app.toggleFavorite('u1', false),
    viewer: (app, listeners) => listeners['file-favorite-changed']({ detail: { uuid: 'u1', isFavorite: true } }),
  };
  for (const [from, act] of Object.entries(star)) {
    const listeners = {};
    const asked = [];
    const app = load({
      addEventListener: (type, listener) => { listeners[type] ||= listener; },
      fileActions: {
        ...favoriteActions([]),
        fetchActions: async (uuids) => {
          asked.push(Array.from(uuids));
          return { u1: [FAVORITE(true), BULK('optimize')] };
        },
      },
      document: { addEventListener() {}, getElementById: () => null, querySelector: () => tile() },
    }).ctx.photosApp();
    app.$watch = () => {};
    app.init();
    app.selection = ['u1'];
    app._actionsCache = { u1: [FAVORITE(false), BULK('optimize')] };
    await app._loadSelectionActions();
    assert.equal(app.selectionFavoriteAdds(), true, from);

    await act(app, listeners);
    await flush();

    assert.deepEqual(asked, [['u1']], from);
    assert.equal(app.selectionFavoriteAdds(), false, from);
    assert.equal(app.selectionOptimizes(), true, from);
  }
});

test('an answer about a photo starred again since is dropped', async () => {
  const answers = [];
  const app = load({
    fileActions: { ...favoriteActions([]), fetchActions: () => new Promise((resolve) => answers.push(resolve)) },
    document: { getElementById: () => null, querySelector: () => tile() },
  }).ctx.photosApp();
  app.selection = ['u1'];
  app._actionsCache = { u1: [FAVORITE(false)] };

  await app.toggleFavorite('u1', false);
  await app.toggleFavorite('u1', true);
  answers[1]({ u1: [FAVORITE(false)] });
  await flush();
  answers[0]({ u1: [FAVORITE(true)] });
  await flush();

  // Deselected and picked again: the cache answers.
  await app._loadSelectionActions();
  assert.equal(answers.length, 2);
  assert.equal(app.selectionFavoriteAdds(), true);
});

test('starring a photo out of the selection asks nothing about the selection', async () => {
  const asked = [];
  const app = load({
    fileActions: { ...favoriteActions([]), fetchActions: async (uuids) => { asked.push(uuids); return {}; } },
    document: { getElementById: () => null, querySelector: () => tile() },
  }).ctx.photosApp();
  app.selection = ['u2'];
  app._actionsCache = { u1: [FAVORITE(false)], u2: [FAVORITE(false)] };

  await app.toggleFavorite('u1', false);

  assert.deepEqual(asked, []);
});

test('marking or optimizing a selected photo from its menu brings the selection bar up to date', async () => {
  for (const id of ['toggle_sensitive', 'optimize']) {
    const asked = [];
    const { ctx } = load({
      fileActions: {
        ...optimizeActions([]),
        setSensitive: async (uuids) => uuids,
        fetchActions: async (uuids) => {
          asked.push(Array.from(uuids));
          return { u1: [SENSITIVE(true)] };
        },
      },
      AppAlert: { success() {} },
      document: { getElementById: () => null, querySelector: () => null },
    });
    withOperations(ctx);
    const app = ctx.photosApp();
    app.selection = ['u1'];
    app._actionsCache = { u1: [SENSITIVE(false)] };
    app.ctxMenu = { open: true, photo: { uuid: 'u1' }, actions: [] };

    app.runCtxAction({ id, state: { is_sensitive: false } });
    await flush();

    assert.deepEqual(asked, [['u1']], id);
    assert.equal(app.selectionSensitiveAdds(), false, id);
  }
});

// Records the parts of the page asked for again, in place of fetching them.
function recordRefreshes(app) {
  const refreshed = [];
  app._refresh = (targets) => { refreshed.push(Array.from(targets)); return Promise.resolve(); };
  return refreshed;
}

function removableTile(day) {
  const el = tile();
  el.removed = false;
  el.closest = () => day;
  el.remove = () => { el.removed = true; day.tiles -= 1; };
  return el;
}

test('trashing removes the tile, and the day once it is empty', async () => {
  const day = { tiles: 1, removed: false, querySelector() { return this.tiles ? {} : null; } };
  day.remove = () => { day.removed = true; };
  const shown = removableTile(day);
  const { ctx } = load({
    AppDialog: { confirm: () => Promise.resolve(true) },
    document: { getElementById: () => null, querySelector: () => shown },
  });
  const asked = withOperations(ctx);
  const app = ctx.photosApp();
  const refreshed = recordRefreshes(app);
  app.showPropertiesPanel = true;
  app.propertiesUuid = 'u1';

  await app.trashPhoto('u1', 'beach.jpg');

  assert.deepEqual(asked, [['trash', ['u1']]]);
  assert.equal(shown.removed, true);
  assert.equal(day.removed, true);
  assert.equal(app.showPropertiesPanel, false);
  // The last photo of the listing: its empty state comes with the content.
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
});

test('trashing one photo of several brings the counts up to date', async () => {
  const page = grid(['a', 'b']);
  page.tiles.a.closest = () => null;
  page.tiles.a.remove = () => { page.tiles.a.removed = true; };
  const { ctx } = load({ document: page.document, AppDialog: { confirm: () => Promise.resolve(true) } });
  withOperations(ctx);
  const app = ctx.photosApp();
  const refreshed = recordRefreshes(app);

  await app.trashPhoto('a', 'beach.jpg');

  assert.equal(page.tiles.a.removed, true);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-header']]);
});

test('trashing asks first, and a cancel sends nothing', async () => {
  let called = false;
  const app = load({
    AppDialog: { confirm: () => Promise.resolve(false) },
    fetch: () => { called = true; return Promise.resolve({ ok: true }); },
  }).ctx.photosApp();

  await app.trashPhoto('u1', 'beach.jpg');

  assert.equal(called, false);
});

test('a photo the trash turns down stays, and the toast says why', async () => {
  const alerts = [];
  const shown = removableTile({ tiles: 1, querySelector: () => ({}), remove() {} });
  const { ctx } = load({
    AppDialog: { confirm: () => Promise.resolve(true) },
    AppAlert: { error: (m) => alerts.push(m) },
    document: { getElementById: () => null, querySelector: () => shown },
  });
  withOperations(ctx, ['u1']);

  await ctx.photosApp().trashPhoto('u1', 'beach.jpg');

  assert.equal(shown.removed, false);
  assert.deepEqual(alerts, ['Not allowed.']);
});

test('a trash request the server refuses says why', async () => {
  const alerts = [];
  const { ctx } = load({
    AppDialog: { confirm: () => Promise.resolve(true) },
    AppAlert: { error: (m) => alerts.push(m) },
  });
  // run() rejects with a FileOperationRefused, its body as the server sent it.
  const refusal = Object.assign(new Error('refused'), { status: 429, body: { detail: 'Too many operations in progress.' } });
  ctx.Alpine = { store: () => ({ run: () => Promise.reject(refusal) }) };

  await ctx.photosApp().trashPhoto('u1', 'beach.jpg');

  assert.deepEqual(alerts, ['Too many operations in progress.']);
});

// Asks nothing and records how many files the user was asked about.
function optimizeActions(asked, confirmed = true) {
  return {
    confirmOptimize: async (count) => { asked.push(count); return confirmed; },
    optimizeSummary: (report) => `Optimized ${report.counts.done}`,
  };
}

test('optimize takes the selected photos a conversion takes, not the others', async () => {
  const confirms = [];
  const alerts = [];
  const { ctx } = load({
    fileActions: optimizeActions(confirms),
    AppAlert: { success: (m) => alerts.push(m) },
  });
  const operations = withOperations(ctx);
  const app = ctx.photosApp();
  app._actionsCache = {
    a: [{ id: 'optimize', bulk: true }],
    b: [{ id: 'download', bulk: true }],
  };
  app.selection = ['a', 'b'];
  app.selectionActions = [];

  assert.equal(app.selectionOptimizes(), true);
  assert.equal(app.selectionShows('optimize'), true);
  await app.optimizeSelection();

  assert.deepEqual(confirms, [1]);
  assert.deepEqual(operations, [['optimize', ['a']]]);
  assert.deepEqual(alerts, ['Optimized 1']);
  assert.deepEqual(Array.from(app.selection), []);
  assert.equal('a' in app._actionsCache, false, 'its actions are asked again');
});

test('optimize waits for the registry, and is off when no photo takes it', () => {
  const app = load().ctx.photosApp();
  app._actionsCache = { a: [{ id: 'download', bulk: true }] };
  app.selection = ['a'];

  app.selectionActions = null;
  assert.equal(app.selectionOptimizes(), false);
  app.selectionActions = [];
  assert.equal(app.selectionOptimizes(), false);
});

test('optimizing asks first, and a cancel sends nothing', async () => {
  const { ctx } = load({ fileActions: optimizeActions([], false) });
  const operations = withOperations(ctx);

  await ctx.photosApp().optimizePhotos(['a']);

  assert.deepEqual(operations, []);
});

test('a second click while the first is asked about sends nothing more', async () => {
  let answer;
  const confirms = [];
  const { ctx } = load({
    fileActions: {
      confirmOptimize: (count) => { confirms.push(count); return new Promise((resolve) => { answer = resolve; }); },
      optimizeSummary: () => 'Optimized',
    },
    AppAlert: { success() {} },
  });
  const operations = withOperations(ctx);
  const app = ctx.photosApp();

  const first = app.optimizePhotos(['a']);
  const second = await app.optimizePhotos(['a']);
  answer(true);
  await first;

  assert.equal(second, false);
  assert.deepEqual(confirms, [1]);
  assert.deepEqual(operations, [['optimize', ['a']]]);
});

test('the toast counts the failures the report counts, past the fifty it lists', async () => {
  const alerts = [];
  const uuids = Array.from({ length: 51 }, (_, i) => `p${i}`);
  const { ctx } = load({
    fileActions: optimizeActions([]),
    AppAlert: { error: (m) => alerts.push(['error', m]), warning: (m) => alerts.push(['warning', m]) },
  });
  const errors = uuids.slice(0, 50).map((uuid) => ({ uuid, name: uuid, reason: 'locked', message: 'Locked.' }));
  ctx.Alpine = {
    store: () => ({
      run: async () => ({ uuid: 'op', status: 'completed', counts: { failed: 51 }, errors }),
    }),
  };

  await ctx.photosApp().optimizePhotos(uuids);

  assert.deepEqual(alerts, [['error', 'Locked.']]);
});

test('a selection past what one operation takes is sent as several', async () => {
  const alerts = [];
  const { ctx } = load({
    fileActions: optimizeActions([]),
    AppAlert: { success: (m) => alerts.push(m) },
    document: {
      getElementById: (id) => (id === 'file-operations-item-limit' ? { textContent: '2' } : null),
      querySelector: () => null,
    },
  });
  const operations = withOperations(ctx);

  const cleared = await ctx.photosApp().optimizePhotos(['a', 'b', 'c']);

  assert.deepEqual(operations, [['optimize', ['a', 'b']], ['optimize', ['c']]]);
  assert.deepEqual(alerts, ['Optimized 3']);
  assert.equal(cleared, true);
});

test('a refused optimization keeps the selection, to try again', async () => {
  const alerts = [];
  const { ctx } = load({
    fileActions: optimizeActions([]),
    AppAlert: { error: (m) => alerts.push(m) },
  });
  const refusal = Object.assign(new Error('refused'), { status: 429, body: { detail: 'Too many operations in progress.' } });
  ctx.Alpine = { store: () => ({ run: () => Promise.reject(refusal) }) };
  const app = ctx.photosApp();
  app._actionsCache = { a: [{ id: 'optimize', bulk: true }] };
  app.selection = ['a'];
  app.selectionActions = [];

  await app.optimizeSelection();

  assert.deepEqual(alerts, ['Too many operations in progress.']);
  assert.deepEqual(Array.from(app.selection), ['a']);
});

test('a cancelled operation sends no more of the selection', async () => {
  const sent = [];
  const { ctx } = load({
    fileActions: optimizeActions([]),
    AppAlert: { success() {}, info() {}, warning() {}, error() {} },
    document: {
      getElementById: (id) => (id === 'file-operations-item-limit' ? { textContent: '2' } : null),
      querySelector: () => null,
    },
  });
  ctx.Alpine = {
    store: () => ({
      run: async (kind, items) => {
        sent.push(Array.from(items, (item) => item.uuid || item));
        return { uuid: 'op', status: 'cancelled', counts: { done: 1 }, errors: [] };
      },
    }),
  };

  const whole = await ctx.photosApp().optimizePhotos(['a', 'b', 'c']);

  assert.deepEqual(sent, [['a', 'b']]);
  assert.equal(whole, false);
});

test('the photos of a stopped operation show what they now are', async () => {
  const shown = Object.assign(tile({ uuid: 'a' }), { querySelectorAll: () => [], querySelector: () => null });
  const { ctx } = load({
    fileActions: optimizeActions([]),
    AppAlert: { success() {}, info() {}, warning() {}, error() {} },
    document: { getElementById: () => null, querySelector: () => shown },
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ name: 'beach.jxl', type: 'jxl' }) }),
    getCSRFToken: () => 'token',
  });
  ctx.Alpine = {
    store: () => ({ run: async () => ({ uuid: 'op', status: 'cancelled', counts: { done: 1 }, errors: [] }) }),
  };

  await ctx.photosApp().optimizePhotos(['a']);

  assert.equal(shown.dataset.displayName, 'beach.jxl');
  assert.equal(shown.dataset.fileType, 'jxl');
});

test('photos picked while an optimization runs stay picked', async () => {
  let answer;
  const { ctx } = load({
    fileActions: {
      confirmOptimize: () => new Promise((resolve) => { answer = resolve; }),
      optimizeSummary: () => 'Optimized',
    },
    AppAlert: { success() {} },
  });
  withOperations(ctx);
  const app = ctx.photosApp();
  app._actionsCache = { a: [{ id: 'optimize', bulk: true }], b: [] };
  app.selection = ['a'];
  app.selectionActions = [];

  const running = app.optimizeSelection();
  app.selection = ['a', 'b'];
  answer(true);
  await running;

  assert.deepEqual(Array.from(app.selection), ['b']);
});

test('a refused optimization asks again what the selection takes', async () => {
  const asked = [];
  const { ctx } = load({
    fileActions: {
      ...optimizeActions([]),
      fetchActions: async (uuids) => {
        asked.push(Array.from(uuids));
        return { a: [{ id: 'optimize', bulk: true }] };
      },
    },
    AppAlert: { error() {} },
  });
  const refusal = Object.assign(new Error('refused'), { status: 429, body: { detail: 'Too many operations in progress.' } });
  ctx.Alpine = { store: () => ({ run: () => Promise.reject(refusal) }) };
  const app = ctx.photosApp();
  app._actionsCache = { a: [{ id: 'optimize', bulk: true }] };
  app.selection = ['a'];
  app.selectionActions = [];

  await app.optimizeSelection();

  assert.deepEqual(asked, [['a']]);
  assert.equal(app.selectionOptimizes(), true);
});

test('the open properties of an optimized photo are read again, not closed', async () => {
  const { ctx } = load({ fileActions: optimizeActions([]), AppAlert: { success() {} } });
  withOperations(ctx);
  const app = ctx.photosApp();
  const calls = [];
  app.propertiesUuid = 'a';
  app.reloadPropertiesPanel = () => calls.push('reload');
  app.closePropertiesPanel = () => calls.push('close');

  await app.optimizePhotos(['a']);

  assert.deepEqual(calls, ['reload']);
});

test('optimize is off while a selected photo has not been answered for', () => {
  const app = load().ctx.photosApp();
  // The lookup of the second batch failed: what the first answered is kept.
  app._actionsCache = { a: [{ id: 'optimize', bulk: true }] };
  app.selection = ['a', 'b'];
  app.selectionActions = [];

  assert.equal(app.selectionOptimizes(), false);
});

test('a converted photo shows its new name and type', async () => {
  const shown = Object.assign(tile({ uuid: 'a' }), { querySelectorAll: () => [], querySelector: () => null });
  const { ctx } = load({
    fileActions: optimizeActions([]),
    AppAlert: { success() {} },
    document: { getElementById: () => null, querySelector: () => shown },
    fetch: async (url) => {
      assert.equal(url, '/api/v1/files/a');
      return { ok: true, status: 200, json: async () => ({ name: 'beach.jxl', type: 'jxl' }) };
    },
    getCSRFToken: () => 'token',
  });
  withOperations(ctx);

  await ctx.photosApp().optimizePhotos(['a']);

  assert.equal(shown.dataset.displayName, 'beach.jxl');
  assert.equal(shown.dataset.fileType, 'jxl');
});

test('tag views of the shared partials point at the photos timeline', () => {
  const app = load({ location: { search: '?tag=t1' }, URLSearchParams }).ctx.photosApp();

  assert.equal(app.tagViewHref({ uuid: 't1' }), '/photos?tag=t1');
  assert.equal(app.isTagViewActive({ uuid: 't1' }), true);
  assert.equal(app.isTagViewActive({ uuid: 't2' }), false);
});

function starButton(dataset) {
  const shown = tile(dataset);
  return { shown, button: { closest: () => shown } };
}

test('the tile star toggles the favorite and flips itself', async () => {
  const requests = [];
  const { shown, button } = starButton({ canFavorite: '1', favorite: '1' });
  const app = load({
    fileActions: favoriteActions(requests),
    document: { getElementById: () => null, querySelector: () => shown },
  }).ctx.photosApp();

  await app.toggleTileFavorite(button);

  assert.deepEqual(requests, [[['u1'], false]]);
  assert.equal(shown.dataset.favorite, '0');
  assert.equal(shown.dataset.busy, undefined);
});

test('the tile star does nothing where the registry did not offer it', async () => {
  let called = false;
  const { button } = starButton({ canFavorite: '0' });
  const app = load({
    fetch: () => { called = true; return Promise.resolve({ ok: true }); },
  }).ctx.photosApp();

  await app.toggleTileFavorite(button);

  assert.equal(called, false);
});

test('a second click while the first is on its way is ignored', async () => {
  let calls = 0;
  let finish;
  const { shown, button } = starButton({ canFavorite: '1' });
  const app = load({
    fileActions: {
      setFavorite: (uuids) => { calls += 1; return new Promise((r) => { finish = () => r(Array.from(uuids)); }); },
    },
    document: { getElementById: () => null, querySelector: () => shown },
  }).ctx.photosApp();

  const first = app.toggleTileFavorite(button);
  await app.toggleTileFavorite(button);
  finish();
  await first;

  assert.equal(calls, 1);
  assert.equal(shown.dataset.favorite, '1');
});

function withTileData(textContent) {
  return { getElementById: (id) => (id === 'photo-tile-data' ? { textContent } : null), querySelector: () => null };
}

test('the grid opens at the step and widths the page was rendered with', () => {
  const app = load({
    document: withTileData('{"size": 2, "widths": [96, 120, 144, 192, 256]}'),
  }).ctx.photosApp();

  assert.equal(app.tileSize, 2);
  assert.deepEqual({ ...app.tileStyle() }, { '--photo-tile': '120px' });
});

test('moving the slider resizes the tiles', () => {
  const app = load({
    document: withTileData('{"size": 3, "widths": [96, 120, 144, 192, 256]}'),
  }).ctx.photosApp();

  app.tileSize = 5;

  assert.deepEqual({ ...app.tileStyle() }, { '--photo-tile': '256px' });
});

test('without readable widths the root keeps the width the server rendered', () => {
  for (const document of [withTileData('not json'), { getElementById: () => null, querySelector: () => null }]) {
    assert.deepEqual({ ...load({ document }).ctx.photosApp().tileStyle() }, {});
  }
});

function sizedImage(sizes) {
  const attrs = { sizes };
  return {
    attrs,
    writes: 0,
    getAttribute: (name) => attrs[name] ?? null,
    setAttribute(name, value) { attrs[name] = value; this.writes += 1; },
  };
}

test('the thumbnails follow the slider, and only those that differ are rewritten', () => {
  // As the template renders it, line break included: already right.
  const current = sizedImage('auto, (min-width: 640px) 256px,\n               calc((100vw - 24px) / 3)');
  const stale = sizedImage('auto, (min-width: 640px) 144px, calc((100vw - 24px) / 3)');
  const app = load({
    document: {
      ...withTileData('{"size": 5, "widths": [96, 120, 144, 192, 256]}'),
      querySelectorAll: (selector) => (selector === '[data-photo-tile] img[srcset]' ? [current, stale] : []),
    },
  }).ctx.photosApp();

  app._applyTileSizes();

  assert.equal(current.writes, 0);
  assert.equal(stale.attrs.sizes, 'auto, (min-width: 640px) 256px, calc((100vw - 24px) / 3)');
});

test('without readable widths no thumbnail is touched', () => {
  const image = sizedImage('auto, (min-width: 640px) 144px, calc((100vw - 24px) / 3)');
  const app = load({
    document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [image] },
  }).ctx.photosApp();

  app._applyTileSizes();

  assert.equal(image.writes, 0);
});

test('releasing the slider saves the step under the photos module', async () => {
  const requests = [];
  const app = load({
    document: withTileData('{"size": 3, "widths": [96, 120, 144, 192, 256]}'),
    fetch: (url, opts) => { requests.push([url, opts.method, opts.body]); return Promise.resolve({ ok: true }); },
    getCSRFToken: () => 't',
  }).ctx.photosApp();

  app.tileSize = 4;
  await app.saveTileSize();

  assert.deepEqual(requests, [['/api/v1/settings/photos/tile_size', 'PUT', '{"value":4}']]);
});

test('a refused save is swallowed', async () => {
  const app = load({
    fetch: () => Promise.reject(new Error('offline')),
    getCSRFToken: () => 't',
  }).ctx.photosApp();

  await app.saveTileSize();
});

// ── Selection ────────────────────────────────────────────

// A page of tiles in display order, and the album the page shows (or none).
// #timeline-grid holds the tiles a test has not removed (`removed`), each a
// row of its own, as undated photos and the tiles of a hand-sorted album are.
function grid(uuids, album = null) {
  const tiles = uuids.map((uuid) => gridTile({ uuid, selected: '0' }));
  const byUuid = Object.fromEntries(tiles.map((t) => [t.dataset.uuid, t]));
  const timelineGrid = { get children() { return tiles.filter((t) => !t.removed); } };
  return {
    tiles: byUuid,
    grid: timelineGrid,
    document: {
      getElementById: (id) => {
        if (id === 'timeline-grid') return timelineGrid;
        return id === 'album-data' && album ? { textContent: JSON.stringify(album) } : null;
      },
      querySelector: (selector) => {
        const match = /data-uuid="([^"]+)"/.exec(selector);
        return match ? byUuid[match[1]] || null : null;
      },
      querySelectorAll: () => tiles,
    },
  };
}

test('photosRange spans both ends whichever comes first', () => {
  const { ctx } = load();
  const order = ['a', 'b', 'c', 'd'];
  assert.deepEqual(Array.from(ctx.photosRange(order, 'c', 'a')), ['a', 'b', 'c']);
  assert.deepEqual(Array.from(ctx.photosRange(order, 'b', 'd')), ['b', 'c', 'd']);
  assert.deepEqual(Array.from(ctx.photosRange(order, 'b', 'x')), []);
});

test('the check mark toggles a tile in and out of the selection', () => {
  const page = grid(['a', 'b', 'c']);
  const app = load({ document: page.document }).ctx.photosApp();

  app.toggleTileSelection(page.tiles.b, { shiftKey: false });
  assert.deepEqual(Array.from(app.selection), ['b']);
  assert.equal(page.tiles.b.dataset.selected, '1');

  app.toggleTileSelection(page.tiles.b, { shiftKey: false });
  assert.deepEqual(Array.from(app.selection), []);
  assert.equal(page.tiles.b.dataset.selected, '0');
});

test('shift selects every tile between the last one picked and this one', () => {
  const page = grid(['a', 'b', 'c', 'd', 'e']);
  const app = load({ document: page.document }).ctx.photosApp();

  app.toggleTileSelection(page.tiles.d, { shiftKey: false });
  app.toggleTileSelection(page.tiles.b, { shiftKey: true });

  assert.deepEqual(Array.from(app.selection).sort(), ['b', 'c', 'd']);
  assert.deepEqual(
    Object.values(page.tiles).map((t) => t.dataset.selected),
    ['0', '1', '1', '1', '0'],
  );
});

test('a shift-click with nothing picked before selects that tile alone', () => {
  const page = grid(['a', 'b', 'c']);
  const app = load({ document: page.document }).ctx.photosApp();

  app.toggleTileSelection(page.tiles.c, { shiftKey: true });

  assert.deepEqual(Array.from(app.selection), ['c']);
});

test('a click opens the viewer until something is selected, then selects', () => {
  const page = grid(['a', 'b']);
  const { ctx, dispatched } = load({ document: page.document });
  const app = ctx.photosApp();

  app.tileClicked({ shiftKey: false }, page.tiles.a);
  assert.equal(dispatched.length, 1);

  app.toggleTileSelection(page.tiles.a, { shiftKey: false });
  app.tileClicked({ shiftKey: false }, page.tiles.b);
  assert.equal(dispatched.length, 1);
  assert.deepEqual(Array.from(app.selection), ['a', 'b']);
});

test('clearing the selection unmarks every tile', () => {
  const page = grid(['a', 'b']);
  const app = load({ document: page.document }).ctx.photosApp();
  app.toggleTileSelection(page.tiles.a, { shiftKey: false });
  app.toggleTileSelection(page.tiles.b, { shiftKey: false });

  app.clearSelection();

  assert.deepEqual(Array.from(app.selection), []);
  assert.deepEqual(Object.values(page.tiles).map((t) => t.dataset.selected), ['0', '0']);
});

function longPress() {
  const timers = [];
  return {
    timers,
    globals: {
      setTimeout: (fn) => { timers.push(fn); return timers.length; },
      clearTimeout: () => {},
      navigator: {},
    },
  };
}

function touchEnd() {
  return { cancelable: true, prevented: false, preventDefault() { this.prevented = true; } };
}

test('a long press selects the tile and cancels the click its release would send', () => {
  const page = grid(['a']);
  const press = longPress();
  const app = load({ document: page.document, ...press.globals }).ctx.photosApp();

  app.startLongPress(page.tiles.a);
  press.timers[0]();
  const end = touchEnd();
  app.endLongPress(end);

  assert.deepEqual(Array.from(app.selection), ['a']);
  assert.equal(end.prevented, true);
});

test('a short touch lets its click through', () => {
  const page = grid(['a']);
  const press = longPress();
  const app = load({ document: page.document, ...press.globals }).ctx.photosApp();

  app.startLongPress(page.tiles.a);
  const end = touchEnd();
  app.endLongPress(end);

  assert.deepEqual(Array.from(app.selection), []);
  assert.equal(end.prevented, false);
});

test('the tap after a long press selects the next tile', () => {
  const page = grid(['a', 'b']);
  const press = longPress();
  const { ctx, dispatched } = load({ document: page.document, ...press.globals });
  const app = ctx.photosApp();

  app.startLongPress(page.tiles.a);
  press.timers[0]();
  app.endLongPress(touchEnd());
  app.tileClicked({ shiftKey: false }, page.tiles.b);

  assert.deepEqual(Array.from(app.selection), ['a', 'b']);
  assert.equal(dispatched.length, 0);
});

test('the contextmenu of a long press does not open the menu', () => {
  const { fileActions, calls } = fetchActionsReturning({ u1: [] });
  const app = load({ fileActions, setTimeout: () => 1, clearTimeout: () => {} }).ctx.photosApp();

  app.startLongPress(tile());
  app.openCtxMenu({ clientX: 1, clientY: 1 }, tile());

  assert.equal(app.ctxMenu.open, false);
  assert.equal(calls.length, 0);
});

test('a navigation that replaces the listing drops the selection', () => {
  const page = grid(['a']);
  const app = load({ document: page.document }).ctx.photosApp();
  app.toggleTileSelection(page.tiles.a, { shiftKey: false });

  app.onMerged({ target: { id: 'timeline-grid' } });
  assert.equal(app.selection.length, 1);
  app.onMerged({ target: { id: 'photos-content' } });
  assert.equal(app.selection.length, 0);
});

// ── Albums ───────────────────────────────────────────────

// Answers from `routes` ("METHOD url" -> body, or a function): null is a 204,
// and a list is its last page.
function jsonFetch(routes, requests = []) {
  return (url, opts = {}) => {
    const method = opts.method || 'GET';
    requests.push([method, url, opts.body ? JSON.parse(opts.body) : undefined]);
    const body = typeof routes === 'function' ? routes(url, opts) : routes[`${method} ${url}`];
    return Promise.resolve({
      ok: true,
      status: body === null ? 204 : 200,
      headers: { get: () => null },
      json: () => Promise.resolve(body),
    });
  };
}

const ALBUM_ACTIONS = 'POST /api/v1/photos/albums/available-actions';

test('a batch goes out a thousand rows at a time, and answers every row the server answered', async () => {
  const requests = [];
  const { ctx } = load({
    getCSRFToken: () => 't',
    fetch: jsonFetch((url, opts) => JSON.parse(opts.body).uuids.map((uuid) => ({ uuid })), requests),
  });
  const uuids = Array.from({ length: 2300 }, (_, i) => `u${i}`);

  const rows = await ctx.photosBatch('/api/v1/photos/media/batch', 'edit', uuids, { date_mode: 'restore' });

  assert.deepEqual(requests.map((r) => [r[1], r[2].action, r[2].uuids.length, r[2].data]), [
    ['/api/v1/photos/media/batch', 'edit', 1000, { date_mode: 'restore' }],
    ['/api/v1/photos/media/batch', 'edit', 1000, { date_mode: 'restore' }],
    ['/api/v1/photos/media/batch', 'edit', 300, { date_mode: 'restore' }],
  ]);
  assert.equal(rows.length, 2300);
  assert.equal(rows[2299].uuid, 'u2299');
});

test('a batch that answers nothing answers no row, and sends no data it was not given', async () => {
  const requests = [];
  const { ctx } = load({ getCSRFToken: () => 't', fetch: jsonFetch(() => null, requests) });

  const rows = await ctx.photosBatch('/api/v1/photos/hidden/batch', 'unhide', ['a']);

  assert.deepEqual(requests, [['POST', '/api/v1/photos/hidden/batch', { action: 'unhide', uuids: ['a'] }]]);
  assert.deepEqual(Array.from(rows), []);
});

test('the album on screen and what its registry allows there', async () => {
  const requests = [];
  const page = grid(['a'], { uuid: 'al1', title: 'Summer', sort_mode: 'manual' });
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch({ [ALBUM_ACTIONS]: { al1: [{ id: 'remove_items' }, { id: 'reorder' }] } }, requests),
  }).ctx.photosApp();

  await app.syncAlbum();

  assert.deepEqual(requests, [['POST', '/api/v1/photos/albums/available-actions', { uuids: ['al1'] }]]);
  assert.equal(app.albumUuid, 'al1');
  assert.equal(app.albumAllows('remove_items'), true);
  assert.equal(app.albumAllows('set_cover'), false);
});

test('the album menu takes the actions the page asked for once, then asks again', async () => {
  const requests = [];
  const page = grid(['a'], { uuid: 'al1', title: 'Summer' });
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch({ [ALBUM_ACTIONS]: { al1: [{ id: 'rename' }, { id: 'reorder' }] } }, requests),
  }).ctx.photosApp();
  await app.syncAlbum();
  const anchor = { getBoundingClientRect: () => ({ left: 10, bottom: 40 }) };

  app.openAlbumMenu(anchor);
  await flush();
  assert.equal(requests.length, 1);
  app.openAlbumMenu(anchor);
  await flush();

  assert.equal(requests.length, 2);
  assert.deepEqual(Array.from(app.albumMenu.actions, (a) => a.id), ['rename']);
});

// Alpine hands a component's methods a reactive proxy: an object read back
// from its state is a proxy of what was stored, never the same reference.
function alpineReactive(target) {
  const proxies = new WeakMap();
  const wrap = (value) => {
    if (Object.prototype.toString.call(value) !== '[object Object]') return value;
    if (!proxies.has(value)) {
      proxies.set(value, new Proxy(value, { get: (t, key, receiver) => wrap(Reflect.get(t, key, receiver)) }));
    }
    return proxies.get(value);
  };
  return wrap(target);
}

test('a failed read of the album actions is asked again when the menu opens', async () => {
  const requests = [];
  let fail = true;
  const page = grid(['a'], { uuid: 'al1', title: 'Summer' });
  const app = alpineReactive(load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: (url, opts) => {
      requests.push(url);
      if (fail) return Promise.reject(new Error('offline'));
      return jsonFetch({ [ALBUM_ACTIONS]: { al1: [{ id: 'rename' }] } })(url, opts);
    },
  }).ctx.photosApp());
  await app.syncAlbum();
  fail = false;

  app.openAlbumMenu({ getBoundingClientRect: () => ({ left: 10, bottom: 40 }) });
  await flush();

  assert.equal(requests.length, 2);
  assert.deepEqual(Array.from(app.albumMenu.actions, (a) => a.id), ['rename']);
});

test('outside an album nothing is allowed and nothing is asked', async () => {
  const requests = [];
  const app = load({ fetch: jsonFetch({}, requests) }).ctx.photosApp();

  await app.syncAlbum();

  assert.equal(app.albumUuid, null);
  assert.equal(app.albumAllows('remove_items'), false);
  assert.equal(requests.length, 0);
});

test('the picker lists only the albums the viewer may add to', async () => {
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const app = load({
    document: { getElementById: (id) => (id === 'album-picker' ? dialog : null), querySelector: () => null },
    getCSRFToken: () => 't',
    fetch: jsonFetch({
      'GET /api/v1/photos/albums': [
        { uuid: 'x', title: 'Mine', item_count: 3 }, { uuid: 'y', title: 'Read only', item_count: 0 },
      ],
      [ALBUM_ACTIONS]: { x: [{ id: 'add_items' }], y: [{ id: 'rename' }] },
    }),
  }).ctx.photosApp();

  await app.openAlbumPicker(['a', 'b']);

  assert.equal(dialog.open, true);
  assert.deepEqual(Array.from(app.picker.files), ['a', 'b']);
  assert.deepEqual(Array.from(app.picker.albums, (a) => a.uuid), ['x']);
  assert.equal(app.picker.loading, false);
});

// The picker open on a selection of `uuids`, the album API answering `routes`.
function pickerPage(uuids, routes, extra = {}) {
  const page = grid(uuids);
  const dialog = { open: true, close() { this.open = false; } };
  const requests = [];
  const alerts = [];
  const app = load({
    document: { ...page.document, getElementById: (id) => (id === 'album-picker' ? dialog : null) },
    getCSRFToken: () => 't',
    fetch: jsonFetch(routes, requests),
    AppAlert: { success: (m) => alerts.push(m), error: (m) => alerts.push(m), warning: (m) => alerts.push(m) },
    location: { href: '/photos' },
    ...extra,
  }).ctx.photosApp();
  const refreshed = [];
  app.$ajax = (url, opts) => { refreshed.push(Array.from(opts.targets)); return Promise.resolve(); };
  for (const uuid of uuids) app.toggleTileSelection(page.tiles[uuid], { shiftKey: false });
  app.picker.files = app.selection.slice();
  return { app, dialog, requests, alerts, refreshed };
}

// Answers a batch of one uuid with a 400 saying `refusal` and any other
// request with `answer` of what it was sent: past the first thousand, a
// refused slice.
function refusingTheLastSlice(requests, answer = () => null, refusal = {}) {
  return (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : undefined;
    requests.push([opts.method || 'GET', url, body]);
    if (body && body.uuids && body.uuids.length === 1) {
      return Promise.resolve({ ok: false, status: 400, json: () => Promise.resolve(refusal) });
    }
    const answered = answer(url, body);
    return Promise.resolve({
      ok: true,
      status: answered === null ? 204 : 200,
      json: () => Promise.resolve(answered),
    });
  };
}

const ITEMS = (album) => `POST /api/v1/photos/albums/${album}/items/batch`;

test('adding sends the photos as a batch, closes the picker and clears the selection', async () => {
  const { app, dialog, requests, alerts } = pickerPage(['a', 'b'], { [ITEMS('x')]: [{ uuid: 'a' }, { uuid: 'b' }] });

  await app.addToAlbum({ uuid: 'x', title: 'Summer' });

  assert.deepEqual(requests.map((r) => [r[0], r[1], r[2]]), [
    ['POST', '/api/v1/photos/albums/x/items/batch', { action: 'add', uuids: ['a', 'b'] }],
  ]);
  assert.equal(dialog.open, false);
  assert.equal(app.selection.length, 0);
  assert.deepEqual(alerts, ['Added 2 photos to "Summer"']);
});

test('adding counts the items the server added, not the photos asked', async () => {
  // b was in the album already: the answer leaves it out.
  const some = pickerPage(['a', 'b'], { [ITEMS('x')]: [{ uuid: 'a' }] });
  await some.app.addToAlbum({ uuid: 'x', title: 'Summer' });
  assert.deepEqual(some.alerts, ['Added 1 photo to "Summer"']);

  const none = pickerPage(['a', 'b'], { [ITEMS('x')]: [] });
  await none.app.addToAlbum({ uuid: 'x', title: 'Summer' });
  assert.deepEqual(none.alerts, ['Already in "Summer"']);
});

test('a new album is created empty, then takes the photos', async () => {
  const { app, requests, alerts } = pickerPage(['a', 'b'], {
    'POST /api/v1/photos/albums': { uuid: 'n', title: 'Winter', item_count: 0 },
    [ITEMS('n')]: [{ uuid: 'a' }, { uuid: 'b' }],
  });
  app._askAlbumTitle = async () => 'Winter';

  await app.createAlbumFromPicker();

  assert.deepEqual(requests.map((r) => [r[0], r[1], r[2]]), [
    ['POST', '/api/v1/photos/albums', { title: 'Winter' }],
    ['POST', '/api/v1/photos/albums/n/items/batch', { action: 'add', uuids: ['a', 'b'] }],
  ]);
  assert.equal(app.selection.length, 0);
  assert.deepEqual(alerts, ['Created "Winter" with 2 photos']);
});

test('an album none of the photos could go into is deleted again, the selection kept for a retry', async () => {
  const requests = [];
  const { app, alerts } = pickerPage(['a'], {}, {
    fetch: refusingTheLastSlice(requests, (url) => (url === '/api/v1/photos/albums' ? { uuid: 'n', title: 'Winter' } : null)),
  });
  app._askAlbumTitle = async () => 'Winter';

  await app.createAlbumFromPicker();

  assert.deepEqual(requests.map((r) => [r[0], r[1]]), [
    ['POST', '/api/v1/photos/albums'],
    ['POST', '/api/v1/photos/albums/n/items/batch'],
    ['DELETE', '/api/v1/photos/albums/n'],
  ]);
  assert.deepEqual(alerts, ['Failed to create the album']);
  assert.deepEqual(Array.from(app.selection), ['a']);
});

test('an album none of the photos could go into says why they could not', async () => {
  const gone = '0190a7c2-5b1e-7c3d-9e4f-0a1b2c3d4e5f';
  const { app, alerts } = pickerPage(['a'], {}, {
    fetch: refusingTheLastSlice(
      [],
      (url) => (url === '/api/v1/photos/albums' ? { uuid: 'n', title: 'Winter' } : null),
      { uuids: [`Item ${gone} does not exist or is out of your reach.`] },
    ),
  });
  app._askAlbumTitle = async () => 'Winter';

  await app.createAlbumFromPicker();

  assert.deepEqual(alerts, ['1 item no longer exists or is out of your reach.']);
});

test('an album the server refuses to create says why', async () => {
  const { app, alerts } = pickerPage([], {}, {
    fetch: () => Promise.resolve({
      ok: false,
      status: 400,
      json: () => Promise.resolve({ title: ['Ensure this field has no more than 200 characters.'] }),
    }),
  });
  app._askAlbumTitle = async () => 'Winter';

  await app.createAlbum();

  assert.deepEqual(alerts, ['Ensure this field has no more than 200 characters.']);
});

test('an album that could not be reached says it failed', async () => {
  const { app, alerts } = pickerPage([], {}, { fetch: () => Promise.reject(new TypeError('Failed to fetch')) });
  app._askAlbumTitle = async () => 'Winter';

  await app.createAlbum();

  assert.deepEqual(alerts, ['Failed to create the album']);
});

test('an album filled part way is kept, and says the others could not be added', async () => {
  const uuids = Array.from({ length: 1001 }, (_, i) => `u${i}`);
  const requests = [];
  const { app, alerts, refreshed } = pickerPage(uuids, {}, {
    fetch: refusingTheLastSlice(requests, (url, body) => (url === '/api/v1/photos/albums'
      ? { uuid: 'n', title: 'Winter' }
      : body.uuids.map((uuid) => ({ uuid })))),
  });
  app._askAlbumTitle = async () => 'Winter';

  await app.createAlbumFromPicker();
  await app._refreshing;

  assert.equal(requests.some((r) => r[0] === 'DELETE'), false);
  assert.deepEqual(alerts, ['Created "Winter" with 1000 photos; the others could not be added']);
  assert.deepEqual(refreshed, [['photos-nav']]);
  assert.equal(app.selection.length, 0);
});

test('removing from the album takes the tiles off the page', async () => {
  const day = { querySelector: () => null, remove() { this.removed = true; } };
  const page = grid(['a', 'b'], { uuid: 'al1' });
  for (const t of Object.values(page.tiles)) {
    t.dataset.removable = '1';
    t.closest = () => day;
    t.remove = () => { t.removed = true; };
  }
  const requests = [];
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    // A removal answers nothing.
    fetch: jsonFetch((url) => (url.endsWith('/available-actions') ? { al1: [{ id: 'remove_items' }] } : null), requests),
    AppAlert: { success() {}, error() {} },
    location: { href: '/photos/albums/al1' },
  }).ctx.photosApp();
  app.$ajax = () => Promise.resolve();
  await app.syncAlbum();

  await app.removeFromAlbum(['a']);

  assert.deepEqual(requests[1], [
    'POST', '/api/v1/photos/albums/al1/items/batch', { action: 'remove', uuids: ['a'] },
  ]);
  assert.equal(page.tiles.a.removed, true);
  assert.equal(page.tiles.b.removed, undefined);
});

// An album page of `uuids`, every tile removable, the album API answering
// through `fetch`.
function albumPage(uuids, fetch) {
  const day = { querySelector: () => null, remove() {} };
  const page = grid(uuids, { uuid: 'al1' });
  for (const t of Object.values(page.tiles)) {
    t.dataset.removable = '1';
    t.closest = () => day;
    t.remove = () => { t.removed = true; };
  }
  const alerts = [];
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: (url, opts) => (url.endsWith('/available-actions')
      ? jsonFetch({ [ALBUM_ACTIONS]: { al1: [{ id: 'remove_items' }] } })(url, opts)
      : fetch(url, opts)),
    AppAlert: { success: (m) => alerts.push(m), error: (m) => alerts.push(m) },
    location: { href: '/photos/albums/al1' },
  }).ctx.photosApp();
  const refreshed = [];
  app.$ajax = (url, opts) => { refreshed.push(Array.from(opts.targets)); return Promise.resolve(); };
  return { app, page, alerts, refreshed };
}

test('a removal refused past its first thousand takes off what went, then reads the album again', async () => {
  const uuids = Array.from({ length: 1001 }, (_, i) => `u${i}`);
  const { app, page, alerts, refreshed } = albumPage(uuids, refusingTheLastSlice([]));
  await app.syncAlbum();
  app.selectAll();

  await app.removeFromAlbum(app.selection.slice());
  await app._refreshing;

  assert.equal(page.tiles.u999.removed, true);
  assert.equal(page.tiles.u1000.removed, undefined);
  assert.deepEqual(alerts, ['Removed 1000 photos from the album; the others could not be removed']);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
  assert.equal(app.selection.length, 0);
});

test('a removal refused outright reads the album again, so a retry starts from what it holds', async () => {
  const { app, page, alerts, refreshed } = albumPage(['a'], refusingTheLastSlice([]));
  await app.syncAlbum();
  app.toggleTileSelection(page.tiles.a, { shiftKey: false });

  await app.removeFromAlbum(['a']);
  await app._refreshing;

  assert.equal(page.tiles.a.removed, undefined);
  assert.deepEqual(alerts, ['Failed to remove from the album']);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
  assert.equal(app.selection.length, 0);
});

test('removing does nothing where the registry did not offer it', async () => {
  const requests = [];
  const page = grid(['a'], { uuid: 'al1' });
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch({ [ALBUM_ACTIONS]: { al1: [] } }, requests),
  }).ctx.photosApp();
  await app.syncAlbum();

  await app.removeFromAlbum(['a']);

  assert.equal(requests.length, 1);
});

// ── Manual order ─────────────────────────────────────────

function dataTransfer() {
  return { effectAllowed: 'uninitialized', dropEffect: 'none', setData() {} };
}

test('a drag declares move, and the tile it passes over accepts it as move', async () => {
  const page = grid(['a', 'b', 'c'], { uuid: 'al1' });
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch({ [ALBUM_ACTIONS]: { al1: [{ id: 'reorder' }] } }),
  }).ctx.photosApp();
  await app.syncAlbum();
  const start = { dataTransfer: dataTransfer(), preventDefault() { this.prevented = true; } };
  const over = { dataTransfer: dataTransfer(), clientX: 90, preventDefault() { this.prevented = true; } };
  page.tiles.c.getBoundingClientRect = () => ({ left: 0, width: 100 });

  app.startTileDrag(start, page.tiles.a);
  app.overTileDrag(over, page.tiles.c);

  assert.equal(start.dataTransfer.effectAllowed, 'move');
  assert.equal(over.dataTransfer.dropEffect, 'move');
  assert.equal(over.prevented, true);
  assert.equal(page.tiles.c.dataset.dropSide, 'after');
});

test('a drag from a selected tile carries the selection, in page order', async () => {
  const page = grid(['a', 'b', 'c', 'd'], { uuid: 'al1' });
  const requests = [];
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch((url) => (url.endsWith('/available-actions') ? { al1: [{ id: 'reorder' }] } : null), requests),
  }).ctx.photosApp();
  await app.syncAlbum();
  app.toggleTileSelection(page.tiles.c, { shiftKey: false });
  app.toggleTileSelection(page.tiles.a, { shiftKey: false });
  const target = page.tiles.d;
  target.getBoundingClientRect = () => ({ left: 0, width: 100 });
  target.after = (...moved) => { target.inserted = moved.map((t) => t.dataset.uuid); };

  app.startTileDrag({ dataTransfer: dataTransfer() }, page.tiles.a);
  await app.dropTileDrag({ clientX: 80, preventDefault() {} }, target);

  assert.deepEqual(requests[1], [
    'POST', '/api/v1/photos/albums/al1/items/move', { uuids: ['a', 'c'], after: 'd' },
  ]);
  assert.deepEqual(target.inserted, ['a', 'c']);
});

test('a drag of more than the move takes goes in slices that keep the selection in order', async () => {
  const uuids = Array.from({ length: 1001 }, (_, i) => `u${i}`);
  for (const side of ['after', 'before']) {
    const page = grid([...uuids, 'target'], { uuid: 'al1' });
    const requests = [];
    const app = load({
      document: page.document,
      getCSRFToken: () => 't',
      fetch: jsonFetch((url) => (url.endsWith('/available-actions') ? { al1: [{ id: 'reorder' }] } : null), requests),
    }).ctx.photosApp();
    await app.syncAlbum();
    app.selectAll();
    app.toggleTileSelection(page.tiles.target, { shiftKey: false });
    const target = page.tiles.target;
    target.getBoundingClientRect = () => ({ left: 0, width: 100 });
    const inserted = [];
    target.after = (...moved) => inserted.push(...moved.map((t) => t.dataset.uuid));
    target.before = (moved) => inserted.push(moved.dataset.uuid);

    app.startTileDrag({ dataTransfer: dataTransfer() }, page.tiles.u0);
    await app.dropTileDrag({ clientX: side === 'after' ? 80 : 20, preventDefault() {} }, target);

    // The second slice lands next to the first, never next to the target.
    assert.deepEqual(requests.slice(1).map((r) => [r[2].uuids.length, r[2][side]]), [
      [1000, 'target'],
      [1, side === 'after' ? 'u999' : 'target'],
    ]);
    assert.deepEqual(inserted, uuids);
  }
});

test('no drag starts where the registry does not offer reorder', async () => {
  const page = grid(['a'], { uuid: 'al1' });
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch({ [ALBUM_ACTIONS]: { al1: [] } }),
  }).ctx.photosApp();
  await app.syncAlbum();
  const start = { dataTransfer: dataTransfer(), preventDefault() { this.prevented = true; } };

  app.startTileDrag(start, page.tiles.a);

  assert.equal(start.prevented, true);
  assert.equal(app._drag, null);
});

test('a long press the browser cancels does not swallow the next tap', () => {
  const page = grid(['a', 'b']);
  const press = longPress();
  const app = load({ document: page.document, ...press.globals }).ctx.photosApp();

  app.startLongPress(page.tiles.a);
  press.timers[0]();
  // The press ends without a touchend: no endLongPress to clear it.
  app.cancelLongPress();
  app.startLongPress(page.tiles.b);
  const end = touchEnd();
  app.endLongPress(end);

  assert.equal(end.prevented, false);
});

test('a refresh waits for the one before it, so it never reuses a response rendered before its write', async () => {
  const app = load({ location: { href: '/photos/albums/al1' } }).ctx.photosApp();
  const sent = [];
  const answers = [];
  app.$ajax = (url, opts) => {
    sent.push(Array.from(opts.targets));
    return new Promise((resolve) => answers.push(resolve));
  };

  const first = app._refresh(['photos-nav', 'photos-header']);
  const second = app._refresh(['photos-header']);
  await flush();

  // The second one is not on the wire while the first is: the page's ajax
  // layer would hand it the first one's in-flight response.
  assert.equal(sent.length, 1);
  answers[0]();
  await first;
  await flush();
  assert.deepEqual(sent, [['photos-nav', 'photos-header'], ['photos-header']]);
  answers[1]();
  await second;
});

test('a failed refresh does not block the next one', async () => {
  const app = load({ location: { href: '/photos' } }).ctx.photosApp();
  let calls = 0;
  app.$ajax = () => {
    calls += 1;
    return calls === 1 ? Promise.reject(new Error('offline')) : Promise.resolve();
  };

  await app._refresh(['photos-nav']);
  await app._refresh(['photos-nav']);

  assert.equal(calls, 2);
});

test('the tile checkbox follows the selection, ranges and clearing included', () => {
  const page = grid(['a', 'b', 'c']);
  const boxes = {};
  for (const [uuid, t] of Object.entries(page.tiles)) {
    boxes[uuid] = { checked: false };
    t.querySelector = (sel) => (sel === '[data-select]' ? boxes[uuid] : null);
  }
  const app = load({ document: page.document }).ctx.photosApp();

  app.toggleTileSelection(page.tiles.a, { shiftKey: false });
  app.toggleTileSelection(page.tiles.c, { shiftKey: true });
  assert.deepEqual(Object.values(boxes).map((b) => b.checked), [true, true, true]);

  app.toggleTileSelection(page.tiles.b, { shiftKey: false });
  assert.deepEqual(Object.values(boxes).map((b) => b.checked), [true, false, true]);

  app.clearSelection();
  assert.deepEqual(Object.values(boxes).map((b) => b.checked), [false, false, false]);
});

// ── Selection actions ────────────────────────────────────

const FAVORITE = (isFavorite) => ({ id: 'toggle_favorite', bulk: true, state: { is_favorite: isFavorite } });
const BULK = (id) => ({ id, bulk: true });

test('the selection offers the bulk actions every selected photo offers', () => {
  const { ctx } = load();
  const actions = ctx.photosSelectionActions([
    [FAVORITE(false), BULK('download'), BULK('delete'), { id: 'rename', bulk: false }, BULK('cut')],
    [FAVORITE(true), BULK('download')],
  ]);

  assert.deepEqual(Array.from(actions, (a) => a.id), ['toggle_favorite', 'download']);
  assert.equal(actions[0].add, true);
});

test('the favorite toggle removes once every selected photo is a favorite', () => {
  const { ctx } = load();
  const [toggle] = ctx.photosSelectionActions([[FAVORITE(true)], [FAVORITE(true)]]);

  assert.equal(toggle.add, false);
  assert.equal(ctx.photosSelectionActions([]).length, 0);
});

const SENSITIVE = (isSensitive) => ({ id: 'toggle_sensitive', bulk: true, state: { is_sensitive: isSensitive } });

test('the sensitive toggle marks unless every selected photo already is', () => {
  const { ctx } = load();

  const [mixed] = ctx.photosSelectionActions([[SENSITIVE(true)], [SENSITIVE(false)]]);
  const [marked] = ctx.photosSelectionActions([[SENSITIVE(true)], [SENSITIVE(true)]]);

  assert.equal(mixed.id, 'toggle_sensitive');
  assert.equal(mixed.add, true);
  assert.equal(marked.add, false);
});

test('the registry is asked in slices of 200, once per photo', async () => {
  const uuids = Array.from({ length: 450 }, (_, i) => `u${i}`);
  const calls = [];
  const fileActions = {
    fetchActions(batch) {
      calls.push(batch.length);
      return Promise.resolve(Object.fromEntries(batch.map((u) => [u, [BULK('download')]])));
    },
  };
  const app = load({ fileActions }).ctx.photosApp();

  app.selection = uuids;
  const loading = app._loadSelectionActions();
  assert.equal(app.selectionActions, null);
  await loading;
  assert.deepEqual(calls, [200, 200, 50]);
  assert.equal(app.selectionAllows('download'), true);

  app.selection = uuids.slice(0, 10);
  await app._loadSelectionActions();
  assert.deepEqual(calls, [200, 200, 50]);
});

test('an answer about a selection that has changed since is dropped', async () => {
  const pending = [];
  const fileActions = {
    fetchActions: (batch) => new Promise((resolve) => pending.push(() => resolve(
      Object.fromEntries(batch.map((u) => [u, u === 'a' ? [BULK('delete')] : [BULK('download')]])),
    ))),
  };
  const app = load({ fileActions }).ctx.photosApp();

  app.selection = ['a'];
  const first = app._loadSelectionActions();
  app.selection = ['b'];
  const second = app._loadSelectionActions();
  pending[1]();
  await second;
  pending[0]();
  await first;

  assert.deepEqual(Array.from(app.selectionActions, (a) => a.id), ['download']);
});

test('a refused answer offers nothing', async () => {
  const app = load({ fileActions: { fetchActions: () => Promise.resolve(null) } }).ctx.photosApp();
  app.selection = ['a'];
  await app._loadSelectionActions();
  assert.deepEqual(Array.from(app.selectionActions), []);
});

test('select all picks every loaded tile, in page order', () => {
  const page = grid(['a', 'b', 'c']);
  const app = load({ document: page.document }).ctx.photosApp();
  app.toggleTileSelection(page.tiles.b, null);

  app.selectAll();

  assert.deepEqual(Array.from(app.selection), ['a', 'b', 'c']);
  assert.ok(Object.values(page.tiles).every((t) => t.dataset.selected === '1'));
});

test('a right-click on a tile of a multiple selection opens the selection menu', () => {
  const page = grid(['a', 'b', 'c']);
  const { fileActions, calls } = fetchActionsReturning({});
  const app = load({ document: page.document, fileActions }).ctx.photosApp();
  app.toggleTileSelection(page.tiles.a, null);
  app.toggleTileSelection(page.tiles.b, null);

  app.openCtxMenu({ clientX: 50, clientY: 60 }, page.tiles.b);
  assert.equal(app.selectionMenu.open, true);
  assert.equal(app.ctxMenu.open, false);
  assert.deepEqual(calls, []);

  // A tile outside the selection keeps its own menu.
  app.openCtxMenu({ clientX: 50, clientY: 60 }, page.tiles.c);
  assert.equal(app.selectionMenu.open, false);
  assert.equal(app.ctxMenu.open, true);
  assert.equal(app.ctxMenu.photo.uuid, 'c');
});

test('a single selected tile keeps its own menu', () => {
  const page = grid(['a']);
  const { fileActions } = fetchActionsReturning({});
  const app = load({ document: page.document, fileActions }).ctx.photosApp();
  app.toggleTileSelection(page.tiles.a, null);

  app.openCtxMenu({ clientX: 50, clientY: 60 }, page.tiles.a);

  assert.equal(app.selectionMenu.open, false);
  assert.equal(app.ctxMenu.open, true);
});

test('a refused selection flips no star and says so', async () => {
  const page = grid(['a', 'b']);
  const alerts = [];
  const app = load({
    document: page.document,
    fileActions: favoriteActions([], ['b']),
    AppAlert: { error: (m) => alerts.push(['error', m]) },
  }).ctx.photosApp();
  app.selectAll();
  app.selectionActions = [{ ...FAVORITE(false), add: true }];

  await app.favoriteSelection();

  assert.equal(page.tiles.a.dataset.favorite, '0');
  assert.deepEqual(alerts, [['error', 'This item cannot be marked.']]);
  assert.equal(app.selectionBusy, false);
});

test('favoriting the selection flips the stars it could and reports the rest', async () => {
  const page = grid(['a', 'b', 'c']);
  const requests = [];
  const alerts = [];
  const app = load({
    document: page.document,
    // What a long selection resolves to when one of its slices is refused.
    fileActions: {
      async setFavorite(uuids, favorite) {
        requests.push([Array.from(uuids), favorite]);
        return ['a', 'c'];
      },
    },
    AppAlert: { success: (m) => alerts.push(['success', m]), warning: (m) => alerts.push(['warning', m]) },
  }).ctx.photosApp();
  app.selectAll();
  app.selectionActions = [{ ...FAVORITE(false), add: true }];
  app._actionsCache = { a: [], b: [], c: [] };

  await app.favoriteSelection();

  assert.deepEqual(requests, [[['a', 'b', 'c'], true]], 'one request for the whole selection');
  assert.equal(page.tiles.a.dataset.favorite, '1');
  assert.equal(page.tiles.b.dataset.favorite, '0');
  assert.deepEqual(Object.keys(app._actionsCache), ['b']);
  assert.deepEqual(alerts, [['warning', 'Added 2 photos to favorites, 1 failed']]);
  assert.equal(app.selection.length, 0);
  assert.equal(app.selectionBusy, false);
});

test('unfavoriting the selection asks to take the mark off', async () => {
  const page = grid(['a']);
  const requests = [];
  const app = load({
    document: page.document,
    fileActions: favoriteActions(requests),
    AppAlert: { success() {} },
  }).ctx.photosApp();
  app.selectAll();
  app.selectionActions = [{ ...FAVORITE(true), add: false }];

  await app.favoriteSelection();

  assert.deepEqual(requests, [[['a'], false]]);
  assert.equal(page.tiles.a.dataset.favorite, '0');
});

test('nothing is sent for an action the registry did not offer the whole selection', async () => {
  let called = false;
  const page = grid(['a']);
  const app = load({
    document: page.document,
    fetch: () => { called = true; return Promise.resolve({ ok: true }); },
    AppDialog: { confirm: () => { called = true; return Promise.resolve(true); } },
    fileActions: { downloadArchive: () => { called = true; } },
  }).ctx.photosApp();
  app.selectAll();
  app.selectionActions = [];

  await app.favoriteSelection();
  await app.trashSelection();
  await app.downloadSelection();

  assert.equal(called, false);
});

test('downloading hands the selection to the archive helper', async () => {
  const archives = [];
  const page = grid(['a', 'b']);
  const app = load({
    document: page.document,
    fileActions: { downloadArchive: (uuids, name) => { archives.push([Array.from(uuids), name]); } },
  }).ctx.photosApp();
  app.selectAll();
  app.selectionActions = [BULK('download')];

  await app.downloadSelection();

  assert.deepEqual(archives, [[['a', 'b'], 'photos.zip']]);
});

test('trashing the selection removes the tiles the server accepted', async () => {
  const page = grid(['a', 'b']);
  const day = { querySelector: () => ({}), remove() {} };
  for (const t of Object.values(page.tiles)) {
    t.closest = () => day;
    t.remove = () => { t.removed = true; };
  }
  const refreshed = [];
  const { ctx } = load({
    document: page.document,
    AppDialog: { confirm: () => Promise.resolve(true) },
    AppAlert: { warning() {} },
    location: { href: '/photos' },
  });
  const asked = withOperations(ctx, ['b']);
  const app = ctx.photosApp();
  app.$ajax = (url, opts) => { refreshed.push(Array.from(opts.targets)); return Promise.resolve(); };
  app.selectAll();
  app.selectionActions = [BULK('delete')];
  app.showPropertiesPanel = true;
  app.propertiesUuid = 'a';

  await app.trashSelection();
  await app._refreshing;

  assert.deepEqual(asked, [['trash', ['a', 'b']]], 'one operation for the whole selection');
  assert.equal(page.tiles.a.removed, true);
  assert.equal(page.tiles.b.removed, undefined);
  assert.equal(app.showPropertiesPanel, false);
  assert.equal(app.selection.length, 0);
  // The grid still holds a tile: the header is refreshed, not the listing.
  assert.deepEqual(refreshed, [['photos-nav', 'photos-header']]);
});

test('trashing the selection asks first, and a cancel sends nothing', async () => {
  let called = false;
  const page = grid(['a']);
  const app = load({
    document: page.document,
    AppDialog: { confirm: () => Promise.resolve(false) },
    fetch: () => { called = true; return Promise.resolve({ ok: true }); },
  }).ctx.photosApp();
  app.selectAll();
  app.selectionActions = [BULK('delete')];

  await app.trashSelection();

  assert.equal(called, false);
  assert.equal(app.selection.length, 1);
});

test('a selection the trash turns down whole says why', async () => {
  const page = grid(['a', 'b']);
  const alerts = [];
  const { ctx } = load({
    document: page.document,
    AppDialog: { confirm: () => Promise.resolve(true) },
    AppAlert: { error: (m) => alerts.push(m) },
  });
  withOperations(ctx, ['a', 'b']);
  const app = ctx.photosApp();
  app.selectAll();
  app.selectionActions = [BULK('delete')];

  await app.trashSelection();

  assert.deepEqual(alerts, ['Not allowed.']);
});

// A page of *uuids* whose selection, all of it, is ready to be trashed by
// operations of two photos at most; `run` answers them in place of Files.
function trashApp(uuids, run) {
  const page = grid(uuids);
  for (const t of Object.values(page.tiles)) {
    t.closest = () => null;
    t.remove = () => { t.removed = true; };
  }
  const alerts = [];
  const { ctx } = load({
    document: {
      ...page.document,
      getElementById: (id) => (id === 'file-operations-item-limit'
        ? { textContent: '2' }
        : page.document.getElementById(id)),
    },
    AppDialog: { confirm: () => Promise.resolve(true) },
    AppAlert: {
      success: (m) => alerts.push(['success', m]),
      warning: (m) => alerts.push(['warning', m]),
      error: (m) => alerts.push(['error', m]),
    },
  });
  const sent = [];
  ctx.Alpine = { store: () => ({ run: async (_kind, items) => { sent.push(Array.from(items)); return run(items, sent.length); } }) };
  const app = ctx.photosApp();
  const refreshed = recordRefreshes(app);
  app.selectAll();
  app.selectionActions = [BULK('delete')];
  const left = () => uuids.filter((uuid) => !page.tiles[uuid].removed);
  return { app, sent, alerts, refreshed, left };
}

const trashed = (items) => ({ status: 'completed', counts: { done: items.length }, errors: [] });

test('a selection past what one operation takes is trashed in several', async () => {
  const { app, sent, alerts, refreshed, left } = trashApp(['a', 'b', 'c'], trashed);

  await app.trashSelection();

  assert.deepEqual(sent, [['a', 'b'], ['c']]);
  assert.deepEqual(left(), []);
  assert.deepEqual(alerts, [['success', 'Moved 3 photos to the trash']]);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
});

test('a trash refused part way keeps what was not sent selected', async () => {
  const { app, alerts, refreshed, left } = trashApp(['a', 'b', 'c'], (items, call) => {
    if (call === 2) throw Object.assign(new Error('refused'), { status: 429, body: { detail: 'Too many.' } });
    return trashed(items);
  });

  await app.trashSelection();

  assert.deepEqual(left(), ['c']);
  assert.deepEqual(Array.from(app.selection), ['c']);
  assert.deepEqual(alerts, [['warning', 'Moved 2 photos to the trash, 1 failed']]);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-header']]);
});

test('what a refused trash kept selected survives the refresh of the whole listing', async () => {
  // Failures the report does not name have the listing read again.
  const refusedAfterOne = (items, call) => {
    if (call === 2) throw Object.assign(new Error('refused'), { status: 429, body: {} });
    return { status: 'completed', counts: { done: 1, failed: 1 }, errors: [] };
  };
  const meanwhile = [
    ['nothing', () => {}, ['c']],
    ['another listing', (app) => { app._keptSelection.listing = '/photos?tag=other'; }, []],
    ['Escape', (app) => app.clearSelection(), []],
    ['another pick', (app) => { app.selection = ['b']; }, ['b']],
  ];
  for (const [what, act, kept] of meanwhile) {
    const { app } = trashApp(['a', 'b', 'c'], refusedAfterOne);
    stubMerge(app);

    await app.trashSelection();
    act(app);
    app.onMerged({ target: { id: 'photos-content' } });

    assert.deepEqual(Array.from(app.selection), kept, what);
    assert.equal(app._keptSelection, null, what);
  }
});

test('a refusal that only refreshes the header leaves a later refresh nothing to select again', async () => {
  const { app, refreshed } = trashApp(['a', 'b', 'c'], (items, call) => {
    if (call === 2) throw Object.assign(new Error('refused'), { status: 429, body: {} });
    return trashed(items);
  });
  stubMerge(app);

  await app.trashSelection();
  app.onMerged({ target: { id: 'photos-content' } });

  assert.deepEqual(refreshed, [['photos-nav', 'photos-header']]);
  assert.deepEqual(Array.from(app.selection), []);
});

// What a merge of the content does besides the selection.
function stubMerge(app) {
  app.syncAlbum = () => {};
  app._applyTileSizes = () => {};
  app.stopPickingPeople = () => {};
}

test('a trash refused whole says why and keeps the selection', async () => {
  const { app, alerts, refreshed } = trashApp(['a', 'b'], () => {
    throw Object.assign(new Error('refused'), { status: 429, body: { detail: 'Too many.' } });
  });

  await app.trashSelection();

  assert.deepEqual(Array.from(app.selection), ['a', 'b']);
  assert.deepEqual(alerts, [['error', 'Too many.']]);
  assert.deepEqual(refreshed, []);
});

test('a trash stopped part way says so and reads the listing again', async () => {
  // The report does not say which photos went.
  for (const [status, message] of [
    ['cancelled', 'Cancelled: 1 photo moved to the trash'],
    ['failed', 'Interrupted: 1 photo moved to the trash'],
  ]) {
    const { app, sent, alerts, refreshed } = trashApp(
      ['a', 'b', 'c'], () => ({ status, counts: { done: 1 }, errors: [] }),
    );
    app.showPropertiesPanel = true;
    app.propertiesUuid = 'a';

    await app.trashSelection();

    assert.deepEqual(sent, [['a', 'b']], status);
    assert.deepEqual(alerts, [['warning', message]]);
    assert.deepEqual(refreshed, [['photos-nav', 'photos-content']], status);
    assert.equal(app.selection.length, 0, status);
    assert.equal(app.showPropertiesPanel, false, status);
  }
});

test('failures the report does not name bring the listing back', async () => {
  const { app, alerts, refreshed } = trashApp(
    ['a', 'b'], () => ({ status: 'completed', counts: { done: 1, failed: 1 }, errors: [] }),
  );

  await app.trashSelection();

  assert.deepEqual(alerts, [['warning', 'Moved 1 photo to the trash, 1 failed']]);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
});

// ── Preferences ──────────────────────────────────────────

function withPrefsData(textContent) {
  return { getElementById: (id) => (id === 'photos-prefs-data' ? { textContent } : null), querySelector: () => null };
}

test('the preferences start as the page was rendered with them', () => {
  const app = load({ document: withPrefsData('{"tile_shape": "original", "tile_badges": false}') }).ctx.photosApp();

  assert.equal(app.photoPrefs.tile_shape, 'original');
  assert.equal(app.photoPrefs.tile_badges, false);
  assert.deepEqual({ ...load({ document: withPrefsData('nope') }).ctx.photosApp().photoPrefs }, {});
});

test('a preference applies at once and is saved under the photos module', async () => {
  const requests = [];
  const app = load({
    document: withPrefsData('{"tile_shape": "square"}'),
    fetch: (url, opts) => { requests.push([url, opts.method, opts.body]); return Promise.resolve({ ok: true }); },
    getCSRFToken: () => 't',
  }).ctx.photosApp();

  const saving = app.savePhotoPref('tile_shape', 'original');
  assert.equal(app.photoPrefs.tile_shape, 'original');
  await saving;

  assert.deepEqual(requests, [['/api/v1/settings/photos/tile_shape', 'PUT', '{"value":"original"}']]);
  assert.equal(app.photoPrefs.tile_shape, 'original');
});

test('a saved default library or media type fetches the grid and the sidebar again', async () => {
  const swaps = [];
  const app = load({
    location: { href: '/photos' },
    document: withPrefsData('{"default_scope": "mine", "tile_shape": "square"}'),
    fetch: () => Promise.resolve({ ok: true }),
    getCSRFToken: () => 't',
  }).ctx.photosApp();
  app.$ajax = (url, options) => { swaps.push(Array.from(options.targets)); return Promise.resolve(); };

  await app.savePhotoPref('default_scope', 'all');
  await app._refreshing;
  await app.savePhotoPref('default_media_type', 'video');
  await app._refreshing;
  await app.savePhotoPref('tile_shape', 'original');

  assert.deepEqual(swaps, [['photos-nav', 'photos-content'], ['photos-nav', 'photos-content']]);
});

test('a refused save puts the previous value back and says so', async () => {
  const errors = [];
  const app = load({
    document: withPrefsData('{"default_scope": "mine"}'),
    fetch: () => Promise.resolve({ ok: false, status: 400 }),
    getCSRFToken: () => 't',
    AppAlert: { error: (message) => errors.push(message) },
    location: { href: '/photos' },
  }).ctx.photosApp();
  const swaps = [];
  app.$ajax = (url, options) => { swaps.push(Array.from(options.targets)); return Promise.resolve(); };

  await app.savePhotoPref('default_scope', 'all');
  await app._refreshing;

  assert.equal(app.photoPrefs.default_scope, 'mine');
  assert.equal(errors.length, 1);
  // What the page drew from the value it had applied is drawn again.
  assert.deepEqual(swaps, [['photos-nav', 'photos-content']]);
});

// A photos app whose settings writes wait to be answered, in order.
function pendingPrefsApp(prefs) {
  const pending = [];
  const errors = [];
  const swaps = [];
  const app = load({
    location: { href: '/photos' },
    document: withPrefsData(prefs),
    fetch: (url, opts) => new Promise((resolve) => pending.push({ body: opts.body, resolve })),
    getCSRFToken: () => 't',
    AppAlert: { error: (message) => errors.push(message) },
  }).ctx.photosApp();
  app.$ajax = (url, options) => { swaps.push(Array.from(options.targets)); return Promise.resolve(); };
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  return { app, pending, errors, swaps, settle };
}

test('a refused save does not undo a later change that went through', async () => {
  const { app, pending, errors, settle } = pendingPrefsApp('{"tile_shape": "square"}');

  const first = app.savePhotoPref('tile_shape', 'original');
  await settle();
  const second = app.savePhotoPref('tile_shape', 'square');
  pending[0].resolve({ ok: false, status: 500 });
  await first;
  await settle();
  pending[1].resolve({ ok: true });
  await second;

  assert.equal(app.photoPrefs.tile_shape, 'square');
  assert.equal(errors.length, 0);
});

test('the writes of one preference go out one at a time, the last choice last', async () => {
  const { app, pending, settle } = pendingPrefsApp('{"hide_sensitive": false}');

  app.savePhotoPref('hide_sensitive', true);
  await settle();
  app.savePhotoPref('hide_sensitive', false);
  app.savePhotoPref('hide_sensitive', true);
  const last = app.savePhotoPref('hide_sensitive', false);
  await settle();
  assert.equal(pending.length, 1, 'one write in flight');
  pending[0].resolve({ ok: true });
  await settle();
  pending[1].resolve({ ok: true });
  await last;

  // The two choices made meanwhile were never sent.
  assert.deepEqual(pending.map((p) => p.body), ['{"value":true}', '{"value":false}']);
  assert.equal(app.photoPrefs.hide_sensitive, false);
});

test('a refused Hide puts the switch back and fetches the listing again', async () => {
  const { app, pending, errors, swaps, settle } = pendingPrefsApp('{"hide_sensitive": false}');

  const saving = app.savePhotoPref('hide_sensitive', true);
  await settle();
  pending[0].resolve({ ok: false, status: 500 });
  await saving;
  await app._refreshing;

  assert.equal(app.photoPrefs.hide_sensitive, false);
  assert.deepEqual(swaps, [['photos-nav', 'photos-content']]);
  assert.equal(errors.length, 1);
});

// ── Video preview on hover ───────────────────────────────

function fakeTimers() {
  const pending = new Map();
  let next = 1;
  return {
    setTimeout: (fn) => { const id = next++; pending.set(id, fn); return id; },
    clearTimeout: (id) => pending.delete(id),
    runAll() { for (const [id, fn] of [...pending]) { pending.delete(id); fn(); } },
    get count() { return pending.size; },
  };
}

function videoTile(uuid) {
  const children = [];
  const button = { appendChild: (el) => { children.push(el); el.parentButton = button; } };
  return { dataset: { uuid }, children, querySelector: (selector) => (selector === 'button' ? button : null) };
}

function hoverApp({ enabled = true, touch = false } = {}) {
  const timers = fakeTimers();
  const created = [];
  const document = {
    getElementById: (id) => (id === 'photos-prefs-data' ? { textContent: JSON.stringify({ video_hover_preview: enabled }) } : null),
    querySelector: () => null,
    createElement: (tag) => {
      const el = {
        tag,
        dataset: {},
        attributes: {},
        played: false,
        paused: false,
        removed: false,
        loads: 0,
        setAttribute(name, value) { this.attributes[name] = value; },
        removeAttribute(name) { if (name === 'src') this.src = undefined; },
        play() { this.played = true; return Promise.resolve(); },
        pause() { this.paused = true; },
        load() { this.loads += 1; },
        remove() { this.removed = true; },
      };
      created.push(el);
      return el;
    },
  };
  const { ctx } = load({
    document,
    mobile: touch,
    setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout,
    fetch: () => Promise.resolve({ ok: true }),
    getCSRFToken: () => 't',
  });
  return { app: ctx.photosApp(), timers, created };
}

test('resting on a video tile plays a muted loop of it', () => {
  const { app, timers, created } = hoverApp();
  const tile = videoTile('v1');

  app.startHoverPreview(tile);
  assert.equal(created.length, 0, 'nothing loads before the pointer rests');
  timers.runAll();

  assert.equal(created.length, 1);
  const [video] = created;
  assert.equal(video.src, '/api/v1/files/v1/content');
  assert.equal(video.muted, true);
  assert.equal(video.loop, true);
  assert.equal(video.played, true);
  assert.deepEqual(tile.children, [video]);
});

test('leaving the tile stops the download and removes the video', () => {
  const { app, timers, created } = hoverApp();
  const tile = videoTile('v1');
  app.startHoverPreview(tile);
  timers.runAll();

  app.stopHoverPreview(tile);

  const [video] = created;
  assert.equal(video.paused, true);
  assert.equal(video.src, undefined);
  assert.equal(video.loads, 1);
  assert.equal(video.removed, true);
});

test('sweeping across a tile loads nothing', () => {
  const { app, timers, created } = hoverApp();
  const tile = videoTile('v1');

  app.startHoverPreview(tile);
  app.stopHoverPreview(tile);
  timers.runAll();

  assert.equal(created.length, 0);
  assert.equal(timers.count, 0);
});

test('one preview at a time', () => {
  const { app, timers, created } = hoverApp();
  app.startHoverPreview(videoTile('v1'));
  timers.runAll();

  app.startHoverPreview(videoTile('v2'));
  timers.runAll();

  assert.equal(created.length, 2);
  assert.equal(created[0].removed, true);
  assert.equal(created[1].removed, false);
});

test('no preview with the preference off, on a touch screen, or while selecting', () => {
  for (const [options, select] of [[{ enabled: false }, false], [{ touch: true }, false], [{}, true]]) {
    const { app, timers, created } = hoverApp(options);
    if (select) app.selection = ['p1'];

    app.startHoverPreview(videoTile('v1'));
    timers.runAll();

    assert.equal(created.length, 0, JSON.stringify(options));
  }
});

test('turning the preference off stops the preview on screen', async () => {
  const { app, timers, created } = hoverApp();
  app.startHoverPreview(videoTile('v1'));
  timers.runAll();

  await app.savePhotoPref('video_hover_preview', false);

  assert.equal(created[0].removed, true);
});

// ── Hidden ───────────────────────────────────────────────

function hiddenPage(uuids, { hiddenView = false, folders = [] } = {}) {
  const page = grid(uuids);
  const day = { querySelector: () => null, remove() {} };
  for (const t of Object.values(page.tiles)) {
    t.closest = () => day;
    t.remove = () => { t.removed = true; };
  }
  const getElementById = (id) => {
    if (id === 'photos-hidden-view-data' && hiddenView) return { textContent: 'true' };
    if (id === 'photos-hidden-folders-data') return { textContent: JSON.stringify(folders) };
    return page.document.getElementById(id);
  };
  return { ...page, document: { ...page.document, getElementById } };
}

function loadHidden(page, routes, requests, alerts = [], extra = {}) {
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch(routes, requests),
    AppAlert: { success: (m) => alerts.push(m), error: (m) => alerts.push(m), warning: (m) => alerts.push(m) },
    location: { href: '/photos' },
    ...extra,
  }).ctx.photosApp();
  const refreshed = [];
  app.$ajax = (url, opts) => { refreshed.push(Array.from(opts.targets)); return Promise.resolve(); };
  app.syncHiddenView();
  return { app, refreshed };
}

test('the page tells the menus whether it is the Hidden view', () => {
  const { app } = loadHidden(hiddenPage(['a'], { hiddenView: true }), {}, []);
  assert.equal(app.hiddenView, true);

  const other = loadHidden(hiddenPage(['a']), {}, []).app;
  assert.equal(other.hiddenView, false);
});

const HIDDEN_BATCH = 'POST /api/v1/photos/hidden/batch';
const hiddenEntries = (...uuids) => uuids.map((uuid) => ({ uuid, type: 'media' }));
// An unhide answers the photos named as the library now reads them.
const unhidden = (...uuids) => uuids.map((uuid) => ({ uuid, is_hidden: false }));

test('hiding sends the selection as a batch and takes the tiles off the page', async () => {
  const page = hiddenPage(['a', 'b', 'c']);
  const requests = [];
  const alerts = [];
  const { app, refreshed } = loadHidden(page, { [HIDDEN_BATCH]: hiddenEntries('a', 'b') }, requests, alerts);
  app.toggleTileSelection(page.tiles.a, { shiftKey: false });
  app.toggleTileSelection(page.tiles.b, { shiftKey: false });

  await app.setPhotosHidden(app.selection, true);
  await app._refreshing;

  assert.deepEqual(requests.map((r) => r.slice(0, 3)), [
    ['POST', '/api/v1/photos/hidden/batch', { action: 'hide', uuids: ['a', 'b'] }],
  ]);
  assert.equal(page.tiles.a.removed, true);
  assert.equal(page.tiles.c.removed, undefined);
  assert.equal(app.selection.length, 0);
  assert.deepEqual(alerts, ['Hid 2 photos from your library']);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-header']]);
});

test('on the Map page, hiding brings the markers and counts back with the content', async () => {
  const page = hiddenPage(['a', 'b']);
  const { app, refreshed } = loadHidden(page, { [HIDDEN_BATCH]: hiddenEntries('a') }, [], [], {
    document: {
      ...page.document,
      getElementById: (id) => (id === 'library-map-page' ? {} : page.document.getElementById(id)),
    },
  });

  await app.setPhotosHidden(['a'], true);
  await app._refreshing;

  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
});

test('unhiding on the Hidden view sends the batch alone, and takes the tiles off the page', async () => {
  const page = hiddenPage(['a'], { hiddenView: true });
  const requests = [];
  const { app } = loadHidden(page, { [HIDDEN_BATCH]: unhidden('a') }, requests);

  await app.setPhotosHidden(['a'], false);

  // What the library still hides comes with the answer: reading the whole
  // Hidden view would cost what is hidden, not what was asked.
  assert.deepEqual(requests.map((r) => r.slice(0, 3)), [
    ['POST', '/api/v1/photos/hidden/batch', { action: 'unhide', uuids: ['a'] }],
  ]);
  assert.equal(page.tiles.a.removed, true);
});

test('unhiding keeps the tiles a hidden folder still hides, and says so', async () => {
  const page = hiddenPage(['a', 'b'], { hiddenView: true });
  const alerts = [];
  const { app, refreshed } = loadHidden(
    page,
    // b is in a hidden folder: the answer says it still reads hidden.
    { [HIDDEN_BATCH]: [{ uuid: 'a', is_hidden: false }, { uuid: 'b', is_hidden: true }] },
    [],
    alerts,
  );

  await app.setPhotosHidden(['a', 'b'], false);
  await app._refreshing;

  assert.equal(page.tiles.a.removed, true);
  assert.equal(page.tiles.b.removed, undefined);
  assert.deepEqual(alerts, [
    '1 photo back in your library',
    '1 photo still hidden by its folder: unhide the folder in Preferences',
  ]);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-header']]);
});

test('an unhide refused past its first thousand brings back what went through, and says the rest failed', async () => {
  const uuids = Array.from({ length: 1001 }, (_, i) => `u${i}`);
  const page = hiddenPage(uuids, { hiddenView: true });
  const alerts = [];
  const { app } = loadHidden(page, {}, [], alerts, {
    fetch: (url, opts = {}) => {
      const asked = JSON.parse(opts.body).uuids;
      if (asked.length === 1) return Promise.resolve({ ok: false, status: 400 });
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(unhidden(...asked)) });
    },
  });

  await app.setPhotosHidden(uuids, false);

  assert.equal(page.tiles.u0.removed, true);
  assert.equal(page.tiles.u999.removed, true);
  assert.equal(page.tiles.u1000.removed, undefined);
  assert.deepEqual(alerts, ['Failed to unhide', '1000 photos back in your library']);
  assert.equal(app.hiddenBusy, false);
});

test('a navigation to the other side while hiding refreshes the listing instead', async () => {
  let resolve;
  const page = hiddenPage(['a', 'b']);
  const { app, refreshed } = loadHidden(page, {}, [], [], {
    fetch: () => new Promise((r) => { resolve = r; }),
  });

  const done = app.setPhotosHidden(['a'], true);
  app.hiddenView = true;
  resolve({ ok: true, status: 200, json: () => Promise.resolve(hiddenEntries('a')) });
  await done;
  await app._refreshing;

  assert.equal(page.tiles.a.removed, undefined);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
});

test('a refused hide leaves the tiles where they are', async () => {
  const page = hiddenPage(['a']);
  const alerts = [];
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: () => Promise.resolve({ ok: false, status: 400 }),
    AppAlert: { error: (m) => alerts.push(m) },
  }).ctx.photosApp();

  await app.setPhotosHidden(['a'], true);

  assert.equal(page.tiles.a.removed, undefined);
  assert.deepEqual(alerts, ['Failed to hide']);
  assert.equal(app.hiddenBusy, false);
});

test('a hide the server refuses says why', async () => {
  const page = hiddenPage(['a']);
  const alerts = [];
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: () => Promise.resolve({
      ok: false,
      status: 400,
      json: () => Promise.resolve({ uuids: ['This photo is in a group you left.'] }),
    }),
    AppAlert: { error: (m) => alerts.push(m) },
  }).ctx.photosApp();

  await app.setPhotosHidden(['a'], true);

  assert.equal(page.tiles.a.removed, undefined);
  assert.deepEqual(alerts, ['This photo is in a group you left.']);
});

test('the hidden folders come from the page and leave the list once shown again', async () => {
  const folders = [
    { uuid: 'f1', type: 'folder', name: 'Trips', path: 'Trips', group: null },
    { uuid: 'f2', type: 'folder', name: 'Family', path: 'Family', group: { id: 3, name: 'Family' } },
  ];
  const requests = [];
  const { app } = loadHidden(hiddenPage([], { folders }), { 'DELETE /api/v1/photos/hidden/f1': null }, requests);

  assert.deepEqual(Array.from(app.hiddenFolders, (f) => app.hiddenFolderLabel(f)), ['Trips', 'Family (Family)']);

  await app.unhideFolder(folders[0]);

  assert.deepEqual(requests[0].slice(0, 3), ['DELETE', '/api/v1/photos/hidden/f1', undefined]);
  assert.deepEqual(Array.from(app.hiddenFolders, (f) => f.uuid), ['f2']);
});

test('hiding a folder picked in the dialog reloads the list and the page', async () => {
  const requests = [];
  const { app, refreshed } = loadHidden(hiddenPage([]), {
    'PUT /api/v1/photos/hidden/f1': null,
    'GET /api/v1/photos/hidden?type=folder&limit=1000': [
      { uuid: 'f1', type: 'folder', name: 'Trips', path: 'Trips', group: null },
    ],
  }, requests, [], { AppDialog: { folderPicker: () => Promise.resolve({ uuid: 'f1', name: 'Trips' }) } });

  await app.hideFolder();
  await app._refreshing;

  assert.deepEqual(requests.map((r) => r.slice(0, 3)), [
    ['PUT', '/api/v1/photos/hidden/f1', undefined],
    ['GET', '/api/v1/photos/hidden?type=folder&limit=1000', undefined],
  ]);
  assert.deepEqual(Array.from(app.hiddenFolders, (f) => f.uuid), ['f1']);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
});

test('My Files itself cannot be hidden', async () => {
  const requests = [];
  const alerts = [];
  const { app } = loadHidden(hiddenPage([]), {}, requests, alerts, {
    AppDialog: { folderPicker: () => Promise.resolve({ uuid: null, name: 'My Files' }) },
  });

  await app.hideFolder();

  assert.equal(requests.length, 0);
  assert.deepEqual(alerts, ['Choose a folder inside My Files, not My Files itself']);
});

// #timeline-grid as the template renders it, with just enough DOM for
// _removeTiles: rows are 'month:<Y-m>', 'day:<Y-m-d>:<uuid>,<uuid>',
// 'undated' and 'tile:<uuid>' (an undated photo), in grid order. Appending a
// page is pushing more rows; `more` says whether a sentinel follows the grid.
// With `newer`, the grid opens with #timeline-newer, which `prepend` fills as
// the sentinel above the grid does.
function timeline(rows, { newer = false } = {}) {
  const grid = { children: [] };
  const run = { id: 'timeline-newer', children: [] };
  if (newer) grid.children.push(run);
  const tiles = {};
  const state = { more: false };
  const node = (attr, value, parent) => ({
    dataset: { [attr]: value },
    parent,
    children: [],
    matches: (selector) => selector.split(',').some((part) => part.trim() === `[data-${attr}]`),
    // A tile is what carries its place in the listing.
    hasAttribute: (name) => name === 'data-cursor' && attr === 'uuid',
    querySelectorAll() { return this.children.filter((child) => child.dataset.uuid); },
    remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); this.removed = true; },
  });
  const build = (row, parent) => {
    const [kind, value, uuids] = row.split(':');
    if (kind === 'month' || kind === 'undated') return [node(kind, value || '', parent)];
    const day = kind === 'day' ? node('day', value, parent) : null;
    if (day) {
      day.title = { style: {} };
      day.querySelector = (selector) => (selector === 'h3' ? day.title : day.children[0] || null);
    }
    const out = day ? [day] : [];
    for (const uuid of (day ? uuids : value).split(',')) {
      const t = node('uuid', uuid, day || parent);
      t.closest = () => day;
      (day ? day.children : out).push(t);
      tiles[uuid] = t;
    }
    return out;
  };
  const push = (row) => grid.children.push(...build(row, grid));
  rows.forEach(push);
  const flat = () => grid.children.flatMap((child) => (child === run ? run.children : [child]));
  return {
    state,
    append: (more, ...next) => { next.forEach(push); state.more = more; },
    prepend: (...next) => { run.children.unshift(...next.flatMap((row) => build(row, run))); },
    headers: () => flat()
      .filter((child) => child.matches('[data-month], [data-undated]'))
      .map((child) => child.dataset.month || 'undated'),
    titled: () => flat()
      .filter((child) => child.dataset.day)
      .map((child) => `${child.dataset.day}${child.title.style.visibility === 'hidden' ? ' (untitled)' : ''}`),
    document: {
      getElementById: (id) => ({
        'timeline-grid': grid,
        'timeline-more': { firstElementChild: state.more ? {} : null },
      })[id] || null,
      querySelector: (selector) => {
        const match = /data-uuid="([^"]+)"/.exec(selector);
        const t = match && tiles[match[1]];
        return t && !t.removed ? t : null;
      },
    },
  };
}

test('removing every photo of a month takes its header off with it', () => {
  const page = timeline(['month:2026-09', 'day:2026-09-30:a,b', 'month:2026-08', 'day:2026-08-12:c']);
  const app = load({ document: page.document }).ctx.photosApp();

  app._removeTiles(['a']);
  assert.deepEqual(page.headers(), ['2026-09', '2026-08']);

  app._removeTiles(['b']);
  assert.deepEqual(page.headers(), ['2026-08']);
});

test('a month going on past a page boundary keeps its header while a day is left', () => {
  // The second page continues September: no header of its own.
  const page = timeline(['month:2026-09', 'day:2026-09-30:a']);
  page.append(false, 'day:2026-09-02:b', 'month:2026-08', 'day:2026-08-12:c');
  const app = load({ document: page.document }).ctx.photosApp();

  app._removeTiles(['a']);
  assert.deepEqual(page.headers(), ['2026-09', '2026-08']);

  app._removeTiles(['b']);
  assert.deepEqual(page.headers(), ['2026-08']);
});

test('the last month stays headed until the next page says whether it goes on', () => {
  const page = timeline(['month:2026-09', 'day:2026-09-30:a', 'month:2026-08', 'day:2026-08-31:b']);
  page.state.more = true;
  const app = load({ document: page.document }).ctx.photosApp();

  app._removeTiles(['b']);
  assert.deepEqual(page.headers(), ['2026-09', '2026-08']);

  page.append(false, 'month:2026-07', 'day:2026-07-04:c');
  app.onMerged({ target: { id: 'timeline-grid' } });
  assert.deepEqual(page.headers(), ['2026-09', '2026-07']);
});

test('the next page can still fill the last month left empty', () => {
  const page = timeline(['month:2026-09', 'day:2026-09-30:a']);
  page.state.more = true;
  const app = load({ document: page.document }).ctx.photosApp();
  app._removeTiles(['a']);

  page.append(false, 'day:2026-09-02:b');
  app.onMerged({ target: { id: 'timeline-grid' } });

  assert.deepEqual(page.headers(), ['2026-09']);
});

test('removing the last undated photo takes the Undated header off', () => {
  const page = timeline(['month:2026-09', 'day:2026-09-30:a', 'undated', 'tile:x', 'tile:y']);
  const app = load({ document: page.document }).ctx.photosApp();

  app._removeTiles(['x']);
  assert.deepEqual(page.headers(), ['2026-09', 'undated']);

  app._removeTiles(['y']);
  assert.deepEqual(page.headers(), ['2026-09']);
});

test('hiding every photo of a month takes its header off with it', async () => {
  const page = timeline(['month:2026-09', 'day:2026-09-30:a,b', 'month:2026-08', 'day:2026-08-12:c']);
  const { app } = loadHidden(page, { [HIDDEN_BATCH]: hiddenEntries('a', 'b') }, []);

  await app.setPhotosHidden(['a', 'b'], true);

  assert.deepEqual(page.headers(), ['2026-08']);
});

test('a page put on top keeps one header for the month it shares with the page below', () => {
  const page = timeline(['month:2024-07', 'day:2024-07-14:a'], { newer: true });
  const app = load({ document: page.document }).ctx.photosApp();

  page.prepend('month:2024-08', 'day:2024-08-01:n', 'month:2024-07', 'day:2024-07-20:m');
  app.onMerged({ target: { id: 'timeline-newer' } });

  assert.deepEqual(page.headers(), ['2024-08', '2024-07']);
  assert.deepEqual(page.titled(), ['2024-08-01', '2024-07-20', '2024-07-14']);
});

test('a day cut across the seam is titled once, at its top', () => {
  const page = timeline(['month:2024-07', 'day:2024-07-14:a'], { newer: true });
  const app = load({ document: page.document }).ctx.photosApp();

  page.prepend('month:2024-07', 'day:2024-07-14:b');
  app.onMerged({ target: { id: 'timeline-newer' } });

  assert.deepEqual(page.headers(), ['2024-07']);
  assert.deepEqual(page.titled(), ['2024-07-14', '2024-07-14 (untitled)']);
});

test('a day cut across the seam gets its title back once its first part is gone', () => {
  const page = timeline(['month:2024-07', 'day:2024-07-14:a'], { newer: true });
  const app = load({ document: page.document }).ctx.photosApp();
  page.prepend('month:2024-07', 'day:2024-07-14:b');
  app.onMerged({ target: { id: 'timeline-newer' } });

  app._removeTiles(['b']);

  assert.deepEqual(page.headers(), ['2024-07']);
  assert.deepEqual(page.titled(), ['2024-07-14']);
});

test('removing every photo of a month put on top takes its header off', () => {
  const page = timeline(['month:2024-07', 'day:2024-07-14:a'], { newer: true });
  page.prepend('month:2024-08', 'day:2024-08-01:n');
  const app = load({ document: page.document }).ctx.photosApp();

  app._removeTiles(['n']);

  assert.deepEqual(page.headers(), ['2024-07']);
});

// ── Shared albums ───────────────────────────────────

test('a photo only the album serves gets its menu without asking Files', () => {
  const { fileActions, calls } = fetchActionsReturning({});
  const app = load({ fileActions }).ctx.photosApp();

  app.openCtxMenu({ clientX: 10, clientY: 10 }, tile({
    albumScoped: '1', removable: '0', filesUrl: '', downloadUrl: '/api/v1/photos/albums/al1/items/u1/download',
  }));

  assert.deepEqual(calls, []);
  assert.deepEqual(Array.from(app.ctxMenu.actions), []);
  assert.equal(app.ctxMenu.photo.albumScoped, true);
  assert.equal(app.ctxMenu.photo.removable, false);
  assert.equal(app.ctxMenu.photo.downloadUrl, '/api/v1/photos/albums/al1/items/u1/download');
});

test('the selection knows what an album-scoped photo rules out', () => {
  const page = grid(['a', 'b'], { uuid: 'al1' });
  page.tiles.a.dataset.albumScoped = '1';
  page.tiles.a.dataset.removable = '0';
  page.tiles.b.dataset.removable = '1';
  const app = load({ document: page.document }).ctx.photosApp();
  app.albumUuid = 'al1';
  app.albumActions = ['remove_items', 'download'];

  app.toggleTileSelection(page.tiles.b, { shiftKey: false });
  assert.equal(app.selectionAlbumScoped(), false);
  assert.equal(app.selectionRemovable(), true);
  assert.equal(app.selectionDownloadable(), true);

  app.toggleTileSelection(page.tiles.a, { shiftKey: false });
  assert.equal(app.selectionAlbumScoped(), true);
  assert.equal(app.selectionRemovable(), false);
});

test('the files registry is not asked about album-scoped photos', async () => {
  const page = grid(['a', 'b']);
  page.tiles.a.dataset.albumScoped = '1';
  const { fileActions, calls } = fetchActionsReturning({ b: [BULK('download')] });
  const app = load({ document: page.document, fileActions }).ctx.photosApp();
  app.selection = ['a', 'b'];

  await app._loadSelectionActions();

  assert.deepEqual(calls, [['b']]);
  assert.deepEqual(Array.from(app.selectionActions), []);
});

test('removing refuses a selection holding a photo the viewer may not remove', async () => {
  const requests = [];
  const page = grid(['a'], { uuid: 'al1' });
  page.tiles.a.dataset.removable = '0';
  const app = load({ document: page.document, fetch: jsonFetch({}, requests) }).ctx.photosApp();
  app.albumUuid = 'al1';
  app.albumActions = ['remove_items'];

  await app.removeFromAlbum(['a']);

  assert.equal(requests.length, 0);
});

test('on an album the selection downloads through the album', async () => {
  const saved = [];
  const requests = [];
  const page = grid(['a', 'b'], { uuid: 'al1' });
  const anchor = { click() { saved.push(this.download); }, remove() {} };
  const app = load({
    document: { ...page.document, createElement: () => anchor, body: { appendChild() {} } },
    getCSRFToken: () => 't',
    URL: { createObjectURL: () => 'blob:x', revokeObjectURL() {} },
    fetch: (url, opts) => {
      requests.push([opts.method, url, JSON.parse(opts.body)]);
      return Promise.resolve({ ok: true, blob: () => Promise.resolve('zip') });
    },
    AppAlert: { error() {} },
  }).ctx.photosApp();
  app.albumUuid = 'al1';
  app.albumActions = ['download'];
  app.selectAll();

  await app.downloadSelection();

  assert.deepEqual(requests, [['POST', '/api/v1/photos/albums/al1/download', { uuids: ['a', 'b'] }]]);
  assert.deepEqual(saved, ['photos.zip']);
  assert.equal(app.selectionBusy, false);
});

test('a failed album download says so', async () => {
  const alerts = [];
  const page = grid(['a'], { uuid: 'al1' });
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: () => Promise.resolve({ ok: false, status: 403 }),
    AppAlert: { error: (m) => alerts.push(m) },
  }).ctx.photosApp();
  app.albumUuid = 'al1';
  app.albumActions = ['download'];
  app.selectAll();

  await app.downloadSelection();

  assert.deepEqual(alerts, ['Failed to download the photos']);
});

test('an album download the server refuses says why', async () => {
  const alerts = [];
  const page = grid(['a'], { uuid: 'al1' });
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: () => Promise.resolve({
      ok: false,
      status: 400,
      json: () => Promise.resolve({ detail: 'This archive would be larger than 4 GB.' }),
    }),
    AppAlert: { error: (m) => alerts.push(m) },
  }).ctx.photosApp();
  app.albumUuid = 'al1';
  app.albumActions = ['download'];
  app.selectAll();

  await app.downloadSelection();

  assert.deepEqual(alerts, ['This archive would be larger than 4 GB.']);
  assert.equal(app.selectionBusy, false);
});

test('the share action opens the album share modal', () => {
  const page = grid([], { uuid: 'al1', title: 'Trip' });
  const { ctx, dispatched } = load({ document: page.document });
  const app = ctx.photosApp();

  app.openAlbumShare();
  assert.equal(dispatched.length, 0);

  app.albumUuid = 'al1';
  app.albumActions = ['share'];
  app.runAlbumAction({ id: 'share' });

  assert.equal(dispatched[0].type, 'open-album-share');
  assert.deepEqual({ ...dispatched[0].detail }, { uuid: 'al1', title: 'Trip' });
});

test('leaving asks first, then leaves for the timeline', async () => {
  const requests = [];
  const location = { href: '/photos/albums/al1' };
  const page = grid([], { uuid: 'al1', title: 'Trip' });
  let answer = false;
  const app = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch({ 'POST /api/v1/photos/albums/al1/leave': null }, requests),
    AppDialog: { confirm: () => Promise.resolve(answer) },
    AppAlert: { error() {} },
    location,
  }).ctx.photosApp();

  await app.runAlbumAction({ id: 'leave' });
  assert.equal(requests.length, 0);

  answer = true;
  await app.runAlbumAction({ id: 'leave' });
  assert.deepEqual(requests.map((r) => [r[0], r[1]]), [['POST', '/api/v1/photos/albums/al1/leave']]);
  assert.equal(location.href, '/photos');
});

test('downloading the album follows its archive link', async () => {
  const clicked = [];
  const page = grid([], { uuid: 'al1', title: 'Trip' });
  const anchor = { click() { clicked.push(this.href); }, remove() {} };
  const app = load({
    document: { ...page.document, createElement: () => anchor, body: { appendChild() {} } },
  }).ctx.photosApp();

  await app.runAlbumAction({ id: 'download' });

  assert.deepEqual(clicked, ['/api/v1/photos/albums/al1/download']);
});

test('a hover preview of an album-scoped video reads through the album', () => {
  const timers = [];
  const appended = [];
  const video = { play: () => Promise.resolve(), pause() {}, removeAttribute() {}, load() {}, remove() {}, dataset: {}, setAttribute() {} };
  const app = load({
    setTimeout: (fn) => { timers.push(fn); return 1; },
    clearTimeout() {},
    matchMedia: () => ({ matches: false }),
    document: { getElementById: () => null, querySelector: () => null, createElement: () => video },
  }).ctx.photosApp();
  app.photoPrefs = { video_hover_preview: true };
  const t = tile({ contentUrl: '/api/v1/photos/albums/al1/items/u1/content' });
  t.querySelector = () => ({ appendChild: (el) => appended.push(el) });

  app.startHoverPreview(t);
  timers[0]();

  assert.equal(video.src, '/api/v1/photos/albums/al1/items/u1/content');
});

test('similar photos are offered on what the page says the instance embeds', () => {
  const flag = { textContent: '["photo", "video"]' };
  const { ctx } = load({
    document: { getElementById: (id) => (id === 'photos-embedded-media' ? flag : null), querySelector: () => null },
  });
  const app = ctx.photosApp();
  assert.equal(app.embeds('photo'), true);
  assert.equal(app.embeds('video'), true);
  flag.textContent = '["photo"]';
  assert.equal(app.embeds('video'), false);
  flag.textContent = '[]';
  assert.equal(app.embeds('photo'), false);
  flag.textContent = '';
  assert.equal(app.embeds('photo'), false);
});

test('a video offers similar photos where the instance embeds videos', async () => {
  const { fileActions } = fetchActionsReturning({ u1: [{ id: 'view' }] });
  for (const [embedded, offered] of [[['photo', 'video'], true], [['photo'], false]]) {
    const document = pageJson({ 'photos-embedded-media': embedded });
    const app = load({ fileActions, document }).ctx.photosApp();

    app.openCtxMenu({ clientX: 1, clientY: 1 }, tile({ mediaType: 'video' }));
    await flush();

    assert.equal(app.ctxShows('similar'), offered, embedded.join());
  }
});

test('the hover preview of a video a search found starts at the moment that matched', () => {
  const timers = [];
  const video = { play: () => Promise.resolve(), pause() {}, removeAttribute() {}, load() {}, remove() {}, dataset: {}, setAttribute() {} };
  const app = load({
    setTimeout: (fn) => { timers.push(fn); return 1; },
    clearTimeout() {},
    matchMedia: () => ({ matches: false }),
    document: { getElementById: () => null, querySelector: () => null, createElement: () => video },
  }).ctx.photosApp();
  app.photoPrefs = { video_hover_preview: true };
  const t = tile({ mediaType: 'video', at: '42.000' });
  t.querySelector = () => ({ appendChild() {} });

  app.startHoverPreview(t);
  timers[0]();

  assert.equal(video.currentTime, 42);
});

test('similar photos opens the ranking in the library on screen, in history', async () => {
  const { ctx } = load({ URLSearchParams, location: { search: '?scope=all&date=2024', href: '' } });
  const app = ctx.photosApp();
  const calls = [];
  app.$ajax = async (url, options) => { calls.push([url, { ...options }]); };

  await app.showSimilar('3f2a');

  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], '/photos?similar=3f2a&scope=all');
  assert.equal(calls[0][1].history, 'push');
  assert.deepEqual(Array.from(calls[0][1].targets), ['photos-nav', 'photos-content']);
});

test('a similar photos navigation that never answered drops the loading veil', async () => {
  const { ctx } = load({ URLSearchParams, location: { search: '', href: '' } });
  const app = ctx.photosApp();
  app.contentLoading = true;
  app.$ajax = async () => { throw new Error('offline'); };

  await app.showSimilar('3f2a');

  assert.equal(app.contentLoading, false);
});


test('the Hide preference fetches the grid and the sidebar again once saved', async () => {
  const swaps = [];
  const app = load({
    location: { href: '/photos' },
    document: withPrefsData('{"hide_sensitive": false}'),
    fetch: () => Promise.resolve({ ok: true }),
    getCSRFToken: () => 't',
  }).ctx.photosApp();
  app.$ajax = (url, options) => { swaps.push(Array.from(options.targets)); return Promise.resolve(); };

  await app.savePhotoPref('hide_sensitive', true);
  await app._refreshing;

  assert.equal(app.photoPrefs.hide_sensitive, true);
  assert.deepEqual(swaps, [['photos-nav', 'photos-content']]);
});

// A photos app whose tiles leave through _removeTiles, recording what left
// and what was fetched again.
function sensitiveApp({ hide = false, blurOff = false, document } = {}) {
  const removed = [];
  const refreshed = [];
  const { ctx } = load({
    fileActions: { async setSensitive(uuids) { return uuids; } },
    ...(document ? { document } : {}),
  });
  ctx.Alpine = { store: (name) => (name === 'sensitiveBlur' ? { isOff: () => blurOff } : undefined) };
  const app = ctx.photosApp();
  app.photoPrefs.hide_sensitive = hide;
  app._removeTiles = (uuids) => removed.push(...uuids);
  app._refresh = (targets) => { refreshed.push(Array.from(targets)); return Promise.resolve(); };
  return { app, removed, refreshed };
}

test('under the Hide preference a photo marked sensitive leaves the grid', async () => {
  const { app, removed, refreshed } = sensitiveApp({ hide: true });

  await app.markSensitive(['u1'], true);
  await app.markSensitive(['u2'], false);

  assert.deepEqual(removed, ['u1']);
  assert.deepEqual(refreshed, [['photos-nav', 'photos-content']]);
});

test('under the Hide preference a mark refreshes the header of a grid it leaves tiles in, the whole Map page', async () => {
  for (const [onMap, expected] of [[false, 'photos-header'], [true, 'photos-content']]) {
    const document = {
      getElementById: (id) => {
        if (id === 'timeline-grid') return { children: [gridTile({ uuid: 'u2' })] };
        return onMap && id === 'library-map-page' ? {} : null;
      },
      querySelector: () => null,
    };
    const { app, refreshed } = sensitiveApp({ hide: true, document });

    await app.markSensitive(['u1'], true);

    assert.deepEqual(refreshed, [['photos-nav', expected]], `onMap=${onMap}`);
  }
});

test('a photo marked sensitive stays, blurred, while the switch is off or blurs nothing', async () => {
  for (const options of [{ hide: false }, { hide: true, blurOff: true }]) {
    const { app, removed } = sensitiveApp(options);

    await app.markSensitive(['u1'], true);

    assert.deepEqual(removed, [], JSON.stringify(options));
  }
});

test('a saved blur preference lists again under the Hide preference alone', () => {
  for (const [options, expected] of [
    [{ hide: true }, 1],
    [{}, 0],
  ]) {
    const { app, refreshed } = sensitiveApp(options);

    app.onSensitiveBlurSettled({ detail: { key: 'sensitive_blur', value: 'high' } });
    app.onSensitiveBlurSettled({ detail: { key: 'reveal_sensitive_on_hover', value: true } });

    assert.equal(refreshed.length, expected, JSON.stringify(options));
  }
});

// ── Photos the grid let go ───────────────────────────────
// timeline_window.js takes the rows far from the screen out of the grid and
// leaves a stub for them. A selection is made of photos, not of tiles: it
// keeps the ones whose tiles left, in their place and with what their tiles
// said of them.

// A grid whose rows can leave it. `letGo(ctx, uuids)` hands their tiles to
// the grid's own script, which puts a stub in their place; `comeBack(uuids)`
// puts tiles for them before that stub, fresh from the server, as its read
// does. `data` maps a uuid to what its tile says besides.
function windowedGrid(uuids, { album = null, data = {} } = {}) {
  const children = [];
  const node = (extra) => ({
    dataset: {},
    style: {},
    attributes: {},
    setAttribute(name, value) { this.attributes[name] = value; },
    matches: () => false,
    before(...nodes) { children.splice(children.indexOf(this), 0, ...nodes); },
    remove() { children.splice(children.indexOf(this), 1); this.removed = true; },
    ...extra,
  });
  const newTile = (uuid) => node({
    dataset: { uuid, cursor: `c-${uuid}`, selected: '0', viewable: '1', displayName: `${uuid}.jpg`, fileType: 'jpeg', ...(data[uuid] || {}) },
    hasAttribute: (name) => TILE_ATTRIBUTES.includes(name),
    offsetParent: {},
    closest: () => null,
  });
  const tiles = {};
  for (const uuid of uuids) {
    tiles[uuid] = newTile(uuid);
    children.push(tiles[uuid]);
  }
  const isStub = (child) => 'timelineStub' in child.dataset;
  const shown = () => children.filter((child) => child.dataset.uuid);
  const timelineGrid = { children, querySelectorAll: () => children.filter(isStub) };
  const stubs = [];
  return {
    tiles,
    grid: timelineGrid,
    stubs,
    letGo(ctx, gone) {
      const stub = ctx.timelineLetGoRows(gone.map((uuid) => tiles[uuid]), 100, '');
      stubs.push(stub);
      return stub;
    },
    comeBack(back, stub = stubs[stubs.length - 1]) {
      for (const uuid of back) {
        tiles[uuid] = newTile(uuid);
        stub.before(tiles[uuid]);
      }
      stub.remove();
    },
    document: {
      createElement: () => node({ hasAttribute(name) { return name === 'data-timeline-stub' && isStub(this); } }),
      getElementById: (id) => {
        if (id === 'timeline-grid') return timelineGrid;
        return id === 'album-data' && album ? { textContent: JSON.stringify(album) } : null;
      },
      querySelector: (selector) => {
        const match = /data-uuid="([^"]+)"/.exec(selector);
        const found = match && tiles[match[1]];
        return found && !found.removed ? found : null;
      },
      querySelectorAll: (selector) => (selector.includes('data-selected="0"')
        ? shown().filter((child) => child.dataset.selected === '0')
        : shown()),
    },
  };
}

test('a selected photo stays selected, in its place, once its tile has left the grid', () => {
  const page = windowedGrid(['a', 'b', 'c', 'd']);
  const { ctx } = load({ document: page.document });
  const app = ctx.photosApp();
  app.toggleTileSelection(page.tiles.b, { shiftKey: false });

  page.letGo(ctx, ['b', 'c']);

  assert.deepEqual(Array.from(app.selection), ['b']);
  assert.deepEqual(Array.from(app._tileUuids()), ['a', 'b', 'c', 'd']);
});

test('shift selects through the photos the grid let go', () => {
  const page = windowedGrid(['a', 'b', 'c', 'd', 'e']);
  const { ctx } = load({ document: page.document });
  const app = ctx.photosApp();
  app.toggleTileSelection(page.tiles.a, { shiftKey: false });
  page.letGo(ctx, ['b', 'c']);

  app.toggleTileSelection(page.tiles.d, { shiftKey: true });

  assert.deepEqual(Array.from(app.selection), ['a', 'b', 'c', 'd']);
  assert.equal(page.tiles.d.dataset.selected, '1');
});

test('a range reaches back to a photo whose own tile has left', () => {
  const page = windowedGrid(['a', 'b', 'c', 'd', 'e']);
  const { ctx } = load({ document: page.document });
  const app = ctx.photosApp();
  app.toggleTileSelection(page.tiles.b, { shiftKey: false });
  page.letGo(ctx, ['a', 'b', 'c']);

  app.toggleTileSelection(page.tiles.e, { shiftKey: true });

  assert.deepEqual(Array.from(app.selection), ['b', 'c', 'd', 'e']);
});

test('select all takes the photos the grid let go, in page order', () => {
  const page = windowedGrid(['a', 'b', 'c', 'd']);
  const { ctx } = load({ document: page.document });
  const app = ctx.photosApp();
  page.letGo(ctx, ['a', 'b']);

  app.selectAll();

  assert.deepEqual(Array.from(app.selection), ['a', 'b', 'c', 'd']);
});

test('rows coming back show the selection they held, and nothing else', () => {
  const page = windowedGrid(['a', 'b', 'c', 'd']);
  const { ctx } = load({ document: page.document });
  const app = ctx.photosApp();
  app.toggleTileSelection(page.tiles.b, { shiftKey: false });
  const stub = page.letGo(ctx, ['b', 'c']);
  const box = { checked: false };

  page.comeBack(['b', 'c']);
  page.tiles.b.querySelector = (selector) => (selector === '[data-select]' ? box : null);
  app.onMerged({ target: { id: stub.id } });

  assert.equal(page.tiles.b.dataset.selected, '1');
  assert.equal(box.checked, true);
  assert.equal(page.tiles.c.dataset.selected, '0');
  assert.deepEqual(Array.from(app.selection), ['b']);
});

test('what a tile said of its photo still gates the selection once the tile is gone', async () => {
  const page = windowedGrid(['a', 'b', 'c'], {
    album: { uuid: 'al1' },
    data: {
      a: { removable: '1' },
      b: { removable: '1', canEditDetails: '1', takenAt: '2024-07-14T10:00:00+00:00' },
      c: { removable: '0', albumScoped: '1' },
    },
  });
  const { ctx } = load({
    document: page.document,
    getCSRFToken: () => 't',
    fetch: jsonFetch({ [ALBUM_ACTIONS]: { al1: [{ id: 'remove_items' }] } }),
    fileActions: { fetchActions: async () => ({}) },
  });
  const app = ctx.photosApp();
  await app.syncAlbum();
  page.letGo(ctx, ['b', 'c']);

  app.selection = ['a', 'b'];
  assert.equal(app.selectionRemovable(), true);
  assert.equal(app.selectionAlbumScoped(), false);
  assert.equal(app.canEditCaptureDetails(['b']), true);
  assert.equal(app.canEditCaptureDetails(['a', 'b']), false);

  app.selection = ['a', 'b', 'c'];
  assert.equal(app.selectionRemovable(), false);
  assert.equal(app.selectionAlbumScoped(), true);
});

test('the date dialog starts from a selected photo whose tile has left', () => {
  const page = windowedGrid(['a', 'b'], {
    data: { a: { canEditDetails: '1', takenAt: '2024-07-14T10:00:00+00:00' }, b: { canEditDetails: '1' } },
  });
  const { ctx } = load({ document: page.document });
  const app = ctx.photosApp();
  page.letGo(ctx, ['a']);

  app.openCaptureDialog(['a', 'b']);

  assert.equal(app.captureDialog.sample, '2024-07-14T10:00:00+00:00');
  assert.deepEqual(Array.from(app.captureDialog.uuids), ['a', 'b']);
});

test('photos taken off the listing leave the rows the grid let go', () => {
  const page = windowedGrid(['a', 'b', 'c']);
  const { ctx } = load({ document: page.document });
  const app = ctx.photosApp();
  page.letGo(ctx, ['a', 'b']);
  app.selection = ['a', 'c'];

  app._removeTiles(['a', 'c']);

  assert.deepEqual(Array.from(app._tileUuids()), ['b']);
  assert.deepEqual(Array.from(app.selection), []);
  // No tile is left, but a photo is: the listing is not empty.
  assert.equal(app._emptied(), false);

  app._removeTiles(['b']);
  assert.equal(app._emptied(), true);
});

test('the play button reads the head of the album back before it starts', async () => {
  const page = windowedGrid(['a', 'b', 'c']);
  const scrolled = [];
  const getElementById = (id) => (id === 'photos-content'
    ? { scrollTo: (options) => scrolled.push(options.top) }
    : page.document.getElementById(id));
  const { ctx, dispatched } = load({ document: { ...page.document, getElementById } });
  const app = ctx.photosApp();
  const stub = page.letGo(ctx, ['a', 'b']);
  ctx.Alpine = { $data: (el) => ({ load: async () => { assert.equal(el, stub); page.comeBack(['a', 'b']); } }) };

  const playing = app.playSlideshow();
  // Not from the first tile left on the grid.
  assert.equal(dispatched.length, 0);
  await playing;

  assert.deepEqual(scrolled, [0]);
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].detail.uuid, 'a');
  assert.equal(dispatched[0].detail.slideshow, true);
});

// The page of an album whose first rows the grid let go, and what its play
// button dispatched. `read` stands for the read of the stub at its head.
function playingFromAStub(read) {
  const page = windowedGrid(['a', 'b', 'c']);
  const shown = { grid: page.grid };
  const getElementById = (id) => {
    if (id === 'photos-content') return { scrollTo() {} };
    return id === 'timeline-grid' ? shown.grid : page.document.getElementById(id);
  };
  const { ctx, dispatched } = load({ document: { ...page.document, getElementById } });
  const app = ctx.photosApp();
  page.letGo(ctx, ['a', 'b']);
  ctx.Alpine = { $data: () => ({ load: async () => read(page, shown) }) };
  return { app, dispatched };
}

test('the play button starts nothing when the head of the album did not come back', async () => {
  // The read failed: the first tile left on the grid is not the album's first.
  const { app, dispatched } = playingFromAStub(() => {});

  await app.playSlideshow();

  assert.equal(dispatched.length, 0);
});

test('the play button starts nothing on a listing the page moved to meanwhile', async () => {
  const { app, dispatched } = playingFromAStub((page, shown) => {
    page.comeBack(['a', 'b']);
    shown.grid = { children: [] };
  });

  await app.playSlideshow();

  assert.equal(dispatched.length, 0);
});
