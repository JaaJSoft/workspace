// Mail folders: load, tree, expand/collapse, selection, refresh, classify,
// folder context menu actions (rename, move, hide, delete, restore),
// folder icon picker, drag-and-drop targets, hidden folders dialog.
window.mailFoldersMixin = function mailFoldersMixin() {
  return {
    // ----- Folders -----
    async loadFolders(accountUuid) {
      const res = await this._fetch(`/api/v1/mail/folders?account=${accountUuid}`);
      if (res.ok) {
        const data = await res.json();
        this.folders[accountUuid] = data;
      }

    },

    // Resolve a folder UUID that may predate a merge to the folder actually
    // in the sidebar: the canonical that owns it. Aliases are absent from
    // the folder payload, so a bare uuid match misses them.
    _resolveFolderUuid(accountUuid, folderUuid) {
      const flds = this.folders[accountUuid] || [];
      return flds.find(f => f.uuid === folderUuid)
        || flds.find(f => (f.aliases || []).some(a => a.uuid === folderUuid))
        || null;
    },

    getFolders(accountUuid) {
      const flds = this.folders[accountUuid] || [];
      // Sort: inbox first, then by type, then alpha
      const order = ['inbox', 'drafts', 'sent', 'archive', 'spam', 'trash', 'other'];
      return [...flds].sort((a, b) => {
        const ai = order.indexOf(a.type);
        const bi = order.indexOf(b.type);
        if (ai !== bi) return ai - bi;
        return a.display_name.localeCompare(b.display_name);
      });
    },

    toggleAccountExpanded(uuid) {
      this.expandedAccounts[uuid] = !this.expandedAccounts[uuid];

    },

    folderIcon(type) {
      const map = {
        inbox: 'inbox',
        sent: 'send',
        drafts: 'file-edit',
        trash: 'trash-2',
        spam: 'alert-triangle',
        archive: 'archive',
        other: 'folder',
      };
      return map[type] || 'folder';
    },

    // ----- Folder tree -----
    getFolderTree(accountUuid) {
      const flds = this.folders[accountUuid] || [];
      const specialTypes = new Set(['inbox', 'sent', 'drafts', 'trash', 'spam', 'archive']);
      const typeOrder = ['inbox', 'drafts', 'sent', 'archive', 'spam', 'trash', 'other'];

      // Separate special vs other folders
      const special = [];
      const other = [];
      for (const f of flds) {
        if (specialTypes.has(f.type)) special.push(f);
        else other.push(f);
      }

      // Sort special by type order
      special.sort((a, b) => typeOrder.indexOf(a.type) - typeOrder.indexOf(b.type));

      // Sort "other" by full IMAP name so parents always come before children
      other.sort((a, b) => a.name.localeCompare(b.name));

      const tree = [];
      const nodeMap = {};

      // Add special folders at root
      for (const folder of special) {
        const node = { folder, children: [], depth: 0 };
        tree.push(node);
        nodeMap[folder.name] = node;
      }

      // Build hierarchy for "other" folders
      for (const folder of other) {
        const sep = folder.name.includes('/') ? '/' : (folder.name.includes('.') ? '.' : null);
        let parentNode = null;
        let depth = 0;
        if (sep) {
          const lastSep = folder.name.lastIndexOf(sep);
          if (lastSep > 0) {
            const parentName = folder.name.substring(0, lastSep);
            parentNode = nodeMap[parentName];
            if (parentNode) {
              depth = parentNode.depth + 1;
            }
          }
        }

        const node = { folder, children: [], depth };
        nodeMap[folder.name] = node;

        if (parentNode) {
          parentNode.children.push(node);
        } else {
          tree.push(node);
        }
      }

      return tree;
    },

    _flattenTree(nodes) {
      const result = [];
      for (const node of nodes) {
        result.push(node);
        // Default to expanded for parent folders (unless explicitly collapsed)
        const expanded = node.children.length > 0 &&
          (this.expandedFolders[node.folder.name] === undefined || this.expandedFolders[node.folder.name]);
        if (expanded) {
          result.push(...this._flattenTree(node.children));
        }
      }
      return result;
    },

    getFlatFolderTree(accountUuid) {
      return this._flattenTree(this.getFolderTree(accountUuid));
    },

    // Flat list of an account's folders in sidebar tree order (special types
    // first, then nested "other" folders by IMAP path), each tagged with
    // `_depth` for indentation. Unlike getFlatFolderTree this ignores the
    // expand/collapse state, so folder pickers always list every folder.
    flatFolderOptions(accountUuid) {
      const result = [];
      const flatten = (nodes) => {
        for (const node of nodes) {
          result.push({ ...node.folder, _depth: node.depth });
          flatten(node.children);
        }
      };
      flatten(this.getFolderTree(accountUuid));
      return result;
    },

    toggleFolderExpanded(folderName) {
      // Default is expanded (true), so toggling undefined -> false
      const current = this.expandedFolders[folderName] === undefined ? true : this.expandedFolders[folderName];
      this.expandedFolders[folderName] = !current;

    },

    getSubtreeUnreadCount(node) {
      let count = node.folder.unread_count || 0;
      for (const child of node.children) {
        count += this.getSubtreeUnreadCount(child);
      }
      return count;
    },

    // ----- Folder selection -----
    // A folder or a label is the scope of one list, not a page of its own:
    // switching rewrites the entry on every screen size, and only opening a
    // message adds one, so back leaves mail instead of replaying the drawer.
    selectUnifiedInbox() {
      return this._switchScope(null, null);
    },

    // What the list showed was deleted. Its rows go first: they would stay
    // under All Inboxes if that one failed to load.
    _leaveDeletedScope() {
      this.messages = [];
      this.totalMessages = 0;
      this.hasMoreMessages = false;
      return this.selectUnifiedInbox();
    },

    selectFolder(folder) {
      return this._switchScope(folder, null);
    },

    _switchScope(folder, label) {
      const loading = this._enterScope(folder, label);
      window.navHistory.replace(this._mailUrl());
      this._closeDrawerOnMobile();
      return loading;
    },

    // Lists a folder, a label, or the unified inbox when both are null.
    // Writes no history.
    _enterScope(folder, label) {
      this.unifiedInbox = !folder && !label;
      this.selectedFolder = folder;
      this.selectedLabel = label;
      this._clearMessage();
      this.selectedMessages = [];
      this.currentPage = 1;
      this._resetFilters();
      return this.loadMessages();
    },

    getTotalInboxUnread() {
      let total = 0;
      for (const accId in this.folders) {
        for (const f of this.folders[accId]) {
          if (f.type === 'inbox') total += (f.unread_count || 0);
        }
      }
      return total;
    },

    // Whether the list on screen spans every account, so a refresh syncs them all.
    _listSpansAccounts() {
      return !!(this.unifiedInbox || this.selectedLabel || this.filters.everywhere);
    },

    async refreshFolder() {
      if (this._listSpansAccounts()) {
        // Sync them all in parallel. One that fails does not keep the
        // others' mail from showing.
        const synced = await Promise.allSettled(this.accounts.map(
          acc => this.syncAccount(acc.uuid, { reload: false }),
        ));
        if (synced.some(result => result.status === 'rejected')) {
          window.AppAlert.error(gettext('Some accounts could not be synced.'));
        }
        if (this.selectedLabel) await this.fetchLabels();
        this.loadMessages();
        return;
      }
      const accountUuid = this.selectedFolder?.account.uuid;
      if (!accountUuid) return;
      await this.syncAccount(accountUuid);
    },

    async classifyFolder() {
      if (this.classifyingFolder) return;
      this.classifyingFolder = true;
      try {
        const csrfToken = getCSRFToken();
        const body = { type: 'classify' };
        if (this.selectedFolder) body.folder = this.selectedFolder.uuid;
        const resp = await fetch('/api/v1/ai/tasks', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
          body: JSON.stringify(body),
        });
        if (resp.ok) {
          setTimeout(() => this.loadMessages(), 3000);
        }
      } catch (e) {
        console.warn('Classify failed:', e);
      } finally {
        this.classifyingFolder = false;
      }
    },

    // ----- Folder context menu -----
    openFolderContextMenu(event, folder) {
      event.preventDefault();
      if (!document.getElementById('folder-context-menu')) return;

      this.folderCtx.folder = folder;
      this.folderCtx.x = event.clientX;
      this.folderCtx.y = event.clientY;
      this.folderCtx.open = true;
    },

    async folderCtxAction(action) {
      const folder = this.folderCtx.folder;
      this.folderCtx.open = false;
      if (!folder) return;

      switch (action) {
        case 'refresh':
          this.selectFolder(folder);
          break;
        case 'mark_all_read':
          await this._markFolderAllRead(folder);
          break;
        case 'change_icon':
          this.showFolderIconPicker(folder);
          break;
        case 'toggle_classify':
          await this._toggleFolderClassify(folder);
          break;
        case 'create':
          await this._createFolder(folder.account.uuid, folder);
          break;
        case 'rename':
          await this._renameFolder(folder);
          break;
        case 'move':
          await this._moveFolder(folder);
          break;
        case 'hide':
          await this._hideFolder(folder);
          break;
        case 'merge':
          await this._mergeFolder(folder);
          break;
        case 'merged_folders':
          await this._showMergedFolders({ uuid: folder.account.uuid });
          break;
        case 'delete':
          await this._deleteFolder(folder);
          break;
        case 'sync':
          this.syncAccount(folder.account.uuid);
          break;
      }
    },

    async _markFolderAllRead(folder) {
      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}/mark-read`, {
        method: 'POST',
      });
      // A 502 is a mailbox whose server refused the flag: its messages stay
      // unread, those of the other mailboxes merged with it are read, which
      // the counts read again show. Nothing on screen is marked read.
      if (res.status === 502) {
        window.AppAlert.warning(await window.apiErrorFrom(
          res,
          gettext('The mail server refused to mark these messages read. Try again later.'),
        ));
        await this.loadFolders(folder.account.uuid);
        return;
      }
      if (!res.ok) return;
      folder.unread_count = 0;
      // The rows of its mailboxes: the list open may be another folder's.
      const mailboxes = new Set([folder.uuid, ...(folder.aliases || []).map(a => a.uuid)]);
      const ofFolder = (message) => mailboxes.has(message.folder?.uuid);
      this.messages.forEach(m => { if (ofFolder(m)) m.is_read = true; });
      if (this.messageDetail && ofFolder(this.messageDetail)) this.messageDetail.is_read = true;
      // Backend recomputed MailLabel.unread_count for affected labels;
      // pull fresh values so sidebar label badges don't stay stale.
      // Recomputing locally from this.messages would under-count: that
      // array only holds the current page, so messages in other pages or
      // folders attached to the same label wouldn't be considered.
      await this.fetchLabels();
    },

    async _createFolder(accountUuid, parentFolder) {
      const isSubfolder = parentFolder && parentFolder.type === 'other';
      const title = isSubfolder ? gettext('New subfolder') : gettext('New folder');
      const message = isSubfolder
        ? interpolate(gettext('Create a subfolder in "%(name)s".'), { name: parentFolder.display_name }, true)
        : gettext('Enter a name for the new folder.');

      const name = await AppDialog.prompt({
        title,
        message,
        placeholder: gettext('Folder name'),
        okLabel: gettext('Create'),
        okClass: 'btn-module',
        icon: 'folder-plus',
        iconClass: 'bg-module/15 text-module',
      });
      if (!name) return;

      const body = { account: accountUuid, display_name: name };
      if (isSubfolder) {
        body.parent = parentFolder.uuid;
      }

      const res = await this._fetch('/api/v1/mail/folders', {
        method: 'POST',
        body,
      });

      if (res.ok) {
        // Auto-expand parent so the new subfolder is visible
        if (isSubfolder) {
          this.expandedFolders[parentFolder.name] = true;
        }
        await this.loadFolders(accountUuid);

      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to create folder')) });
      }
    },

    async _renameFolder(folder) {
      if (folder.type !== 'other') return;

      const name = await AppDialog.prompt({
        title: gettext('Rename folder'),
        value: folder.display_name,
        okLabel: gettext('Rename'),
        okClass: 'btn-module',
        icon: 'pencil',
        iconClass: 'bg-module/15 text-module',
      });
      if (!name || name === folder.display_name) return;

      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}`, {
        method: 'PATCH',
        body: { display_name: name },
      });

      if (res.ok) {
        const updated = await res.json();
        // Update local state
        const flds = this.folders[folder.account.uuid] || [];
        const idx = flds.findIndex(f => f.uuid === folder.uuid);
        if (idx !== -1) flds[idx] = { ...flds[idx], ...updated };
        if (this.selectedFolder?.uuid === folder.uuid) {
          Object.assign(this.selectedFolder, updated);
        }

      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to rename folder')) });
      }
    },

    async _deleteFolder(folder) {
      if (folder.type !== 'other') return;

      const ok = await AppDialog.confirm({
        title: gettext('Delete folder'),
        message: interpolate(
          gettext('Delete "%(name)s" and all its messages? This cannot be undone.'),
          { name: folder.display_name },
          true,
        ),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}`, {
        method: 'DELETE',
      });

      if (res.ok) {
        // Remove from local state
        const flds = this.folders[folder.account.uuid];
        if (flds) {
          this.folders[folder.account.uuid] = flds.filter(f => f.uuid !== folder.uuid);
        }
        if (this.selectedFolder?.uuid === folder.uuid) {
          this.selectedFolder = null;
          this.messages = [];
          this._clearMessage();
          window.navHistory.replace(this._mailUrl());
        }

      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to delete folder')) });
      }
    },

    async _moveFolder(folder) {
      if (folder.type !== 'other') return;

      const accountUuid = folder.account.uuid;
      const allFolders = this.folders[accountUuid] || [];

      // Collect own descendants (cannot move into self or own children).
      // IMAP delimiters vary by server (Gmail uses '/', Dovecot often '.').
      // The real delimiter is on the account, not on the folder, so both
      // common separators are tested - the names of a given account's
      // children only use one of them, so no false positives in practice.
      const ownPrefixes = [folder.name + '/', folder.name + '.'];
      const excluded = new Set([folder.uuid]);
      for (const f of allFolders) {
        if (ownPrefixes.some(p => f.name.startsWith(p))) excluded.add(f.uuid);
      }

      // Build target options: root + eligible folders
      const options = [{ label: gettext('/ (Root)'), value: '' }];
      const tree = this.getFolderTree(accountUuid);
      const flatten = (nodes, depth) => {
        for (const node of nodes) {
          if (!excluded.has(node.folder.uuid)) {
            const indent = '\u00A0\u00A0'.repeat(depth);
            options.push({
              label: indent + node.folder.display_name,
              value: node.folder.uuid,
            });
          }
          flatten(node.children, depth + 1);
        }
      };
      flatten(tree, 0);

      // '' is the root: a select has no null value.
      const currentParent = folder.parent ? folder.parent.uuid : '';

      const selected = await AppDialog.select({
        title: gettext('Move folder'),
        message: interpolate(gettext('Move "%(name)s" to:'), { name: folder.display_name }, true),
        options,
        value: currentParent,
        okLabel: gettext('Move'),
        okClass: 'btn-module',
        icon: 'folder-input',
        iconClass: 'bg-module/15 text-module',
      });
      if (selected === null || selected === undefined) return;

      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}`, {
        method: 'PATCH',
        body: { parent: selected || null },
      });

      if (res.ok) {
        await this.loadFolders(accountUuid);
        // If the moved folder was selected, update reference
        if (this.selectedFolder?.uuid === folder.uuid) {
          const flds = this.folders[accountUuid] || [];
          const updated = flds.find(f => f.uuid === folder.uuid);
          if (updated) this.selectedFolder = updated;
        }

      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to move folder')) });
      }
    },

    // ----- Hide/unhide folders -----
    async _hideFolder(folder) {
      if (folder.type !== 'other') return;

      const ok = await AppDialog.confirm({
        title: gettext('Hide folder'),
        message: interpolate(
          gettext('Hide "%(name)s"? It will no longer appear in the sidebar or search results. You can restore it from the account menu.'),
          { name: folder.display_name },
          true,
        ),
        okLabel: gettext('Hide'),
        okClass: 'btn-module',
        icon: 'eye-off',
        iconClass: 'bg-module/15 text-module',
      });
      if (!ok) return;

      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}`, {
        method: 'PATCH',
        body: { is_hidden: true },
      });

      if (res.ok) {
        const flds = this.folders[folder.account.uuid];
        if (flds) {
          this.folders[folder.account.uuid] = flds.filter(f => f.uuid !== folder.uuid);
        }
        if (this.selectedFolder?.uuid === folder.uuid) {
          this.selectedFolder = null;
          this.messages = [];
          this._clearMessage();
          window.navHistory.replace(this._mailUrl());
        }

      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to hide folder')) });
      }
    },

    // ----- Merge folders -----
    async _mergeFolder(folder) {
      const accountUuid = folder.account.uuid;
      const options = this.flatFolderOptions(accountUuid)
        .filter(f => f.uuid !== folder.uuid)
        .map(f => ({
          label: '  '.repeat(f._depth || 0) + f.display_name,
          value: f.uuid,
        }));
      if (options.length === 0) {
        await AppDialog.error({ message: gettext('This account has no other folder to merge into.') });
        return;
      }

      const target = await AppDialog.select({
        title: gettext('Merge folder'),
        message: interpolate(
          gettext('Mail in "%(name)s" will show up in the folder you pick, and new mail will be filed there. Nothing moves on the server.'),
          { name: folder.display_name },
          true,
        ),
        options,
        okLabel: gettext('Merge'),
        okClass: 'btn-module',
        icon: 'git-merge',
        iconClass: 'bg-module/15 text-module',
      });
      if (!target) return;

      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}`, {
        method: 'PATCH',
        body: { alias_of: target },
      });

      if (res.ok) {
        await this.loadFolders(accountUuid);
        // The merged folder is gone from the sidebar: follow the user to the
        // folder their mail is now under rather than leaving a dead selection.
        if (this.selectedFolder?.uuid === folder.uuid) {
          const flds = this.folders[accountUuid] || [];
          this.selectedFolder = flds.find(f => f.uuid === target) || null;
          await this.loadMessages();
        }
      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to merge folder')) });
      }
    },

    async _showMergedFolders(account) {
      // Claim the dialog before the request, then drop a response that a
      // later open has superseded: unmergeFolder files against whichever
      // account is stored here, so a stale list would act on the wrong one.
      this.mergedGroupsAccount = account.uuid;
      const res = await this._fetch(
        `/api/v1/mail/folders?account=${account.uuid}&include_aliases=true&include_hidden=true`,
      );
      if (!res.ok) return;
      const all = await res.json();
      if (this.mergedGroupsAccount !== account.uuid) return;
      this.mergedGroups = all
        .filter(f => !f.alias_of && (f.aliases || []).length > 0)
        .map(f => ({ canonical: f, aliases: f.aliases }));
      document.getElementById('mail-merged-folders-dialog').showModal();
    },

    async unmergeFolder(aliasUuid) {
      const accountUuid = this.mergedGroupsAccount;
      const res = await this._fetch(`/api/v1/mail/folders/${aliasUuid}`, {
        method: 'PATCH',
        body: { alias_of: null },
      });
      if (res.ok) {
        this.mergedGroups = this.mergedGroups
          .map(g => ({ ...g, aliases: g.aliases.filter(a => a.uuid !== aliasUuid) }))
          .filter(g => g.aliases.length > 0);
        if (accountUuid) await this.loadFolders(accountUuid);
        if (this.mergedGroups.length === 0) {
          document.getElementById('mail-merged-folders-dialog').close();
        }
      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to unmerge folder')) });
      }
    },

    async _toggleFolderClassify(folder) {
      const next = !folder.is_ai_classified;
      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}`, {
        method: 'PATCH',
        body: { is_ai_classified: next },
      });

      if (res.ok) {
        // Mutate the reactive folder object so the context-menu label
        // ("Disable/Enable auto-labeling") reflects the new state next open.
        folder.is_ai_classified = next;
        if (this.selectedFolder?.uuid === folder.uuid) {
          this.selectedFolder.is_ai_classified = next;
        }
      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to update folder')) });
      }
    },

    async _showHiddenFolders(account) {
      const res = await this._fetch(`/api/v1/mail/folders?account=${account.uuid}&include_hidden=true`);
      if (!res.ok) return;
      const allFolders = await res.json();
      this.hiddenFolders = allFolders.filter(f => f.is_hidden);
      this.hiddenFoldersSearch = '';
      document.getElementById('mail-hidden-folders-dialog').showModal();

    },

    async restoreFolder(folder) {
      const res = await this._fetch(`/api/v1/mail/folders/${folder.uuid}`, {
        method: 'PATCH',
        body: { is_hidden: false },
      });
      if (res.ok) {
        this.hiddenFolders = this.hiddenFolders.filter(f => f.uuid !== folder.uuid);
        await this.loadFolders(folder.account.uuid);

        if (this.hiddenFolders.length === 0) {
          document.getElementById('mail-hidden-folders-dialog').close();
        }
      } else {
        await AppDialog.error({ message: await window.apiErrorFrom(res, gettext('Failed to restore folder')) });
      }
    },

    // ----- Folder icon picker -----
    showFolderIconPicker(folder) {
      this.folderIconEdit = {
        uuid: folder.uuid,
        name: folder.display_name,
        icon: folder.icon || null,
        color: folder.color || null,
      };
      document.getElementById('mail-folder-icon-dialog').showModal();

    },

    // `uuid` is the folder the choice was made on, which the dialog may
    // have left for another one by the time the save lands.
    onFolderIconSaved(icon, color, uuid) {
      for (const accountUuid of Object.keys(this.folders)) {
        const flds = this.folders[accountUuid];
        if (!flds) continue;
        const folder = flds.find(f => f.uuid === uuid);
        if (folder) {
          folder.icon = icon;
          folder.color = color;
          break;
        }
      }
      if (this.selectedFolder?.uuid === uuid) {
        this.selectedFolder.icon = icon;
        this.selectedFolder.color = color;
      }
    },

    // ----- Move target list -----
    getMoveTargetFolders(msg) {
      if (!msg) return [];
      const accountId = msg.account?.uuid || this.selectedFolder?.account.uuid;
      if (!accountId) return [];
      const currentFolderId = msg.folder?.uuid || this.selectedFolder?.uuid;
      const tree = this.getFolderTree(accountId);
      const result = [];
      const flatten = (nodes, depth) => {
        for (const node of nodes) {
          if (node.folder.uuid !== currentFolderId) {
            result.push({ ...node.folder, _depth: depth });
          }
          flatten(node.children, depth + 1);
        }
      };
      flatten(tree, 0);
      return result;
    },

    // ----- Drag & drop (folders) -----
    onMsgDragStart(event, msg) {
      // If the dragged message is in the selection, drag all selected; otherwise just this one
      let ids;
      if (this.selectedMessages.length > 0 && this.selectedMessages.includes(msg.uuid)) {
        ids = [...this.selectedMessages];
      } else {
        ids = [msg.uuid];
      }
      this._draggingMsgIds = ids;
      event.dataTransfer.effectAllowed = 'copyMove';
      event.dataTransfer.setData('text/plain', JSON.stringify(ids));
      // Custom drag image label
      const count = ids.length;
      const label = document.createElement('div');
      label.textContent = interpolate(ngettext('%(count)s message', '%(count)s messages', count), { count }, true);
      label.className = 'badge badge-module badge-sm';
      label.style.position = 'absolute';
      label.style.top = '-9999px';
      document.body.appendChild(label);
      event.dataTransfer.setDragImage(label, 0, 0);
      setTimeout(() => label.remove(), 0);
    },

    onMsgDragEnd(event) {
      this._draggingMsgIds = null;
      this.dragOverFolder = null;
      this.dragOverLabel = null;
    },

    onFolderDragOver(event, folder) {
      // Only highlight if it's not the current folder
      if (folder.uuid !== this.selectedFolder?.uuid) {
        event.dataTransfer.dropEffect = 'move';
        this.dragOverFolder = folder;
      } else {
        event.dataTransfer.dropEffect = 'none';
      }
    },

    onFolderDragLeave(event, folder) {
      if (this.dragOverFolder?.uuid === folder.uuid) {
        this.dragOverFolder = null;
      }
    },

    onFolderDrop(event, folder) {
      this.dragOverFolder = null;
      if (folder.uuid === this.selectedFolder?.uuid) return;
      try {
        const raw = event.dataTransfer.getData('text/plain');
        const ids = JSON.parse(raw);
        if (Array.isArray(ids) && ids.length > 0) {
          this.moveMessages(ids, folder);
        }
      } catch (e) {}
      this._draggingMsgIds = null;
    },
  };
};
