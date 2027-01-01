// Importing photos and videos from the Photos page: the Import button, a drop
// anywhere on the listing, and the import folder preference. The bytes go
// through the Files upload queue (files/ui/js/upload_queue.js), into the
// folder GET/POST/PUT /api/v1/photos/import-folder answers for.

const PHOTOS_IMPORT_API = '/api/v1/photos/import-folder';
const PHOTOS_IMPORT_SORT_API = '/api/v1/photos/import-folder/sort';
// The most uuids the by-date endpoint takes in one report.
const PHOTOS_IMPORT_BY_DATE_BATCH = 500;
const PHOTOS_PENDING_URL = '/photos/pending';
const PHOTOS_ANALYSIS_POLL_MS = 4000;
const PHOTOS_ANALYSIS_MAX_POLLS = 75;
// What the address carries without naming another listing: the viewer and the
// properties panel, which open over it, and where the map looks.
const PHOTOS_VIEW_PARAMS = ['open', 'properties', 'lat', 'lng', 'z', 'from', 'to'];

// The address of the listing on screen, however it is looked at.
function photosListingAddress() {
  const url = new URL(window.location.href);
  PHOTOS_VIEW_PARAMS.forEach((name) => url.searchParams.delete(name));
  return `${url.pathname}?${url.searchParams}`;
}

// A file is imported when its name carries an extension of a format the
// library reads, as the page lists them: the MIME type a browser guesses is
// empty for a HEIC or a camera RAW.
function photosImportable(file) {
  const dot = file.name.lastIndexOf('.');
  const extension = dot > 0 ? file.name.slice(dot + 1).toLowerCase() : '';
  return photosLibraryExtensions().includes(extension);
}

function photosLibraryExtensions() {
  const el = document.getElementById('photos-library-extensions-data');
  try {
    return (el && JSON.parse(el.textContent)) || [];
  } catch (_) {
    return [];
  }
}

function photosImportFolderData() {
  const el = document.getElementById('photos-import-folder-data');
  try {
    return (el && JSON.parse(el.textContent)) || null;
  } catch (_) {
    return null;
  }
}

