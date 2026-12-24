// Runs *fn* once a burst of calls has gone quiet for *wait* ms, and at least
// every *maxWait* ms while the burst goes on: a plain debounce would put the
// call off for as long as calls keep coming.
window.coalesceCalls = function coalesceCalls(fn, { wait, maxWait }) {
  let timer = null;
  let burstStart = null;
  const run = () => {
    timer = null;
    burstStart = null;
    fn();
  };
  return () => {
    const now = Date.now();
    if (burstStart === null) burstStart = now;
    clearTimeout(timer);
    timer = setTimeout(run, Math.max(0, Math.min(wait, burstStart + maxWait - now)));
  };
};

// The files below the entries of a drop (FileSystemEntry), each as
// { file, dir }, dir being the '/'-separated path of its folder from the
// drop: a dropped folder is the first segment of its files' dir. Every folder
// also comes as { dir } alone, so an empty one is created too. A folder's
// reader hands its children over in batches until one comes back empty. A
// file the system will not read is left out and counted in `unread`.
async function readDroppedTree(roots) {
  const entries = [];
  let unread = 0;
  const fileOf = (entry) => new Promise((resolve, reject) => entry.file(resolve, reject));
  const batchOf = (reader) => new Promise((resolve, reject) => reader.readEntries(resolve, reject));
  const walk = async (entry, dir) => {
    if (entry.isFile) {
      try {
        entries.push({ file: await fileOf(entry), dir });
      } catch (_) {
        unread += 1;
      }
      return;
    }
    if (!entry.isDirectory) return;
    const path = dir ? `${dir}/${entry.name}` : entry.name;
    entries.push({ dir: path });
    const reader = entry.createReader();
    for (;;) {
      let batch;
      try {
        batch = await batchOf(reader);
      } catch (_) {
        unread += 1;
        return;
      }
      if (!batch.length) return;
      for (const child of batch) await walk(child, path);
    }
  };
  for (const root of roots) await walk(root, '');
  return { entries, unread };
}

