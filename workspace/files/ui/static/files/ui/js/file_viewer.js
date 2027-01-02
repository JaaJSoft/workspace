// The Files viewer. fileViewerShellMixin() owns the state, the gallery, the
// history and the keyboard; two presentations spread it:
//   fileViewerInline()  in place of the Files and Photos listings
//                       (file_viewer_inline.html), opened with an
//                       `open-file-viewer` event or a `?open=<uuid>` URL
//   fileViewerModal()   a modal dialog over a page whose items are not
//                       Files rows, chat and task attachments
//                       (file_viewer_modal.html), opened with the event the
//                       page names
// One per page listens. The open event's detail is
// {uuid, name, type, at?, edit?, viewerUrl?, downloadUrl?, isFile?, galleryId?}.
//
// A presentation supplies the hooks:
//   _present()      show the shell; called again while open by gallery steps
//   _dismiss()      hide it, ending in _onClosed()
//   _keysBlocked()  something above the viewer owns the keyboard
//   _onOpened(uuid) optional, after each file starts loading
//   _onShown(panel) optional, once its panel has merged, or failed to (null)
//   _galleryRoot()  optional, the element the gallery pages through
// and may override the configuration fields below (_openEvent, _history,
// _filesItems, _gallery, _viewerUrl, _downloadUrl).
//
// The actions of a Files file come from the registry
// (POST /api/v1/files/available-actions); an item that is not one gets none, and no
// request. The shell stars and unstars the file itself, then raises
// `file-favorite-changed` ({uuid, isFavorite}) for the page to update its
// listing. A shell given `properties` also offers the page's properties
// panel for the file on screen (a button, Ctrl+I): it raises
// `open-properties`, which the page hosting propertiesPanelMixin() answers,
// and `viewer-file-shown` on each file, so an open panel follows the
// gallery (followViewer()). `viewer-closed` says the page is back on screen.
// How many files the filmstrip shows on each side of the one on screen.
const FILMSTRIP_REACH = 12;
// The icon of a file without a thumbnail whose row names no icon (a photo
// tile), by the viewer it opens in.
const FILMSTRIP_VIEWER_ICONS = { image: 'image', video: 'video' };

