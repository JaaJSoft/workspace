// How many items one POST /api/v1/files/available-actions asks about: small
// enough for the first rows of a long listing to be usable before the last.
const ACTIONS_BATCH_SIZE = 200;

const SORT_OPTIONS = [
  { id: 'default', label: gettext('Default') },
  { id: 'name', label: gettext('Name') },
  { id: 'size', label: gettext('Size') },
  { id: 'created', label: gettext('Created') },
  { id: 'modified', label: gettext('Modified') },
  { id: 'favorite', label: gettext('Favorite') },
  { id: 'type', label: gettext('Type') },
];

// The state and verbs behind files/ui/partials/sort_menu.html, shared by the
// listing's Sort popover and the Default sort preference. Methods only, no
// getters: both callers spread it into their component.
window.fileSortMenu = function fileSortMenu() {
  return {
    sortField: 'default',
    sortDir: 'asc',

    // The trash has no favorites: a trashed item cannot be starred.
    sortOptions(withFavorite) {
      return SORT_OPTIONS.filter((option) => withFavorite || option.id !== 'favorite');
    },

    sortLabel() {
      return SORT_OPTIONS.find((option) => option.id === this.sortField)?.label || gettext('Sort');
    },

    sortButtonLabel() {
      return this.sortField === 'default' ? gettext('Sort') : this.sortLabel();
    },

    // Picking the field in use flips the direction, the way a column header does.
    pickSort(field) {
      if (field === this.sortField && field !== 'default') {
        this.sortDir = this.sortDir === 'asc' ? 'desc' : 'asc';
        return;
      }
      this.sortField = field;
    },

    // Mirrors the `max-sm` half of `.popover-sheet`: below 640px a toolbar
    // popover is a modal bottom sheet, so it traps the focus; above, it is an
    // anchored popover the page stays reachable around.
    popoverIsSheet() {
      return window.matchMedia('(max-width: 639px)').matches;
    },
  };
};

const TYPE_FILTERS = {
  files: { label: gettext('Files'), icon: 'file' },
  folders: { label: gettext('Folders'), icon: 'folder' },
  favorites: { label: gettext('Favorites'), icon: 'star' },
};

// The query string a listing's toolbar writes, and what a request adds to
// read a part of the listing (views.LISTING_REQUEST_PARAMS): neither is
// carried from one request to the next.
const LISTING_QUERY = ['q', 'node_type', 'favorite', 'with_tag', 'ordering'];
const LISTING_REQUEST_PARAMS = ['after', 'all', 'until', 'nodes', 'open'];

// The sentinel at the end of the rows a listing has loaded
// (listing_more.html), which appends the next page as it scrolls into view.
// Each page ends with its own, which replaces this one: the observer lives
// and dies with the element it watches.
window.fileListingSentinel = function fileListingSentinel() {
  return {
    loading: false,
    _observer: null,
    _request: null,

    init() {
      // Captured: a method run from the button sees the button as its $el.
      this._sentinel = this.$el;
      if (!('IntersectionObserver' in window)) return;
      this._observer = new IntersectionObserver(
        (entries) => {
          if (entries.some((entry) => entry.isIntersecting)) this.load();
        },
        { root: this.$el.closest('[data-listing-scroll]'), rootMargin: '0px 0px 800px 0px' },
      );
      this._observer.observe(this.$el);
    },

    destroy() {
      if (this._observer) this._observer.disconnect();
    },

    // `all` reads every row left instead of a page. A call while a page is
    // on its way waits for it: the listing then ends with another sentinel,
    // which the caller asks in turn.
    load(all = false) {
      if (this._request) return this._request;
      this.loading = true;
      const url = this._sentinel.dataset.url + (all ? '&all=1' : '');
      this._request = this.$ajax(url, { targets: ['listing-items', 'listing-more'], focus: false })
        .catch(() => {
          // The button stays for a retry; the observer will not fire again
          // while the sentinel sits still in view.
        })
        .finally(() => {
          this.loading = false;
          this._request = null;
        });
      return this._request;
    },
  };
};