window.fileBrowser = function fileBrowser() {
  const tags = window.tagsMixin();

  return {
    // Tag CRUD + assignment (tag_dropdown.html / tag_dialog.html bindings).
    // The mixin reads/writes `selectedFile`, seeded by the properties partial.
    ...tags,

    // Assignments change the chips rendered in the listing, so announce
    // them the same way the mixin announces tag create/edit/delete.
    async toggleFileTag(tag) {
      await tags.toggleFileTag.call(this, tag);
      window.dispatchEvent(new CustomEvent('tags-changed'));
    },

    cleaningTrash: false,

    // True from the moment a folder request leaves until the new listing is
    // bound. The binding of a large folder blocks the page for a while, and
    // that wait is part of what the user is looking at the overlay for, so
    // the flag only clears once the new #folder-browser announces itself.
    folderLoading: false,

    // Chains batch intakes: two batches deciding name collisions at once
    // would stack their dialogs.
    _uploadIntake: Promise.resolve(),

    // An item an action runs on is dimmed behind a spinner until the action
    // settles: data-busy, styled in folder_content.html.
    _startLoading(...uuids) {
      this._paintBusy(uuids, true);
    },

    _stopLoading(...uuids) {
      this._paintBusy(uuids, false);
    },

    _paintBusy(uuids, busy) {
      for (const uuid of uuids) {
        document.querySelector(`#folder-browser [data-uuid="${CSS.escape(uuid)}"]`)
          ?.toggleAttribute('data-busy', busy);
      }
    },

    // Properties panel state and loading (properties_panel.js). Its
    // `selectedFile` is also the tags mixin's target.
    ...window.propertiesPanelMixin(),

    get currentFolder() {
      const folderEl = document.getElementById('folder-browser');
      return folderEl?.dataset.folder || '';
    },

    _initFileActions() {
      // Listen for file actions from context menu
      window.addEventListener('file-action', (e) => {
        const { action, uuid, name, nodeType, state } = e.detail;

        switch (action) {
          case 'toggle_favorite':
            this.toggleFavorite(uuid, state && state.is_favorite);
            break;
          case 'toggle_pin':
            this.togglePin(uuid, state && state.is_pinned);
            break;
          case 'toggle_sensitive':
            this.markSensitive([uuid], !(state && state.is_sensitive));
            break;
          case 'rename':
            this.showRenameDialog(uuid, name);
            break;
          case 'delete':
            this.confirmDelete(uuid, name, nodeType, !!e.detail.isGroupFolder);
            break;
          case 'remove_own_share':
            this.confirmRemoveOwnShare(uuid, name);
            break;
          case 'restore':
            this.confirmRestore(uuid, name, nodeType);
            break;
          case 'purge':
            this.confirmPurge(uuid, name, nodeType);
            break;
          case 'cut':
            this.cutToClipboard([{ uuid, name, nodeType }]);
            break;
          case 'copy':
            this.copyToClipboard([{ uuid, name, nodeType }]);
            break;
          case 'paste_into':
            this.pasteFromClipboard(uuid);
            break;
          case 'extract':
            this.extractArchive(uuid, name);
            break;
          case 'optimize':
            this.optimizeItems([uuid]);
            break;
          case 'manage_tags':
            this.openTagPicker(uuid, name);
            break;
          case 'customize_icon':
            window.dispatchEvent(new CustomEvent('open-folder-icon', { detail: { uuid } }));
            break;
          case 'create_shortcut':
            this.createShortcut(uuid, name);
            break;
        }
      });

      // A drop on a folder, from the listing, the breadcrumbs or the sidebar
      window.addEventListener('file-move-request', (e) => {
        this.moveItemsTo(e.detail.items, e.detail.targetFolderId, e.detail.listing);
      });

      // Each file the upload queue puts on the server (or discards again) is
      // placed as it lands, grouped, not once the whole queue drains. Every
      // uuid is asked for, whatever folder it went to: the listing leaves
      // out what it does not hold, a navigation landing meanwhile included.
      const uploaded = new Set();
      const placeUploaded = window.coalesceCalls(() => {
        const uuids = Array.from(uploaded);
        uploaded.clear();
        this.refreshFolderBrowser(uuids);
      }, {
        wait: 400,
        maxWait: 2000,
      });
      window.addEventListener('uploaded-files-changed', (e) => {
        for (const uuid of e.detail.uuids) uploaded.add(uuid);
        placeUploaded();
      });

      // A file added or changed outside the listing: an image saved from
      // the viewer as a copy, or edited in place.
      window.addEventListener('files-changed', () => {
        this.refreshFolderBrowser();
      });

      // Listen for folder icon changes (from properties panel): the
      // breadcrumbs show them too.
      window.addEventListener('folder-icons-changed', () => {
        window.folderNav.refreshListing(this.$ajax);
      });

      // Listen for folder background actions (from background context menu)
      window.addEventListener('folder-action', (e) => {
        const { action } = e.detail;
        switch (action) {
          case 'createFolder':
            this.showCreateFolderDialog();
            break;
          case 'createFile':
            this.showCreateFileDialog();
            break;
          case 'upload':
            this.triggerUpload();
            break;
          case 'paste':
            this.pasteFromClipboard();
            break;
        }
      });

      // Listen for bulk actions
      // Listen for bulk actions. The event names its selection flat: the
      // uuids of the rows the page holds, and for a whole listing the
      // query that names it and how many items it counts.
      window.addEventListener('bulk-action', (e) => {
        const { action, add } = e.detail;
        const selection = e.detail;
        switch (action) {
          case 'delete':
            this.bulkDeleteItems(selection);
            break;
          case 'favorite':
            this.bulkToggleFavorite(selection, add);
            break;
          case 'cut':
            this.bulkCutToClipboard(selection);
            break;
          case 'copy':
            this.bulkCopyToClipboard(selection);
            break;
          case 'paste':
            this.pasteFromClipboard();
            break;
          case 'restore':
            this.bulkRestoreItems(selection);
            break;
          case 'purge':
            this.bulkPurgeItems(selection);
            break;
          case 'pin':
            this.bulkTogglePin(selection, add);
            break;
          case 'sensitive':
            this.markSensitive(selection, add);
            break;
          case 'download':
            this.bulkDownload(selection);
            break;
          case 'optimize':
            this.optimizeItems(selection);
            break;
        }
      });
    },

    // The selection a bulk action is handed, in one shape: `uuids` for the
    // rows the page holds, `count` for how many items it is, and `query`
    // when it is a whole listing, which the server then reads in place of
    // the uuids. A bare array of uuids is a selection of those.
    _selection(rows) {
      if (Array.isArray(rows)) return { uuids: rows, count: rows.length };
      const uuids = (rows && rows.uuids) || [];
      const query = (rows && rows.query) || null;
      return { uuids, query, count: query ? rows.count || 0 : uuids.length };
    },

    // What the helpers of file_actions.js take for *selection*.
    _rowsOf(selection) {
      return selection.query ? { query: selection.query, count: selection.count } : selection.uuids;
    },

    showCreateFolderDialog() {
      window.fileActions.showCreateFolderDialog();
    },

    showCreateFileDialog(defaultType = 'txt') {
      const dialog = document.getElementById('create-file-dialog');
      if (!dialog) return;
      const nameInput = dialog.querySelector('[x-ref="fileName"]');
      const typeSelect = dialog.querySelector('select');
      const customInput = dialog.querySelector('[x-ref="customExt"]');
      if (nameInput) {
        nameInput.value = '';
      }
      if (customInput) {
        customInput.value = '';
      }
      if (typeSelect) {
        typeSelect.value = defaultType;
        typeSelect.dispatchEvent(new Event('change', { bubbles: true }));
      }
      dialog.showModal();
      setTimeout(() => nameInput && nameInput.focus(), 100);
    },

    showRenameDialog(uuid, name) {
      window.fileActions.showRenameDialog(uuid, name);
    },

    async confirmDelete(uuid, name, nodeType, isGroupFolder) {
      if (window.getFilePrefs().confirmBeforeDelete) {
        const confirmed = await AppDialog.confirm({
          title: nodeType === 'folder' ? gettext('Delete folder?') : gettext('Delete file?'),
          message: nodeType === 'folder'
            ? interpolate(gettext('Move "%(name)s" to trash? This will also move all contents.'), { name }, true)
            : interpolate(gettext('Move "%(name)s" to trash?'), { name }, true),
          okLabel: gettext('Move to trash'),
          okClass: 'btn-error',
          icon: 'trash-2',
          iconClass: 'bg-error/10 text-error'
        });
        if (!confirmed) return;
      }
      await this.deleteItem(uuid);
      if (isGroupFolder) {
        window.dispatchEvent(new CustomEvent('group-folders-changed'));
      }
    },

    // Give up the share that names the user. Always asked: only the owner can
    // give the file back.
    async confirmRemoveOwnShare(uuid, name) {
      const confirmed = await AppDialog.confirm({
        title: gettext('Remove from my shares?'),
        message: interpolate(
          gettext('You give up the access you were given to "%(name)s". The owner keeps the file and can share it with you again.'),
          { name },
          true,
        ),
        okLabel: gettext('Remove'),
        okClass: 'btn-error',
        icon: 'user-minus',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      this._startLoading(uuid);
      try {
        await window.fileActions.removeOwnShare(uuid);
        if (this.propertiesUuid === uuid) this.closePropertiesPanel();
        this.refreshFolderBrowser([uuid]);
      } catch (error) {
        window.AppAlert.error(error.message);
      } finally {
        this._stopLoading(uuid);
      }
    },

    async createFolder(name) {
      try {
        const folder = await window.fileActions.createFolder(name, this.currentFolder || null);
        this.refreshFolderBrowser([folder.uuid]);
      } catch (error) {
        window.AppAlert.error(error.message || gettext('Failed to create folder'));
      }
    },


    async createFile(name, fileType, customExt) {
      const trimmedName = (name || '').trim();
      if (!trimmedName) {
        window.AppAlert.error(gettext('File name is required'));
        return;
      }

      const typeMap = {
        txt: { ext: 'txt', mime: 'text/plain' },
        md: { ext: 'md', mime: 'text/markdown' },
        json: { ext: 'json', mime: 'application/json' },
        csv: { ext: 'csv', mime: 'text/csv' }
      };

      let extension = '';
      let mimeType = '';
      if (fileType === 'custom') {
        extension = (customExt || '').trim().replace(/^\./, '');
        if (!extension) {
          window.AppAlert.error(gettext('Custom extension is required'));
          return;
        }
        mimeType = 'application/octet-stream';
      } else if (typeMap[fileType]) {
        extension = typeMap[fileType].ext;
        mimeType = typeMap[fileType].mime;
      }

      let finalName = trimmedName;
      const lowerName = trimmedName.toLowerCase();
      if (extension) {
        const extSuffix = `.${extension.toLowerCase()}`;
        if (!lowerName.endsWith(extSuffix) && !trimmedName.includes('.')) {
          finalName = `${trimmedName}.${extension}`;
        } else if (fileType === 'custom' && !lowerName.endsWith(extSuffix)) {
          finalName = `${trimmedName}.${extension}`;
        }
      }

      // No bytes: the server makes a file created without any an empty one.
      const body = { name: finalName, node_type: 'file' };
      if (mimeType) body.mime_type = mimeType;
      if (this.currentFolder) body.parent = this.currentFolder;

      try {
        const response = await fetch('/api/v1/files', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken()
          },
          body: JSON.stringify(body)
        });
        if (response.ok) {
          document.getElementById('create-file-dialog').close();
          this.refreshFolderBrowser([(await response.json()).uuid]);
        } else {
          window.AppAlert.error(await window.apiErrorFrom(response, gettext('Failed to create file')));
        }
      } catch (error) {
        window.AppAlert.error(gettext('Failed to create file'));
      }
    },

    triggerUpload() {
      const input = document.getElementById('file-upload-input');
      if (input) {
        input.click();
      }
    },

    async handleUpload(event) {
      const files = Array.from(event.target.files);
      // Cleared at once so picking the same files again still fires change.
      event.target.value = '';
      if (!files.length) return;
      // The folder picker names each file by its path below the picked folder.
      if (files.some((file) => file.webkitRelativePath)) {
        await this.uploadTree(
          files.map((file) => ({
            file,
            dir: file.webkitRelativePath.split('/').slice(0, -1).join('/'),
          }))
        );
        return;
      }
      await this.uploadFiles(files);
    },

    // Uploads *entries* ({ file, dir }, dir being the '/'-separated folder
    // path of the file below *folderId*; { dir } alone for a folder to create
    // even if empty), recreating every folder of the tree first. A folder that already exists under the same name is reused, so
    // uploading a folder again merges into it and the file collisions are
    // decided as usual, folder by folder.
    async uploadTree(entries, folderId = this.currentFolder || null) {
      const byDir = new Map();
      for (const entry of entries) {
        if (!byDir.has(entry.dir)) byDir.set(entry.dir, []);
        if (entry.file) byDir.get(entry.dir).push(entry.file);
      }
      const folderIds = new Map([['', folderId]]);
      const childFolders = new Map();
      const ensureFolder = async (dir) => {
        if (folderIds.has(dir)) return folderIds.get(dir);
        const cut = dir.lastIndexOf('/');
        const parentId = await ensureFolder(cut === -1 ? '' : dir.slice(0, cut));
        const name = dir.slice(cut + 1);
        if (!childFolders.has(parentId)) {
          childFolders.set(parentId, await this._childFolders(parentId));
        }
        let uuid = childFolders.get(parentId).get(name.toLowerCase());
        if (!uuid) {
          uuid = (await window.fileActions.createFolder(name, parentId)).uuid;
          childFolders.get(parentId).set(name.toLowerCase(), uuid);
        }
        folderIds.set(dir, uuid);
        return uuid;
      };
      // One folder at a time: two creations of the same parent would race.
      for (const [dir, files] of byDir) {
        let target;
        try {
          target = await ensureFolder(dir);
        } catch (error) {
          window.AppAlert.error(error.message || gettext('Failed to create folder'));
          // The folders created before it are there: show them.
          if (folderIds.size > 1) this.refreshFolderBrowser();
          return;
        }
        if (files.length) await this.uploadFiles(files, target);
      }
      // The files show as they go up; the new folders show now.
      this.refreshFolderBrowser();
    },

    // What to ask the list for the nodes of one type sitting in *folderId*,
    // the personal root when there is none.
    _childrenQuery(folderId, nodeType) {
      return folderId
        ? { node_type: nodeType, parent: folderId }
        : { node_type: nodeType, parent: 'none', scope: 'mine' };
    },

    async _childFolders(folderId) {
      const folders = new Map();
      let rows;
      try {
        rows = await window.fileActions.listAll(this._childrenQuery(folderId, 'folder'));
      } catch (_) {
        return folders;
      }
      for (const row of rows) {
        folders.set(row.name.toLowerCase(), row.uuid);
      }
      return folders;
    },

    // The target folder is read once, here: the queue keeps it per file, so
    // navigating while it drains never redirects the rest of the batch.
    uploadFiles(files, folderId = this.currentFolder || null) {
      const batch = Array.from(files);
      const intake = async () => {
        const decisions = await this._decideNameCollisions(batch, { targetFolderId: folderId });
        Alpine.store('uploads').add(
          batch.map((file) => ({ file, folderId, onConflict: decisions.get(file) }))
        );
      };
      this._uploadIntake = this._uploadIntake.catch(() => {}).then(intake);
      return this._uploadIntake;
    },

    // Incoming files, shared by another app with the installed app: the
    // service worker kept them under the id in the address (incoming_files.js),
    // and they go up to the folder the user picks. The id leaves the address
    // once the picker is answered, so a reload while it is open asks again.
    async receiveIncomingFiles() {
      const params = new URLSearchParams(window.location.search);
      if (!params.has('incoming')) return;
      const id = params.get('incoming');
      let files = null;
      if (id) {
        try {
          files = await window.incomingFiles.get(id);
        } catch (error) {
          console.warn('Could not read the incoming files:', error);
        }
      }
      const leave = () => {
        params.delete('incoming');
        const query = params.toString();
        window.navHistory.replace(window.location.pathname + (query ? '?' + query : ''));
      };
      if (!files || !files.length) {
        leave();
        window.AppAlert.error(gettext('The shared files could not be received. Share them again.'));
        return;
      }

      const picked = await AppDialog.folderPicker({
        title: gettext('Save shared files'),
        message: interpolate(
          ngettext(
            'Choose the folder to save the shared file in.',
            'Choose the folder to save the %(count)s shared files in.',
            files.length
          ),
          { count: files.length },
          true
        ),
        okLabel: gettext('Save here'),
        okClass: 'btn-module',
        icon: 'share',
        iconClass: 'bg-module/15 text-module',
      });
      window.incomingFiles.remove(id).catch(() => {});
      leave();
      if (!picked) return;

      const folderId = picked.uuid || null;
      if (folderId !== (this.currentFolder || null)) {
        window.folderNav.navigateTo(folderId ? '/files/' + folderId : '/files');
      }
      await this.uploadFiles(files, folderId);
    },

    // Map each file to what the server should do if its name is taken
    // ('replace' | 'rename' | 'skip' | undefined = let the server reject).
    // Only the "ask" and "skip" preferences need to know about a collision
    // before the bytes go up; the other two are decided server-side.
    async _decideNameCollisions(files, { targetFolderId } = {}) {
      const mode = window.getFilePrefs().nameCollision || 'ask';
      const decisions = new Map();
      if (mode === 'replace' || mode === 'keep_both') {
        for (const file of files) decisions.set(file, mode === 'replace' ? 'replace' : 'rename');
        return decisions;
      }
      const taken = await this._siblingFileNames(
        targetFolderId === undefined ? this.currentFolder || null : targetFolderId
      );
      const colliding = files.filter(file => taken.has(file.name.toLowerCase()));
      let chosenForRest = mode === 'skip' ? 'skip' : null;
      for (const [index, file] of colliding.entries()) {
        if (chosenForRest) {
          decisions.set(file, chosenForRest);
          continue;
        }
        const remaining = colliding.length - index - 1;
        const answer = await AppDialog.select({
          title: gettext('File already exists'),
          okClass: 'btn-module',
          message: interpolate(
            gettext('A file named "%(name)s" already exists in this folder. What should happen to the new one?'),
            { name: file.name },
            true
          ),
          options: [
            { value: 'rename', label: gettext('Keep both (rename the new file)') },
            { value: 'replace', label: gettext('Replace the existing file') },
            { value: 'skip', label: gettext('Skip this file') },
          ],
          value: 'rename',
          okLabel: gettext('Continue'),
          icon: 'files',
          iconClass: 'bg-module/15 text-module',
          checkbox: remaining
            ? interpolate(
              ngettext(
                'Do the same for the %(count)s other conflict',
                'Do the same for the %(count)s other conflicts',
                remaining
              ),
              { count: remaining },
              true
            )
            : '',
        });
        const { value, checked } = remaining ? answer : { value: answer, checked: false };
        // Closing the dialog is the safe choice: the existing file stays.
        const choice = value || 'skip';
        decisions.set(file, choice);
        if (checked) chosenForRest = choice;
      }
      return decisions;
    },

    async _siblingFileNames(folderId) {
      try {
        const rows = await window.fileActions.listAll(this._childrenQuery(folderId, 'file'));
        return new Set(rows.map(f => f.name.toLowerCase()));
      } catch (_) {
        return new Set();
      }
    },

    _pasteSummary(isCopy, { done, replaced, renamed, skipped, failed }) {
      const parts = [];
      if (done) {
        parts.push(interpolate(
          isCopy
            ? ngettext('Copied %(count)s item', 'Copied %(count)s items', done)
            : ngettext('Moved %(count)s item', 'Moved %(count)s items', done),
          { count: done },
          true
        ));
      }
      if (replaced) parts.push(interpolate(ngettext('replaced %(count)s', 'replaced %(count)s', replaced), { count: replaced }, true));
      if (renamed) {
        parts.push(interpolate(
          ngettext('kept %(count)s under a new name', 'kept %(count)s under a new name', renamed),
          { count: renamed },
          true
        ));
      }
      if (skipped) parts.push(interpolate(ngettext('skipped %(count)s', 'skipped %(count)s', skipped), { count: skipped }, true));
      if (failed) parts.push(interpolate(ngettext('%(count)s failed', '%(count)s failed', failed), { count: failed }, true));
      if (!parts.length) return '';
      const text = parts.join(', ');
      return text.charAt(0).toUpperCase() + text.slice(1);
    },

    // --- Drag & drop upload ---
    dropZoneActive: false,
    _dropCounter: 0,

    get canUpload() {
      return !!document.getElementById('file-upload-input');
    },

    onFileDragEnter(e) {
      if (!e.dataTransfer.types.includes('Files') || !this.canUpload) return;
      e.preventDefault();
      this._dropCounter++;
      this.dropZoneActive = true;
    },

    onFileDragOver(e) {
      if (!e.dataTransfer.types.includes('Files') || !this.canUpload) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    },

    onFileDragLeave() {
      this._dropCounter--;
      if (this._dropCounter <= 0) {
        this._dropCounter = 0;
        this.dropZoneActive = false;
      }
    },

    // A dropped folder goes up whole, as the folder picker sends one. Its
    // entries are taken while the drop lasts: the browser empties the
    // dataTransfer once the event returns.
    async onFileDrop(e) {
      e.preventDefault();
      this._dropCounter = 0;
      this.dropZoneActive = false;
      if (!this.canUpload) return;
      const roots = Array.from(e.dataTransfer.items || [])
        .filter((item) => item.kind === 'file' && item.webkitGetAsEntry)
        .map((item) => item.webkitGetAsEntry())
        .filter(Boolean);
      const files = Array.from(e.dataTransfer.files);
      if (!roots.some((entry) => entry.isDirectory)) {
        if (files.length) await this.uploadFiles(files);
        return;
      }
      // Navigating while the tree is read must not move where it lands.
      const destination = this.currentFolder || null;
      const { entries, unread } = await readDroppedTree(roots);
      if (unread) {
        window.AppAlert.warning(interpolate(ngettext(
          '%(count)s item of the dropped folder could not be read.',
          '%(count)s items of the dropped folder could not be read.',
          unread,
        ), { count: unread }, true));
      }
      if (entries.length) await this.uploadTree(entries, destination);
    },

    async renameItem(uuid, newName) {
      this._startLoading(uuid);
      try {
        await window.fileActions.renameItem(uuid, newName);
        window.dispatchEvent(new CustomEvent('pinned-folders-changed'));
        this.refreshFolderBrowser([uuid]);
      } catch (error) {
        window.AppAlert.error(error.message || gettext('Failed to rename'));
      } finally {
        this._stopLoading(uuid);
      }
    },

    deleteItem(uuid) {
      return this._runOperation('trash', [uuid]);
    },


    async confirmRestore(uuid, name, nodeType) {
      const confirmed = await AppDialog.confirm({
        title: nodeType === 'folder' ? gettext('Restore folder?') : gettext('Restore file?'),
        message: interpolate(gettext('Restore "%(name)s" from trash?'), { name }, true),
        okLabel: gettext('Restore'),
        okClass: 'btn-module',
        icon: 'rotate-ccw',
        iconClass: 'bg-module/15 text-module'
      });
      if (confirmed) {
        this.restoreItem(uuid);
      }
    },

    restoreItem(uuid) {
      return this._runOperation('restore', [uuid]);
    },


    async confirmPurge(uuid, name, nodeType) {
      const confirmed = await AppDialog.confirm({
        title: nodeType === 'folder' ? gettext('Delete folder permanently?') : gettext('Delete file permanently?'),
        message: interpolate(gettext('This will permanently delete "%(name)s" and cannot be undone.'), { name }, true),
        okLabel: gettext('Delete permanently'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error'
      });
      if (confirmed) {
        this.purgeItem(uuid);
      }
    },

    purgeItem(uuid) {
      return this._runOperation('purge', [uuid]);
    },


    async confirmCleanTrash() {
      const confirmed = await AppDialog.confirm({
        title: gettext('Empty trash?'),
        message: gettext('This will permanently delete all items in trash and cannot be undone.'),
        okLabel: gettext('Empty trash'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error'
      });
      if (confirmed) {
        this.emptyTrash();
      }
    },

    async emptyTrash() {
      this.cleaningTrash = true;
      try {
        await this._runOperation('empty_trash', []);
      } finally {
        this.cleaningTrash = false;
      }
    },

    // Runs a batch operation on *uuids*, greying their rows while it goes,
    // and tells how it ended. *items* replaces the bare uuids when each one
    // carries a conflict choice; *query* names a whole listing in their
    // place, under the one *onConflict* choice; *summary* words a success
    // worth announcing. The listing refreshes on `file-operation-finished`,
    // wherever the operation was started. Returns the report, or null when
    // refused.
    // *batched* sends a long list of uuids as several operations
    // (fileOperations.runInBatches); a query is always one.
    async _runOperation(kind, uuids, { target, items, query, onConflict, summary, batched = false } = {}) {
      this._startLoading(...uuids);
      try {
        const options = target === undefined ? {} : { target };
        if (query) Object.assign(options, { query, onConflict });
        const report = batched && !query
          ? await window.fileOperations.runInBatches(kind, uuids, options)
          : await window.fileOperations.run(kind, items || uuids, options);
        window.fileOperations.announce(report, { summary });
        if (report.refusal) window.AppAlert.error(report.refusal.message || gettext('Something went wrong'));
        return report;
      } catch (error) {
        window.AppAlert.error(error.message || gettext('Something went wrong'));
        return null;
      } finally {
        this._stopLoading(...uuids);
      }
    },


    async toggleFavorite(uuid, isFavorite) {
      if (!uuid) return;
      await this._mark(window.fileActions.setFavorite, [uuid], !isFavorite, gettext('Failed to update favorites'));
    },


    async markSensitive(rows, sensitive) {
      const selection = this._selection(rows);
      if (!selection.count) return;
      const uuids = selection.uuids;
      this._startLoading(...uuids);
      // Part of a long selection may have gone through before a refusal.
      let changed = true;
      try {
        await window.fileActions.setSensitive(this._rowsOf(selection), sensitive);
      } catch (error) {
        window.AppAlert.error(error.message || gettext('Failed to update the files'));
        changed = Boolean(error.done && error.done.length);
      } finally {
        this._stopLoading(...uuids);
      }
      if (changed) this.refreshFolderBrowser(selection.query ? undefined : uuids);
    },

    async togglePin(uuid, isPinned) {
      if (!uuid) return;
      await this._mark(window.fileActions.setPinned, [uuid], !isPinned, gettext('Failed to update pin'));
    },


    // Bulk actions
    async bulkDeleteItems(rows) {
      const selection = this._selection(rows);
      if (!selection.count) return;

      if (window.getFilePrefs().confirmBeforeDelete) {
        const count = selection.count;
        const confirmed = await AppDialog.confirm({
          title: interpolate(ngettext('Delete %(count)s item?', 'Delete %(count)s items?', count), { count }, true),
          message: interpolate(
            ngettext(
              'Move %(count)s item to trash? Folders will also move all their contents.',
              'Move %(count)s items to trash? Folders will also move all their contents.',
              count
            ),
            { count },
            true
          ),
          okLabel: gettext('Move to trash'),
          okClass: 'btn-error',
          icon: 'trash-2',
          iconClass: 'bg-error/10 text-error'
        });
        if (!confirmed) return;
      }

      await this._runOperation('trash', selection.uuids, {
        query: selection.query,
        summary: (report) => interpolate(
          ngettext('Deleted %(count)s item', 'Deleted %(count)s items', report.counts.done || 0),
          { count: report.counts.done || 0 },
          true
        ),
      });
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    async bulkToggleFavorite(rows, add) {
      const selection = this._selection(rows);
      if (!selection.count) return;
      const success = await this._mark(window.fileActions.setFavorite, selection, add, gettext('Failed to update favorites'));
      if (success !== null) {
        this._announceMarks(success, selection.count - success, add
          ? { done: ngettext('Added to favorites: %(count)s item', 'Added to favorites: %(count)s items', success),
              partial: gettext('Added to favorites: %(success)s succeeded, %(failed)s failed') }
          : { done: ngettext('Removed from favorites: %(count)s item', 'Removed from favorites: %(count)s items', success),
              partial: gettext('Removed from favorites: %(success)s succeeded, %(failed)s failed') });
      }
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    // Mark or unmark *rows* - uuids, or a selection - greying their rows
    // meanwhile. Resolves to how many items are now as asked: fewer than the
    // selection when the server refused part of a long one, null when it
    // changed none. A whole listing changes whole or not at all. A refusal
    // is announced.
    async _mark(setter, rows, value, failure) {
      const selection = this._selection(rows);
      const uuids = selection.uuids;
      this._startLoading(...uuids);
      let done = null;
      try {
        done = await setter(this._rowsOf(selection), value);
      } catch (error) {
        window.AppAlert.error(error.message || failure);
        if (error.done && error.done.length) done = error.done;
      } finally {
        this._stopLoading(...uuids);
      }
      if (!done) return null;
      window.dispatchEvent(new CustomEvent('pinned-folders-changed'));
      this.refreshFolderBrowser(selection.query ? undefined : uuids);
      return selection.query ? selection.count : done.length;
    },

    _announceMarks(success, failed, { done, partial }) {
      if (failed) {
        window.AppAlert.warning(interpolate(partial, { success, failed }, true));
      } else {
        window.AppAlert.success(interpolate(done, { count: success }, true));
      }
    },


    async bulkRestoreItems(rows) {
      const selection = this._selection(rows);
      if (!selection.count) return;

      const count = selection.count;
      const confirmed = await AppDialog.confirm({
        title: gettext('Restore items?'),
        message: interpolate(ngettext('Restore %(count)s item from trash?', 'Restore %(count)s items from trash?', count), { count }, true),
        okLabel: gettext('Restore'),
        okClass: 'btn-module',
        icon: 'rotate-ccw',
        iconClass: 'bg-module/15 text-module'
      });
      if (!confirmed) return;

      await this._runOperation('restore', selection.uuids, {
        query: selection.query,
        summary: (report) => interpolate(
          ngettext('Restored %(count)s item', 'Restored %(count)s items', report.counts.done || 0),
          { count: report.counts.done || 0 },
          true
        ),
      });
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    async bulkPurgeItems(rows) {
      const selection = this._selection(rows);
      if (!selection.count) return;

      const count = selection.count;
      const confirmed = await AppDialog.confirm({
        title: gettext('Delete permanently?'),
        message: interpolate(
          ngettext(
            'This will permanently delete %(count)s item and cannot be undone.',
            'This will permanently delete %(count)s items and cannot be undone.',
            count
          ),
          { count },
          true
        ),
        okLabel: gettext('Delete permanently'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error'
      });
      if (!confirmed) return;

      await this._runOperation('purge', selection.uuids, {
        query: selection.query,
        summary: (report) => interpolate(
          ngettext(
            'Permanently deleted %(count)s item',
            'Permanently deleted %(count)s items',
            report.counts.done || 0
          ),
          { count: report.counts.done || 0 },
          true
        ),
      });
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    async optimizeItems(rows) {
      const selection = this._selection(rows);
      // Busy from the question on: it reads the conversions first, and a
      // second click meanwhile would ask, then send, twice.
      if (!selection.count || this._optimizing) return;
      this._optimizing = true;
      let report = null;
      try {
        if (!(await window.fileActions.confirmOptimize(selection.count))) return;
        report = await this._runOperation('optimize', selection.uuids, {
          query: selection.query,
          summary: (report) => window.fileActions.optimizeSummary(report),
          batched: true,
        });
      } finally {
        this._optimizing = false;
      }
      // Refused or stopped before the end: the selection is there to try again.
      const whole = report && report.status === 'completed'
        && (report.sent === undefined || report.sent === selection.uuids.length);
      if (whole) window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    bulkDownload(rows) {
      return window.fileActions.downloadArchive(this._rowsOf(this._selection(rows)));
    },

    async bulkTogglePin(rows, add) {
      const selection = this._selection(rows);
      if (!selection.count) return;
      const success = await this._mark(window.fileActions.setPinned, selection, add, gettext('Failed to update pin'));
      if (success !== null) {
        this._announceMarks(success, selection.count - success, add
          ? { done: ngettext('Pinned %(count)s item', 'Pinned %(count)s items', success),
              partial: gettext('Pinned %(success)s items, %(failed)s failed') }
          : { done: ngettext('Unpinned %(count)s item', 'Unpinned %(count)s items', success),
              partial: gettext('Unpinned %(success)s items, %(failed)s failed') });
      }
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },


    // Clipboard operations. *listing* is a whole listing taken in place of
    // items: its query and its count.
    cutToClipboard(items, listing = null) {
      if (!listing && (!items || items.length === 0)) return;
      window.fileClipboard.cut(listing ? [] : this._tagSourceFolder(items), this._tagListingSource(listing));
      const count = listing ? listing.count : items.length;
      window.AppAlert.info(interpolate(
        ngettext('%(count)s item cut to clipboard', '%(count)s items cut to clipboard', count),
        { count },
        true
      ));
    },

    copyToClipboard(items, listing = null) {
      if (!listing && (!items || items.length === 0)) return;
      window.fileClipboard.copy(listing ? [] : this._tagSourceFolder(items), this._tagListingSource(listing));
      const count = listing ? listing.count : items.length;
      window.AppAlert.info(interpolate(
        ngettext('%(count)s item copied to clipboard', '%(count)s items copied to clipboard', count),
        { count },
        true
      ));
    },

    bulkCutToClipboard(rows) {
      const selection = this._selection(rows);
      if (!selection.count) return;
      this.cutToClipboard(this._getItemsFromUuids(selection.uuids), this._listingOf(selection));
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    bulkCopyToClipboard(rows) {
      const selection = this._selection(rows);
      if (!selection.count) return;
      this.copyToClipboard(this._getItemsFromUuids(selection.uuids), this._listingOf(selection));
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    _listingOf(selection) {
      return selection.query ? { query: selection.query, count: selection.count } : null;
    },

    // Where a whole listing was taken from, as _tagSourceFolder says it of
    // items: undefined when the listing is not a folder.
    _tagListingSource(listing) {
      if (!listing) return null;
      const named = listing.query.tag || listing.query.view;
      return { ...listing, sourceFolder: named ? undefined : listing.query.folder || null };
    },

    // Paste needs to know where an item came from: pasting a copy back into
    // its own folder is a plain duplicate ("name (Copy).ext"), not a
    // collision worth a dialog.
    _tagSourceFolder(items) {
      const sourceFolder = this.currentFolder || null;
      return items.map(item => ({ ...item, sourceFolder }));
    },

    _getItemsFromUuids(uuids) {
      return uuids.map(uuid => {
        const row = document.querySelector(`[data-uuid="${uuid}"]`);
        return {
          uuid,
          name: row?.dataset.displayName || '',
          nodeType: row?.dataset.nodeType || 'file'
        };
      });
    },

    // Into the folder named, the one on screen when none is: never into a
    // view that is no folder (Recent, Shared with me), which takes nothing.
    async pasteFromClipboard(targetFolder) {
      const items = window.fileClipboard.getItems();
      const listing = window.fileClipboard.getListing();
      if (!listing && (!items || items.length === 0)) {
        window.AppAlert.warning(gettext('Clipboard is empty'));
        return;
      }
      if (!targetFolder && !this.canUpload) return;

      const isCopy = window.fileClipboard.isCopy();
      const target = targetFolder || this.currentFolder || null;
      if (listing) {
        // Kept on the clipboard when nothing started.
        if (!await this._transferListing(listing, target, { isCopy })) return;
      } else {
        await this._transferItems(items, target, { isCopy });
      }

      // Only clear clipboard on cut (move), keep it for copy
      if (!isCopy) {
        window.fileClipboard.clear();
      }
    },

    // A drop on a folder (listing, breadcrumb or sidebar entry) - see
    // drag_move.js for the gesture, this is where the move happens.
    async moveItemsTo(items, targetFolderId, listing = null) {
      if (listing) {
        if (!await this._transferListing(listing, targetFolderId, { isCopy: false })) return;
      } else {
        if (!items || items.length === 0) return;
        await this._transferItems(items, targetFolderId, { isCopy: false });
      }
      window.dispatchEvent(new CustomEvent('clear-file-selection'));
    },

    // Moves (or copies) every item of a whole listing into targetFolderId.
    // The page holds a part of its rows, so name collisions cannot be asked
    // about one by one: one choice goes for them all, the user's preference
    // or, when it says to ask, a single question. Returns false when that
    // question is closed or the server refuses the operation: nothing
    // started, and what was cut or selected is still there to try again.
    async _transferListing(listing, targetFolderId, { isCopy }) {
      let onConflict;
      // Back into its own folder, a copy is a duplicate the server suffixes
      // and a move has nothing to move: neither collides.
      const staying = listing.sourceFolder !== undefined && (listing.sourceFolder || null) === targetFolderId;
      if (!staying) {
        onConflict = await this._decideListingCollisions();
        if (!onConflict) return false;
      }
      const report = await this._runOperation(isCopy ? 'copy' : 'move', [], {
        target: targetFolderId,
        query: listing.query,
        onConflict,
        summary: (report) => this._pasteSummary(isCopy, report.counts),
      });
      return report !== null;
    },

    // What every name collision of a whole listing does: 'replace',
    // 'rename' or 'skip', null when the user closed the question.
    async _decideListingCollisions() {
      const mode = window.getFilePrefs().nameCollision || 'ask';
      const decided = { replace: 'replace', keep_both: 'rename', skip: 'skip' }[mode];
      if (decided) return decided;
      const answer = await AppDialog.select({
        title: gettext('Files with the same name'),
        okClass: 'btn-module',
        message: gettext('Some of these files may already exist in the destination. What should happen to a file whose name is taken?'),
        options: [
          { value: 'rename', label: gettext('Keep both (rename the new file)') },
          { value: 'replace', label: gettext('Replace the existing file') },
          { value: 'skip', label: gettext('Skip this file') },
        ],
        value: 'rename',
        okLabel: gettext('Continue'),
        icon: 'files',
        iconClass: 'bg-module/15 text-module',
      });
      return answer || null;
    },

    // Moves (or copies) every item into targetFolderId, resolving name
    // collisions the way the user's preference says, and announces the
    // outcome. Items carry {uuid, name, nodeType} and optionally the
    // sourceFolder they were taken from.
    async _transferItems(items, targetFolderId, { isCopy }) {
      // Only a file landing in another folder can collide with a sibling:
      // folders are never unique-checked, and a copy into its own folder is
      // just a duplicate the server suffixes on its own. An item whose origin
      // is unknown (dragged from favorites, recent, a tag) is checked too.
      const collidable = items.filter(
        item => item.nodeType === 'file'
          && (item.sourceFolder === undefined || (item.sourceFolder || null) !== targetFolderId)
      );
      const decisions = await this._decideNameCollisions(collidable, { targetFolderId });

      // A collision decided as 'skip' is the server's to skip, so it counts
      // with the rest. An item with no collision at pre-check time still
      // refuses one that appears before its turn, rather than let the copy
      // default rename it silently.
      const payload = items.map((item) => {
        const onConflict = decisions.get(item) || (collidable.includes(item) ? 'error' : null);
        return onConflict ? { uuid: item.uuid, on_conflict: onConflict } : { uuid: item.uuid };
      });
      await this._runOperation(isCopy ? 'copy' : 'move', items.map((item) => item.uuid), {
        target: targetFolderId,
        items: payload,
        summary: (report) => this._pasteSummary(isCopy, report.counts),
      });
    },

    async createShortcut(uuid, name) {
      const folder = await AppDialog.folderPicker({
        title: gettext('Create shortcut'),
        message: interpolate(gettext('Choose where to put a shortcut to "%(name)s".'), { name }, true),
        okLabel: gettext('Create'),
        okClass: 'btn-module',
        icon: 'file-symlink',
        iconClass: 'bg-module/15 text-module',
      });
      if (!folder) return;

      try {
        const resp = await fetch('/api/v1/files', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          // A name already taken there gets the next free "name (Copy)".
          body: JSON.stringify({
            name,
            node_type: 'shortcut',
            shortcut_target: uuid,
            parent: folder.uuid || null,
            on_conflict: 'rename',
          }),
        });
        if (!resp.ok) {
          window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Failed to create shortcut')));
          return;
        }
        window.AppAlert.success(interpolate(
          gettext('Shortcut created in "%(folder)s"'), { folder: folder.name }, true
        ));
        // Root is null on both sides: the picker's root and an empty dataset.
        if ((folder.uuid || null) === (this.currentFolder || null)) {
          this.refreshFolderBrowser([(await resp.json()).uuid]);
        }
      } catch (e) {
        window.AppAlert.error(gettext('Failed to create shortcut'));
      }
    },

    async extractArchive(uuid, name) {
      const folder = await AppDialog.folderPicker({
        title: gettext('Extract archive'),
        message: interpolate(gettext('Choose where to extract "%(name)s".'), { name }, true),
        okLabel: gettext('Extract'),
        okClass: 'btn-module',
        icon: 'archive-restore',
        iconClass: 'bg-module/15 text-module',
      });
      if (!folder) return;

      await this._runOperation('extract', [uuid], {
        target: folder.uuid || null,
        summary: () => interpolate(gettext('"%(name)s" extracted'), { name }, true),
      });
    },

    // A folder the sync does not reach (a group's, one shared with the
    // user) is refused with a 4xx and only refreshed: that is no failure.
    // A server or a network that fails is one, and is said.
    async syncAndRefreshFolderBrowser() {
      const folderId = this.currentFolder;
      const syncUrl = folderId
        ? `/api/v1/files/${folderId}/sync`
        : '/api/v1/files/sync';
      const failed = gettext('Could not sync the folder with its storage');
      try {
        const response = await fetch(syncUrl, {
          method: 'POST',
          headers: {
            'X-CSRFToken': getCSRFToken(),
          },
        });
        if (response.status >= 500) {
          window.AppAlert.error(await window.apiErrorFrom(response, failed));
        }
      } catch (error) {
        window.AppAlert.error(await window.apiErrorFrom(null, failed));
      }

      // Asked for by the user: the whole browser, under its loading veil.
      window.folderNav.refreshListing(this.$ajax);
      window.dispatchEvent(new CustomEvent('pinned-folders-changed'));
    },

    // The listing changed: the rows of *uuids* are placed again when the
    // caller knows which nodes it changed, every loaded row is rendered
    // again otherwise (table.js). A page with no listing on screen renders
    // the browser again.
    refreshFolderBrowser(uuids) {
      if (!document.getElementById('listing-body')) {
        window.folderNav.refreshListing(this.$ajax);
        return;
      }
      const refresh = () => {
        window.dispatchEvent(new CustomEvent('refresh-listing', { detail: uuids ? { uuids } : {} }));
      };
      refresh();
      if (uuids) this._onceListingLands(refresh);
    },

    // A render of the listing already on its way read its rows before they
    // changed, and lands over the ones just placed: `again` runs when it
    // does. Nothing is on its way most of the time, and nothing is queued.
    _onceListingLands(again) {
      const busy = (id) => document.getElementById(id)?.getAttribute('aria-busy') === 'true';
      if (busy('folder-browser')) {
        window.addEventListener('folder-browser-replaced', again, { once: true });
      } else if (busy('listing-body')) {
        const landed = (event) => {
          if (event.target?.id !== 'listing-body') return;
          document.removeEventListener('ajax:merged', landed);
          again();
        };
        document.addEventListener('ajax:merged', landed);
      }
    },

    // --- Tag navigation (the contract the shared tag partials call) ---
    tagViewHref(tag) {
      return '/files?tag=' + tag.uuid;
    },

    openTagView(tag) {
      window.folderNav.navigateTo(this.tagViewHref(tag));
    },

    // --- Tag picker (context menu "Tags" action) ---
    // The tags mixin operates on `selectedFile`, which the properties panel
    // also owns. The picker borrows it while open and hands it back on close.
    tagPickerName: '',
    _tagPickerOpen: false,
    _tagPickerRestore: null,

    async openTagPicker(uuid, name) {
      this.tagPickerName = name || '';
      this._tagPickerRestore = this.selectedFile;

      // Same file as the open properties panel: reuse its live object so the
      // chips there stay in sync with what the picker toggles.
      if (!this.selectedFile || this.selectedFile.uuid !== uuid) {
        const resp = await fetch(`/api/v1/files/${uuid}`);
        if (!resp.ok) {
          window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Failed to load tags')));
          return;
        }
        const data = await resp.json();
        this.selectedFile = { uuid, tags: data.tags || [] };
      }

      this._tagPickerOpen = true;
      document.getElementById('tag-picker-dialog')?.showModal();
    },

    closeTagPicker() {
      document.getElementById('tag-picker-dialog')?.close();
      this.onTagPickerClosed();
    },

    // Hands `selectedFile` back to whoever owned it before the picker.
    // Every dismissal path (Done, backdrop, Escape) routes here, so it
    // must stay idempotent - the guard is what makes it so.
    onTagPickerClosed() {
      if (!this._tagPickerOpen) return;
      this._tagPickerOpen = false;
      this.selectedFile = this._tagPickerRestore;
      this._tagPickerRestore = null;
      this.tagPickerName = '';
    },


    init() {
      this._initFileActions();
      this.loadTags();

      // Catch up on changes made elsewhere while the stream was down
      // (resumed tab, or a bfcache restore after a mobile back). The listing
      // is server-rendered, so its loaded rows are rendered again rather than
      // patched; the selection outlives it (table.js).
      // Anything may have changed while the stream was down, the folder's
      // own name and the tags the toolbar offers included: the whole
      // browser is rendered again, its loaded rows kept.
      window.addEventListener('sse:reconnect', () => {
        this.loadTags();
        window.folderNav.refreshListing(this.$ajax);
      });

      // A file still being scanned and previewed shows a spinner rendered
      // server-side: its item is rendered again once its thumbnail is drawn,
      // so the preview shows while the rest of the pipeline runs, and again
      // once the pipeline settles, so the spinner goes. A batch upload
      // settles one file after another, so the files are grouped, without
      // waiting for the end of the batch. The listing on screen refreshes
      // the ones it holds (refreshHeldItems in table.js) and ignores the rest.
      const processed = new Set();
      const refreshProcessed = window.coalesceCalls(() => {
        const uuids = Array.from(processed);
        processed.clear();
        window.dispatchEvent(new CustomEvent('refresh-listing-items', { detail: { uuids } }));
      }, {
        wait: 400,
        maxWait: 2000,
      });
      const onProcessed = (e) => {
        const uuid = e.detail && e.detail.file;
        if (!uuid) return;
        if (e.type === 'sse:files.processing.settled' && this.propertiesUuid === uuid) {
          this.reloadPropertiesPanel();
        }
        processed.add(uuid);
        refreshProcessed();
      };
      window.addEventListener('sse:files.preview.generated', onProcessed);
      window.addEventListener('sse:files.processing.settled', onProcessed);

      // Whoever started it - this page, another tab's panel, a page reload -
      // what an operation changed shows once it is over.
      window.addEventListener('file-operation-finished', () => {
        window.dispatchEvent(new CustomEvent('pinned-folders-changed'));
        this.refreshFolderBrowser();
      });

      // Listen for form submissions from dialogs
      window.addEventListener('create-folder', (e) => this.createFolder(e.detail.name));
      window.addEventListener('create-file', (e) => this.createFile(e.detail.name, e.detail.fileType, e.detail.customExt));
      window.addEventListener('rename-item', (e) => this.renameItem(e.detail.uuid, e.detail.name));
      window.addEventListener('create-group-folder', (e) => {
        window.fileActions.createGroupFolder(e.detail.groupId, e.detail.groupName)
          .then(() => window.dispatchEvent(new CustomEvent('group-folders-changed')))
          .catch((err) => window.AppAlert.error(err.message || gettext('Failed to create group folder')));
      });

      // The sidebar's Tags section lives outside this component and asks
      // for the dialogs it cannot open itself.
      window.addEventListener('open-tag-manager', () => this.openTagManager());
      window.addEventListener('open-tag-dialog', () => this.showTagModal());

      // Tag chips are rendered server-side in the listing, so any tag edit
      // or assignment needs a re-render. Debounced: ticking several
      // checkboxes in a row should cost one swap, not one per click.
      window.addEventListener('tags-changed', () => {
        clearTimeout(this._tagsRefreshTimer);
        this._tagsRefreshTimer = setTimeout(() => {
          const viewedTag = new URLSearchParams(window.location.search).get('tag');
          // Deleting the tag we're looking at leaves a view that now 404s.
          if (viewedTag && !this.allTags.some((t) => t.uuid === viewedTag)) {
            const link = document.getElementById('folder-nav-replace');
            if (link) {
              link.href = '/files';
              link.click();
              return;
            }
          }
          // The filter's tag list and chips are part of the toolbar.
          window.folderNav.refreshListing(this.$ajax);
        }, 400);
      });

      // Properties panel events
      window.addEventListener('open-properties', (e) => {
        const { uuid, nodeType } = e.detail;
        this.openPropertiesPanel(uuid, nodeType);
      });
      window.addEventListener('viewer-file-shown', (e) => this.followViewer(e.detail));
      window.addEventListener('nav:restore', () => this.followPropertiesUrl());
      this.followPropertiesUrl();
      this.receiveIncomingFiles();
      // Starred from the viewer: the listing's star column and the panel follow.
      window.addEventListener('file-favorite-changed', (e) => {
        this.refreshFolderBrowser([e.detail.uuid]);
        if (this.propertiesUuid === e.detail.uuid) this.reloadPropertiesPanel();
      });

      window.addEventListener('shares-changed', () => this.reloadPropertiesPanel());
      // A contributed section of the panel changed what it renders.
      window.addEventListener('properties-section-changed', () => this.reloadPropertiesPanel());

      // alpine-ajax marks every swap target aria-busy for the life of its
      // request. Listening on the document, that attribute is what tells a
      // folder navigation (sidebar links live outside this component) apart
      // from a properties-panel or activity refresh.
      document.addEventListener('ajax:send', () => {
        if (document.getElementById('folder-browser')?.getAttribute('aria-busy') === 'true') {
          this.folderLoading = true;
        }
      });
      // Failures bubble up here for every request, and a properties panel
      // failing must not take the veil off a folder still loading. On
      // ajax:missing the event names its target. On ajax:error it does
      // not, but alpine-ajax releases the target's aria-busy right after
      // dispatching, so the attribute answers once this handler yields.
      document.addEventListener('ajax:missing', (e) => {
        if (e.detail?.target?.id === 'folder-browser') this.folderLoading = false;
      });
      document.addEventListener('ajax:error', () => {
        queueMicrotask(() => {
          if (document.getElementById('folder-browser')?.getAttribute('aria-busy') !== 'true') {
            this.folderLoading = false;
          }
        });
      });

      // Close properties panel on folder navigation (but not on same-folder
      // refresh, nor on a back or forward onto an entry that had it open)
      this._lastViewUrl = null;
      window.addEventListener('folder-browser-replaced', (e) => {
        this.folderLoading = false;
        const newUrl = e.detail?.viewUrl;
        if (this._lastViewUrl && newUrl && newUrl !== this._lastViewUrl
            && this.showPropertiesPanel && !this.propertiesAddressed()) {
          this.closePropertiesPanel();
        }
        this._lastViewUrl = newUrl;
      });
    }
  };
};