window.fileViewerShellMixin = function fileViewerShellMixin() {
  return {
    ...viewerPanelMixin(),
    open: false,
    fileUuid: null,
    fileName: '',
    fileType: '',
    // What the header calls the file's format (LOG, JSON), read off the
    // panel's [data-viewer-format] marker; the type until it merges, and
    // for an item whose endpoint names none.
    fileFormat: '',
    // The folder the file sits in, {labels, url, space}, read off the
    // panel's [data-viewer-location] marker; null until it merges, and for
    // an item the Files viewer endpoint does not serve.
    fileLocation: null,
    // Where the download comes from (see _urls).
    downloadUrl: '',
    // Whether the item on screen is a Files file: only then do the action
    // registry and the favorite endpoint know it.
    filesItem: false,
    // Set from the merged panel's marker element (see openFile) rather
    // than the HTTP status: loadViewerPanel goes through $ajax, which
    // does not expose it.
    viewerBlocked: false,
    // The panel follows its file's content by itself ([data-viewer-live],
    // the office editor): reloading it on new content would throw its
    // session out, every time a co-editor's work is saved.
    panelLive: false,
    // An image being rotated and cropped holds the viewer (the image
    // viewer dispatches viewer-editing): an arrow key or a swipe would
    // drop the drawing, and the arrows would cover the crop handles.
    panelEditing: false,
    // Where the panel wants the download to come from instead (an edited
    // image, rendered as shown); null for the raw bytes.
    downloadOverride: null,
    // What the header's "Open in new tab" opens, read off the panel's
    // [data-viewer-new-tab] marker: null until it merges, and for a viewer
    // whose file a tab would show no better (see newTabHref).
    newTabUrl: null,
    canOpenNewTab: false,
    // What the action registry lets the user do on the file on screen; false
    // while it answers. canShowProperties stays false without `properties`.
    canShowProperties: false,
    canFavorite: false,
    isFavorite: false,
    _propertiesEnabled: false,
    _actionsSeq: 0,
    _favoriteBusy: false,
    // Declared rather than assigned on the fly: Alpine writes a property a
    // nested component lacks onto the outermost one, where another
    // component's field of the same name would answer for it.
    _initialized: false,
    _listeners: [],
    // The detail of the last open event. Its URLs and isFile hold for its
    // uuid, and back then forward reopens it when no row names it.
    _opener: null,
    // The `at` and `edit` of the last openFile, for a load started over.
    _openedWith: { at: null, edit: false },
    // How many reads of the gallery the viewer has waited on. The gallery
    // is read off the page, which tells Alpine nothing: whatever counts or
    // steps through it reads this too, so the pager follows a read that
    // changed it.
    _galleryReads: 0,

    // The window event that opens the viewer.
    _openEvent: 'open-file-viewer',
    // Opening adds a ?open entry, so back closes the viewer.
    _history: true,
    // The items are Files files, unless the opener says otherwise (isFile).
    _filesItems: true,
    // How an item reads off the page: the attribute holding its uuid, and
    // those holding its name and type. `row` narrows to the elements that
    // are items, `viewable` to the ones the gallery steps through.
    _gallery: {
      uuid: 'data-uuid',
      name: 'data-display-name',
      type: 'data-file-type',
      row: '[data-node-type="file"]',
      viewable: '[data-viewable="1"]',
    },
    // Where an item's panel and download come from when neither the opener
    // nor its row names them; {uuid} stands for its uuid.
    _viewerUrl: '/files/view/{uuid}',
    _downloadUrl: '/api/v1/files/{uuid}/content',

    _onOpened() {},

    _onShown() {},

    _galleryRoot() {
      return document;
    },

    _row(uuid) {
      const root = this._galleryRoot();
      const gallery = this._gallery;
      return root ? root.querySelector(`[${gallery.uuid}="${uuid}"]${gallery.row}`) : null;
    },

    _item(row) {
      const gallery = this._gallery;
      return {
        uuid: row.getAttribute(gallery.uuid),
        name: row.getAttribute(gallery.name),
        fileType: row.getAttribute(gallery.type),
        // The viewer that opens it, when the listing names one.
        viewer: row.dataset.viewer || '',
        // A row may name the moment a video opens at, in seconds.
        at: row.dataset.at ? Number(row.dataset.at) : null,
        // What the filmstrip draws it with. A photo tile carries its level
        // as data-sensitive, which blurs the tile; a Files row as
        // data-sensitive-level, which blurs nothing: the row holds avatars.
        thumbnail: row.dataset.thumbnail || '',
        icon: row.dataset.icon || FILMSTRIP_VIEWER_ICONS[row.dataset.viewer] || 'file',
        sensitive: Number(row.dataset.sensitiveLevel || row.dataset.sensitive) || 0,
      };
    },

    // The gallery in page order: its viewable items and, where they sit
    // among them, the elements standing for items the page does not hold
    // ([data-gallery-more]), each as {more, count}. The file browser has one
    // after the rows it has loaded (#listing-more); a Photos timeline also
    // has them above its first row and wherever it let rows go. `count` is
    // how many items the element says it stands for (data-gallery-count),
    // 0 when it cannot tell.
    _galleryEntries() {
      void this._galleryReads;
      const root = this._galleryRoot();
      if (!root) return [];
      const gallery = this._gallery;
      const rows = `[${gallery.uuid}]${gallery.row}${gallery.viewable}`;
      return Array.from(root.querySelectorAll(`${rows}, [data-gallery-more]`))
        .filter((el) => el.offsetParent !== null)
        .map((el) => (el.hasAttribute('data-gallery-more')
          ? { more: el, count: Number(el.dataset.galleryCount) || 0 }
          : this._item(el)));
    },

    _getViewableFiles() {
      return this._galleryEntries().filter((entry) => !entry.more);
    },

    // The files the page holds around the one on screen, for the
    // filmstrip: none while it is the only one.
    filmstripItems() {
      const current = this.fileUuid;
      const files = this._getViewableFiles();
      const index = files.findIndex((entry) => entry.uuid === current);
      if (index < 0 || files.length < 2) return [];
      return files.slice(Math.max(0, index - FILMSTRIP_REACH), index + FILMSTRIP_REACH + 1);
    },

    // Brings the file on screen to the middle of the filmstrip.
    centerFilmstrip(strip) {
      const active = strip.querySelector('[data-filmstrip-active]');
      if (!active) return;
      strip.scrollLeft = active.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2;
    },

    // An element of the gallery that cannot tell how many items it stands
    // for, null when there is none: the gallery then holds more than the
    // pager can count.
    _galleryMore() {
      const open = this._galleryEntries()
        .find((entry) => entry.more && !entry.more.hasAttribute('data-gallery-count'));
      return open ? open.more : null;
    },

    // What comes right after the file on screen in the gallery (1), or
    // right before it (-1): an item, an element standing for some, or
    // nothing at either end.
    _neighbour(direction) {
      // Read the reactive uuid before querying the DOM so these bindings
      // re-evaluate when the viewer opens, even if the file list was
      // empty (or not yet swapped in) when Alpine initialized.
      const current = this.fileUuid;
      const entries = this._galleryEntries();
      const index = entries.findIndex((entry) => entry.uuid === current);
      return index < 0 ? undefined : entries[index + direction];
    },

    _hasNext() {
      return !!this._neighbour(1);
    },

    _hasPrev() {
      return !!this._neighbour(-1);
    },

    navigateNext() {
      return this._step(1);
    },

    navigatePrev() {
      return this._step(-1);
    },

    // Steps to the item next to the one on screen. Where the gallery holds
    // items the page does not have, they are read first, until one comes
    // or the read brings nothing. A read takes a while: the step is dropped
    // when the viewer moved to another file, closed or started editing
    // meanwhile, or it would undo that.
    async _step(direction) {
      if (this.panelEditing) return;
      const from = this.fileUuid;
      let read = null;
      let left = 0;
      for (;;) {
        const to = this._neighbour(direction);
        if (!to) return;
        if (!to.more) {
          if (this.viewerPanelHolds().length
              && (!await this.viewerPanelMayLeave() || this.fileUuid !== from)) return;
          this.openFile(to.uuid, to.name, to.fileType, true, to.at);
          return;
        }
        // Still there once read: the read brought nothing, unless the
        // element stands for fewer items than it did. One read only brings
        // so many, and going back they come in from its far end.
        if (to.more === read && to.count >= left) return;
        read = to.more;
        left = to.count;
        await window.Alpine.$data(read).load();
        this._galleryReads += 1;
        if (this.fileUuid !== from || this.panelEditing) return;
      }
    },

    // The place of the file on screen among the gallery's items, counting
    // the ones the page does not hold where they say how many they are;
    // -1 when it is not one of them.
    _currentIndex() {
      const current = this.fileUuid;
      let index = 0;
      for (const entry of this._galleryEntries()) {
        if (!entry.more && entry.uuid === current) return index;
        index += entry.more ? entry.count : 1;
      }
      return -1;
    },

    _totalViewable() {
      void this.fileUuid;
      return this._galleryEntries()
        .reduce((total, entry) => total + (entry.more ? entry.count : 1), 0);
    },

    _openerOf(uuid) {
      return this._opener && this._opener.uuid === uuid ? this._opener : null;
    },

    // The opener (a task attachment, served by projects) or the row (an
    // album shared with the viewer) may name the panel and the download:
    // viewerUrl and downloadUrl, data-viewer-url and data-download-url on
    // the row. An empty download URL means the item may not be downloaded.
    _urls(uuid) {
      const opener = this._openerOf(uuid) || {};
      const row = this._row(uuid);
      const data = row ? row.dataset : {};
      let download = this._downloadUrl.replace('{uuid}', uuid);
      if ('downloadUrl' in data) download = data.downloadUrl;
      if ('downloadUrl' in opener) download = opener.downloadUrl;
      return {
        viewer: opener.viewerUrl || data.viewerUrl || this._viewerUrl.replace('{uuid}', uuid),
        download,
      };
    },

    // `at`, in seconds, starts a video there rather than at its beginning;
    // `edit` opens an image straight into rotate and crop.
    async openFile(uuid, name, fileType, updateUrl = true, at = null, edit = false) {
      const urls = this._urls(uuid);
      const opener = this._openerOf(uuid);
      this._openedWith = { at, edit };
      this.fileUuid = uuid;
      this.fileName = name || gettext('File');
      this.fileType = fileType || '';
      this.fileFormat = this.fileType;
      this.fileLocation = null;
      this.downloadUrl = urls.download;
      this.filesItem = opener && 'isFile' in opener ? !!opener.isFile : this._filesItems;
      this.viewerBlocked = false;
      this.panelLive = false;
      this.panelEditing = false;
      this.downloadOverride = null;
      this.newTabUrl = null;
      const wasOpen = this.open;
      this.open = true;
      this._present();

      // Opening adds an entry, so back closes the viewer; stepping
      // through the gallery only rewrites it.
      if (updateUrl && this._history) {
        const url = new URL(window.location);
        url.searchParams.set('open', uuid);
        if (wasOpen) window.navHistory.replace(url);
        else window.navHistory.push(url);
      }
      this._onOpened(uuid);
      this._loadActions(uuid);

      const viewerUrl = edit ?
        urls.viewer + (urls.viewer.includes('?') ? '&' : '?') + 'edit=1' :
        urls.viewer;
      // Not merged: a later open or a close took the panel over, and what is
      // in it now is not this file's.
      if (!await this.loadViewerPanel(viewerUrl)) {
        if (this.viewerError) this._onShown(null);
        return;
      }
      const panel = document.getElementById(this._viewerPanelId());
      this.viewerBlocked = !!(panel && panel.querySelector('[data-viewer-blocked]'));
      this.panelLive = !!(panel && panel.querySelector('[data-viewer-live]'));
      this.fileLocation = this._readLocation(panel);
      const format = panel && panel.querySelector('[data-viewer-format]');
      if (format) this.fileFormat = format.getAttribute('data-viewer-format') || '';
      this.newTabUrl = this._readNewTab(panel);
      const video = at != null && panel ? panel.querySelector('video') : null;
      // Before the metadata has loaded, this sets where playback starts.
      if (video) video.currentTime = at;
      this._onShown(panel);
    },

    // Every close path funnels here once the shell is hidden. Cancels any
    // in-flight load so a late response cannot mount into the closed
    // viewer, then disposes and empties the panel.
    _onClosed() {
      this.open = false;
      this.teardownViewerPanel();
      this.fileUuid = null;
      this.fileName = '';
      this.fileType = '';
      this.fileFormat = '';
      this.fileLocation = null;
      this.downloadUrl = '';
      this.filesItem = false;
      this.viewerBlocked = false;
      this.panelLive = false;
      this.panelEditing = false;
      this.downloadOverride = null;
      this.newTabUrl = null;
      this.canOpenNewTab = false;
      this.viewerError = null;
      this.canShowProperties = false;
      this.canFavorite = false;
      this.isFavorite = false;
      window.dispatchEvent(new CustomEvent('viewer-closed'));
    },

    _readNewTab(panel) {
      const marker = panel && panel.querySelector('[data-viewer-new-tab]');
      return (marker && marker.getAttribute('data-viewer-new-tab')) || null;
    },

    // The header's "Open in new tab" link, or null to hide it. A Files file
    // also needs the registry's open_new_tab; an attachment has no registry,
    // and the panel the server rendered for it is the answer.
    newTabHref() {
      if (!this.newTabUrl || this.viewerBlocked) return null;
      if (this.filesItem && !this.canOpenNewTab) return null;
      return this.newTabUrl;
    },

    _readLocation(panel) {
      const marker = panel && panel.querySelector('[data-viewer-location]');
      if (!marker) return null;
      let labels;
      try {
        labels = JSON.parse(marker.getAttribute('data-viewer-location'));
      } catch (_) {
        return null;
      }
      if (!Array.isArray(labels) || !labels.length) return null;
      return {
        labels,
        url: marker.getAttribute('data-viewer-location-url') || '',
        space: marker.getAttribute('data-viewer-location-space') || 'personal',
      };
    },

    // The header has one line for it: a deep path keeps its root and the
    // two folders nearest the file, the full one goes in the tooltip.
    locationLabel() {
      const labels = this.fileLocation ? this.fileLocation.labels : [];
      const shown = labels.length > 4 ? [labels[0], '…', ...labels.slice(-2)] : labels;
      return shown.join(' / ');
    },

    locationTitle() {
      const labels = this.fileLocation ? this.fileLocation.labels : [];
      const path = labels.join(' / ');
      return this.fileLocation && this.fileLocation.url
        ? interpolate(gettext('Show in Files: %(path)s'), { path }, true)
        : path;
    },

    async _loadActions(uuid) {
      this.canShowProperties = false;
      this.canFavorite = false;
      this.isFavorite = false;
      this.canOpenNewTab = false;
      const seq = ++this._actionsSeq;
      if (!this.filesItem) return;
      let actions = null;
      try {
        actions = await window.fileActions.fetchActions([uuid]);
      } catch (_) {}
      if (seq !== this._actionsSeq || !this.open || this.fileUuid !== uuid) return;
      const available = (actions && actions[uuid]) || [];
      const favorite = available.find(a => a.id === 'toggle_favorite');
      this.canFavorite = !!favorite;
      this.isFavorite = !!(favorite && favorite.state && favorite.state.is_favorite);
      this.canOpenNewTab = available.some(a => a.id === 'open_new_tab');
      if (!this._propertiesEnabled) return;
      this.canShowProperties = available.some(a => a.id === 'properties');
      window.dispatchEvent(new CustomEvent('viewer-file-shown', {
        detail: { uuid, properties: this.canShowProperties },
      }));
    },

    async toggleFavorite() {
      if (!this.canFavorite || this._favoriteBusy || !this.fileUuid) return;
      const uuid = this.fileUuid;
      const isFavorite = !this.isFavorite;
      this._favoriteBusy = true;
      try {
        await window.fileActions.setFavorite([uuid], isFavorite);
        if (this.fileUuid === uuid) this.isFavorite = isFavorite;
        window.dispatchEvent(new CustomEvent('file-favorite-changed', {
          detail: { uuid, isFavorite },
        }));
      } catch (error) {
        window.AppAlert.error(error.message || gettext('Failed to update favorites'));
      } finally {
        this._favoriteBusy = false;
      }
    },

    // Asking again for the file the panel shows closes it.
    toggleProperties() {
      if (!this.canShowProperties || !this.fileUuid) return;
      window.dispatchEvent(new CustomEvent('open-properties', {
        detail: { uuid: this.fileUuid, nodeType: 'file' },
      }));
    },

    // Runs `go` once the editor in the panel lets its file go: at once
    // when nothing would be lost, else after it saved or the user agreed,
    // provided the viewer still shows the same file. Resolves to whether
    // the file was let go.
    _leaveThen(go) {
      if (!this.viewerPanelHolds().length) {
        go();
        return Promise.resolve(true);
      }
      const uuid = this.fileUuid;
      return this.viewerPanelMayLeave().then((leave) => {
        if (leave && this.fileUuid === uuid) go();
        return leave;
      });
    },

    // Another file of the gallery, picked on the filmstrip.
    showFile(uuid, name, fileType, at) {
      if (uuid === this.fileUuid) return Promise.resolve(false);
      return this._leaveThen(() => this.openFile(uuid, name, fileType, true, at));
    },

    close() {
      return this._leaveThen(() => this._close());
    },

    _close() {
      this._dismiss();
      if (!this._history) return;

      const url = new URL(window.location);
      if (!url.searchParams.has('open')) return;
      url.searchParams.delete('open');
      window.navHistory.returnTo(url);
    },

    handleKeydown(event) {
      if (!this.open || this._keysBlocked()) return;

      if (event.key === 'Escape') {
        this.close();
      }

      if ((event.ctrlKey || event.metaKey) && event.key === 'i' && this.canShowProperties) {
        event.preventDefault();
        this.toggleProperties();
      }

      // Arrow navigation - skip if focus is in an editable element
      if ((event.key === 'ArrowLeft' || event.key === 'ArrowRight') && !event.altKey) {
        const tag = document.activeElement && document.activeElement.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
        if (document.activeElement && document.activeElement.isContentEditable) return;

        event.preventDefault();
        if (event.key === 'ArrowLeft') {
          this.navigatePrev();
        } else {
          this.navigateNext();
        }
      }
    },

    async _openFileFromUuid(fileUuid) {
      if (!isValidUuid(fileUuid)) return;
      // The listing row, or the opener, already says what the request below
      // would answer.
      const row = this._row(fileUuid);
      if (row) {
        const item = this._item(row);
        this.openFile(fileUuid, item.name, item.fileType, false);
        return;
      }
      const opener = this._openerOf(fileUuid);
      if (opener) {
        this.openFile(fileUuid, opener.name, opener.type, false);
        return;
      }
      if (!this._filesItems) return;
      try {
        const response = await fetch('/api/v1/files/' + fileUuid);
        if (response.ok) {
          const fileData = await response.json();
          this.openFile(fileData.uuid, fileData.name, fileData.type, false);
        }
      } catch (err) {
        console.error('Failed to open file from URL:', err);
      }
    },

    _on(target, type, handler) {
      target.addEventListener(type, handler);
      this._listeners.push(() => target.removeEventListener(type, handler));
    },

    // Called by the presentation's init(). `swipeEl` is the element a
    // horizontal swipe steps through the gallery on.
    _listen(swipeEl) {
      // Prevent multiple initializations
      if (this._initialized) {
        return;
      }
      this._initialized = true;
      this._listeners = [];

      this._on(window, 'keydown', (e) => this.handleKeydown(e));
      this._on(window, this._openEvent, (e) => {
        const detail = e.detail;
        this._opener = { ...detail };
        this.openFile(detail.uuid, detail.name, detail.type, true, detail.at, !!detail.edit);
      });

      // The file is the event's own resource (files.file.updated) or the
      // one its lock belongs to (files.lock.released).
      const reloadCurrent = (e) => {
        const uuid = e.detail && (e.detail.uuid || e.detail.file);
        if (this.open && this.fileUuid && uuid === this.fileUuid) {
          this.openFile(this.fileUuid, this.fileName, this.fileType, false);
        }
      };
      // An editor holding unsaved changes is not reloaded over: what it
      // holds would be lost, and its save tells a newer write apart.
      this._on(window, 'sse:files.file.updated', (e) => {
        if (!this.panelLive && !this.viewerPanelHolds().length) reloadCurrent(e);
      });
      // A live panel too: one opened read-only under someone's lock only
      // becomes editable by loading again.
      this._on(window, 'sse:files.lock.released', (e) => {
        if (!this.viewerPanelHolds().length) reloadCurrent(e);
      });
      // The release may have gone by while the stream was down. While the
      // panel loads, its answer may predate it: the same load starts over.
      this._on(window, 'sse:reconnect', () => {
        if (!this.open || this.viewerPanelHolds().length) return;
        if (this.viewerLoading || this.viewerPanelLocked()) {
          const { at, edit } = this._openedWith;
          this.openFile(this.fileUuid, this.fileName, this.fileType, false, at, edit);
        }
      });

      this._listeners.push(window.attachSwipeNavigation(swipeEl, {
        onPrev: () => this.navigatePrev(),
        onNext: () => this.navigateNext(),
      }));

      if (!this._history) return;
      // Back or forward: the viewer follows ?open.
      this._on(window, 'nav:restore', async () => {
        const urlParams = new URLSearchParams(window.location.search);
        const fileUuid = urlParams.get('open');

        if (fileUuid === this.fileUuid || (!fileUuid && !this.open)) return;
        if (this.open && this.viewerPanelHolds().length && !await this.viewerPanelMayLeave()) {
          // Staying: the entry left behind becomes the file's again.
          const url = new URL(window.location);
          url.searchParams.set('open', this.fileUuid);
          window.navHistory.push(url);
          return;
        }
        if (fileUuid) await this._openFileFromUuid(fileUuid);
        else this._dismiss();
      });
    },

    destroy() {
      (this._listeners || []).forEach((off) => off && off());
      this._listeners = [];
    },
  };
};