window.fileTableControls = function fileTableControls() {
  // Kept out of the reactive state; a folder swap destroys the instance and destroy() drops them.
  const windowListeners = [];
  const listenOnWindow = (type, handler) => {
    window.addEventListener(type, handler);
    windowListeners.push([type, handler]);
  };
  let shortcutHandler = null;

  return {
    ...window.fileSortMenu(),
    storageKey: 'fileTableControls:v4',
    // The toolbar's controls, read from the listing's address on init and
    // written back to it: the server filters and sorts (_queryChanged).
    searchQuery: '',
    typeFilter: 'all',
    tagFilter: [],
    // What the whole listing holds, beyond the rows loaded: the footer says
    // it again with every answer (_readSummary).
    listingTotal: 0,
    listingHasTags: false,
    // Whether rows come after the loaded ones, and how many are loaded: the
    // select-all checkbox reads both.
    hasMore: false,
    loadedCount: 0,
    columns: [
      { id: 'select', label: pgettext('table column', 'Select'), required: false },
      { id: 'icon', label: gettext('Type'), required: true },
      { id: 'name', label: gettext('Name'), required: true },
      { id: 'favorite', label: gettext('Fav'), required: false },
      { id: 'tags', label: gettext('Tags'), required: false },
      { id: 'size', label: gettext('Size'), required: false },
      { id: 'created', label: gettext('Created'), required: false },
      { id: 'modified', label: gettext('Modified'), required: false },
      { id: 'actions', label: gettext('Actions'), required: false }
    ],
    defaultColumnOrder: ['select', 'icon', 'name', 'favorite', 'tags', 'size', 'created', 'modified', 'actions'],
    defaultColumnVisibility: {
      select: true,
      icon: true,
      name: true,
      favorite: true,
      tags: true,
      size: true,
      created: false,
      modified: true,
      actions: true
    },
    columnOrder: ['select', 'icon', 'name', 'favorite', 'tags', 'size', 'created', 'modified', 'actions'],
    columnVisibility: {
      select: true,
      icon: true,
      name: true,
      favorite: true,
      tags: true,
      size: true,
      created: false,
      modified: true,
      actions: true
    },
    table: null,
    tbody: null,
    ready: false,
    _initializing: true,
    _saveTimer: null,

    // Selection state
    selectedUuids: new Set(),
    lastSelectedUuid: null, // Track last selected item for shift-click range selection

    // Hovered row (for shortcuts when nothing is selected)
    hoveredUuid: null,

    // Clipboard state
    hasClipboardItems: false,

    // Actions state (fetched from API, keyed by UUID)
    actionsMap: {},
    actionsLoading: false,

    // Bulk actions (computed from actionsMap intersection)
    bulkActions: [],

    // Plain method, not an ES getter: fileTableWithView() merges its mixins
    // with object spread, which invokes getters once at spread time and
    // freezes their value. Methods survive the spread.
    orderedColumns() {
      return this.columnOrder
        .map((id) => this.columns.find((col) => col.id === id))
        .filter(Boolean);
    },

    init() {
      // A listing is rendered in one view mode: rows in a <table> for the
      // list, cards in a grid for the mosaic. Both carry the same data-*
      // attributes, so counts and selection read either; only column layout
      // is table work.
      // Captured here: a method run from an item's own expression sees that
      // item as its `$el`, not this root.
      this._root = this.$el;
      this._scroller = this._root.querySelector('[data-listing-scroll]');
      this._readQuery();
      this._readSummary(this._root.querySelector('#listing-footer'));
      this._itemsByUuid = new Map();
      this._paintedSelection = new Set();
      this._placing = new Set();
      this._bindBody();
      this.ready = true;
      this._reindex();
      this.applyColumns();
      const kept = this._takeKeptState();
      if (kept) {
        this._applyKeptState(kept);
        // Before the watcher below exists: painted here, once.
        this._paintSelection();
      }
      this._initializing = false;

      for (const key of ['searchQuery', 'typeFilter', 'tagFilter', 'sortField', 'sortDir']) {
        this.$watch(key, () => this._queryChanged());
      }

      // Clear selection after bulk actions
      listenOnWindow('clear-file-selection', () => {
        this.clearSelection();
      });

      // Track clipboard state
      listenOnWindow('clipboard-changed', () => {
        this.hasClipboardItems = window.fileClipboard.hasItems();
      });
      this.hasClipboardItems = window.fileClipboard.hasItems();

      this.$watch('selectedUuids', () => {
        this._paintSelection();
        this._computeBulkActions();
        this._keepState();
      });
      this._keepState();
      if (this._scroller) {
        this._scroller.addEventListener('scroll', () => this._keepScroll(), { passive: true });
      }

      this.fetchActions();

      // Keyboard shortcuts (single listener - remove previous on re-init)
      if (window._fileShortcutHandler) {
        window.removeEventListener('keydown', window._fileShortcutHandler);
      }
      shortcutHandler = (e) => this._handleKeyboardShortcut(e);
      window._fileShortcutHandler = shortcutHandler;
      window.addEventListener('keydown', shortcutHandler);
    },

    destroy() {
      for (const [type, handler] of windowListeners.splice(0)) {
        window.removeEventListener(type, handler);
      }
      // The next listing may have installed its own handler already.
      if (shortcutHandler && window._fileShortcutHandler === shortcutHandler) {
        window.removeEventListener('keydown', shortcutHandler);
        window._fileShortcutHandler = null;
      }
      shortcutHandler = null;
    },

    // --- Item events, delegated -------------------------------------------
    // Rows and cards carry no listener of their own: the listing container
    // (folder_content.html) forwards its events here, and the item is the
    // closest [data-uuid]. Binding a dozen listeners per item cost a large
    // folder seconds before it could be used.

    _eventElement(event) {
      const target = event.target;
      return target instanceof Element ? target : target?.parentElement || null;
    },

    _eventItem(event) {
      return this._eventElement(event)?.closest('[data-uuid]') || null;
    },

    _itemData(item) {
      const uuid = item.dataset.uuid;
      return {
        uuid,
        name: item.dataset.displayName || '',
        nodeType: item.dataset.nodeType || 'file',
        fileType: item.dataset.fileType || '',
        actions: this.actionsMap[uuid] || [],
        // A shortcut's target, rendered only when the shortcut opens it.
        opens: item.dataset.opens || '',
        targetUuid: item.dataset.targetUuid || '',
        targetName: item.dataset.targetName || '',
        targetFileType: item.dataset.targetFileType || '',
      };
    },

    onListingClick(event, inTrash) {
      const target = this._eventElement(event);
      const item = target?.closest('[data-uuid]');
      if (!item) return;
      const uuid = item.dataset.uuid;

      if (target.closest('input[data-select-item]')) {
        this.toggleRowSelection(uuid, event.shiftKey);
        return;
      }
      const control = target.closest('[data-item-control]');
      if (control) {
        if (control.dataset.itemControl === 'favorite') {
          this.toggleFavorite(uuid, item.dataset.favorite === '1');
        } else if (control.dataset.itemControl === 'menu') {
          this.openContextMenu(event, this._itemData(item));
        }
        return;
      }

      if (target.closest('a, button, input, select, textarea, label, [data-stop-row-click]')) {
        return;
      }
      // With a selection under way, a click extends it instead of opening,
      // whether or not the item could be opened.
      if (this.selectedUuids.size > 0) {
        this.toggleRowSelection(uuid, event.shiftKey);
        return;
      }
      if (item.dataset.nodeType === 'shortcut') {
        if (!inTrash) window.fileActions.openShortcutTarget(this._itemData(item));
        return;
      }
      const isFolder = item.dataset.nodeType === 'folder';
      // A trashed folder has no listing to open; a trashed file opens in the
      // viewer, read-only.
      if (isFolder ? inTrash : item.dataset.viewable !== '1') return;
      if (isFolder) {
        window.folderNav.navigateTo(`/files/${uuid}`);
        return;
      }
      window.dispatchEvent(new CustomEvent('open-file-viewer', {
        detail: { uuid, name: item.dataset.displayName || '', type: item.dataset.fileType || '' }
      }));
    },

    onListingContextMenu(event, inTrash) {
      const item = this._eventItem(event);
      if (item) {
        this.openContextMenu(event, this._itemData(item));
      } else if (!inTrash) {
        this.openBackgroundContextMenu(event);
      }
    },

    // The hovered item is the keyboard shortcuts' target when nothing is
    // selected.
    onListingPointerOver(event) {
      const item = this._eventItem(event);
      if (item && this.hoveredUuid !== item.dataset.uuid) {
        this.hoveredUuid = item.dataset.uuid;
      }
    },

    onListingPointerOut(event) {
      const item = this._eventItem(event);
      if (!item || item.contains(event.relatedTarget)) return;
      // A dialog the item opened (rename, delete) still acts on it.
      if (document.querySelector('dialog[open]')) return;
      if (this.hoveredUuid === item.dataset.uuid) this.hoveredUuid = null;
    },

    onListingDragStart(event) {
      const item = this._eventItem(event);
      if (!item) return;
      this.onNodeDragStart(event, item.dataset.uuid, item.dataset.displayName || '', item.dataset.nodeType || 'file');
    },

    // A file is offered for a drag once the registry allows it a cut. A
    // folder is draggable from the server: pinning it needs no cut.
    _paintDraggable(actionsByUuid) {
      for (const [uuid, actions] of Object.entries(actionsByUuid)) {
        const item = this._itemsByUuid?.get(uuid);
        if (!item || item.dataset.nodeType !== 'file') continue;
        if (actions.some((a) => a.id === 'cut')) {
          item.setAttribute('draggable', 'true');
        } else {
          item.removeAttribute('draggable');
        }
      }
    },

    openContextMenu(event, nodeData) {
      event.preventDefault();

      // Selection-aware dispatch:
      //   - right-clicked file IS in a multi-selection -> menu acts on the
      //     whole selection (replace actions with the bulk-action intersection
      //     and attach selectionUuids so the menu dispatches bulk events).
      //   - right-clicked file is NOT in the current selection -> standard OS
      //     behavior: replace the selection with just that one file.
      if (this.selectedUuids.has(nodeData.uuid)) {
        if (this.selectedUuids.size > 1) {
          const uuids = this.getSelectedUuids();
          nodeData = {
            ...nodeData,
            selectionUuids: uuids,
            actions: this._buildSelectionActions(uuids),
          };
        }
      } else if (this.selectedUuids.size > 0) {
        this.selectedUuids = new Set([nodeData.uuid]);
        this.lastSelectedUuid = nodeData.uuid;
      }

      window.dispatchEvent(new CustomEvent('open-context-menu', {
        detail: { event, nodeData }
      }));
    },

    // Intersection of bulk-capable actions across all selected files,
    // sorted in the same category order the bulk toolbar uses. Toggle
    // actions get an extra `_bulkAdd` flag baked in so the context menu
    // can dispatch the right direction without re-reading actionsMap.
    _buildSelectionActions(uuids) {
      const lists = uuids.map(uuid => this.actionsMap[uuid] || []);
      if (lists.some(l => l.length === 0)) return [];

      let common = lists[0].filter(a => a.bulk);
      for (let i = 1; i < lists.length; i++) {
        const ids = new Set(lists[i].filter(a => a.bulk).map(a => a.id));
        common = common.filter(a => ids.has(a.id));
        if (common.length === 0) break;
      }

      const catOrder = ['transfer', 'organize', 'edit', 'danger', 'trash'];
      const sorted = common.slice().sort(
        (a, b) => catOrder.indexOf(a.category) - catOrder.indexOf(b.category)
      );

      const allHaveState = (actionId, key) => uuids.every(uuid => {
        const a = (this.actionsMap[uuid] || []).find(x => x.id === actionId);
        return a && a.state && a.state[key];
      });

      return sorted.map(action => {
        if (action.id === 'toggle_favorite') {
          return { ...action, _bulkAdd: !allHaveState('toggle_favorite', 'is_favorite') };
        }
        if (action.id === 'toggle_pin') {
          return { ...action, _bulkAdd: !allHaveState('toggle_pin', 'is_pinned') };
        }
        if (action.id === 'toggle_sensitive') {
          return { ...action, _bulkAdd: !allHaveState('toggle_sensitive', 'is_sensitive') };
        }
        return action;
      });
    },

    // Only reached off any item (onListingContextMenu); a control keeps the
    // browser's own menu.
    openBackgroundContextMenu(event) {
      if (event.target.closest('button, a, input, select, textarea')) return;

      event.preventDefault();
      // Dispatch event for background context menu
      window.dispatchEvent(new CustomEvent('open-background-context-menu', {
        detail: { event }
      }));
    },

    // Selection methods
    // Items show their selection through a data-selected attribute set here,
    // not through a binding per item: every binding reading selectedUuids
    // re-ran on each click, for every item of the listing.
    _paintSelection() {
      const selected = this.selectedUuids;
      const painted = this._paintedSelection;
      for (const uuid of painted) {
        if (!selected.has(uuid)) this._paintItemSelection(uuid, false);
      }
      for (const uuid of selected) {
        if (!painted.has(uuid)) this._paintItemSelection(uuid, true);
      }
      this._paintedSelection = new Set(selected);
    },

    _paintItemSelection(uuid, selected) {
      const item = this._itemsByUuid.get(uuid);
      if (!item) return;
      item.toggleAttribute('data-selected', selected);
      const checkbox = item.querySelector('input[data-select-item]');
      if (checkbox) checkbox.checked = selected;
    },

    // --- The listing, read from the server ----------------------------------
    // The server filters, sorts and pages the listing. The page holds the
    // rows it has loaded in #listing-items: a first page, then one more each
    // time the sentinel at their end (#listing-more) scrolls into view. The
    // toolbar writes its controls into the address and has the body rendered
    // again; a change to the listing renders again the rows it touches.

    // The toolbar's controls as the address set them (views._listing_state).
    _readQuery() {
      const el = document.getElementById('listing-state-data');
      let state = {};
      try { state = el ? JSON.parse(el.textContent) : {}; } catch (e) { state = {}; }
      this.searchQuery = state.q || '';
      this.typeFilter = state.type || 'all';
      this.tagFilter = Array.isArray(state.tags) ? state.tags : [];
      this.sortField = state.sort || 'default';
      this.sortDir = state.dir === 'desc' ? 'desc' : 'asc';
    },

    _ordering() {
      if (this.sortField === 'default') return 'default';
      return (this.sortDir === 'desc' ? '-' : '') + this.sortField;
    },

    // The ordering the server applies when the address names none.
    _defaultOrdering() {
      const prefs = window._filePrefsCache || {};
      const field = prefs.defaultSort || 'default';
      if (field === 'default') return 'default';
      return (prefs.defaultSortDir === 'desc' ? '-' : '') + field;
    },

    // The address of the listing as the toolbar has it: the view's own
    // parameters (a tag, Favorites...) and the file the viewer shows kept,
    // the toolbar's written again.
    _addressUrl() {
      const url = new URL(window.location.href);
      for (const key of LISTING_QUERY) url.searchParams.delete(key);
      const query = (this.searchQuery || '').trim();
      if (query) url.searchParams.set('q', query);
      if (this.typeFilter === 'files') url.searchParams.set('node_type', 'file');
      if (this.typeFilter === 'folders') url.searchParams.set('node_type', 'folder');
      if (this.typeFilter === 'favorites') url.searchParams.set('favorite', 'true');
      for (const tag of this.tagFilter) url.searchParams.append('with_tag', tag);
      const ordering = this._ordering();
      if (ordering !== this._defaultOrdering()) url.searchParams.set('ordering', ordering);
      return url;
    },

    // The URL a request for (a part of) the listing goes to.
    _listingUrl(params = {}) {
      const url = new URL(window.location.href);
      for (const key of LISTING_REQUEST_PARAMS) url.searchParams.delete(key);
      for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
      return url.pathname + url.search;
    },

    // Several controls change in one go (Clear filters): one request.
    _queryChanged() {
      if (this._initializing || this._queryQueued) return;
      this._queryQueued = true;
      queueMicrotask(() => {
        this._queryQueued = false;
        const url = this._addressUrl();
        if (url.href === window.location.href) return;
        window.navHistory.replace(url.pathname + url.search, window.navHistory.state());
        this._renderBody({}, { toTop: true });
      });
    },

    // Render the listing's body and footer again from the server.
    async _renderBody(params = {}, { toTop = false } = {}) {
      try {
        await this.$ajax(this._listingUrl(params), { targets: ['listing-body', 'listing-footer'], focus: false });
      } catch {
        // Offline: the listing is rendered again when the stream reconnects.
        return;
      }
      if (toTop && this._scroller) this._scroller.scrollTop = 0;
    },

    // The whole listing changed, or more of it than a few items: its rows
    // are rendered again, as many as the page had loaded, so what was
    // scrolled stays in place.
    reloadListing() {
      const more = this._root.querySelector('#listing-more');
      const cursor = more?.dataset.cursor || more?.dataset.end;
      this._renderBody(cursor ? { until: cursor } : {});
    },

    // `refresh-listing`: the listing changed. With the uuids of the nodes it
    // changed (created, renamed, starred, moved out...), only those are
    // placed again; without, its rows are rendered again.
    onListingChanged(detail) {
      if (detail && Array.isArray(detail.uuids)) {
        this.refreshItems(detail.uuids);
      } else {
        this.reloadListing();
      }
    },

    // The cursor ending the loaded rows while more come after them: a node
    // changed past it waits for its page. Never the end of a listing every
    // page of which is in, or a node sorted past its last row would be left
    // out instead of landing after it.
    _moreCursor() {
      return this._root.querySelector('#listing-more[data-cursor]')?.dataset.cursor || '';
    },

    // Every row of the listing, read before selecting them all.
    async loadAll() {
      let more = this._root.querySelector('#listing-more[data-url]');
      while (more) {
        await window.Alpine.$data(more).load(true);
        const next = this._root.querySelector('#listing-more[data-url]');
        // A request that failed leaves the same sentinel: stop there.
        if (next === more) return;
        more = next;
      }
    },

    // alpine-ajax merged part of the listing (ajax:merged on the root).
    onListingMerged(target) {
      switch (target?.id) {
        case 'listing-body': {
          this._bindBody();
          this._rowsChanged();
          const header = this.table?.querySelector('thead tr');
          if (header) this.applyRowColumns(header);
          break;
        }
        case 'listing-items':
          this._rowsChanged();
          break;
        case 'listing-more':
          this._readMore();
          break;
        case 'listing-footer':
          this._readSummary(target);
          break;
        case 'listing-incoming':
          // Once Alpine has bound what came in: a card moved before that
          // would count as moved, never as added, and stay unbound.
          setTimeout(() => this._placeIncoming(target));
          break;
      }
    },

    _bindBody() {
      const body = this._root.querySelector('#listing-body');
      this._items = body?.querySelector('#listing-items') || null;
      this.table = body?.querySelector('table') || null;
      this.tbody = this.table ? this._items : null;
      if (this.table && !this._columnsReady) {
        this._columnsReady = true;
        this.initStorageKey();
        this.loadState();
        this.pruneMissingColumns();
      }
      this._readMore();
    },

    _readMore() {
      this.hasMore = !!this._root.querySelector('#listing-more[data-url]');
    },

    // What the footer says of the whole listing (listing_footer.html).
    _readSummary(footer) {
      if (!footer) return;
      this.listingTotal = parseInt(footer.dataset.total || '0', 10) || 0;
      const hasTags = footer.dataset.hasTags === '1';
      if (hasTags !== this.listingHasTags) {
        this.listingHasTags = hasTags;
        if (this.ready) this.applyColumnVisibility();
      }
    },

    // The listing's rows changed: index them again and give the new ones
    // the state the listing paints on its items.
    _rowsChanged() {
      const previous = this._itemsByUuid;
      const fresh = this._reindex();
      for (const item of fresh) this._adoptItem(item, previous.get(item.dataset.uuid));
      if (fresh.length) this.fetchActions(fresh.map((item) => item.dataset.uuid));
    },

    // The rows the listing holds, by uuid. Returns the elements it did not
    // hold before. An item twice - a page and an in-place refresh crossing -
    // keeps its first element. The selection keeps only what is still held.
    _reindex() {
      const items = this._items ? Array.from(this._items.children) : [];
      const previous = this._itemsByUuid;
      const indexed = new Map();
      const fresh = [];
      for (const item of items) {
        const uuid = item.dataset.uuid;
        if (!uuid) continue;
        if (indexed.has(uuid)) {
          item.remove();
          continue;
        }
        indexed.set(uuid, item);
        if (previous.get(uuid) !== item) fresh.push(item);
      }
      this._itemsByUuid = indexed;
      this.loadedCount = indexed.size;
      const held = Array.from(this.selectedUuids).filter((uuid) => indexed.has(uuid));
      if (held.length !== this.selectedUuids.size) {
        this.selectedUuids = new Set(held);
        if (!indexed.has(this.lastSelectedUuid)) this.lastSelectedUuid = null;
      }
      return fresh;
    },

    // An item the server rendered takes over the state the listing paints:
    // the selection, the busy mark of an action running on it, whether it
    // drags, and its cells in the table's order.
    _adoptItem(item, previous) {
      const uuid = item.dataset.uuid;
      // alpine-ajax stamps the request an element came from, and requests
      // made from inside it start there: this one is not a page.
      delete item.dataset.source;
      if (this.selectedUuids.has(uuid)) this._paintItemSelection(uuid, true);
      if (previous) item.toggleAttribute('data-busy', previous.hasAttribute('data-busy'));
      if (this.actionsMap[uuid]) this._paintDraggable({ [uuid]: this.actionsMap[uuid] });
      if (this.tbody) this.applyRowColumns(item);
    },

    // --- A few items, rendered again in place ------------------------------
    // A push or an action names the items that changed. Each is rendered
    // again with the item listed before it (listing_nodes.html) and put
    // right after that one, or left out when the listing no longer holds it
    // among the loaded rows; the rest of the listing is neither rendered
    // nor bound again. The batch that cannot be placed this way - more
    // items than one request may name, rows the server and the page see
    // differently - renders the listing again instead.

    // Items a push says changed: only those the page holds, since a push
    // names files of every listing.
    refreshHeldItems(uuids) {
      this.refreshItems(uuids.filter((uuid) => this._itemsByUuid.has(uuid)));
    },

    async refreshItems(uuids) {
      if (!uuids || uuids.length === 0) return;
      // Asked again with every batch until one lands: a request on its way
      // is superseded by the next one, which alpine-ajax keeps alone.
      for (const uuid of uuids) this._placing.add(uuid);
      const asked = Array.from(this._placing);
      const limit = parseInt(this._root.dataset.nodesRefreshLimit, 10);
      if (asked.length > limit) {
        this._placing.clear();
        this.reloadListing();
        return;
      }
      const params = { nodes: asked.join(',') };
      const cursor = this._moreCursor();
      if (cursor) params.until = cursor;
      try {
        await this.$ajax(this._listingUrl(params), { targets: ['listing-incoming', 'listing-footer'], focus: false });
      } catch {
        // Offline, or a cursor the server no longer reads (the sort changed
        // under it): the listing is rendered again.
        this._placing.clear();
        this.reloadListing();
      }
    },

    // Put the items an answer brought where it says (onListingMerged). The
    // answer settles the nodes its request named, and those alone: another
    // request may have asked for more since, and they wait for its answer.
    // alpine-ajax stamps the merged element with the URL it came from.
    _placeIncoming(incoming) {
      const source = new URL(incoming.dataset.source || '', window.location.href);
      const asked = (source.searchParams.get('nodes') || '').split(',').filter(Boolean);
      for (const uuid of asked) this._placing.delete(uuid);
      const arrived = Array.from(incoming.querySelectorAll('[data-uuid]'));
      // What is not placed must not stay behind, hidden: a second element
      // with the same uuid would answer every lookup of that item.
      const renderAgain = () => {
        incoming.replaceChildren();
        this.reloadListing();
      };
      const items = this._items;
      if (!items) {
        if (arrived.length) renderAgain();
        return;
      }
      // Each item asked for leaves its place: it comes back in its new one,
      // or the listing no longer holds it.
      for (const uuid of asked) this._itemsByUuid.get(uuid)?.remove();
      const placed = new Map();
      for (const item of arrived) {
        const after = item.dataset.after;
        item.removeAttribute('data-after');
        if (!after) {
          items.prepend(item);
        } else {
          const anchor = placed.get(after) || this._itemsByUuid.get(after);
          if (!anchor || anchor.parentElement !== items) {
            renderAgain();
            return;
          }
          anchor.after(item);
        }
        placed.set(item.dataset.uuid, item);
      }
      this._rowsChanged();
      // The empty state, or the next page, is the body's to render.
      if (this._itemsByUuid.size === 0) this.reloadListing();
    },

    toggleRowSelection(uuid, shiftKey = false) {
      // Shift-click: select range from last selected to current
      if (shiftKey && this.lastSelectedUuid && this.lastSelectedUuid !== uuid) {
        // The range runs over the loaded items, in listing order.
        const allUuids = this.visibleItemUuids();

        const startIdx = allUuids.indexOf(this.lastSelectedUuid);
        const endIdx = allUuids.indexOf(uuid);

        if (startIdx !== -1 && endIdx !== -1) {
          const [from, to] = startIdx < endIdx ? [startIdx, endIdx] : [endIdx, startIdx];
          for (let i = from; i <= to; i++) {
            this.selectedUuids.add(allUuids[i]);
          }
          this.lastSelectedUuid = uuid;
          this.selectedUuids = new Set(this.selectedUuids);
          return;
        }
      }

      // Normal toggle
      if (this.selectedUuids.has(uuid)) {
        this.selectedUuids.delete(uuid);
        // If we deselect the last selected, clear it
        if (this.lastSelectedUuid === uuid) {
          this.lastSelectedUuid = null;
        }
      } else {
        this.selectedUuids.add(uuid);
        this.lastSelectedUuid = uuid;
      }
      // Trigger reactivity
      this.selectedUuids = new Set(this.selectedUuids);
    },

    // UUIDs of the loaded items, in listing order.
    visibleItemUuids() {
      return this._items
        ? Array.from(this._items.children).map((el) => el.dataset.uuid).filter(Boolean)
        : [];
    },

    // Selecting everything reads every row first; the listing then holds
    // them all. Selecting the listing by its query instead is a follow-up.
    async toggleSelectAll() {
      if (this.selectAllState() === 'all') {
        this.selectedUuids = new Set();
        return;
      }
      if (this.hasMore) await this.loadAll();
      this.selectedUuids = new Set(this.visibleItemUuids());
    },

    // Plain method, not an ES getter (see orderedColumns above). All only
    // once nothing is left to load.
    selectAllState() {
      void this.loadedCount;
      const visibleUuids = this.visibleItemUuids();
      if (visibleUuids.length === 0) return 'none';

      const selectedCount = visibleUuids.filter(uuid => this.selectedUuids.has(uuid)).length;
      if (selectedCount === 0) return 'none';
      if (selectedCount === visibleUuids.length && !this.hasMore) return 'all';
      return 'partial';
    },

    clearSelection() {
      this.selectedUuids = new Set();
    },

    // --- What a re-render of the same view keeps ---------------------------
    // Rendering the browser again (a view mode switch, a preference, a push
    // the listing could not place) builds this component again from the
    // server's HTML, with as many rows as the page had loaded. The
    // selection and the scroll belong to the view, not to the component:
    // each instance keeps them under its view's URL, and the next instance
    // takes them back when it renders that same view. Rendering another
    // view overwrites them, so navigating starts afresh. The filters and
    // the sort are in the address.

    _listingView() {
      return this._root?.closest('#folder-browser')?.dataset.viewUrl || null;
    },

    _keepState() {
      const view = this._listingView();
      if (!view) return;
      window._fileListingKept = {
        view,
        viewMode: this._root.dataset.viewMode,
        selectedUuids: Array.from(this.selectedUuids),
        lastSelectedUuid: this.lastSelectedUuid,
        scrollTop: this._scroller ? this._scroller.scrollTop : 0,
      };
    },

    _keepScroll() {
      const kept = window._fileListingKept;
      if (kept && kept.view === this._listingView()) kept.scrollTop = this._scroller.scrollTop;
    },

    _takeKeptState() {
      const kept = window._fileListingKept;
      const view = this._listingView();
      return kept && view && kept.view === view ? kept : null;
    },

    // Only the items the new listing still holds: a trashed or moved file
    // drops out of the selection. The scroll only in the same view mode,
    // where an offset still points at the same rows.
    _applyKeptState(kept) {
      const listed = (uuid) => this._itemsByUuid.has(uuid);
      this.selectedUuids = new Set(kept.selectedUuids.filter(listed));
      this.lastSelectedUuid = listed(kept.lastSelectedUuid) ? kept.lastSelectedUuid : null;
      if (this._scroller && kept.viewMode === this._root.dataset.viewMode && kept.scrollTop) {
        this._scroller.scrollTop = kept.scrollTop;
      }
    },

    getSelectedUuids() {
      return Array.from(this.selectedUuids);
    },

    hasAction(uuid, actionId) {
      return (this.actionsMap[uuid] || []).some((a) => a.id === actionId);
    },

    // The rows or cards the listing holds for these uuids, as the items the
    // transfer helpers take.
    itemsFromUuids(uuids) {
      const items = [];
      for (const uuid of uuids) {
        const el = this._itemsByUuid.get(uuid);
        if (!el) continue;
        items.push({
          uuid,
          name: el.dataset.displayName || '',
          nodeType: el.dataset.nodeType || 'file',
          element: el,
        });
      }
      return items;
    },

    // The folder this listing shows, null for the root, undefined when the
    // listing is not a folder (favorites, recent, a tag, shared with me).
    listingFolder() {
      const browser = document.getElementById('folder-browser');
      if (!browser || browser.dataset.folderListing !== '1') return undefined;
      return browser.dataset.folder || null;
    },

    // A row or card starts a drag. Grabbing a selected item carries the
    // whole selection; a folder additionally offers the sidebar pin. The
    // move payload is only attached when every item can be cut - the
    // registry decides, the drop targets refuse the rest.
    onNodeDragStart(event, uuid, name, nodeType) {
      const dt = event.dataTransfer;
      if (nodeType === 'folder') {
        dt.setData('application/x-pin-folder', JSON.stringify({ uuid, name }));
      }
      const uuids = this.selectedUuids.has(uuid) ? this.getSelectedUuids() : [uuid];
      const items = this.itemsFromUuids(uuids);
      const movable = items.length > 0 && items.every((item) => this.hasAction(item.uuid, 'cut'));
      if (!movable && nodeType !== 'folder') {
        event.preventDefault();
        return;
      }
      // The pin zone asks for 'copy', a folder target for 'move': both have
      // to be members of what the source allows.
      dt.effectAllowed = movable ? 'copyMove' : 'copy';
      if (movable) {
        window.fileDragMove.start(
          dt,
          items.map(({ uuid, name, nodeType }) => ({ uuid, name, nodeType })),
          { sourceFolder: this.listingFolder(), sources: items.map((item) => item.element) }
        );
        // The files of the drag also embed into a note they are dropped on,
        // which asks for the 'copy' declared above.
        if (window.fileRefsDrag) {
          window.fileRefsDrag.write(
            dt,
            items.filter((item) => item.nodeType === 'file').map(({ uuid, name }) => ({ uuid, name }))
          );
        }
      }
    },

    getSelectedCount() {
      return this.selectedUuids.size;
    },

    // --- Footer (status bar) helpers ---
    selectedSize() {
      let total = 0;
      for (const uuid of this.selectedUuids) {
        total += parseInt(this._itemsByUuid.get(uuid)?.dataset.size || '0', 10) || 0;
      }
      return total;
    },

    selectionSummaryText() {
      const count = this.selectedUuids.size;
      let text = interpolate(ngettext('%(count)s selected', '%(count)s selected', count), { count }, true);
      const size = this.selectedSize();
      if (size > 0) {
        // formatFileSize is the shared global from common/static/ui/js/filesize.js
        text += ` - ${formatFileSize(size)}`;
      }
      return text;
    },

    // Fetch from the API the actions of the given items, by default every
    // item the listing has loaded, rows and cards alike.
    async fetchActions(uuids = Array.from(this._itemsByUuid.keys())) {
      if (uuids.length === 0) return;

      this.actionsLoading = true;
      try {
        // A long listing asks in slices. Each answer is merged as it lands:
        // a row only needs its own entry, so the first rows are usable while
        // the rest of the listing is still being answered.
        const slices = [];
        for (let i = 0; i < uuids.length; i += ACTIONS_BATCH_SIZE) {
          slices.push(uuids.slice(i, i + ACTIONS_BATCH_SIZE));
        }
        // allSettled: a slice lost to the network must not end the wait for
        // the ones still in flight, nor drop the loading state early.
        await Promise.allSettled(slices.map(async (slice) => {
          const part = await window.fileActions.fetchActions(slice);
          if (!part) return;
          // Merged as each slice lands: an item only needs its own entry, so
          // the first ones are usable while the rest are still answered.
          Object.assign(this.actionsMap, part);
          this._paintDraggable(part);
          this._computeBulkActions();
          if (window.fileDragMove) window.fileDragMove.rememberActions(part);
        }));
      } catch (e) {
        // silent
      } finally {
        this.actionsLoading = false;
      }
    },

    // Compute bulk actions: intersection of actions for all selected UUIDs, filtered to bulk-capable
    _computeBulkActions() {
      const uuids = this.getSelectedUuids();
      if (uuids.length === 0) {
        this.bulkActions = [];
        return;
      }

      const lists = uuids.map(uuid => this.actionsMap[uuid] || []);
      if (lists.some(l => l.length === 0)) {
        this.bulkActions = [];
        return;
      }

      // Start with first file's bulk-capable actions, intersect with the rest
      let common = lists[0].filter(a => a.bulk);
      for (let i = 1; i < lists.length; i++) {
        const ids = new Set(lists[i].filter(a => a.bulk).map(a => a.id));
        common = common.filter(a => ids.has(a.id));
        if (common.length === 0) break;
      }

      const catOrder = ['transfer', 'organize', 'edit', 'danger', 'trash'];
      this.bulkActions = common.sort((a, b) => catOrder.indexOf(a.category) - catOrder.indexOf(b.category));
    },

    executeBulkAction(action) {
      const uuids = this.getSelectedUuids();
      if (uuids.length === 0) return;

      switch (action.id) {
        case 'toggle_favorite': {
          const allFav = uuids.every(uuid => {
            const a = (this.actionsMap[uuid] || []).find(x => x.id === 'toggle_favorite');
            return a && a.state && a.state.is_favorite;
          });
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'favorite', uuids, add: !allFav }
          }));
          break;
        }
        case 'toggle_pin': {
          const allPinned = uuids.every(uuid => {
            const a = (this.actionsMap[uuid] || []).find(x => x.id === 'toggle_pin');
            return a && a.state && a.state.is_pinned;
          });
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'pin', uuids, add: !allPinned }
          }));
          break;
        }
        case 'toggle_sensitive': {
          const allSensitive = uuids.every(uuid => {
            const a = (this.actionsMap[uuid] || []).find(x => x.id === 'toggle_sensitive');
            return a && a.state && a.state.is_sensitive;
          });
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'sensitive', uuids, add: !allSensitive }
          }));
          break;
        }
        case 'download':
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'download', uuids }
          }));
          break;
        case 'cut':
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'cut', uuids }
          }));
          break;
        case 'copy':
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'copy', uuids }
          }));
          break;
        case 'delete':
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'delete', uuids }
          }));
          break;
        case 'restore':
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'restore', uuids }
          }));
          break;
        case 'purge':
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'purge', uuids }
          }));
          break;
      }
    },

    bulkPaste() {
      window.dispatchEvent(new CustomEvent('bulk-action', {
        detail: { action: 'paste' }
      }));
    },

    // --- Keyboard shortcuts ---

    _isInputFocused() {
      const el = document.activeElement;
      if (!el) return false;
      const tag = el.tagName;
      if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
      if (tag === 'INPUT') {
        const type = (el.type || '').toLowerCase();
        // Checkboxes and radios don't accept text - allow shortcuts
        if (type === 'checkbox' || type === 'radio') return false;
        return true;
      }
      if (el.isContentEditable) return true;
      return false;
    },

    _getRowDataByUuid(uuid) {
      if (!uuid) return null;
      const row = this._itemsByUuid.get(uuid);
      return row ? this._itemData(row) : null;
    },

    _nodeHasAction(data, actionId) {
      return data && data.actions && data.actions.some(a => a.id === actionId);
    },

    _getActionState(data, actionId) {
      if (!data || !data.actions) return {};
      const action = data.actions.find(a => a.id === actionId);
      return action && action.state ? action.state : {};
    },

    _handleKeyboardShortcut(e) {
      // Never interfere with events inside open dialogs
      if (e.target.closest('dialog[open]')) return;
      // The viewer covering the listing owns the keys: a Delete there must
      // not reach the row selected or hovered behind it.
      if (document.getElementById('files-main')?.hasAttribute('data-viewer-covered')) return;
      // Skip when typing in text inputs
      if (this._isInputFocused()) return;

      const ctrl = e.ctrlKey || e.metaKey;
      const key = e.key;

      // Alt+Up to the parent folder (Alt+Left/Right are the browser's own
      // back and forward). Before any selection/hover checks.
      if (e.altKey && key === 'ArrowUp') {
        e.preventDefault();
        const parentUrl = document.getElementById('folder-browser')?.dataset.parentUrl;
        if (parentUrl) window.folderNav.navigateTo(parentUrl);
        return;
      }

      const count = this.getSelectedCount();

      // Determine target: selection takes priority, then hovered row
      const useHover = count === 0 && this.hoveredUuid;

      // --- Shortcuts that don't require any target ---

      // Ctrl+V: Paste
      if (ctrl && key === 'v') {
        if (window.fileClipboard.hasItems()) {
          e.preventDefault();
          window.dispatchEvent(new CustomEvent('folder-action', {
            detail: { action: 'paste' }
          }));
        }
        return;
      }

      // No target at all - nothing to act on
      if (count === 0 && !useHover) return;

      // --- Multi-selection shortcuts (selected items only) ---
      if (count > 1) {
        const uuids = this.getSelectedUuids();

        if (key === 'Delete') {
          e.preventDefault();
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'delete', uuids }
          }));
          return;
        }

        if (ctrl && key === 'x') {
          e.preventDefault();
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'cut', uuids }
          }));
          return;
        }

        if (ctrl && key === 'c') {
          e.preventDefault();
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'copy', uuids }
          }));
          return;
        }

        if ((key === 'f' || key === 'F') && !ctrl) {
          e.preventDefault();
          window.dispatchEvent(new CustomEvent('bulk-action', {
            detail: { action: 'favorite', uuids, add: true }
          }));
          return;
        }

        // No single-item shortcuts for multi-selection
        return;
      }

      // --- Single target: 1 selected item OR hovered item ---
      const targetUuid = useHover ? this.hoveredUuid : this.getSelectedUuids()[0];
      const data = this._getRowDataByUuid(targetUuid);
      if (!data) return;

      // Delete
      if (key === 'Delete' && this._nodeHasAction(data, 'delete')) {
        e.preventDefault();
        window.dispatchEvent(new CustomEvent('file-action', {
          detail: { action: 'delete', uuid: data.uuid, name: data.name, nodeType: data.nodeType }
        }));
        return;
      }

      // Ctrl+X: Cut
      if (ctrl && key === 'x' && this._nodeHasAction(data, 'cut')) {
        e.preventDefault();
        window.dispatchEvent(new CustomEvent('file-action', {
          detail: { action: 'cut', uuid: data.uuid, name: data.name, nodeType: data.nodeType }
        }));
        return;
      }

      // Ctrl+C: Copy
      if (ctrl && key === 'c' && this._nodeHasAction(data, 'copy')) {
        e.preventDefault();
        window.dispatchEvent(new CustomEvent('file-action', {
          detail: { action: 'copy', uuid: data.uuid, name: data.name, nodeType: data.nodeType }
        }));
        return;
      }

      // F: Toggle favorite
      if ((key === 'f' || key === 'F') && !ctrl && this._nodeHasAction(data, 'toggle_favorite')) {
        e.preventDefault();
        const state = this._getActionState(data, 'toggle_favorite');
        window.dispatchEvent(new CustomEvent('file-action', {
          detail: { action: 'toggle_favorite', uuid: data.uuid, state }
        }));
        return;
      }

      // Enter / Space: Open folder or view file
      if (key === 'Enter' || key === ' ') {
        e.preventDefault();
        if (this._nodeHasAction(data, 'open')) {
          window.folderNav.navigateTo(`/files/${data.uuid}`);
        } else if (this._nodeHasAction(data, 'view')) {
          window.dispatchEvent(new CustomEvent('open-file-viewer', {
            detail: { uuid: data.uuid, name: data.name, type: data.fileType }
          }));
        } else if (this._nodeHasAction(data, 'open_target')) {
          window.fileActions.openShortcutTarget(data);
        }
        return;
      }

      // F2: Rename
      if (key === 'F2' && this._nodeHasAction(data, 'rename')) {
        e.preventDefault();
        window.dispatchEvent(new CustomEvent('file-action', {
          detail: { action: 'rename', uuid: data.uuid, name: data.name }
        }));
        return;
      }

      // P: Pin/unpin (folders only)
      if ((key === 'p' || key === 'P') && !ctrl && this._nodeHasAction(data, 'toggle_pin')) {
        e.preventDefault();
        const state = this._getActionState(data, 'toggle_pin');
        window.dispatchEvent(new CustomEvent('file-action', {
          detail: { action: 'toggle_pin', uuid: data.uuid, state }
        }));
        return;
      }

      // Ctrl+I: Properties
      if (ctrl && key === 'i' && this._nodeHasAction(data, 'properties')) {
        e.preventDefault();
        window.dispatchEvent(new CustomEvent('open-properties', {
          detail: { uuid: data.uuid, nodeType: data.nodeType }
        }));
        return;
      }
    },

    initStorageKey() {
      const baseKey = this.storageKey;
      const columns = this.headerColumnIds();
      if (columns.length) {
        this.storageKey = `${baseKey}:${columns.join('|')}`;
      } else {
        this.storageKey = baseKey;
      }
    },

    _applyStateData(data) {
      if (!data) return;
      if (Array.isArray(data.columnOrder)) {
        this.columnOrder = data.columnOrder.slice();
      }
      if (data.columnVisibility && typeof data.columnVisibility === 'object') {
        this.columnVisibility = { ...this.columnVisibility, ...data.columnVisibility };
      }
    },

    // The saved controls are embedded in the page (#table-controls-data),
    // read on the first listing and kept across folder swaps, where a save
    // replaces them. null when the user never saved any.
    _serverState() {
      if (window._tableControlsCache === undefined) {
        let saved = null;
        const el = document.getElementById('table-controls-data');
        if (el) {
          try { saved = JSON.parse(el.textContent); } catch (e) { saved = null; }
        }
        window._tableControlsCache = saved;
      }
      return window._tableControlsCache;
    },

    loadState() {
      try {
        const raw = localStorage.getItem(this.storageKey);
        if (raw) this._applyStateData(JSON.parse(raw));
      } catch (e) { /* ignore */ }

      // The server copy wins over this browser's: it follows the user
      // across devices.
      const saved = this._serverState();
      if (!saved) return;
      this._applyStateData(saved);
      this.pruneMissingColumns();
      this._saveToLocalStorage();
      this._lastSyncedState = JSON.stringify(this._getStatePayload());
    },

    _getStatePayload() {
      return {
        columnOrder: this.columnOrder,
        columnVisibility: this.columnVisibility
      };
    },

    _saveToLocalStorage() {
      try {
        localStorage.setItem(this.storageKey, JSON.stringify(this._getStatePayload()));
      } catch (e) { /* ignore */ }
    },

    saveState() {
      // Always keep localStorage in sync (fast, synchronous)
      this._saveToLocalStorage();
      // Skip server persist during initial load
      if (this._initializing) return;
      // Debounce server persist (500ms) to batch rapid changes
      clearTimeout(this._saveTimer);
      this._saveTimer = setTimeout(() => {
        const payload = this._getStatePayload();
        const serialized = JSON.stringify(payload);
        if (serialized === this._lastSyncedState) return;
        window.saveUserSetting('files', 'table_controls', payload)
          .then(() => { this._lastSyncedState = serialized; window._tableControlsCache = payload; })
          .catch(() => {});
      }, 500);
    },

    // Column ids the rendered header declares; none without a table.
    headerColumnIds() {
      if (!this.table) return [];
      return Array.from(this.table.querySelectorAll('thead th[data-col]'))
        .map((cell) => cell.dataset.col)
        .filter(Boolean);
    },

    pruneMissingColumns() {
      // Without a header there is nothing to compare the saved columns
      // against, and pruning would wipe the list-view preference.
      if (!this.table) return;
      const present = new Set(this.headerColumnIds());
      this.columns = this.columns.filter((col) => present.has(col.id));
      this.columnOrder = this.columnOrder.filter((id) => present.has(id));

      const missing = this.columns
        .map((col) => col.id)
        .filter((id) => !this.columnOrder.includes(id));
      this.columnOrder.push(...missing);

      this.columns.forEach((col) => {
        if (!(col.id in this.columnVisibility)) {
          this.columnVisibility[col.id] = true;
        }
        if (col.required) {
          this.columnVisibility[col.id] = true;
        }
      });
    },

    applyColumns() {
      if (!this.ready) return;
      this.applyColumnVisibility();
      this.applyColumnOrder();
    },

    applyColumnVisibility() {
      if (!this.table) return;
      this.table.querySelectorAll('tr').forEach((row) => this.applyRowColumnVisibility(row));
    },

    applyRowColumnVisibility(row) {
      for (const cell of row.children) {
        const id = cell.dataset.col;
        if (id) cell.style.display = this.isColumnVisible(id) ? '' : 'none';
      }
    },

    // A row rendered by the server comes with every column, in the default
    // order: this gives it the layout the rest of the table has.
    applyRowColumns(row) {
      this.applyRowColumnVisibility(row);
      this.reorderRowCells(row);
    },

    applyColumnOrder() {
      if (!this.table) return;
      const headerRow = this.table.querySelector('thead tr');
      if (headerRow) {
        this.reorderRowCells(headerRow);
      }
      if (!this.tbody) return;
      Array.from(this.tbody.children).forEach((row) => this.reorderRowCells(row));
    },

    reorderRowCells(row) {
      const children = Array.from(row.children);
      const cells = children.filter((cell) => cell.dataset && cell.dataset.col);
      if (!cells.length) return;
      const cellMap = new Map(cells.map((cell) => [cell.dataset.col, cell]));
      const ordered = this.columnOrder.map((id) => cellMap.get(id)).filter(Boolean);
      const moved = new Set(ordered);
      const expected = [...children.filter((cell) => !moved.has(cell)), ...ordered];
      // The server renders the default order: most rows have nothing to move.
      if (expected.every((cell, index) => cell === children[index])) return;
      ordered.forEach((cell) => row.appendChild(cell));
    },

    isColumnVisible(id) {
      const column = this.columns.find((col) => col.id === id);
      if (column && column.required) return true;
      // An empty column is width taken from the names; it comes back with
      // the first tag anywhere in the listing, loaded or not.
      if (id === 'tags' && !this.listingHasTags) return false;
      return this.columnVisibility[id] !== false;
    },

    setColumnVisible(id, visible) {
      const column = this.columns.find((col) => col.id === id);
      if (column && column.required) {
        this.columnVisibility[id] = true;
        return;
      }
      this.columnVisibility[id] = Boolean(visible);
      this.applyColumnVisibility();
      this.saveState();
    },

    moveColumn(id, direction) {
      const index = this.columnOrder.indexOf(id);
      if (index === -1) return;
      const nextIndex = index + direction;
      if (nextIndex < 0 || nextIndex >= this.columnOrder.length) return;
      this.columnOrder.splice(index, 1);
      this.columnOrder.splice(nextIndex, 0, id);
      this.applyColumnOrder();
      this.saveState();
    },

    resetColumns() {
      this.columnOrder = this.defaultColumnOrder.filter((id) => this.columns.some((col) => col.id === id));
      this.columnVisibility = { ...this.defaultColumnVisibility };
      this.columns.forEach((col) => {
        if (!(col.id in this.columnVisibility)) {
          this.columnVisibility[col.id] = true;
        }
        if (col.required) {
          this.columnVisibility[col.id] = true;
        }
      });
      this.applyColumns();
      this.saveState();
    },

    // The name query is left out of the count: the search box shows it.
    activeFilterCount() {
      return (this.typeFilter !== 'all' ? 1 : 0) + this.tagFilter.length;
    },

    hasActiveFilters() {
      return this.activeFilterCount() > 0 || Boolean((this.searchQuery || '').trim());
    },

    clearFilters() {
      this.searchQuery = '';
      this.typeFilter = 'all';
      this.tagFilter = [];
    },

    typeFilterLabel() {
      return TYPE_FILTERS[this.typeFilter]?.label || '';
    },

    typeFilterIcon() {
      return TYPE_FILTERS[this.typeFilter]?.icon || '';
    },

    hasTagFilter(uuid) {
      return this.tagFilter.indexOf(uuid) !== -1;
    },

    toggleTagFilter(uuid) {
      this.tagFilter = this.hasTagFilter(uuid)
        ? this.tagFilter.filter((id) => id !== uuid)
        : [...this.tagFilter, uuid];
    },
  };
};

