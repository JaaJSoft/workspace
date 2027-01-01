// Photos: the module shell (sidebar, viewer hand-off, selection, albums).
// The sentinel paging the timeline is timeline_sentinel.js; timeline_window.js
// keeps its grid to the rows around the screen, and names its rows
// (timelineRows) and the photos it let go.

// The swap targets of this page. A response that lacks one (a login page once
// the session expired) must leave the live element alone: alpine-ajax's
// default is to remove it, which would empty the timeline.
const PHOTOS_SWAP_TARGETS = [
  'photos-nav', 'photos-content', 'photos-header', 'timeline-grid', 'timeline-more',
  'timeline-newer', 'timeline-less', 'map-photos',
];

// The file actions a photo's context menu offers, out of everything the files
// registry may return for it. The registry still decides which of these the
// user may run on a given file; this only drops the ones that mean nothing on
// a timeline (cut, paste, pin, extract...).
const PHOTO_ACTIONS = [
  'view', 'download', 'copy_link', 'toggle_favorite', 'share', 'properties',
  'rename', 'optimize', 'toggle_sensitive', 'delete',
];

// The widest and the tallest a tile gets in the "original" shape, as
// photos_filters.tile_aspect clamps it.
const PHOTOS_TILE_ASPECT_RANGE = [0.5, 2.5];

// Tiles of photos just rotated or cropped, by uuid, until the new thumbnail
// is drawn (a task does it): what the save answered, and whether the
// thumbnail is there yet. Either can come first.
const photosTileEdits = new Map();

// The file actions the selection offers, when the registry offers them as
// bulk actions on every selected photo.
const PHOTO_BULK_ACTIONS = ['toggle_favorite', 'toggle_sensitive', 'download', 'delete'];

// The state each toggle of the selection reads.
const PHOTO_TOGGLE_STATES = { toggle_favorite: 'is_favorite', toggle_sensitive: 'is_sensitive' };

// The parts of the page to fetch again once a preference is saved.
const PHOTO_PREF_REFRESH = {
  show_hidden: ['photos-nav'],
  default_scope: ['photos-nav', 'photos-content'],
  default_media_type: ['photos-nav', 'photos-content'],
  hide_sensitive: ['photos-nav', 'photos-content'],
};

// The sensitivity level of a photo marked by hand (files.sensitivity.MAX_LEVEL):
// blurred under every blur preference but off.
const SENSITIVE_MARKED_LEVEL = 4;

// How many photos one request for their available actions asks about.
const PHOTOS_ACTIONS_BATCH = 200;

// The album actions its header menu offers: the ones on the album as a whole.
// The rest (add, remove, cover, reorder) gate controls elsewhere on the page.
const ALBUM_MENU_ACTIONS = [
  'rename', 'edit_description', 'change_sort', 'share', 'download', 'leave', 'delete',
];

// The context menu's panel (w-56): a menu opened from a button ends at the
// button's right edge.
const PHOTOS_MENU_WIDTH = 224;

// The rule a menu row carries when it opens a group.
const PHOTOS_MENU_RULE = 'mt-0.5 pt-0.5 border-t border-base-300';

// The rows a menu shows, as groups of row ids: `groups` lists every row
// with its condition (an id, or false), and the groups left empty drop out.
function photosMenuRows(groups) {
  return groups.map((group) => group.filter(Boolean)).filter((group) => group.length);
}

// The rule class of row `id` in `rows`: the first row of every group but
// the first, so a rule only ever sits between two non-empty groups.
function photosMenuRule(rows, id) {
  return rows.findIndex((group) => group[0] === id) > 0 ? PHOTOS_MENU_RULE : '';
}

// How long the pointer rests on a video tile before its preview plays, in ms.
const PHOTOS_HOVER_PREVIEW_DELAY = 400;

// How long a finger rests on a tile before it selects it, in ms.
const PHOTOS_LONG_PRESS = 450;
// A contextmenu event this soon after a touch is the long press itself.
const PHOTOS_TOUCH_GRACE = 1500;

const ALBUMS_API = '/api/v1/photos/albums';

// A refusal rejects with the status as the message and, as `reason`, what the
// server said about it: empty when it said nothing, missing when no answer
// came at all.
function photosJson(method, url, body) {
  const init = { method, headers: { 'X-CSRFToken': getCSRFToken() } };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  return fetch(url, init).then(async (response) => {
    if (!response.ok) {
      const error = new Error(String(response.status));
      error.status = response.status;
      error.reason = await window.apiErrorFrom(response, '');
      throw error;
    }
    return response.status === 204 ? null : response.json();
  });
}

// Why an operation of Files left photos behind, empty when the server said
// nothing: the refusal of the request (a FileOperationRefused), or what the
// first item it turned down says.
function photosOperationReason(report, refusal) {
  if (refusal) return window.apiErrorMessage(refusal.body, '');
  const first = report && report.errors && report.errors[0];
  return (first && first.message) || '';
}

// What a batch endpoint takes at once.
const PHOTOS_BATCH_SIZE = 1000;

// One batch action on any number of rows, a thousand at a time. Answers the
// rows the server answered, or nothing for an action that answers none. A
// refusal past the first thousand leaves the earlier ones applied: the error
// then carries what is left to do as `remaining`, for a caller whose action
// must not be sent twice for the same row, and in `answered` what the server
// answered for the rest.
async function photosBatch(url, action, uuids, data) {
  const answered = [];
  for (let start = 0; start < uuids.length; start += PHOTOS_BATCH_SIZE) {
    const body = { action, uuids: uuids.slice(start, start + PHOTOS_BATCH_SIZE) };
    if (data !== undefined) body.data = data;
    let rows;
    try {
      rows = await photosJson('POST', url, body);
    } catch (err) {
      if (start > 0) err.remaining = uuids.slice(start);
      err.answered = answered;
      throw err;
    }
    if (rows) answered.push(...rows);
  }
  return answered;
}

// The album the page shows, as the server rendered it, or null on the
// timeline. Read from the DOM each time: a navigation swaps it.
function photosCurrentAlbum() {
  const el = document.getElementById('album-data');
  if (!el) return null;
  try {
    return JSON.parse(el.textContent);
  } catch (_) {
    return null;
  }
}

// The uuids of `ordered` from `from` to `to`, both included, whichever
// comes first; empty when either is missing.
function photosRange(ordered, from, to) {
  const start = ordered.indexOf(from);
  const end = ordered.indexOf(to);
  if (start === -1 || end === -1) return [];
  return ordered.slice(Math.min(start, end), Math.max(start, end) + 1);
}

function photosCountLabel(count) {
  return interpolate(ngettext('%(count)s photo', '%(count)s photos', count), { count }, true);
}