// The viewer in place of the listing. It covers the element `covers` names,
// marked data-viewer-covered while it does, but left mounted: the scroll
// position and the pages loaded so far are still there on close, and the
// gallery, which pages through the rows in the DOM, still sees them.
//
// An element inside it marked [data-viewer-keep] (a breadcrumb) stays visible
// and live: the viewer starts below it. Everything else covered goes inert,
// so focus and the listing's shortcuts stay off the rows behind, and
// transparent, so what the room left under the kept element would show of
// it (a title) does not peek out. Opacity, not display: none, which would
// drop the layout the gallery and scrollIntoView rely on, nor visibility,
// which children inherit and a transition-all card animates back: the
// focus handed to it on close would land while it is still hidden.
//
// slideshow: true offers the slideshow (viewer_slideshow.js, which the page
// loads first).
//
// Back on the listing, the row's `[data-viewer-focus]` element, if it has
// one, takes the focus: the row's first control may be a checkbox, and an
// input holding the focus mutes the listing's shortcuts.
window.fileViewerInline = function fileViewerInline(options) {
  const coversId = options && options.covers;
  // Kept off the component: Alpine's reactive proxy breaks DOM methods.
  let inerted = [];
  let keptObserver = null;

  const shell = fileViewerShellMixin();
  const slideshow = options && options.slideshow ? window.viewerSlideshowMixin() : {};

  return {
    ...shell,
    ...slideshow,
    slideshowEnabled: !!(options && options.slideshow),
    slideshowPlaying: false,
    slideshowIdle: false,
    _propertiesEnabled: !!(options && options.properties),
    // How far down the kept element pushes the viewer, in px.
    keptHeight: 0,
    // A navigation the editor agreed to is on its way again.
    _navigationApproved: false,

    _covered() {
      return coversId ? document.getElementById(coversId) : null;
    },

    _cover() {
      const covered = this._covered();
      if (!covered) return;
      covered.setAttribute('data-viewer-covered', '');
      const kept = covered.querySelector('[data-viewer-keep]');
      if (kept) {
        for (let node = kept; node !== covered; node = node.parentElement) {
          for (const sibling of node.parentElement.children) {
            if (sibling !== node && !sibling.inert) inerted.push(sibling);
          }
        }
      } else if (!covered.inert) {
        inerted.push(covered);
      }
      inerted.forEach((el) => {
        el.inert = true;
        el.style.opacity = '0';
      });
      this._watchKept(kept, covered);
    },

    _uncover() {
      const covered = this._covered();
      if (covered) covered.removeAttribute('data-viewer-covered');
      inerted.forEach((el) => {
        el.inert = false;
        el.style.removeProperty('opacity');
      });
      inerted = [];
      this._watchKept(null);
    },

    // Measured from the covered element's top: what sits above the kept
    // element (a header's padding) stays uncovered with it, and the same
    // room is left below it, its container's bottom padding. Both are
    // observed, since a breakpoint can change that padding alone.
    _watchKept(kept, covered) {
      if (keptObserver) keptObserver.disconnect();
      keptObserver = null;
      const measure = () => {
        if (!kept) {
          this.keptHeight = 0;
          return;
        }
        const room = parseFloat(getComputedStyle(kept.parentElement).paddingBottom) || 0;
        this.keptHeight = kept.getBoundingClientRect().bottom + room - covered.getBoundingClientRect().top;
      };
      measure();
      if (!kept) return;
      keptObserver = new ResizeObserver(measure);
      keptObserver.observe(kept);
      keptObserver.observe(covered);
    },

    // Focus moves in on opening only, not on each gallery step. It goes to
    // the frame rather than a button: a button focused from script after a
    // click on a row would draw its focus ring.
    _present() {
      const covered = this._covered();
      if (covered && covered.hasAttribute('data-viewer-covered')) return;
      this._cover();
      this.$nextTick(() => this.$refs.frame.focus({ preventScroll: true }));
    },

    handleKeydown(event) {
      if (this.slideshowEnabled && !this._keysBlocked() && this._slideshowKeydown(event)) return;
      shell.handleKeydown.call(this, event);
    },

    _dismiss() {
      if (this.slideshowEnabled) this.stopSlideshow();
      this._uncover();
      const row = this.fileUuid ? this._row(this.fileUuid) : null;
      this._onClosed();
      const target = row && row.querySelector('[data-viewer-focus]');
      if (target) target.focus({ preventScroll: true });
    },

    // The listing is live around the viewer, so a dialog it opened (a
    // rename from the properties panel) takes the keys first.
    _keysBlocked() {
      return !!document.querySelector('dialog[open]');
    },

    // A link or a form that takes the page elsewhere (x-target.push or
    // .replace, a sidebar entry, the kept breadcrumb) waits for the editor
    // in the panel to save or be let go, then is followed again.
    _holdNavigation(event) {
      const el = event.target;
      if (!this.open || this._navigationApproved || !el || !el.attributes) return;
      if (!Array.from(el.attributes).some((a) => /^x-target\.(push|replace)\b/.test(a.name))) return;
      if (!this.viewerPanelHolds().length) return;
      event.preventDefault();
      this.viewerPanelMayLeave().then((leave) => {
        if (!leave || !this.open) return;
        this._navigationApproved = true;
        try {
          if (el.tagName === 'FORM') el.requestSubmit();
          else el.click();
        } finally {
          this._navigationApproved = false;
        }
      });
    },

    // Kept in view behind the viewer: closing lands on it, and the
    // listing's infinite scroll loads what the gallery steps into next.
    _onOpened(uuid) {
      const row = this._row(uuid);
      if (row) row.scrollIntoView({ block: 'nearest' });
    },

    init() {
      // The page around stays clickable: a navigation that drops ?open (a
      // sidebar link, the kept breadcrumb) takes the viewer away with the
      // content it covered, writing no history of its own.
      if (this._initialized) return;
      this._listen(this.$refs.frame);
      if (this.slideshowEnabled) this._listenSlideshow();
      // A back still asking the editor is settled by nav:restore, once answered.
      this._on(window, 'nav:change', () => {
        if (this._viewerLeaveAsked) return;
        if (this.open && !new URLSearchParams(window.location.search).has('open')) {
          this._dismiss();
        }
      });
      // Caught before it is sent, which the swap and the nav:change above
      // come after: by then the editor is gone.
      const holdNavigation = (e) => this._holdNavigation(e);
      document.addEventListener('ajax:before', holdNavigation, true);
      this._listeners.push(() => document.removeEventListener('ajax:before', holdNavigation, true));
      // A refresh swapped the covered listing under the open viewer: the new
      // markup comes in live, and its header is a new element to measure.
      this._on(document, 'ajax:merged', (e) => {
        const covered = this._covered();
        if (!this.open || !covered || !covered.contains(e.target)) return;
        this._uncover();
        this._cover();
      });
      // A link to the page may name the file to open.
      const fileUuid = new URLSearchParams(window.location.search).get('open');
      if (fileUuid) return this._openFileFromUuid(fileUuid);
    },
  };
};