// --- Combined file table with view toggle ---
window.fileTableWithView = function fileTableWithView() {
  const tableControls = fileTableControls();
  const viewControls = viewToggle();

  const tableInit = tableControls.init;
  const viewInit = viewControls.init;
  const tableDestroy = tableControls.destroy;
  const viewDestroy = viewControls.destroy;

  return {
    ...tableControls,
    ...viewControls,

    init() {
      tableInit.call(this);
      viewInit.call(this);
    },

    destroy() {
      tableDestroy.call(this);
      viewDestroy.call(this);
    },
  };
};

// --- View toggle component ---
window.viewToggle = function viewToggle() {
  let onPreferencesChanged = null;

  return {
    viewMode: 'list',
    mosaicTileSize: 3,
    compactList: false,

    init() {
      // Initialize from user preferences
      const prefs = window.getFilePrefs();
      this.viewMode = prefs.defaultViewMode || 'list';
      this.mosaicTileSize = prefs.mosaicTileSize || 3;
      this.compactList = prefs.compactList === true;

      onPreferencesChanged = (e) => {
        if (e.detail) {
          if (e.detail.defaultViewMode) this.viewMode = e.detail.defaultViewMode;
          if (e.detail.mosaicTileSize) this.mosaicTileSize = e.detail.mosaicTileSize;
          this.compactList = e.detail.compactList === true;
        }
      };
      window.addEventListener('preferences-changed', onPreferencesChanged);
    },

    destroy() {
      if (onPreferencesChanged) window.removeEventListener('preferences-changed', onPreferencesChanged);
      onPreferencesChanged = null;
    },

    // Tile size computed helpers
    tileMinWidth() {
      return { 1: 100, 2: 140, 3: 180, 4: 230, 5: 290 }[this.mosaicTileSize] || 180;
    },
    tileGap() {
      return this.mosaicTileSize <= 2 ? 8 : 16;
    },
    tileIconSize() {
      return { 1: 28, 2: 36, 3: 48, 4: 64, 5: 80 }[this.mosaicTileSize] || 48;
    },
    // A column stretches past its minimum width until the next one fits;
    // the fallback after `auto` is a typical width, not the widest.
    tileImageSizes() {
      return `auto, ${Math.round(this.tileMinWidth() * 1.25)}px`;
    },

    // The listing is rendered in the saved view mode, so switching is a
    // save followed by a re-render; the folder veil covers the round trip.
    async setViewMode(mode) {
      const previous = this.viewMode;
      this.viewMode = mode;
      window.updateFilePrefs({ defaultViewMode: mode });
      if (await window.saveFilePrefs()) {
        window.folderNav.refreshListing(this.$ajax);
        return;
      }
      this.viewMode = previous;
      window.updateFilePrefs({ defaultViewMode: previous });
      window.AppAlert?.error(gettext('Could not switch the view'));
    },

    setMosaicTileSize(size) {
      window.updateFilePrefs({ mosaicTileSize: parseInt(size) });
      window.saveFilePrefs();
    },
  };
};
