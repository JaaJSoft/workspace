// The sidebar's Storage entry. The server renders its figures, and they are
// read again on anything that can move them, a burst counting for one.
window.storageUsage = function storageUsage() {
  return {
    init() {
      let loading = false;
      let stale = false;
      // alpine-ajax answers a GET with the one still pending on the same URL,
      // whose figures may be older than what asked for them: ask again after it.
      const load = async () => {
        stale = true;
        if (loading) return;
        loading = true;
        try {
          while (stale) {
            stale = false;
            await this.$ajax('/files/storage/usage', { target: 'storage-usage' });
          }
        } finally {
          loading = false;
        }
      };
      const refresh = window.coalesceCalls(load, { wait: 500, maxWait: 3000 });
      for (const type of [
        'sse:files.file.created',
        'sse:files.file.updated',
        'sse:files.file.moved',
        'sse:files.file.trashed',
        'sse:files.file.restored',
        'sse:files.file.deleted',
        'sse:reconnect',
        // An upload that replaces a file is an update, never told to its author.
        'uploaded-files-changed',
        'file-operation-finished',
      ]) {
        window.addEventListener(type, refresh);
      }
    },
  };
};

window.storageAnalysis = function storageAnalysis() {
  return {
    scopeName: '',
    currentUrl: null,
    loading: false,
    hasContent: false,
    busy: false,
    // Path filter typed in the header; mirrored to ?q= on the analysis URL.
    query: '',
    // The files ticked in the lists, uuid -> size: kept while the dialog
    // shows the same folder, dropped when it shows another.
    selection: {},
    // The copy to keep per group of duplicates (content hash -> uuid), when
    // the user picked another than the oldest.
    keeps: {},
    // Files an operation just took, hidden until the analysis comes back.
    gone: {},
    bulkActions: [],
    bulkActionsLoading: false,
    _bulkFetchGen: 0,
    _bulkFetchTimer: null,
    _scopePath: null,
    // A refresh after an operation: the analysis stays readable meanwhile.
    quiet: false,

    init() {
      window.addEventListener('open-storage-analysis', (e) => {
        const detail = e.detail || {};
        this.open(detail.uuid || null, detail.name || gettext('My files'));
      });
      // ?storage=root|<uuid>[&storage_category=x][&storage_q=y] survives a
      // reload: reopen the dialog on the same scope the user was looking at.
      const params = new URLSearchParams(window.location.search);
      const scope = params.get('storage');
      if (scope === 'root' || window.isValidUuid(scope)) {
        const uuid = scope === 'root' ? null : scope;
        this.$nextTick(() => {
          this.scopeName = '';
          this.query = params.get('storage_q') || '';
          this.currentUrl = uuid ? `/files/storage/${uuid}` : '/files/storage';
          const dlg = this.$refs.dialog;
          if (dlg && !dlg.open) dlg.showModal();
          const url = new URL(this.currentUrl, window.location.origin);
          const category = params.get('storage_category');
          if (category) url.searchParams.set('category', category);
          if (this.query) url.searchParams.set('q', this.query);
          this.load(url.pathname + url.search);
        });
      }
    },

    open(uuid, name) {
      this.scopeName = name;
      this.hasContent = false;
      this.query = '';
      this.currentUrl = uuid ? `/files/storage/${uuid}` : '/files/storage';
      const dlg = this.$refs.dialog;
      if (dlg && !dlg.open) dlg.showModal();
      this.load(this.currentUrl);
    },

    load(url) {
      this.currentUrl = url;
      this.$ajax(url, { target: 'storage-analysis' });
    },

    syncScope() {
      this.quiet = false;
      this.gone = {};
      const swapped = document.getElementById('storage-analysis');
      if (!swapped) return;
      if (swapped.dataset.name) this.scopeName = swapped.dataset.name;
      const path = swapped.dataset.url ? new URL(swapped.dataset.url, window.location.origin).pathname : null;
      if (path !== this._scopePath) {
        this._scopePath = path;
        this.keeps = {};
        this.clearSelection();
      }
      // A link inside the partial (drill-down, category) may have changed
      // the query the server applied; keep the box in step unless the user
      // is typing, in which case their keystrokes win.
      const typing = document.activeElement === this.$refs.searchInput;
      if (!typing && (swapped.dataset.query || '') !== this.query) this.query = swapped.dataset.query || '';
      if (swapped.dataset.url) this.syncUrl(swapped.dataset.url);
    },

    // Re-run the current analysis with the header filter applied.
    search() {
      const swapped = document.getElementById('storage-analysis');
      const url = new URL(swapped && swapped.dataset.url ? swapped.dataset.url : this.currentUrl, window.location.origin);
      const query = this.query.trim();
      if (query) url.searchParams.set('q', query);
      else url.searchParams.delete('q');
      this.load(url.pathname + url.search);
    },

    clearSearch() {
      if (!this.query) return;
      this.query = '';
      this.search();
    },

    // Mirror the analysed scope into the page URL, rewriting the entry:
    // browsing the analysis adds nothing to the history.
    syncUrl(analysisUrl) {
      const source = new URL(analysisUrl, window.location.origin);
      const match = source.pathname.match(/^\/files\/storage(?:\/([^/]+))?$/);
      if (!match || (match[1] && !window.isValidUuid(match[1]))) return;
      const url = new URL(window.location.href);
      url.searchParams.set('storage', match[1] || 'root');
      const category = source.searchParams.get('category');
      if (category) url.searchParams.set('storage_category', category);
      else url.searchParams.delete('storage_category');
      const query = source.searchParams.get('q');
      if (query) url.searchParams.set('storage_q', query);
      else url.searchParams.delete('storage_q');
      window.navHistory.replace(url.toString(), window.navHistory.state());
    },

    clearUrl() {
      const url = new URL(window.location.href);
      if (!url.searchParams.has('storage')) return;
      url.searchParams.delete('storage');
      url.searchParams.delete('storage_category');
      url.searchParams.delete('storage_q');
      window.navHistory.replace(url.toString(), window.navHistory.state());
    },

    reload() {
      const swapped = document.getElementById('storage-analysis');
      // Refreshing after a mutation keeps the scope the user is looking at,
      // which may be a drilled-into sub-folder rather than the opening one.
      const active = swapped && swapped.dataset.url;
      this.load(active || this.currentUrl);
    },

    close() {
      const dlg = this.$refs.dialog;
      if (dlg && dlg.open) dlg.close();
    },

    onClose() {
      const target = document.getElementById('storage-analysis');
      if (target) target.innerHTML = '';
      this.hasContent = false;
      this._scopePath = null;
      this.keeps = {};
      this.clearSelection();
      this.clearUrl();
    },

    // ── Selection ──────────────────────────────────────

    isSelected(uuid) {
      return uuid in this.selection;
    },

    isGone(uuid) {
      return uuid in this.gone;
    },

    toggle(uuid, size) {
      if (uuid in this.selection) delete this.selection[uuid];
      else this.selection[uuid] = size;
      this.selectionChanged();
    },

    selectedUuids() {
      return Object.keys(this.selection);
    },

    selectedCount() {
      return this.selectedUuids().length;
    },

    selectedSize() {
      return Object.values(this.selection).reduce((total, size) => total + size, 0);
    },

    selectionLabel() {
      const count = this.selectedCount();
      return interpolate(
        ngettext('%(count)s file selected (%(size)s)', '%(count)s files selected (%(size)s)', count),
        { count, size: window.formatFileSize(this.selectedSize()) },
        true,
      );
    },

    clearSelection() {
      this.selection = {};
      this.selectionChanged();
    },

    // The rows of one list (`largest`, `duplicates`) still shown.
    _sectionRows(section) {
      const rows = document.querySelectorAll(`#storage-analysis [data-select="${section}"]`);
      return Array.from(rows).filter((row) => !this.isGone(row.dataset.uuid));
    },

    sectionSelected(section) {
      const rows = this._sectionRows(section);
      return rows.length > 0 && rows.every((row) => this.isSelected(row.dataset.uuid));
    },

    toggleSection(section, checked) {
      for (const row of this._sectionRows(section)) {
        if (checked) this.selection[row.dataset.uuid] = Number(row.dataset.size);
        else delete this.selection[row.dataset.uuid];
      }
      this.selectionChanged();
    },

    // What the selection may take, asked once the ticking settles: the
    // buttons stay disabled until the answer is in.
    selectionChanged() {
      clearTimeout(this._bulkFetchTimer);
      const gen = ++this._bulkFetchGen;
      const uuids = this.selectedUuids();
      this.bulkActions = [];
      this.bulkActionsLoading = uuids.length > 0;
      if (!uuids.length) return;
      this._bulkFetchTimer = setTimeout(async () => {
        let answer = null;
        try {
          answer = await window.fileActions.fetchBatchActions({ uuids });
        } catch (_) {
          // Unreadable answer: nothing is offered, and the bar stops waiting.
        }
        if (gen !== this._bulkFetchGen) return;
        this.bulkActions = (answer && answer.actions) || [];
        this.bulkActionsLoading = false;
      }, 150);
    },

    offers(actionId) {
      return !this.bulkActionsLoading && this.bulkActions.some((action) => action.id === actionId);
    },

    // ── Duplicates: the copy each group keeps ──────────

    isKept(contentHash, uuid, keptByDefault) {
      const picked = this.keeps[contentHash];
      return picked ? picked === uuid : keptByDefault;
    },

    keepCopy(contentHash, uuid) {
      this.keeps[contentHash] = uuid;
    },

    // ── Actions on the selection ───────────────────────

    async trashSelection() {
      const uuids = this.selectedUuids();
      if (!uuids.length || this.busy || !this.offers('delete')) return;
      const count = uuids.length;
      const confirmed = await AppDialog.confirm({
        title: interpolate(
          ngettext('Move %(count)s file to the trash?', 'Move %(count)s files to the trash?', count),
          { count },
          true,
        ),
        message: interpolate(
          gettext('%(size)s go to the trash, where you can restore them. The space is freed once the trash is emptied.'),
          { size: window.formatFileSize(this.selectedSize()) },
          true,
        ),
        okLabel: gettext('Move to trash'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      await this._runOnSelection('trash', uuids, {}, (report) => this._trashedSummary(report));
    },

    async optimizeSelection() {
      const uuids = this.selectedUuids();
      if (!uuids.length || this.busy || !this.offers('optimize')) return;
      if (!(await window.fileActions.confirmOptimize(uuids.length))) return;
      await this._runOnSelection('optimize', uuids, {}, (report) => window.fileActions.optimizeSummary(report));
    },

    async moveSelection() {
      const uuids = this.selectedUuids();
      if (!uuids.length || this.busy || !this.offers('cut')) return;
      const folder = await AppDialog.folderPicker({
        title: gettext('Move to'),
        message: interpolate(
          ngettext('Choose where to move %(count)s file.', 'Choose where to move %(count)s files.', uuids.length),
          { count: uuids.length },
          true,
        ),
        okLabel: gettext('Move'),
        okClass: 'btn-module',
        icon: 'folder-input',
        iconClass: 'bg-module/15 text-module',
      });
      if (!folder) return;
      // A name already taken there keeps both files, the moved one renamed.
      const items = uuids.map((uuid) => ({ uuid, on_conflict: 'rename' }));
      await this._runOnSelection('move', items, { target: folder.uuid || null }, (report) => {
        // A move under a taken name keeps both files: renamed, yet moved.
        const counts = report.counts || {};
        const moved = (counts.done || 0) + (counts.renamed || 0);
        return interpolate(ngettext('Moved %(count)s item', 'Moved %(count)s items', moved), { count: moved }, true);
      });
    },

    async _runOnSelection(kind, items, options, summary) {
      this.busy = true;
      try {
        const report = await window.fileOperations.runInBatches(kind, items, options);
        window.fileOperations.announce(report, { summary });
        for (const item of report.done) {
          const uuid = typeof item === 'string' ? item : item.uuid;
          this.gone[uuid] = true;
          delete this.selection[uuid];
        }
        this.selectionChanged();
      } catch (err) {
        AppAlert.error(err.message || gettext('The operation failed'));
      } finally {
        this.busy = false;
      }
      this.afterMutation();
    },

    _trashedSummary(report) {
      const done = (report.counts && report.counts.done) || 0;
      return interpolate(
        ngettext(
          'Moved %(count)s file to the trash. Empty it to free the space.',
          'Moved %(count)s files to the trash. Empty it to free the space.',
          done,
        ),
        { count: done },
        true,
      );
    },

    // ── One-click cleanups of the whole folder ─────────

    // What the analysis counted, embedded in the partial.
    _cleanup() {
      const data = document.getElementById('storage-cleanup-data');
      return data ? JSON.parse(data.textContent) : null;
    },

    async trashExtraCopies() {
      const cleanup = this._cleanup();
      const extra = cleanup && cleanup.extra_copies;
      if (!extra || !extra.count || this.busy) return;
      const confirmed = await AppDialog.confirm({
        title: gettext('Trash the extra copies?'),
        message: interpolate(
          ngettext(
            '%(count)s copy (%(size)s) goes to the trash. Each group keeps its oldest copy, or the one you picked. The space is freed once the trash is emptied.',
            '%(count)s copies (%(size)s) go to the trash. Each group keeps its oldest copy, or the one you picked. The space is freed once the trash is emptied.',
            extra.count,
          ),
          { count: extra.count, size: window.formatFileSize(extra.size) },
          true,
        ),
        okLabel: gettext('Move to trash'),
        okClass: 'btn-error',
        icon: 'copy-minus',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      await this._runCleanup('trash', { type: 'extra_copies', keep: Object.values(this.keeps) },
        (report) => this._trashedSummary(report));
    },

    async trashGroupCopies(contentHash, copies, wasted) {
      if (this.busy) return;
      const count = copies - 1;
      const confirmed = await AppDialog.confirm({
        title: gettext('Trash the other copies?'),
        message: interpolate(
          ngettext(
            '%(count)s copy (%(size)s) goes to the trash; the one you keep stays where it is. The space is freed once the trash is emptied.',
            '%(count)s copies (%(size)s) go to the trash; the one you keep stays where it is. The space is freed once the trash is emptied.',
            count,
          ),
          { count, size: window.formatFileSize(wasted) },
          true,
        ),
        okLabel: gettext('Move to trash'),
        okClass: 'btn-error',
        icon: 'copy-minus',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      const picked = this.keeps[contentHash];
      await this._runCleanup(
        'trash',
        { type: 'extra_copies', content_hash: contentHash, keep: picked ? [picked] : [] },
        (report) => this._trashedSummary(report),
      );
    },

    async optimizeAll() {
      const cleanup = this._cleanup();
      const optimizable = cleanup && cleanup.optimizable;
      if (!optimizable || !optimizable.count || this.busy) return;
      if (!(await window.fileActions.confirmOptimize(optimizable.count))) return;
      await this._runCleanup('optimize', { type: 'optimizable' },
        (report) => window.fileActions.optimizeSummary(report));
    },

    // An operation on what a cleanup of the folder shown names, read by the
    // server when it is asked: however many, beyond the rows listed here.
    async _runCleanup(kind, storage, summary) {
      const swapped = document.getElementById('storage-analysis');
      const folder = swapped && swapped.dataset.folder;
      this.busy = true;
      try {
        const report = await window.fileOperations.run(kind, [], {
          storage: folder ? { ...storage, folder } : storage,
        });
        window.fileOperations.announce(report, { summary });
      } catch (err) {
        AppAlert.error(err.message || gettext('The operation failed'));
      } finally {
        this.busy = false;
      }
      this.afterMutation();
    },

    async emptyTrash() {
      const confirmed = await AppDialog.confirm({
        title: gettext('Empty trash?'),
        message: gettext('This will permanently delete all items in trash and cannot be undone.'),
        okLabel: gettext('Empty trash'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      this.busy = true;
      try {
        window.fileOperations.announce(await window.fileOperations.run('empty_trash'));
        this.afterMutation();
      } catch (err) {
        AppAlert.error(err.message || gettext('Failed to empty trash'));
      } finally {
        this.busy = false;
      }
    },

    afterMutation() {
      this.quiet = true;
      this.reload();
      window.dispatchEvent(new CustomEvent('pinned-folders-changed'));
      window.folderNav.refreshListing(this.$ajax);
    },
  };
};