// Saves a response body as a file named `filename`.
async function photosSaveBlob(response, filename) {
  const url = URL.createObjectURL(await response.blob());
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function photosBatches(items, size) {
  const batches = [];
  for (let i = 0; i < items.length; i += size) batches.push(items.slice(i, i + size));
  return batches;
}

// What the selection can have done to it, out of the registry's answer for
// each selected photo (`lists`, one per photo): the PHOTO_BULK_ACTIONS every
// photo offers as a bulk action. A toggle adds unless every photo already
// has its state (a favorite, a sensitive photo), as in Files.
function photosSelectionActions(lists) {
  if (!lists.length) return [];
  const offered = (list, id) => list.find((a) => a.id === id && a.bulk);
  return PHOTO_BULK_ACTIONS
    .filter((id) => lists.every((list) => offered(list, id)))
    .map((id) => {
      const action = offered(lists[0], id);
      const key = PHOTO_TOGGLE_STATES[id];
      if (!key) return action;
      const allHave = lists.every((list) => {
        const toggle = offered(list, id);
        return !!(toggle.state && toggle.state[key]);
      });
      return { ...action, add: !allHave };
    });
}

// The size slider's step and the tile width in px of each step, as the page
// was rendered with them.
function photosTilePrefs() {
  const el = document.getElementById('photo-tile-data');
  try {
    const data = el ? JSON.parse(el.textContent) : null;
    if (data && Array.isArray(data.widths)) return data;
  } catch (_) {
    // Unreadable: the root keeps the width the server rendered.
  }
  return { size: 1, widths: [] };
}

// The Preferences panel's settings (photos/services/preferences.py), as the
// page was rendered with them.
function photosPrefs() {
  const el = document.getElementById('photos-prefs-data');
  try {
    const data = el ? JSON.parse(el.textContent) : null;
    if (data && typeof data === 'object') return data;
  } catch (_) {
    // Unreadable: the page keeps what the server rendered.
  }
  return {};
}

window.photosApp = function photosApp() {
  const tags = window.tagsMixin();
  const tile = photosTilePrefs();

  return {
    // The properties panel is the Files one, tag dropdown included: the
    // tags mixin works on `selectedFile`, which the panel seeds.
    ...tags,
    ...window.propertiesPanelMixin(),
    ...window.photosFacesMixin(),
    ...window.photosImportMixin(),
    ...window.photosHiddenMixin(),
    ...window.photosCaptureDetailsMixin(),
    ...window.sidebarPreference.drawerMixin('photos'),

    tileSize: tile.size,
    _tileWidths: tile.widths,
    photoPrefs: photosPrefs(),
    _prefVersions: {},
    _prefWrites: {},
    _prefSaved: {},
    _hoverPreview: null,
    ctxMenu: { open: false, x: 0, y: 0, photo: null, actions: null },
    _ctxGeneration: 0,
    _tagsLoaded: false,

    // Selected tile uuids, in the order they were picked. Each tile mirrors
    // its own state in data-selected.
    selection: [],
    _selectionAnchor: null,
    // Set while the whole listing is read again for a write that leaves its
    // selection standing: { listing }, then the uuids selected when the new
    // content came in (see _restoreSelection).
    _keptSelection: null,
    _longPressTimer: null,
    _longPressed: false,
    _touchAt: 0,
    // The file actions the whole selection offers (photosSelectionActions),
    // null while the registry is asked. Each photo's answer is kept until a
    // write changes it.
    selectionActions: [],
    selectionBusy: false,
    selectionMenu: { open: false, x: 0, y: 0 },
    _selectionGeneration: 0,
    _actionsCache: {},

    // The album on screen and what its registry lets the viewer do there.
    albumUuid: null,
    albumActions: [],
    _albumGeneration: 0,
    _albumActionsRead: null,
    albumMenu: { open: false, x: 0, y: 0, actions: null },
    picker: { open: false, loading: false, busy: false, albums: [], files: [] },
    _pickerGeneration: 0,
    _drag: null,
    _refreshing: null,
    // A request that swaps #photos-content is in flight.
    contentLoading: false,

    init() {
      window.addEventListener('nav:restore', (e) => this._restoreSwappedView(e));
      window.addEventListener('open-properties', (e) => {
        this.openPropertiesPanel(e.detail.uuid, e.detail.nodeType);
      });
      window.addEventListener('viewer-file-shown', (e) => this.followViewer(e.detail));
      window.addEventListener('nav:restore', () => this.followPropertiesUrl());
      this.followPropertiesUrl();
      window.addEventListener('file-favorite-changed', (e) => {
        const { uuid, isFavorite } = e.detail;
        const tile = this._tile(uuid);
        if (tile) tile.dataset.favorite = isFavorite ? '1' : '0';
        this._forgetActions([uuid]);
        this._renewSelectionActions();
        if (this.propertiesUuid === uuid) this.reloadPropertiesPanel();
      });
      window.addEventListener('shares-changed', () => this.reloadPropertiesPanel());
      // A contributed section of the panel changed what it renders.
      window.addEventListener('properties-section-changed', () => this.reloadPropertiesPanel());
      // Members came or went: the header's faces and the sidebar's groups.
      window.addEventListener('album-shares-changed', () => {
        this._refresh(['photos-nav', 'photos-header']);
      });
      window.addEventListener('rename-item', (e) => this.renamePhoto(e.detail.uuid, e.detail.name));
      // Rotated or cropped in the viewer: the tile follows without a reload,
      // once its new thumbnail is drawn.
      window.addEventListener('image-edit-saving', (e) => photosTileEdits.set(e.detail.uuid, {}));
      window.addEventListener('image-edited', (e) => {
        const { uuid, imageEdit, version, thumbnailReady } = e.detail;
        this._noteTileEdit(uuid, { edit: imageEdit, version, ready: thumbnailReady });
      });
      window.addEventListener('sse:files.processing.settled', (e) => {
        const uuid = e.detail && e.detail.file;
        if (photosTileEdits.has(uuid)) this._noteTileEdit(uuid, { ready: true });
      });
      // Tag counts in the sidebar follow assignments made from the panel.
      window.addEventListener('tags-changed', () => {
        this._refresh(['photos-nav']);
      });
      // An undone face correction: whatever board is on screen is stale.
      window.addEventListener('photos-faces-changed', () => this._reloadView());
      window.addEventListener('keydown', (e) => {
        // A dialog, or the viewer covering the timeline, owns the keys.
        if (document.querySelector('dialog[open]') || document.getElementById('photos-main')?.hasAttribute('data-viewer-covered')) return;
        if (e.key === 'Escape' && this.selection.length) {
          this.clearSelection();
        } else if (e.key === 'a' && (e.ctrlKey || e.metaKey) && !this._typingIn(e.target)) {
          if (!this._tileUuids().length) return;
          e.preventDefault();
          this.selectAll();
        }
      });
      this.$watch('selection', () => this._loadSelectionActions());
      this.$watch('tileSize', () => this._applyTileSizes());
      this.initImport();
      this.syncAlbum();
      this.syncHiddenView();
      this._trackContentLoading();
      this._listenToTiles();
    },

    // Every gesture on a tile, heard once here rather than bound on each
    // tile (see photo_tile.html). On #photos-main, which outlives every swap
    // of the listing and sits inside the import drop zone: a drag reaches the
    // tile handlers first, as it did on the tile. The controls that open
    // something stop the click, or the menu's click.outside would close what
    // the click just opened.
    _listenToTiles() {
      const main = document.getElementById('photos-main');
      if (!main) return;
      const tileOf = (event) => (event.target instanceof Element
        ? event.target.closest('[data-photo-tile]')
        : null);
      const on = (type, handler, options) => main.addEventListener(type, (event) => {
        const tile = tileOf(event);
        if (tile) handler(event, tile);
      }, options);

      on('click', (event, tile) => {
        const control = event.target.closest('[data-tile-open], [data-select], [data-tile-favorite], [data-tile-menu]');
        if (!control || !tile.contains(control)) return;
        if (control.hasAttribute('data-tile-open')) {
          this.tileClicked(event, tile);
          return;
        }
        event.stopPropagation();
        if (control.hasAttribute('data-select')) this.toggleTileSelection(tile, event);
        else if (control.hasAttribute('data-tile-favorite')) this.toggleTileFavorite(control);
        else this.openCtxMenu(event, tile, control);
      });
      on('contextmenu', (event, tile) => {
        event.preventDefault();
        this.openCtxMenu(event, tile);
      });
      on('touchstart', (_event, tile) => this.startLongPress(tile), { passive: true });
      on('touchmove', () => this.cancelLongPress(), { passive: true });
      on('touchend', (event) => this.endLongPress(event));
      on('touchcancel', (event) => this.endLongPress(event));
      on('dragstart', (event, tile) => this.startTileDrag(event, tile));
      on('dragover', (event, tile) => this.overTileDrag(event, tile));
      on('dragleave', (_event, tile) => this.leaveTileDrag(tile));
      on('drop', (event, tile) => this.dropTileDrag(event, tile));
      on('dragend', () => this.endTileDrag());
      // mouseenter and mouseleave do not bubble: these are their pair, the
      // pointer crossing the edge of a video tile.
      const crossesVideoTile = (event, tile) => tile.dataset.mediaType === 'video'
        && !tile.contains(event.relatedTarget);
      on('mouseover', (event, tile) => {
        if (crossesVideoTile(event, tile)) this.startHoverPreview(tile);
      });
      on('mouseout', (event, tile) => {
        if (crossesVideoTile(event, tile)) this.stopHoverPreview(tile);
      });
    },

    // Raised by a request whose own targets name #photos-content. An answer,
    // error included, always ends in ajax:merged or ajax:missing on it. A
    // request that never got one (the network is down) rejects without any
    // ajax event: in the caller for $ajax, unhandled for a link.
    _trackContentLoading() {
      document.addEventListener('ajax:send', (e) => {
        const targets = String(e.detail?.headers?.['X-Alpine-Target'] || '').split(/\s+/);
        if (targets.includes('photos-content')) this.contentLoading = true;
      });
      document.addEventListener('ajax:missing', (e) => {
        if (e.detail?.target?.id === 'photos-content') this.contentLoading = false;
      });
      window.addEventListener('unhandledrejection', () => {
        this.contentLoading = false;
      });
    },

    // A navigation replaced the listing: the tiles the selection named are
    // gone, the People cards picked to merge too, and the album on screen
    // may have changed.
    onMerged(event) {
      const id = (event.target && event.target.id) || '';
      // Rows the grid had let go, read back in place of their stub
      // (timeline_window.js): under headers of their own when they open
      // what the grid holds, as a page put on top is.
      const restored = id.startsWith('timeline-stub-');
      const grown = restored || id === 'timeline-grid' || id === 'timeline-newer';
      if (id === 'photos-content') {
        this.contentLoading = false;
        const kept = this._keptSelection && { ...this._keptSelection, uuids: this.selection };
        this.clearSelection();
        this._keptSelection = kept;
        this.stopPickingPeople();
        this.stopHoverPreview();
        this.syncHiddenView();
      }
      // The Map page brings its grid in after the rest of its content.
      if (id === 'map-photos' || (id === 'photos-content' && !document.getElementById('library-map-page'))) {
        this._restoreSelection();
      }
      if (id === 'photos-content' || id === 'photos-header') this.syncAlbum();
      if (restored || id === 'timeline-newer') this._mendNewerSeam();
      if (grown) {
        this._removeEmptyHeaders();
        this._showSelection();
      }
      if (grown || id === 'photos-content') this._applyTileSizes();
    },

    closeDrawer() {
      const toggle = document.getElementById('photos-drawer');
      if (toggle) toggle.checked = false;
    },

    // ── Tile size ───────────────────────────────────────

    tileStyle() {
      const width = this._tileWidths[this.tileSize - 1];
      return width ? { '--photo-tile': width + 'px' } : {};
    },

    // The tile's img sizes, as photo_tile.html renders it: `auto` where the
    // browser knows it (the laid-out width), the slider's width elsewhere,
    // so moving the slider picks another thumbnail size there too.
    tileImageSizes() {
      const width = this._tileWidths[this.tileSize - 1];
      return `auto, (min-width: 640px) ${width}px, calc((100vw - 24px) / 3)`;
    },

    // Every thumbnail on the page follows the slider, those of a page
    // appended before the server knew the new step included. Only the ones
    // that differ are written, whatever line breaks the template put in:
    // setting sizes has the browser pick a source again.
    _applyTileSizes() {
      if (!this._tileWidths[this.tileSize - 1]) return;
      const sizes = this.tileImageSizes();
      document.querySelectorAll('[data-photo-tile] img[srcset]').forEach((img) => {
        if ((img.getAttribute('sizes') || '').replace(/\s+/g, ' ') !== sizes) {
          img.setAttribute('sizes', sizes);
        }
      });
    },

    // Never awaited: the grid has already resized, and a refused write only
    // costs the size on the next load.
    saveTileSize() {
      return window.saveUserSetting('photos', 'tile_size', this.tileSize).catch(() => {});
    },

    // ── Preferences ─────────────────────────────────────
    // Applied at once, written in the background. The writes of one
    // preference go out one at a time, and a change made while one is in
    // flight replaces whatever was waiting behind it: nothing orders two
    // requests on the server, so the last value chosen could otherwise be
    // stored before an older one. When the latest write is refused, the
    // preference goes back to the last value the server accepted, and what
    // the page drew from it is fetched again: under Hide, tiles may have
    // left the grid meanwhile.

    savePhotoPref(key, value) {
      const version = (this._prefVersions[key] || 0) + 1;
      this._prefVersions[key] = version;
      if (!(key in this._prefSaved)) this._prefSaved[key] = this.photoPrefs[key];
      this.photoPrefs[key] = value;
      if (key === 'video_hover_preview' && !value) this.stopHoverPreview();
      const isLatest = () => this._prefVersions[key] === version;
      const write = () => {
        if (!isLatest()) return undefined;
        return window.saveUserSetting('photos', key, value).then(
          () => {
            this._prefSaved[key] = value;
            if (!isLatest()) return;
            // Server-rendered from the preference: the Hidden entry of the
            // sidebar, and for the defaults, what a URL without ?scope= or
            // ?type= shows and every link of the page, which leave out
            // whatever equals the default.
            if (PHOTO_PREF_REFRESH[key]) this._refresh(PHOTO_PREF_REFRESH[key]);
            // The open panel's Photo section renders the map, or the offer,
            // and so does the Map page.
            if (key === 'show_map') {
              this.reloadPropertiesPanel();
              if (document.getElementById('library-map-page')) this._refresh(['photos-nav', 'photos-content']);
            }
          },
          () => {
            if (!isLatest()) return;
            this.photoPrefs[key] = this._prefSaved[key];
            if (PHOTO_PREF_REFRESH[key]) this._refresh(PHOTO_PREF_REFRESH[key]);
            window.AppAlert.error(gettext('Could not save the preference'));
          },
        );
      };
      this._prefWrites[key] = (this._prefWrites[key] || Promise.resolve()).then(write);
      return this._prefWrites[key];
    },

    // ── Video preview on hover ──────────────────────────
    // A muted loop over the thumbnail, after a short rest so that sweeping
    // the pointer across the grid starts no download. One at a time.

    startHoverPreview(tile) {
      if (!this.photoPrefs.video_hover_preview || this.selection.length) return;
      if (window.matchMedia('(hover: none)').matches) return;
      this.stopHoverPreview();
      const timer = setTimeout(() => {
        const video = document.createElement('video');
        video.muted = true;
        video.loop = true;
        video.playsInline = true;
        video.preload = 'auto';
        video.className = 'absolute inset-0 w-full h-full object-cover pointer-events-none';
        video.setAttribute('aria-hidden', 'true');
        video.dataset.hoverPreview = '';
        video.src = tile.dataset.contentUrl || `/api/v1/files/${tile.dataset.uuid}/content`;
        // Before the metadata has loaded, this sets where playback starts.
        if (tile.dataset.at) video.currentTime = Number(tile.dataset.at);
        tile.querySelector('button').appendChild(video);
        video.play().catch(() => {});
        this._hoverPreview = { tile, timer: null, video };
      }, PHOTOS_HOVER_PREVIEW_DELAY);
      this._hoverPreview = { tile, timer, video: null };
    },

    stopHoverPreview(tile) {
      const preview = this._hoverPreview;
      if (!preview || (tile && preview.tile !== tile)) return;
      clearTimeout(preview.timer);
      if (preview.video) {
        preview.video.pause();
        // Dropping the source is what ends the download.
        preview.video.removeAttribute('src');
        preview.video.load();
        preview.video.remove();
      }
      this._hoverPreview = null;
    },

    keepMissingTarget(event) {
      const target = event.detail && event.detail.target;
      if (target && PHOTOS_SWAP_TARGETS.includes(target.id)) {
        event.preventDefault();
      }
    },

    tileClicked(event, tile) {
      if (this.selection.length) {
        this.toggleTileSelection(tile, event);
        return;
      }
      this.openPhoto(tile);
    },

    // A video found by a search opens at the moment that matched (data-at).
    openPhoto(tile, slideshow = false) {
      window.dispatchEvent(new CustomEvent('open-file-viewer', {
        detail: {
          uuid: tile.dataset.uuid,
          name: tile.dataset.displayName,
          type: tile.dataset.fileType,
          at: tile.dataset.at ? Number(tile.dataset.at) : null,
          slideshow,
        },
      }));
    },

    // The album's play button: the slideshow from the first tile shown.
    // Scrolled far down, the grid has let the album's first rows go: they
    // are read back first, at the top, where the viewer will look for them.
    // Nothing plays when they are not back (the read failed), or when the
    // page went to another listing meanwhile: its first photo is not the
    // one that was asked for.
    async playSlideshow() {
      const grid = this._grid();
      const head = grid ? timelineRows(grid)[0] : null;
      if (!head || !timelineIsStub(head)) {
        this._playFromFirst();
        return;
      }
      const scroller = document.getElementById('photos-content');
      if (scroller) scroller.scrollTo({ top: 0, behavior: 'instant' });
      await window.Alpine.$data(head).load();
      if (this._grid() !== grid) return;
      const first = timelineRows(grid)[0];
      if (first && !timelineIsStub(first)) this._playFromFirst();
    },

    _playFromFirst() {
      const tiles = document.querySelectorAll('#photos-content [data-uuid][data-node-type="file"][data-viewable="1"]');
      const first = Array.from(tiles).find((tile) => tile.offsetParent !== null);
      if (first) this.openPhoto(first, true);
    },

    // Whether this instance embeds photos or videos ("photo", "video"), so
    // Similar photos can work on them. Read from the page each time, as
    // facesEnabled(): a navigation swaps the content it is embedded in.
    embeds(mediaType) {
      const el = document.getElementById('photos-embedded-media');
      try {
        const types = el ? JSON.parse(el.textContent) : [];
        return Array.isArray(types) && types.includes(mediaType);
      } catch (_) {
        return false;
      }
    },

    // A back or forward onto another listing: swapped in place, as the
    // listing was, rather than reloading the page.
    _restoreSwappedView(event) {
      if (!event.detail.stale) return;
      event.preventDefault();
      this.$ajax(window.location.href, {
        targets: ['photos-nav', 'photos-content'],
        focus: false,
      }).catch(() => window.location.reload());
    },

    // The photos that look like this one, in the library on screen.
    showSimilar(uuid) {
      const params = new URLSearchParams({ similar: uuid });
      const scope = new URLSearchParams(window.location.search).get('scope');
      if (scope) params.set('scope', scope);
      return this.$ajax(`/photos?${params}`, {
        targets: ['photos-nav', 'photos-content'],
        history: 'push',
        focus: false,
      }).catch(() => {
        this.contentLoading = false;
      });
    },

    _grid() {
      return document.getElementById('timeline-grid');
    },

    _tile(uuid) {
      return document.querySelector(`#timeline-grid [data-uuid="${uuid}"]`);
    },

    // What its tile says of a photo, or said before the grid let its row go
    // (timeline_window.js): a selection outlives its tiles. Nothing for a
    // photo the page never showed.
    _photoData(uuid) {
      const tile = this._tile(uuid);
      return tile ? tile.dataset : timelineLetGoPhoto(uuid) || {};
    },

    // Whether the listing has nothing left to show: no tile, and no photo
    // in a row the grid let go.
    _emptied() {
      return !this._tileUuids().length;
    },

    // A photo of a shared album the viewer cannot open in Files: the album
    // serves it, and no file action applies to it (see photo_tile.html).
    _albumScoped(uuid) {
      return this._photoData(uuid).albumScoped === '1';
    },

    // Whether the viewer may take the photo out of the album on screen: the
    // tile says so for the album's photos, and only the album has any.
    _removable(uuid) {
      return this._photoData(uuid).removable === '1';
    },

    // ── Properties ──────────────────────────────────────

    // The tag dropdown in the panel lists every tag; nothing else on the
    // page needs them, so they load the first time the panel opens.
    _onPropertiesOpen() {
      if (this._tagsLoaded) return;
      this._tagsLoaded = true;
      this.loadTags();
    },

    // An assignment changes the sidebar's tag counts, like the mixin's own
    // create/edit/delete announcements do.
    async toggleFileTag(tag) {
      await tags.toggleFileTag.call(this, tag);
      window.dispatchEvent(new CustomEvent('tags-changed'));
    },

    // Navigation contract of the shared tag partials (see tags.js).
    tagViewHref(tag) {
      return '/photos?tag=' + encodeURIComponent(tag.uuid);
    },

    openTagView(tag) {
      window.location.href = this.tagViewHref(tag);
    },

    isTagViewActive(tag) {
      return new URLSearchParams(window.location.search).get('tag') === tag.uuid;
    },

    // ── Context menu ────────────────────────────────────

    // Opened at the cursor on a right-click, or under the "..." button that
    // was pressed - a keyboard press has no cursor position to go by.
    openCtxMenu(event, tile, anchor) {
      // On a touch screen the long press that fires contextmenu selects the
      // tile instead (see startLongPress).
      if (!anchor && Date.now() - this._touchAt < PHOTOS_TOUCH_GRACE) return;
      let x = event.clientX;
      let y = event.clientY;
      if (anchor) {
        const rect = anchor.getBoundingClientRect();
        x = rect.right - PHOTOS_MENU_WIDTH;
        y = rect.bottom + 4;
      }

      // A tile of a multiple selection speaks for the whole selection. A
      // single selected tile keeps its own menu: it has more to offer.
      if (this.selection.length > 1 && this.isSelected(tile.dataset.uuid)) {
        this.closeCtxMenu();
        this.selectionMenu = { open: true, x, y };
        return;
      }
      this.selectionMenu.open = false;

      const photo = {
        uuid: tile.dataset.uuid,
        name: tile.dataset.displayName,
        type: tile.dataset.fileType,
        mediaType: tile.dataset.mediaType,
        filesUrl: tile.dataset.filesUrl,
        albumScoped: tile.dataset.albumScoped === '1',
        removable: tile.dataset.removable === '1',
        downloadUrl: tile.dataset.downloadUrl || '',
        canEditDetails: tile.dataset.canEditDetails === '1',
      };
      const generation = ++this._ctxGeneration;
      this.ctxMenu = { open: true, x, y, photo, actions: null };
      // The files registry knows nothing of a file the viewer cannot open.
      if (photo.albumScoped) {
        this.ctxMenu.actions = [];
        return;
      }

      window.fileActions.fetchActions([photo.uuid]).then((data) => {
        if (generation !== this._ctxGeneration) return;
        const available = (data && data[photo.uuid]) || [];
        this.ctxMenu.actions = available.filter((a) => PHOTO_ACTIONS.includes(a.id));
      }).catch(() => {
        if (generation === this._ctxGeneration) this.ctxMenu.actions = [];
      });
    },

    closeCtxMenu() {
      this.ctxMenu.open = false;
    },

    // The photo menu, group by group: looking (open, similar, people),
    // keeping (favorite, album, share, download), the album or person on
    // screen, the file behind the photo, then taking it away (hide, trash)
    // last. Empty until the registry answered.
    ctxMenuRows() {
      const { photo, actions } = this.ctxMenu;
      if (!photo || actions === null) return [];
      const has = (id) => actions.some((a) => a.id === id);
      const own = !photo.albumScoped;
      const inLibrary = own && !this.hiddenView;
      const cluster = !!this.currentCluster();
      return photosMenuRows([
        [
          (has('view') || photo.albumScoped) && 'open',
          inLibrary && this.embeds(photo.mediaType) && 'similar',
          inLibrary && this.facesEnabled() && 'faces',
        ],
        [
          has('toggle_favorite') && 'toggle_favorite',
          inLibrary && 'add_to_album',
          has('share') && 'share',
          (has('download') || (photo.albumScoped && photo.downloadUrl)) && 'download',
        ],
        [
          this.albumAllows('set_cover') && 'album_cover',
          this.albumAllows('remove_items') && photo.removable && 'remove_from_album',
          cluster && 'person_cover',
          cluster && 'not_this_person',
        ],
        [
          photo.filesUrl && 'open_in_files',
          has('copy_link') && 'copy_link',
          has('rename') && 'rename',
          photo.canEditDetails && 'edit_details',
          has('optimize') && 'optimize',
          has('properties') && 'properties',
        ],
        [
          has('toggle_sensitive') && 'toggle_sensitive',
          inLibrary && 'hide',
          this.hiddenView && 'unhide',
          has('delete') && 'delete',
        ],
      ]);
    },

    ctxShows(id) {
      return this.ctxMenuRows().some((group) => group.includes(id));
    },

    ctxRule(id) {
      return photosMenuRule(this.ctxMenuRows(), id);
    },

    ctxAction(id) {
      return (this.ctxMenu.actions || []).find((a) => a.id === id) || null;
    },

    ctxDownloadUrl() {
      const photo = this.ctxMenu.photo;
      if (!photo) return '';
      return photo.albumScoped ? photo.downloadUrl : `/api/v1/files/${photo.uuid}/download`;
    },

    runCtxAction(action) {
      const photo = this.ctxMenu.photo;
      this.closeCtxMenu();
      if (!photo) return;

      switch (action.id) {
        case 'copy_link':
          this.copyLink(photo.uuid);
          break;
        case 'toggle_favorite':
          this.toggleFavorite(photo.uuid, !!(action.state && action.state.is_favorite));
          break;
        case 'share':
          window.dispatchEvent(new CustomEvent('open-share-modal', {
            detail: { uuid: photo.uuid, name: photo.name, nodeType: 'file' },
          }));
          break;
        case 'properties':
          this.openPropertiesPanel(photo.uuid, 'file');
          break;
        case 'rename':
          window.fileActions.showRenameDialog(photo.uuid, photo.name);
          break;
        case 'toggle_sensitive':
          this.markSensitive([photo.uuid], !(action.state && action.state.is_sensitive))
            .then(() => this._renewSelectionActions());
          break;
        case 'delete':
          this.trashPhoto(photo.uuid, photo.name);
          break;
        case 'optimize':
          this.optimizePhotos([photo.uuid]).then(() => this._renewSelectionActions());
          break;
      }
    },

    // ── Rotate and crop (saved from the viewer) ─────────

    // Merges what is known of a tile's pending edit, and shows it once both
    // the edit and its thumbnail are in.
    _noteTileEdit(uuid, news) {
      const known = photosTileEdits.get(uuid) || {};
      const pending = { ...known, ...news, ready: !!(known.ready || news.ready) };
      if (pending.ready && 'version' in pending) {
        photosTileEdits.delete(uuid);
        this._showTileEdit(uuid, pending.edit, pending.version);
      } else {
        photosTileEdits.set(uuid, pending);
      }
    },

    // Points the tile at the thumbnail of `edit` (named by `version`, the
    // token its URL carries) and gives it the shape the edit shows at.
    _showTileEdit(uuid, edit, version) {
      this._forgetActions([uuid]);
      this._renewSelectionActions();
      const tile = this._tile(uuid);
      if (!tile) return;
      const width = Number(tile.dataset.width);
      const height = Number(tile.dataset.height);
      const shown = width && height ? window.imageEdit.shownSize(width, height, edit) : null;
      if (shown) {
        const [low, high] = PHOTOS_TILE_ASPECT_RANGE;
        const aspect = Math.min(Math.max(shown.width / shown.height, low), high);
        tile.style.setProperty('--tile-aspect', aspect.toFixed(4));
      }
      const img = tile.querySelector('img[srcset]');
      if (!img) return;
      const ratio = shown ? Math.max(shown.width, shown.height) / Math.min(shown.width, shown.height) : 1;
      const versioned = (src) => {
        const url = new URL(src, window.location.origin);
        if (version) url.searchParams.set('v', version);
        else url.searchParams.delete('v');
        return url.pathname + url.search;
      };
      // Each candidate is described by its short side, as tile_srcset does.
      img.srcset = img.srcset.split(',').map((candidate) => {
        const src = versioned(candidate.trim().split(/\s+/)[0]);
        const size = Number(new URL(src, window.location.origin).searchParams.get('size')) || 512;
        return `${src} ${Math.max(1, Math.round(size / ratio))}w`;
      }).join(', ');
      img.src = versioned(img.getAttribute('src'));
    },

    // ── Actions ─────────────────────────────────────────

    copyLink(uuid) {
      const url = new URL(window.location.origin + window.location.pathname);
      url.searchParams.set('open', uuid);
      navigator.clipboard.writeText(url.toString())
        .then(() => window.AppAlert.success(gettext('Link copied to clipboard'), { duration: 2000 }))
        .catch(() => window.AppAlert.error(gettext('Failed to copy link')));
    },

    // The star on a tile. The server only renders it where the registry
    // offers the toggle; the check here keeps a stale page from sending a
    // request the endpoint would refuse anyway.
    async toggleTileFavorite(el) {
      const tile = el.closest('[data-uuid]');
      if (!tile || tile.dataset.canFavorite !== '1' || tile.dataset.busy === '1') return;
      tile.dataset.busy = '1';
      try {
        await this.toggleFavorite(tile.dataset.uuid, tile.dataset.favorite === '1');
      } finally {
        delete tile.dataset.busy;
      }
    },

    async toggleFavorite(uuid, isFavorite) {
      try {
        await window.fileActions.setFavorite([uuid], !isFavorite);
        const tile = this._tile(uuid);
        if (tile) tile.dataset.favorite = isFavorite ? '0' : '1';
        this._forgetActions([uuid]);
        this._renewSelectionActions();
      } catch (error) {
        window.AppAlert.error(error.message || gettext('Failed to update favorites'));
      }
    },

    // Blurs the photos for everyone who can open them, or stops blurring
    // them. Resolves to whether the server took all of them; the tiles of
    // those it took follow either way.
    async markSensitive(uuids, sensitive) {
      let marked = uuids;
      let refused = false;
      try {
        await window.fileActions.setSensitive(uuids, sensitive);
      } catch (error) {
        window.AppAlert.error(error.message || gettext('Failed to update the photos'));
        marked = error.done || [];
        refused = true;
      }
      marked.forEach((uuid) => {
        const tile = this._tile(uuid);
        if (tile) tile.dataset.sensitive = sensitive ? String(SENSITIVE_MARKED_LEVEL) : '0';
      });
      this._forgetActions(marked);
      if (marked.length && this._sensitiveMarkLeaves(sensitive)) {
        if (marked.includes(this.propertiesUuid)) this.closePropertiesPanel();
        this._removeTiles(marked);
        this._refreshCounts();
      }
      return !refused;
    },

    _showTileName(tile, name) {
      tile.dataset.displayName = name;
      tile.querySelectorAll('[data-name-title]').forEach((el) => { el.title = name; });
      tile.querySelectorAll('img[alt]').forEach((el) => { el.alt = name; });
      const menuButton = tile.querySelector('[aria-haspopup="menu"]');
      if (menuButton) menuButton.setAttribute('aria-label', interpolate(gettext('More actions for %(name)s'), { name }, true));
    },

    // Whether photos just marked (or unmarked) sensitive leave the listing on
    // screen: a mark blurs under every preference but off, so the Hide preference
    // leaves them out.
    _sensitiveMarkLeaves(sensitive) {
      if (!sensitive || !this.photoPrefs.hide_sensitive) return false;
      const blur = Alpine.store('sensitiveBlur');
      return !!blur && !blur.isOff();
    },

    // The blur preference saved, or put back after a refusal: what the Hide
    // preference leaves out moved with it.
    onSensitiveBlurSettled(event) {
      if (event.detail.key !== 'sensitive_blur') return;
      if (this.photoPrefs.hide_sensitive) this._refresh(['photos-nav', 'photos-content']);
    },

    async renamePhoto(uuid, name) {
      try {
        const file = await window.fileActions.renameItem(uuid, name);
        const tile = this._tile(uuid);
        if (tile) this._showTileName(tile, (file && file.name) || name);
        this.reloadPropertiesPanel();
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Failed to rename'));
      }
    },

    async trashPhoto(uuid, name) {
      const ok = await AppDialog.confirm({
        title: gettext('Move to trash'),
        message: interpolate(
          gettext('Move "%(name)s" to the trash? It can be restored from the Files trash.'), { name }, true,
        ),
        okLabel: gettext('Move to trash'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      let report = null;
      let refusal = null;
      try {
        report = await window.fileOperations.run('trash', [uuid]);
      } catch (err) {
        // Reported below, like an item the server turned down.
        refusal = err;
      }
      if (!report || !window.operationDoneUuids(report, [uuid]).length) {
        window.AppAlert.error(
          photosOperationReason(report, refusal) || gettext('Failed to move the photo to the trash'),
        );
        return;
      }
      if (this.propertiesUuid === uuid) this.closePropertiesPanel();
      this._removeTiles([uuid]);
      this._refreshCounts();
    },

    // The photos left the listing: their tiles go, and the rows the grid
    // let go stop counting the ones they held.
    _removeTiles(uuids) {
      const gone = new Set(uuids);
      this.selection = this.selection.filter((uuid) => !gone.has(uuid));
      const grid = this._grid();
      if (grid) timelineForget(grid, uuids);
      for (const uuid of uuids) {
        const tile = this._tile(uuid);
        if (!tile) continue;
        const day = tile.closest('[data-day]');
        tile.remove();
        // A day group left without photos would keep its date over nothing.
        if (day && !day.querySelector('[data-uuid]')) day.remove();
      }
      this._removeEmptyHeaders();
    },

    // A month (or Undated) header heads every grid child up to the next
    // header, appended pages included: a month going on past a page boundary
    // gets no header of its own on the next page. The last header is kept
    // while a next page can still bring the rest of its month, and checked
    // again once that page is in.
    _removeEmptyHeaders() {
      const grid = document.getElementById('timeline-grid');
      if (!grid) return;
      const more = document.getElementById('timeline-more');
      let header = null;
      let headsPhotos = false;
      for (const child of timelineRows(grid)) {
        if (child.matches('[data-month], [data-undated]')) {
          if (header && !headsPhotos) header.remove();
          header = child;
          headsPhotos = false;
        } else {
          // A day group (never left empty) or an undated tile.
          headsPhotos = true;
        }
      }
      if (header && !headsPhotos && !(more && more.firstElementChild)) header.remove();
      this._titleDays();
    },

    // A page put on top of the grid opens with its own headers, and so did
    // the page below it: where the two meet, the month goes on under the
    // header above.
    _mendNewerSeam() {
      const grid = document.getElementById('timeline-grid');
      if (!grid) return;
      let month = null;
      for (const child of timelineRows(grid)) {
        if (!child.matches('[data-month]')) continue;
        if (child.dataset.month === month) child.remove();
        else month = child.dataset.month;
      }
    },

    // A day cut across a page put on top and the one below (past
    // DAY_OVERFLOW) is titled once, on its first part: the title of a later
    // part is hidden, keeping its line, and shows again once the parts above
    // it are gone.
    _titleDays() {
      const grid = document.getElementById('timeline-grid');
      if (!grid) return;
      let previous = null;
      for (const child of timelineRows(grid)) {
        const title = child.matches('[data-day]') && child.querySelector('h3');
        if (title) {
          const continues = previous && previous.matches('[data-day]')
            && previous.dataset.day === child.dataset.day;
          title.style.visibility = continues ? 'hidden' : '';
        }
        previous = child;
      }
    },

    // Re-renders parts of the page after a write. Chained, never concurrent:
    // alpine-ajax hands a GET the response of an identical one still in
    // flight, so a refresh sent while the previous one is out would receive
    // a page rendered before its own write (a count off by the photos just
    // removed).
    _refresh(targets) {
      const run = () => this.$ajax(window.location.href, { targets, focus: false }).catch(() => {
        if (targets.includes('photos-content')) {
          this.contentLoading = false;
          this._keptSelection = null;
        }
      });
      this._refreshing = (this._refreshing || Promise.resolve()).then(run);
      return this._refreshing;
    },

    // Photos left the listing: the counts follow. Emptied, the whole listing
    // is read again, for its empty state; so is the Map page, which has no
    // header: its counts and points come back with the content, at the view
    // its address keeps.
    _countTargets() {
      const whole = this._emptied() || !!document.getElementById('library-map-page');
      return ['photos-nav', whole ? 'photos-content' : 'photos-header'];
    },

    _refreshCounts() {
      return this._refresh(this._countTargets());
    },

    // ── Selection ───────────────────────────────────────

    // Every photo the page has shown so far, in page order: the tiles of
    // the grid, and the photos of the rows it let go.
    _tileUuids() {
      const grid = this._grid();
      return grid ? timelineUuids(grid) : [];
    },

    _markSelected(uuid, selected) {
      const tile = this._tile(uuid);
      if (tile) this._markTile(tile, selected);
    },

    _markTile(tile, selected) {
      tile.dataset.selected = selected ? '1' : '0';
      const box = tile.querySelector && tile.querySelector('[data-select]');
      if (box) box.checked = selected;
    },

    // Tiles come in unmarked, and a row the grid had let go comes back with
    // the selected photos it held: the grid is bounded, the selection is not,
    // so the tiles are checked against it rather than it against them.
    _showSelection() {
      if (!this.selection.length) return;
      const selected = new Set(this.selection);
      document.querySelectorAll('#timeline-grid [data-photo-tile][data-selected="0"]').forEach((tile) => {
        if (selected.has(tile.dataset.uuid)) this._markTile(tile, true);
      });
    },

    // Selects again what _keptSelection holds, unless the page went to
    // another listing meanwhile.
    _restoreSelection() {
      const kept = this._keptSelection;
      if (!kept || !kept.uuids) return;
      this._keptSelection = null;
      if (kept.listing !== photosListingAddress()) return;
      this.selection = kept.uuids;
      this._showSelection();
    },

    isSelected(uuid) {
      return this.selection.includes(uuid);
    },

    // A click on the check mark, or on the tile once something is selected.
    // Shift extends from the last tile picked, as in Files: every tile
    // between the two, in the order the page shows them, gets selected.
    toggleTileSelection(tile, event) {
      const uuid = tile.dataset.uuid;
      const anchor = this._selectionAnchor;
      if (event && event.shiftKey && anchor && anchor !== uuid && this.isSelected(anchor)) {
        const range = photosRange(this._tileUuids(), anchor, uuid);
        if (range.length) {
          const added = range.filter((u) => !this.isSelected(u));
          added.forEach((u) => this._markSelected(u, true));
          this.selection = this.selection.concat(added);
          this._selectionAnchor = uuid;
          return;
        }
      }
      if (this.isSelected(uuid)) {
        this.selection = this.selection.filter((u) => u !== uuid);
        this._markSelected(uuid, false);
        if (anchor === uuid) this._selectionAnchor = null;
      } else {
        this.selection = this.selection.concat([uuid]);
        this._markSelected(uuid, true);
        this._selectionAnchor = uuid;
      }
    },

    clearSelection() {
      this.selection.forEach((uuid) => this._markSelected(uuid, false));
      this.selection = [];
      this._keptSelection = null;
      this._selectionAnchor = null;
      this.selectionMenu.open = false;
    },

    // Every photo shown so far, in page order: the timeline pages in as it
    // scrolls, and what has not been rendered cannot be seen being picked.
    selectAll() {
      const uuids = this._tileUuids();
      uuids.forEach((uuid) => this._markSelected(uuid, true));
      this.selection = uuids;
      this._selectionAnchor = uuids.length ? uuids[uuids.length - 1] : null;
    },

    // A tile's own checkbox is an input too, and the one focused right after
    // picking a tile: it takes no text, so Ctrl+A there still selects tiles.
    _typingIn(el) {
      if (!el) return false;
      if (el.tagName === 'INPUT') return !['checkbox', 'radio', 'button', 'range'].includes(el.type);
      return el.isContentEditable || ['TEXTAREA', 'SELECT'].includes(el.tagName);
    },

    // Asks the registry about the selected photos it has not answered for
    // yet, then keeps what all of them offer. The generation drops an answer
    // about a selection that has changed since.
    async _loadSelectionActions() {
      const uuids = this.selection.slice();
      const generation = ++this._selectionGeneration;
      // No file action applies to a photo only the album serves.
      uuids.filter((uuid) => this._albumScoped(uuid)).forEach((uuid) => {
        this._actionsCache[uuid] = [];
      });
      const missing = uuids.filter((uuid) => !(uuid in this._actionsCache));
      if (missing.length) {
        this.selectionActions = null;
        try {
          for (const batch of photosBatches(missing, PHOTOS_ACTIONS_BATCH)) {
            const data = await window.fileActions.fetchActions(batch);
            if (!data) throw new Error();
            // Asked again since: this answer may predate a write.
            if (generation !== this._selectionGeneration) return;
            Object.assign(this._actionsCache, data);
          }
        } catch (_) {
          if (generation === this._selectionGeneration) this.selectionActions = [];
          return;
        }
      }
      if (generation !== this._selectionGeneration) return;
      this.selectionActions = photosSelectionActions(uuids.map((uuid) => this._actionsCache[uuid] || []));
    },

    _forgetActions(uuids) {
      uuids.forEach((uuid) => { delete this._actionsCache[uuid]; });
    },

    // After _forgetActions, when the selection stays as it is: nothing else
    // asks the registry again about a photo it still holds.
    _renewSelectionActions() {
      if (this.selection.every((uuid) => uuid in this._actionsCache)) return Promise.resolve();
      return this._loadSelectionActions();
    },

    // ── Selection actions ───────────────────────────────

    _selectionAction(id) {
      return (this.selectionActions || []).find((a) => a.id === id) || null;
    },

    selectionAllows(id) {
      return !this.selectionBusy && this._selectionAction(id) !== null;
    },

    // Whether the selection's favorite toggle adds rather than removes.
    selectionFavoriteAdds() {
      const action = this._selectionAction('toggle_favorite');
      return !action || action.add;
    },

    // Whether the selection's sensitive toggle marks rather than unmarks.
    selectionSensitiveAdds() {
      const action = this._selectionAction('toggle_sensitive');
      return !action || action.add;
    },

    closeSelectionMenu() {
      this.selectionMenu.open = false;
    },

    // The groups of ctxMenuRows that apply to a selection, then Clear.
    selectionMenuRows() {
      const inLibrary = !this.hiddenView && !this.selectionAlbumScoped();
      return photosMenuRows([
        [
          this.selectionAllows('toggle_favorite') && 'toggle_favorite',
          inLibrary && 'add_to_album',
          this.selectionDownloadable() && 'download',
        ],
        [
          this.selectionRemovable() && 'remove_from_album',
          !!this.currentCluster() && 'not_this_person',
        ],
        [
          this.selectionEditsDetails() && 'edit_details',
          this.selectionOptimizes() && 'optimize',
        ],
        [
          this.selectionAllows('toggle_sensitive') && 'toggle_sensitive',
          inLibrary && 'hide',
          this.hiddenView && 'unhide',
          this.selectionAllows('delete') && 'delete',
        ],
        ['clear'],
      ]);
    },

    selectionShows(id) {
      return this.selectionMenuRows().some((group) => group.includes(id));
    },

    selectionRule(id) {
      return photosMenuRule(this.selectionMenuRows(), id);
    },

    // The selection holds a photo only the album serves: what needs Files
    // (adding it elsewhere, hiding it) does not apply.
    selectionAlbumScoped() {
      return this.selection.some((uuid) => this._albumScoped(uuid));
    },

    // Every selected photo may leave the album on screen.
    selectionRemovable() {
      return this.albumAllows('remove_items')
        && this.selection.length > 0
        && this.selection.every((uuid) => this._removable(uuid));
    },

    // On an album the album decides, for every photo it shows; elsewhere
    // the files registry, photo by photo.
    selectionDownloadable() {
      if (this.albumUuid) return !this.selectionBusy && this.albumAllows('download');
      return this.selectionAllows('download');
    },

    _reportEach(done, total, success, failure) {
      if (done === total) {
        window.AppAlert.success(success, { duration: 2500 });
      } else if (done === 0) {
        window.AppAlert.error(failure);
      } else {
        const failed = total - done;
        window.AppAlert.warning(interpolate(
          ngettext('%(done)s, %(count)s failed', '%(done)s, %(count)s failed', failed),
          { done: success, count: failed },
          true,
        ));
      }
    },

    async favoriteSelection() {
      this.closeSelectionMenu();
      const action = this._selectionAction('toggle_favorite');
      if (!action || this.selectionBusy) return;
      const uuids = this.selection.slice();
      const add = action.add;
      this.selectionBusy = true;
      let reason = '';
      const done = await window.fileActions.setFavorite(uuids, add).catch((error) => {
        reason = error.message;
        return error.done || [];
      });
      this.selectionBusy = false;
      done.forEach((uuid) => {
        const tile = this._tile(uuid);
        if (tile) tile.dataset.favorite = add ? '1' : '0';
      });
      this._forgetActions(done);
      const count = done.length;
      this._reportEach(
        count, uuids.length,
        interpolate(add
          ? ngettext('Added %(count)s photo to favorites', 'Added %(count)s photos to favorites', count)
          : ngettext('Removed %(count)s photo from favorites', 'Removed %(count)s photos from favorites', count),
        { count }, true),
        reason || gettext('Failed to update favorites'),
      );
      this.clearSelection();
    },

    async sensitiveSelection() {
      this.closeSelectionMenu();
      const action = this._selectionAction('toggle_sensitive');
      if (!action || this.selectionBusy) return;
      const uuids = this.selection.slice();
      const add = action.add;
      this.selectionBusy = true;
      const done = await this.markSensitive(uuids, add);
      this.selectionBusy = false;
      if (!done) {
        // Still selected, to try again: some may have been marked.
        await this._renewSelectionActions();
        return;
      }
      const count = uuids.length;
      window.AppAlert.success(
        interpolate(add
          ? ngettext('Marked %(count)s photo as sensitive', 'Marked %(count)s photos as sensitive', count)
          : ngettext('Unmarked %(count)s photo as sensitive', 'Unmarked %(count)s photos as sensitive', count),
        { count }, true),
        { duration: 2500 },
      );
      this.clearSelection();
    },

    downloadSelection() {
      this.closeSelectionMenu();
      if (!this.selectionDownloadable()) return Promise.resolve();
      if (this.albumUuid) return this._downloadFromAlbum(this.selection.slice());
      return window.fileActions.downloadArchive(this.selection.slice(), 'photos.zip');
    },

    async _downloadFromAlbum(files) {
      this.selectionBusy = true;
      try {
        const response = await fetch(`${ALBUMS_API}/${this.albumUuid}/download`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ uuids: files }),
        });
        if (response.ok) {
          await photosSaveBlob(response, 'photos.zip');
        } else {
          window.AppAlert.error(await window.apiErrorFrom(response, gettext('Failed to download the photos')));
        }
      } catch (_) {
        window.AppAlert.error(gettext('Failed to download the photos'));
      }
      this.selectionBusy = false;
    },

    // The selected photos a conversion takes. Unlike the other actions, the
    // selection need not be all of them: a library mixes formats.
    _selectionOptimizable() {
      // Every selected photo answered for: a lookup cut short would offer the
      // conversion for part of the selection, and clear the rest with it.
      if (this.selectionActions === null) return [];
      if (this.selection.some((uuid) => !(uuid in this._actionsCache))) return [];
      return this.selection.filter((uuid) => (this._actionsCache[uuid] || [])
        .some((action) => action.id === 'optimize' && action.bulk));
    },

    selectionOptimizes() {
      return !this.selectionBusy && this._selectionOptimizable().length > 0;
    },

    async optimizeSelection() {
      this.closeSelectionMenu();
      if (!this.selectionOptimizes()) return;
      // What was selected when asked: photos picked while it runs stay picked.
      const selected = this.selection.slice();
      if (await this.optimizePhotos(this._selectionOptimizable())) this._deselect(selected);
    },

    _deselect(uuids) {
      const gone = new Set(uuids);
      uuids.forEach((uuid) => this._markSelected(uuid, false));
      this.selection = this.selection.filter((uuid) => !gone.has(uuid));
      if (this.selection.length) return;
      this._selectionAnchor = null;
      this.selectionMenu.open = false;
    },

    // Converts *uuids* once the user agrees. The pixels do not change, so
    // the tiles stay as they are; the actions offered on them do change.
    async optimizePhotos(uuids) {
      // Busy from the question on: it reads the conversions first, and a
      // second click meanwhile would ask, then send, twice.
      if (this.selectionBusy) return false;
      this.selectionBusy = true;
      let report = null;
      let refusal = null;
      try {
        if (!(await window.fileActions.confirmOptimize(uuids.length))) return false;
        try {
          // A whole library is more than one operation takes: sent as several.
          report = await window.fileOperations.runInBatches('optimize', uuids);
        } catch (err) {
          refusal = err;
        }
      } finally {
        this.selectionBusy = false;
      }
      this._forgetActions(uuids);
      const done = report ? report.done : [];
      // A stopped operation does not say which of its photos it converted.
      const touched = report ? [...done, ...report.stopped] : [];
      // Read again rather than closed: a photo left as it was is still there.
      if (touched.includes(this.propertiesUuid)) this.reloadPropertiesPanel();
      // Counted from the counts: the list of errors stops at fifty.
      const counts = (report && report.counts) || {};
      this._reportEach(
        (counts.done || 0) + (counts.skipped || 0), uuids.length,
        report && report.sent ? window.fileActions.optimizeSummary(report) : '',
        photosOperationReason(report, refusal || (report && report.refusal))
          || gettext('Failed to optimize the photos'),
      );
      await this._showConvertedNames(touched);
      const whole = Boolean(report) && report.sent === uuids.length && report.status === 'completed';
      // What stays selected, to try again, is offered the actions it now takes.
      if (!whole && this.selection.length) await this._loadSelectionActions();
      return whole;
    },

    // A converted photo has another name and type, which the viewer and
    // Rename read off its tile: asked again from Files, a few at a time.
    async _showConvertedNames(uuids) {
      for (const batch of photosBatches(uuids.filter((uuid) => this._tile(uuid)), 8)) {
        await Promise.all(batch.map(async (uuid) => {
          let file;
          try {
            file = await photosJson('GET', `/api/v1/files/${uuid}`);
          } catch (_) {
            return;
          }
          const tile = this._tile(uuid);
          if (!tile || !file) return;
          this._showTileName(tile, file.name);
          tile.dataset.fileType = file.type;
        }));
      }
    },

    async trashSelection() {
      this.closeSelectionMenu();
      if (!this.selectionAllows('delete')) return;
      const uuids = this.selection.slice();
      const ok = await AppDialog.confirm({
        title: gettext('Move to trash'),
        message: interpolate(ngettext(
          'Move %(count)s photo to the trash? It can be restored from the Files trash.',
          'Move %(count)s photos to the trash? They can be restored from the Files trash.',
          uuids.length,
        ), { count: uuids.length }, true),
        okLabel: gettext('Move to trash'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      this.selectionBusy = true;
      let report = null;
      let refusal = null;
      try {
        // A whole library is more than one operation takes: sent as several.
        report = await window.fileOperations.runInBatches('trash', uuids);
        refusal = report.refusal;
      } catch (err) {
        // Nothing went: reported below.
        refusal = err;
      }
      this.selectionBusy = false;
      const done = report ? report.done : [];
      const stopped = report ? report.stopped : [];
      const counts = (report && report.counts) || {};
      // The report does not say which photos of a stopped operation went, nor
      // names every failure past the ones it lists: the listing tells.
      const incomplete = stopped.length > 0
        || (counts.failed || 0) > ((report && report.errors) || []).length;
      if (done.includes(this.propertiesUuid) || stopped.includes(this.propertiesUuid)) {
        this.closePropertiesPanel();
      }
      this._removeTiles(done);
      const count = counts.done || 0;
      if (stopped.length) {
        window.AppAlert.warning(interpolate(report.status === 'cancelled'
          ? ngettext(
            'Cancelled: %(count)s photo moved to the trash', 'Cancelled: %(count)s photos moved to the trash', count,
          )
          : ngettext(
            'Interrupted: %(count)s photo moved to the trash', 'Interrupted: %(count)s photos moved to the trash', count,
          ), { count }, true));
      } else {
        this._reportEach(
          count, uuids.length,
          interpolate(ngettext(
            'Moved %(count)s photo to the trash', 'Moved %(count)s photos to the trash', count,
          ), { count }, true),
          photosOperationReason(report, refusal) || gettext('Failed to move the photos to the trash'),
        );
      }
      if (!refusal) this.clearSelection();
      if (!incomplete && !done.length) return;
      const targets = incomplete ? ['photos-nav', 'photos-content'] : this._countTargets();
      // A refusal keeps what was not sent selected, to try again, even when
      // the whole listing is read again.
      if (refusal && targets.includes('photos-content')) this._keptSelection = { listing: photosListingAddress() };
      this._refresh(targets);
    },

    startLongPress(tile) {
      this._touchAt = Date.now();
      this.cancelLongPress();
      // A press the browser cancelled (touchcancel, a scroll taking over)
      // never reached endLongPress: its flag must not cancel this touch.
      this._longPressed = false;
      this._longPressTimer = setTimeout(() => {
        this._longPressTimer = null;
        this._longPressed = true;
        this.toggleTileSelection(tile, null);
        if (navigator.vibrate) navigator.vibrate(10);
      }, PHOTOS_LONG_PRESS);
    },

    cancelLongPress() {
      if (this._longPressTimer) clearTimeout(this._longPressTimer);
      this._longPressTimer = null;
    },

    // The finger lifts. After a long press the browser would follow with a
    // click, which would toggle the tile straight back: cancelling the
    // touchend is what stops that click from being sent. Waiting for the
    // click to swallow it instead would not do: not every browser sends it,
    // and the next real tap would be the one swallowed.
    endLongPress(event) {
      this.cancelLongPress();
      if (this._longPressed) {
        this._longPressed = false;
        if (event.cancelable) event.preventDefault();
      }
    },

    // ── Albums ──────────────────────────────────────────

    // Reads the album the page now shows and what the viewer may do to it.
    // The generation drops an answer about an album the page has left.
    syncAlbum() {
      const album = photosCurrentAlbum();
      const generation = ++this._albumGeneration;
      this.albumUuid = album ? album.uuid : null;
      this.albumActions = [];
      this._albumActionsRead = null;
      if (!album) return Promise.resolve();
      const read = { uuid: album.uuid, request: this._fetchAlbumActions(album.uuid) };
      this._albumActionsRead = read;
      return read.request.then((actions) => {
        if (generation === this._albumGeneration) {
          this.albumActions = actions.map((a) => a.id);
        }
      }).catch(() => {
        // Not `=== read`: Alpine hands back a proxy of the stored object.
        if (generation === this._albumGeneration) this._albumActionsRead = null;
      });
    },

    // The album menu's first opening takes what syncAlbum asked for the album
    // on screen; later ones ask again, so permissions changed since show.
    _albumActionsFor(uuid) {
      const read = this._albumActionsRead;
      if (!read || read.uuid !== uuid) return this._fetchAlbumActions(uuid);
      this._albumActionsRead = null;
      return read.request;
    },

    _fetchAlbumActions(uuid) {
      return photosJson('POST', `${ALBUMS_API}/available-actions`, { uuids: [uuid] })
        .then((data) => (data && data[uuid]) || []);
    },

    countLabel(count) {
      return photosCountLabel(count);
    },

    // "3 selected", for the selection bar. The context keeps it apart
    // from Files' msgid: in French the word agrees with "photo".
    selectedLabel(count) {
      return interpolate(npgettext('selected photos', '%(count)s selected', '%(count)s selected', count), { count }, true);
    },

    // "3 photos selected", the heading of the selection menu.
    selectedPhotosLabel(count) {
      return interpolate(ngettext('%(count)s photo selected', '%(count)s photos selected', count), { count }, true);
    },

    albumAllows(actionId) {
      return this.albumUuid !== null && this.albumActions.includes(actionId);
    },

    async createAlbum() {
      const title = await this._askAlbumTitle();
      if (!title) return;
      try {
        const album = await photosJson('POST', ALBUMS_API, { title });
        window.location.href = album.url;
      } catch (err) {
        window.AppAlert.error(err.reason || gettext('Failed to create the album'));
      }
    },

    _askAlbumTitle(value = '') {
      return AppDialog.prompt({
        title: value ? gettext('Rename album') : gettext('New album'),
        message: value ? '' : gettext('Albums gather photos without moving them in Files.'),
        value,
        placeholder: gettext('Summer 2024'),
        okLabel: value ? gettext('Rename') : gettext('Create'),
        okClass: 'btn-module',
        icon: 'book-image',
        iconClass: 'bg-module/15 text-module',
      }).then((title) => (title || '').trim());
    },

    // The albums the photos can go to: every album whose registry offers
    // add_items to the viewer.
    async openAlbumPicker(uuids) {
      if (!uuids || !uuids.length) return;
      const generation = ++this._pickerGeneration;
      this.picker = { open: true, loading: true, busy: false, albums: [], files: uuids.slice() };
      const dialog = document.getElementById('album-picker');
      if (dialog && !dialog.open) dialog.showModal();
      try {
        const albums = await photosJson('GET', ALBUMS_API);
        let allowed = [];
        if (albums.length) {
          const actions = await photosJson('POST', `${ALBUMS_API}/available-actions`, {
            uuids: albums.map((a) => a.uuid),
          });
          allowed = albums.filter((a) => (actions[a.uuid] || []).some((x) => x.id === 'add_items'));
        }
        if (generation !== this._pickerGeneration) return;
        this.picker.albums = allowed;
      } catch (_) {
        if (generation === this._pickerGeneration) window.AppAlert.error(gettext('Failed to load your albums'));
      }
      if (generation === this._pickerGeneration) this.picker.loading = false;
    },

    _closePicker() {
      const dialog = document.getElementById('album-picker');
      if (dialog && dialog.open) dialog.close();
      this.picker.open = false;
    },

    async addToAlbum(album) {
      const files = this.picker.files;
      this.picker.busy = true;
      try {
        // The answer is the items added: a photo already in the album is not one.
        const items = await photosBatch(`${ALBUMS_API}/${album.uuid}/items/batch`, 'add', files);
        this._closePicker();
        this.clearSelection();
        const added = items.length;
        window.AppAlert.success(
          added
            ? interpolate(ngettext(
              'Added %(count)s photo to "%(album)s"', 'Added %(count)s photos to "%(album)s"', added,
            ), { count: added, album: album.title }, true)
            : interpolate(gettext('Already in "%(album)s"'), { album: album.title }, true),
          { duration: 3000 },
        );
        this._refresh(['photos-nav']);
      } catch (err) {
        window.AppAlert.error(err.reason || gettext('Failed to add to the album'));
      }
      this.picker.busy = false;
    },

    async createAlbumFromPicker() {
      const files = this.picker.files;
      this._closePicker();
      const title = await this._askAlbumTitle();
      if (!title) return;
      let album;
      try {
        album = await photosJson('POST', ALBUMS_API, { title });
      } catch (err) {
        window.AppAlert.error(err.reason || gettext('Failed to create the album'));
        return;
      }
      let count;
      try {
        count = (await photosBatch(`${ALBUMS_API}/${album.uuid}/items/batch`, 'add', files)).length;
      } catch (err) {
        if (!err.remaining) {
          await this._dropEmptyAlbum(album, err.reason);
          return;
        }
        // The slices before the refusal went in: the album is kept with them.
        count = (err.answered || []).length;
        this.clearSelection();
        window.AppAlert.warning(interpolate(ngettext(
          'Created "%(album)s" with %(count)s photo; the others could not be added',
          'Created "%(album)s" with %(count)s photos; the others could not be added',
          count,
        ), { album: album.title, count }, true));
        this._refresh(['photos-nav']);
        return;
      }
      this.clearSelection();
      window.AppAlert.success(interpolate(ngettext(
        'Created "%(album)s" with %(count)s photo', 'Created "%(album)s" with %(count)s photos', count,
      ), { album: album.title, count }, true), { duration: 3000 });
      this._refresh(['photos-nav']);
    },

    // An album created for photos none of which went in: left behind, it
    // would come back as a namesake with the next try. `reason` is why they
    // were refused.
    async _dropEmptyAlbum(album, reason) {
      try {
        await photosJson('DELETE', `${ALBUMS_API}/${album.uuid}`);
      } catch (_) {
        window.AppAlert.error(reason || interpolate(
          gettext('Could not add the photos to "%(album)s"'), { album: album.title }, true,
        ));
        this._refresh(['photos-nav']);
        return;
      }
      window.AppAlert.error(reason || gettext('Failed to create the album'));
    },

    async removeFromAlbum(uuids) {
      const uuid = this.albumUuid;
      if (!uuid || !this.albumAllows('remove_items') || !uuids.length) return;
      if (!uuids.every((u) => this._removable(u))) return;
      const files = uuids.slice();
      let removed = files;
      let refused = false;
      let reason = '';
      try {
        await photosBatch(`${ALBUMS_API}/${uuid}/items/batch`, 'remove', files);
      } catch (err) {
        // A refusal past the first thousand: the slices before it went through.
        const left = new Set(err.remaining || files);
        removed = files.filter((u) => !left.has(u));
        refused = true;
        reason = err.reason;
      }
      this._removeTiles(removed);
      this.clearSelection();
      if (refused) {
        // One photo taken out elsewhere refuses its whole slice: the album is
        // read again, so the page shows what it holds and a retry can work.
        window.AppAlert.error(removed.length
          ? interpolate(ngettext(
            'Removed %(count)s photo from the album; the others could not be removed',
            'Removed %(count)s photos from the album; the others could not be removed',
            removed.length,
          ), { count: removed.length }, true)
          : reason || gettext('Failed to remove from the album'));
        this._refresh(['photos-nav', 'photos-content']);
        return;
      }
      window.AppAlert.success(interpolate(ngettext(
        'Removed %(count)s photo from the album', 'Removed %(count)s photos from the album', files.length,
      ), { count: files.length }, true), { duration: 2000 });
      this._refreshCounts();
    },

    async setAlbumCover(fileUuid) {
      const uuid = this.albumUuid;
      if (!uuid || !this.albumAllows('set_cover')) return;
      try {
        await photosJson('PATCH', `${ALBUMS_API}/${uuid}`, { cover: fileUuid });
      } catch (err) {
        window.AppAlert.error(err.reason || gettext('Failed to set the cover'));
        return;
      }
      this._refresh(['photos-nav', 'photos-header']);
    },

    // The album header's menu, under its button.
    openAlbumMenu(anchor) {
      const album = photosCurrentAlbum();
      if (!album) return;
      const rect = anchor.getBoundingClientRect();
      const generation = ++this._ctxGeneration;
      this.albumMenu = { open: true, x: rect.left, y: rect.bottom + 4, actions: null };
      this._albumActionsFor(album.uuid).then((actions) => {
        if (generation !== this._ctxGeneration) return;
        this.albumMenu.actions = actions.filter((a) => ALBUM_MENU_ACTIONS.includes(a.id));
      }).catch(() => {
        if (generation === this._ctxGeneration) this.albumMenu.actions = [];
      });
    },

    async runAlbumAction(action) {
      this.albumMenu.open = false;
      const album = photosCurrentAlbum();
      if (!album) return;
      const url = `${ALBUMS_API}/${album.uuid}`;
      try {
        switch (action.id) {
          case 'rename': {
            const title = await this._askAlbumTitle(album.title);
            if (!title || title === album.title) return;
            await photosJson('PATCH', url, { title });
            this._refresh(['photos-nav', 'photos-header']);
            break;
          }
          case 'edit_description': {
            const description = await AppDialog.prompt({
              title: gettext('Album description'),
              value: album.description || '',
              placeholder: gettext('What these photos are about'),
              okLabel: gettext('Save'),
              okClass: 'btn-module',
              icon: 'align-left',
              iconClass: 'bg-module/15 text-module',
              inputSize: 'textarea',
            });
            if (description === null) return;
            await photosJson('PATCH', url, { description: description.trim() });
            this._refresh(['photos-header']);
            break;
          }
          case 'change_sort': {
            const sortMode = album.sort_mode === 'manual' ? 'capture_date' : 'manual';
            await photosJson('PATCH', url, { sort_mode: sortMode });
            this._refresh(['photos-nav', 'photos-content']);
            break;
          }
          case 'share':
            this.openAlbumShare();
            break;
          case 'download': {
            const a = document.createElement('a');
            a.href = `${ALBUMS_API}/${encodeURIComponent(album.uuid)}/download`;
            a.download = '';
            document.body.appendChild(a);
            a.click();
            a.remove();
            break;
          }
          case 'leave': {
            const ok = await AppDialog.confirm({
              title: gettext('Leave album'),
              message: interpolate(
                gettext('Leave "%(album)s"? The photos you added stay in it.'), { album: album.title }, true,
              ),
              okLabel: gettext('Leave album'),
              okClass: 'btn-error',
              icon: 'log-out',
              iconClass: 'bg-error/10 text-error',
            });
            if (!ok) return;
            await photosJson('POST', `${url}/leave`, {});
            window.location.href = '/photos';
            break;
          }
          case 'delete': {
            const ok = await AppDialog.confirm({
              title: gettext('Delete album'),
              message: interpolate(
                gettext('Delete "%(album)s"? Its photos stay where they are in Files.'), { album: album.title }, true,
              ),
              okLabel: gettext('Delete album'),
              okClass: 'btn-error',
              icon: 'trash-2',
              iconClass: 'bg-error/10 text-error',
            });
            if (!ok) return;
            await photosJson('DELETE', url);
            window.location.href = '/photos';
            break;
          }
        }
      } catch (err) {
        window.AppAlert.error(err.reason || gettext('Failed to update the album'));
      }
    },

    // The album share modal (album_share.js), on the album on screen.
    openAlbumShare() {
      const album = photosCurrentAlbum();
      if (!album || !this.albumAllows('share')) return;
      window.dispatchEvent(new CustomEvent('open-album-share', {
        detail: { uuid: album.uuid, title: album.title },
      }));
    },

    // ── Manual order ────────────────────────────────────
    // Tiles of an album sorted by hand drag onto one another. A drag that
    // starts on a selected tile carries the whole selection, in page order.

    startTileDrag(event, tile) {
      if (!this.albumAllows('reorder')) {
        event.preventDefault();
        return;
      }
      const uuid = tile.dataset.uuid;
      const uuids = this.isSelected(uuid)
        ? this._tileUuids().filter((u) => this.isSelected(u))
        : [uuid];
      this._drag = { uuids };
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('application/x-photos-album-items', uuids.join(','));
    },

    _dropSide(event, tile) {
      const rect = tile.getBoundingClientRect();
      return event.clientX < rect.left + rect.width / 2 ? 'before' : 'after';
    },

    overTileDrag(event, tile) {
      if (!this._drag || this._drag.uuids.includes(tile.dataset.uuid)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
      tile.dataset.dropSide = this._dropSide(event, tile);
    },

    leaveTileDrag(tile) {
      delete tile.dataset.dropSide;
    },

    endTileDrag() {
      this._drag = null;
      document.querySelectorAll('#timeline-grid [data-drop-side]').forEach((el) => {
        delete el.dataset.dropSide;
      });
    },

    async dropTileDrag(event, tile) {
      const drag = this._drag;
      const target = tile.dataset.uuid;
      if (!drag || drag.uuids.includes(target) || !this.albumUuid) return;
      event.preventDefault();
      const side = this._dropSide(event, tile);
      this.endTileDrag();
      // The move takes a thousand photos at a time. Each slice lands right
      // after the one before it, so a selection of any size keeps its order,
      // and the tiles of the slices that went through follow a refusal.
      const done = [];
      let anchor = target;
      try {
        for (const slice of photosBatches(drag.uuids, PHOTOS_BATCH_SIZE)) {
          await photosJson('POST', `${ALBUMS_API}/${this.albumUuid}/items/move`, {
            uuids: slice,
            [side]: anchor,
          });
          done.push(...slice);
          if (side === 'after') anchor = slice[slice.length - 1];
        }
      } catch (err) {
        window.AppAlert.error(err.reason || gettext('Failed to reorder the album'));
      }
      const moved = done.map((u) => this._tile(u)).filter(Boolean);
      if (side === 'before') {
        moved.forEach((el) => tile.before(el));
      } else {
        tile.after(...moved);
      }
    },
  };
};