window.photosImportMixin = function photosImportMixin() {
  return {
    importFolder: photosImportFolderData(),
    importDropActive: false,
    _importDragDepth: 0,
    _analysisTimer: null,
    // Upload queue rows this page imported and has not reported for sorting
    // by date yet (see _sortImportsByDate).
    _importedRows: new Set(),
    // Those whose report is on its way, not to be sent twice.
    _sortingRows: new Set(),

    initImport() {
      window.addEventListener('uploads-changed', () => {
        this._sortImportsByDate();
        this._showImported();
      });
    },

    importFolderLabel() {
      const folder = this.importFolder;
      if (!folder) return '';
      return folder.group ? `${folder.path} (${folder.group.name})` : folder.path;
    },

    // The server says where the folder sits under the WebDAV mount, and
    // gives no path for a folder it offers no phone backup into.
    importDavUrl() {
      const folder = this.importFolder;
      if (!folder || !folder.dav_path) return '';
      const path = folder.dav_path.split('/').map(encodeURIComponent).join('/');
      return `${window.location.origin}/dav${path}/`;
    },

    pickImportFiles() {
      document.getElementById('photos-import-input').click();
    },

    onImportInput(event) {
      const files = Array.from(event.target.files);
      // Cleared at once so picking the same files again still fires change.
      event.target.value = '';
      this.importFiles(files);
    },

    async importFiles(files) {
      const media = files.filter(photosImportable);
      const rejected = files.length - media.length;
      if (rejected) {
        window.AppAlert.warning(interpolate(ngettext(
          '%(count)s file skipped: only photos and videos can be imported here',
          '%(count)s files skipped: only photos and videos can be imported here',
          rejected,
        ), { count: rejected }, true));
      }
      if (!media.length) return;
      // Resolved per batch: the default folder is only created once something goes into it.
      let folder;
      try {
        const response = await fetch(`${PHOTOS_IMPORT_API}/ensure`, {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (!response.ok) {
          window.AppAlert.error(await window.apiErrorFrom(response, gettext('Could not open the import folder')));
          return;
        }
        folder = await response.json();
      } catch (_) {
        window.AppAlert.error(gettext('Could not open the import folder'));
        return;
      }
      this.importFolder = folder;
      const uploads = Alpine.store('uploads');
      const firstRow = uploads.items.length;
      // Cameras reuse names (IMG_0001.JPG): a clash keeps both, never replaces.
      uploads.add(
        media.map((file) => ({ file, folderId: folder.folder.uuid, onConflict: 'rename' }))
      );
      for (const row of uploads.items.slice(firstRow)) this._importedRows.add(row.id);
    },

    // Reports what this page imported and the queue has finished, for the
    // server to file into year and month folders. Only these rows: the same
    // queue also carries what other pages dropped into other folders. A row
    // leaves _importedRows once the server took its report; a refused one is
    // sent again with the next report.
    async _sortImportsByDate() {
      const rows = Alpine.store('uploads').items.filter(
        // A failed row can still be retried: it waits for its next outcome.
        (row) => this._importedRows.has(row.id)
          && !this._sortingRows.has(row.id)
          && !['queued', 'uploading', 'failed'].includes(row.status)
      );
      if (!this.photoPrefs.import_by_date) {
        for (const row of rows) this._importedRows.delete(row.id);
        return;
      }
      const done = [];
      for (const row of rows) {
        if (row.status === 'done' && row.uuid) done.push(row);
        else this._importedRows.delete(row.id);
      }
      const batches = [];
      for (let i = 0; i < done.length; i += PHOTOS_IMPORT_BY_DATE_BATCH) {
        batches.push(done.slice(i, i + PHOTOS_IMPORT_BY_DATE_BATCH));
      }
      await Promise.all(batches.map(async (batch) => {
        for (const row of batch) this._sortingRows.add(row.id);
        let ok = false;
        try {
          const response = await fetch(PHOTOS_IMPORT_SORT_API, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify({ uuids: batch.map((row) => row.uuid) }),
          });
          ok = response.ok;
        } catch (_) {
          // Until a later report goes through, they stay in the import
          // folder, where they already show up.
        }
        for (const row of batch) {
          this._sortingRows.delete(row.id);
          if (ok) this._importedRows.delete(row.id);
        }
      }));
    },

    async chooseImportFolder() {
      const picked = await AppDialog.folderPicker({
        title: gettext('Import folder'),
        message: gettext('Choose where photos and videos imported from Photos are saved.'),
        okLabel: gettext('Select'),
        okClass: 'btn-module',
        icon: 'folder-input',
        iconClass: 'bg-module/15 text-module',
      });
      if (!picked) return;
      if (!picked.uuid) {
        window.AppAlert.warning(gettext('Choose a folder inside the space, not the space itself'));
        return;
      }
      try {
        const response = await fetch(PHOTOS_IMPORT_API, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ folder: picked.uuid }),
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
          window.AppAlert.error(window.apiErrorMessage(body, gettext('Could not save the import folder')));
          return;
        }
        this.importFolder = body;
      } catch (_) {
        window.AppAlert.error(gettext('Could not save the import folder'));
      }
    },

    // ── Drop to import ──────────────────────────────────
    // Only a drag carrying files from outside the page: Chrome lists an
    // <img> dragged within the page under 'Files' too, so an album reorder
    // (this._drag, photos.js) is told apart by its own state.

    _isImportDrag(e) {
      return !this._drag && e.dataTransfer.types.includes('Files');
    },

    onImportDragEnter(e) {
      if (!this._isImportDrag(e)) return;
      e.preventDefault();
      this._importDragDepth++;
      this.importDropActive = true;
    },

    onImportDragOver(e) {
      if (!this._isImportDrag(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    },

    onImportDragLeave(e) {
      if (!this._isImportDrag(e)) return;
      this._importDragDepth--;
      if (this._importDragDepth <= 0) {
        this._importDragDepth = 0;
        this.importDropActive = false;
      }
    },

    onImportDrop(e) {
      if (!this._isImportDrag(e)) return;
      e.preventDefault();
      this._importDragDepth = 0;
      this.importDropActive = false;
      this.importFiles(Array.from(e.dataTransfer.files));
    },

    // ── After an import ─────────────────────────────────
    // A new file joins the timeline once the worker has read its capture
    // date. Until then the header counts it as being analyzed: follow that
    // count, and show the listing again when it drops to zero.

    async _showImported() {
      clearTimeout(this._analysisTimer);
      await this._refresh(['photos-nav', 'photos-content']);
      const listing = photosListingAddress();
      let polls = 0;
      const tick = async () => {
        if (photosListingAddress() !== listing) return;
        if (!document.querySelector('[data-photos-pending]')) {
          this._refresh(['photos-nav', 'photos-content']);
          return;
        }
        if (++polls > PHOTOS_ANALYSIS_MAX_POLLS) return;
        // The badge alone: a page swap renders the whole timeline.
        await this.$ajax(PHOTOS_PENDING_URL + window.location.search, { target: 'photos-pending', focus: false })
          .catch(() => {});
        this._analysisTimer = setTimeout(tick, PHOTOS_ANALYSIS_POLL_MS);
      };
      if (document.querySelector('[data-photos-pending]')) {
        this._analysisTimer = setTimeout(tick, PHOTOS_ANALYSIS_POLL_MS);
      }
    },
  };
};