// The viewer in a modal dialog, for a page whose items are not Files rows
// (file_viewer_modal.html). Options:
//   event        the window event that opens it
//   gallery      the id of the element prev/next step through, unless the
//                opener names another (galleryId); none when empty. An item
//                in it carries data-attachment-uuid, data-attachment-name and
//                data-attachment-type.
//   viewerUrl, downloadUrl
//                where an item's panel and download come from, {uuid}
//                standing for its uuid; Files' own when empty
//   files        the items are Files files, unless the opener says
//                otherwise (isFile)
//   history      opening adds a ?open entry, so back closes the modal, and
//                back then forward reopens the item. A link carrying ?open
//                opens nothing: the page lays its items out after the modal
//                starts.
//
// The dialog is modal, so the page under it is inert: its shortcuts and its
// focus stay off what the modal covers, and the focus goes back where it was
// on close.
window.fileViewerModal = function fileViewerModal(options) {
  const opts = options || {};
  const config = {
    _openEvent: opts.event,
    _history: !!opts.history,
    _filesItems: !!opts.files,
    _gallery: {
      uuid: 'data-attachment-uuid',
      name: 'data-attachment-name',
      type: 'data-attachment-type',
      row: '',
      viewable: '',
    },
  };
  if (opts.viewerUrl) config._viewerUrl = opts.viewerUrl;
  if (opts.downloadUrl) config._downloadUrl = opts.downloadUrl;

  return {
    ...fileViewerShellMixin(),
    ...config,

    _galleryRoot() {
      const id = (this._opener && this._opener.galleryId) || opts.gallery;
      return id ? document.getElementById(id) : null;
    },

    // A page that already holds a viewer panel (the notes editor) gives
    // the modal's its own id.
    _viewerPanelId() {
      return opts.panel || 'viewer-panel';
    },

    // Gallery steps open over the open dialog: the current spec makes
    // showModal() a no-op there, but older engines throw.
    _present() {
      if (!this.$refs.dialog.open) this.$refs.dialog.showModal();
    },

    _dismiss() {
      if (this.$refs.dialog.open) this.$refs.dialog.close();
      this._onClosed();
    },

    // Escape and the backdrop go through close(), which asks the editor
    // first (the template cancels the dialog's own). A close the browser
    // forces anyway (a second Escape) lands here a task later, after a
    // reopen when one came in between: an editor that keeps the file shows
    // the dialog again.
    _onDialogClose() {
      if (!this.open || this.$refs.dialog.open) return;
      this._leaveThen(() => this._close()).then((left) => {
        if (!left && this.open && !this.$refs.dialog.open) this.$refs.dialog.showModal();
      });
    },

    // A dialog opened from the panel (a prompt) sits above the modal.
    _keysBlocked() {
      return Array.from(document.querySelectorAll('dialog:modal'))
        .some((dialog) => dialog !== this.$refs.dialog);
    },

    init() {
      this._listen(this.$refs.dialog);
    },
  };
};
