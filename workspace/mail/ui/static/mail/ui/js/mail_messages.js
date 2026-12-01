// Mail messages: list, pagination, selection, flags (read/star), delete,
// batch actions, filters, search, message context menu, attachment save,
// move messages, move dialog, archive and spam, original message (headers,
// .eml), message navigation.

// Rows asked for at a time.
const MAIL_PAGE_SIZE = 50;

// What the batch endpoint takes for each action of the page.
const MAIL_BATCH_REQUESTS = {
  mark_read: { action: 'edit', data: { is_read: true } },
  mark_unread: { action: 'edit', data: { is_read: false } },
  star: { action: 'edit', data: { is_starred: true } },
  unstar: { action: 'edit', data: { is_starred: false } },
  delete: { action: 'delete' },
  archive: { action: 'archive' },
  spam: { action: 'spam' },
  not_spam: { action: 'not_spam' },
};

let mailRefusedAlert = null;

window.mailMessagesMixin = function mailMessagesMixin() {
  return {
    // A flag the server refused stays applied here, and the next sync puts
    // its value back. One warning at a time: opening messages on an
    // unreachable server would stack them.
    _warnServerRefused() {
      if (mailRefusedAlert && mailRefusedAlert.isConnected) return;
      mailRefusedAlert = window.AppAlert.warning(
        gettext('The mail server refused this change. It will be undone at the next sync.'),
      );
    },

    // One change on several messages. Answers those that changed: a message
    // its server refused, or one that had nowhere to go, is left out. Throws
    // when the request is refused as a whole, as it is when one of the
    // messages no longer exists, with the server's reason in `reason`.
    async _batchMessages(request, uuids) {
      const res = await this._fetch('/api/v1/mail/messages/batch', {
        method: 'POST',
        body: { ...request, uuids },
      });
      if (!res.ok) {
        const data = await res.json().catch(() => null);
        const error = new Error('Batch refused');
        error.reason = (data && data.detail) || mailFirstFieldError(data);
        throw error;
      }
      return res.json();
    },

    // Through the batch even for one message: only its answer says that a
    // server refused.
    async _flagMessages(uuids, flags) {
      const changed = await this._batchMessages({ action: 'edit', data: flags }, uuids);
      if (changed.length < uuids.length) this._warnServerRefused();
    },

    // The message as the server holds it now, with its body, or null. Not
    // the row of the list: a summary or an event card dismissed since the
    // list was read is still on it.
    async _fetchMessage(uuid) {
      const [res, bodyRes] = await Promise.all([
        this._fetch(`/api/v1/mail/messages/${uuid}`),
        this._fetch(`/api/v1/mail/messages/${uuid}/body`),
      ]);
      if (!res.ok || !bodyRes.ok) return null;
      return { ...(await res.json()), body: await bodyRes.json() };
    },

    // ----- Messages -----
    _getAccountEmail(accountId) {
      const acc = this.accounts.find(a => a.uuid === accountId);
      return acc ? (acc.display_name || acc.email) : '';
    },

    _buildMessagesUrl(page) {
      // Caller-supplied page lets loadMoreMessages keep this.currentPage
      // unchanged until the response commits, avoiding "skipped page" bugs
      // when a fetch fails or is superseded mid-flight.
      const p = page !== undefined ? page : this.currentPage;
      const params = new URLSearchParams();
      if (this.unifiedInbox) {
        // The Inbox of every account at once.
        params.set('folder_type', 'inbox');
      } else if (this.selectedLabel) {
        params.set('label', this.selectedLabel.uuid);
      } else {
        params.set('folder', this.selectedFolder.uuid);
      }
      if (this.filters.search) params.set('q', this.filters.search);
      if (this.filters.unread) params.set('read', 'false');
      if (this.filters.starred) params.set('starred', 'true');
      if (this.filters.attachments) params.set('has_attachments', 'true');
      params.set('limit', MAIL_PAGE_SIZE);
      params.set('offset', (p - 1) * MAIL_PAGE_SIZE);
      // Counting costs a COUNT over the whole listing: the first page's is
      // the one the list shows.
      if (p === 1) params.set('count', 'true');
      return `/api/v1/mail/messages?${params}`;
    },

    // A page of the list: its rows, how many the list holds (first page
    // only), whether one follows.
    async _readMessagePage(res) {
      return {
        rows: await res.json(),
        total: Number(res.headers.get('X-Total-Count')) || 0,
        hasMore: res.headers.get('X-Has-More') === 'true',
      };
    },

    async loadMessages() {
      if (!this.selectedFolder && !this.selectedLabel && !this.unifiedInbox) return;
      // Bump the shared messages request token so any in-flight load (a
      // previous folder/label switch, or a loadMoreMessages) can detect it
      // has been superseded. Without this, switching from Inbox to Sent
      // quickly could let the late Inbox response overwrite Sent's messages.
      const token = ++this._messagesRequestId;
      const isCurrent = () => token === this._messagesRequestId;
      // Refetches every page scrolled through, applied only once all answered.
      const pagesLoaded = Math.max(1, this.currentPage);
      this.loadingMessages = true;
      try {
        const rows = [];
        const seen = new Set();
        let kept = 0;
        let total = 0;
        let last = null;
        for (let page = 1; page <= pagesLoaded; page++) {
          let res;
          try {
            res = await this._fetch(this._buildMessagesUrl(page));
          } catch (e) {
            if (!kept) throw e;
            break;
          }
          if (!isCurrent()) return;
          // A page that fails ends the list there: loadMoreMessages asks
          // for it again on the next scroll.
          if (!res.ok) break;
          const data = await this._readMessagePage(res);
          if (!isCurrent()) return;
          if (page > 1 && !data.rows.length) break;
          if (page === 1) total = data.total;
          // A message arriving between two pages pushes the last row of one
          // to the top of the next.
          for (const msg of data.rows) {
            if (seen.has(msg.uuid)) continue;
            seen.add(msg.uuid);
            rows.push(msg);
          }
          kept = page;
          last = data;
          if (!data.hasMore) break;
        }
        // A page that threw leaves the loop without the checks above.
        if (!kept || !isCurrent()) return;
        this.messages = rows;
        this.currentPage = kept;
        this.totalMessages = total;
        this.hasMoreMessages = last.hasMore;
      } finally {
        // Always clear the spinner, even on early return / network throw.
        // Gated on isCurrent so a stale closure doesn't reset a flag the
        // current closure has correctly set to true.
        if (isCurrent()) this.loadingMessages = false;
      }
    },

    async loadMoreMessages() {
      // Same counter as loadMessages: a folder/label switch mid-loadMore must
      // also invalidate the in-flight request so its results don't get
      // concatenated to messages from a different selection.
      const token = ++this._messagesRequestId;
      const isCurrent = () => token === this._messagesRequestId;
      // Don't mutate this.currentPage until the response commits: an early
      // return (superseded, network throw, !res.ok) used to leave currentPage
      // incremented with no data appended, so the next loadMore would skip
      // a whole page of messages.
      const nextPage = this.currentPage + 1;
      this.loadingMoreMessages = true;
      try {
        const res = await this._fetch(this._buildMessagesUrl(nextPage));
        if (!isCurrent()) return;
        if (res.ok) {
          const data = await this._readMessagePage(res);
          if (!isCurrent()) return;
          this.messages = [...this.messages, ...data.rows];
          this.currentPage = nextPage;
          this.hasMoreMessages = data.hasMore;
        }
      } finally {
        if (isCurrent()) this.loadingMoreMessages = false;
      }
    },

    // ----- Filters -----
    _hasActiveFilters() {
      return !!(this.filters.search || this.filters.unread || this.filters.starred || this.filters.attachments);
    },

    _resetFilters() {
      this.filters = { search: '', unread: false, starred: false, attachments: false };
      if (this._searchTimer) { clearTimeout(this._searchTimer); this._searchTimer = null; }
    },

    applyFilters() {
      this.currentPage = 1;
      this.selectedMessages = [];
      this.loadMessages();
    },

    toggleFilter(name) {
      this.filters[name] = !this.filters[name];
      this.applyFilters();
    },

    onSearchInput() {
      if (this._searchTimer) clearTimeout(this._searchTimer);
      this._searchTimer = setTimeout(() => this.applyFilters(), 400);
    },

    clearFilters() {
      this._resetFilters();
      this.applyFilters();
    },

    // ----- Message detail -----
    // Opening a message adds an entry, so back returns to the list; moving
    // to another one while a message is open only rewrites it.
    async selectMessage(msg) {
      const wasOpen = !!this.selectedMessage;
      this._openingMessageUuid = null;
      this._resetAi();
      this.selectedMessage = msg;
      this.loadingDetail = true;
      const url = this._mailUrl(msg.uuid);
      if (wasOpen) window.navHistory.replace(url);
      else window.navHistory.push(url);
      const data = await this._fetchMessage(msg.uuid);
      // Bail if the user has selected another message in the meantime: a late
      // answer must not overwrite messageDetail/aiSummary for a different
      // selection, nor mark the wrong message read via toggleRead.
      if (this.selectedMessage?.uuid !== msg.uuid) return;
      if (data) {
        this.messageDetail = data;
        if (data.ai_summary_html) this.aiSummary = data.ai_summary_html;
        // Auto-mark as read
        if (!msg.is_read) {
          this.toggleRead(this.messageDetail, true);
          msg.is_read = true;
        }
      }
      if (this.selectedMessage?.uuid === msg.uuid) {
        this.loadingDetail = false;
      }
    },

    // Shows a message known only by its uuid (a link, back or forward).
    // Writes no history. adoptFolder lists the message's own folder.
    async _openMessageById(uuid, { adoptFolder = false } = {}) {
      this._clearMessage();
      this._resetAi();
      const opening = isValidUuid(uuid) ? uuid : null;
      this._openingMessageUuid = opening;
      const data = opening ? await this._fetchMessage(uuid) : null;
      // A later open, close or restore took over while this one was in flight.
      if (this._openingMessageUuid !== opening) return;
      this._openingMessageUuid = null;
      if (data) {
        this.messageDetail = data;
        this.selectedMessage = data;
        if (data.ai_summary_html) this.aiSummary = data.ai_summary_html;
      }
      if (!adoptFolder) return;
      let folder = null;
      if (data) {
        await this.loadFolders(data.account.uuid);
        folder = this._resolveFolderUuid(data.account.uuid, data.folder.uuid);
      }
      this.unifiedInbox = !folder;
      this.selectedFolder = folder;
      this.selectedLabel = null;
      this.currentPage = 1;
      await this.loadMessages();
    },

    // Back to the list. Undoes the entry the opening added when there is
    // one, so the list is never stacked twice in history.
    closeMessage() {
      this._clearMessage();
      window.navHistory.returnTo(this._mailUrl());
    },

    _clearMessage() {
      this._openingMessageUuid = null;
      this.selectedMessage = null;
      this.messageDetail = null;
      this.loadingDetail = false;
    },

    _resetAi() {
      this.aiSummary = null;
      this.aiSummarizing = false;
      this._aiSummaries.cancel();
      if (this._aiPollInterval) clearInterval(this._aiPollInterval);
    },

    // ----- Shared optimistic helpers -----

    /**
     * Adjust unread count on the relevant folder and labels for a message.
     * @param {object} msg - message object (needs account, folder, labels)
     * @param {number} delta - +1 (became unread) or -1 (became read / removed)
     */
    _adjustUnreadCount(msg, delta) {
      const accountId = msg.account?.uuid || this.selectedFolder?.account.uuid || this.selectedLabel?.account.uuid;
      // Folder unread count
      if (this.selectedFolder) {
        this.selectedFolder.unread_count = Math.max(0, (this.selectedFolder.unread_count || 0) + delta);
      } else if (this.unifiedInbox) {
        const accFolders = this.folders[accountId] || [];
        const folder = accFolders.find(f => f.uuid === msg.folder?.uuid);
        if (folder) folder.unread_count = Math.max(0, (folder.unread_count || 0) + delta);
      }
      // Label unread counts
      const msgLabels = msg.labels || [];
      const accountLabels = accountId ? (this.labels[accountId] || []) : [];
      for (const ml of msgLabels) {
        const lbl = accountLabels.find(l => l.uuid === ml.uuid);
        if (lbl) lbl.unread_count = Math.max(0, (lbl.unread_count || 0) + delta);
      }
    },

    /**
     * Optimistically remove messages from the current list.
     * Adjusts unread counts, clears selection/detail, updates totalMessages.
     * @param {string[]} msgUuids - UUIDs of messages to remove
     */
    _optimisticRemoveMessages(msgUuids) {
      const removed = this.messages.filter(m => msgUuids.includes(m.uuid));
      this.messages = this.messages.filter(m => !msgUuids.includes(m.uuid));
      this.selectedMessages = this.selectedMessages.filter(id => !msgUuids.includes(id));
      this.totalMessages = Math.max(0, this.totalMessages - removed.length);
      // Adjust unread counts for removed unread messages
      for (const msg of removed) {
        if (!msg.is_read) this._adjustUnreadCount(msg, -1);
      }
      // Clear detail if the viewed message was removed
      if (this.messageDetail && msgUuids.includes(this.messageDetail.uuid)) {
        this.closeMessage();
      }
    },

    // ----- Flags -----
    async toggleRead(msg, forceRead) {
      this.actionsInFlight += 1;
      const newVal = forceRead !== undefined ? forceRead : !msg.is_read;
      const oldVal = msg.is_read;
      const listMsg = this.messages.find(m => m.uuid === msg.uuid);
      const ref = listMsg || msg;
      const changed = oldVal !== newVal;
      // Optimistic UI update
      if (changed) {
        ref.is_read = newVal;
        if (listMsg && msg !== listMsg) msg.is_read = newVal;
        this._adjustUnreadCount(ref, newVal ? -1 : 1);
      }
      try {
        await this._flagMessages([msg.uuid], { is_read: newVal });
      } catch (e) {
        // Rollback the optimistic mutation so the UI doesn't lie.
        if (changed) {
          ref.is_read = oldVal;
          if (listMsg && msg !== listMsg) msg.is_read = oldVal;
          this._adjustUnreadCount(ref, newVal ? 1 : -1);
        }
      } finally {
        this.actionsInFlight -= 1;
      }
    },

    async toggleStar(msg) {
      this.actionsInFlight += 1;
      const newVal = !msg.is_starred;
      const listMsg = this.messages.find(m => m.uuid === msg.uuid);
      // Optimistic UI update
      msg.is_starred = newVal;
      if (listMsg && listMsg !== msg) listMsg.is_starred = newVal;
      try {
        await this._flagMessages([msg.uuid], { is_starred: newVal });
      } catch (e) {
        msg.is_starred = !newVal;
        if (listMsg && listMsg !== msg) listMsg.is_starred = !newVal;
      } finally {
        this.actionsInFlight -= 1;
      }
    },

    // The server moves a deleted message to the account's Trash, and only
    // expunges it from Trash itself or on an account that has none. Hidden
    // folders are not loaded, so a hidden Trash reads as "none": the dialog
    // then warns of a permanent delete that is not one, never the reverse.
    _deleteIsPermanent(msg) {
      const accountId = msg.account?.uuid || this.selectedFolder?.account.uuid;
      const folders = this.folders[accountId];
      if (!folders) return false;
      const folder = this._resolveFolderUuid(accountId, msg.folder?.uuid);
      if (folder?.type === 'trash') return true;
      return !folders.some(f => f.type === 'trash');
    },

    async deleteMessage(msg) {
      const permanent = this._deleteIsPermanent(msg);
      // A delete that cannot be undone asks whatever the preference says.
      if (permanent || this.mailPrefs.confirmBeforeDelete !== false) {
        const ok = await AppDialog.confirm({
          title: gettext('Delete message'),
          message: permanent
            ? gettext('Permanently delete this message? It cannot be recovered.')
            : gettext('Move this message to trash?'),
          okLabel: permanent ? gettext('Delete permanently') : gettext('Move to trash'),
          okClass: 'btn-error',
          icon: 'trash-2',
          iconClass: 'bg-error/10 text-error',
        });
        if (!ok) return;
      }

      this.actionsInFlight += 1;
      // Optimistic UI update
      this._optimisticRemoveMessages([msg.uuid]);
      try {
        const res = await this._fetch(`/api/v1/mail/messages/${msg.uuid}`, { method: 'DELETE' });
        if (!res.ok) throw new Error('DELETE failed');
      } catch (e) {
        // Reinserting a removed message at its original position in a paged
        // list is fragile; reload to reconcile with the server.
        await this.loadMessages();
      } finally {
        this.actionsInFlight -= 1;
      }
    },

    async dismissExtraction(extraction, message) {
      // Optimistic: drop locally first; refresh on failure.
      if (message && Array.isArray(message.extractions)) {
        message.extractions = message.extractions.filter(e => e.uuid !== extraction.uuid);
      }
      try {
        const resp = await this._fetch(`/api/v1/mail/extractions/${extraction.uuid}`, {
          method: 'DELETE',
        });
        if (!resp.ok && resp.status !== 404) {
          throw new Error(`HTTP ${resp.status}`);
        }
      } catch (e) {
        console.error('Failed to dismiss extraction:', e);
        if (message && typeof this.selectMessage === 'function') {
          this.selectMessage(message);
        }
      }
    },

    // ----- Batch actions -----
    toggleSelectMessage(uuid) {
      const idx = this.selectedMessages.indexOf(uuid);
      if (idx === -1) this.selectedMessages.push(uuid);
      else this.selectedMessages.splice(idx, 1);
    },

    async batchAction(action, targetFolderId) {
      if (this.selectedMessages.length === 0) return;
      this.batchInProgress = true;
      const msgUuids = [...this.selectedMessages];
      const affectedMsgs = this.messages.filter(m => msgUuids.includes(m.uuid));

      // Optimistic UI update
      if (action === 'delete' || action === 'move') {
        this._optimisticRemoveMessages(msgUuids);
      } else if (action === 'mark_read' || action === 'mark_unread') {
        const markRead = action === 'mark_read';
        for (const msg of affectedMsgs) {
          if (msg.is_read !== markRead) {
            msg.is_read = markRead;
            this._adjustUnreadCount(msg, markRead ? -1 : 1);
          }
        }
        if (this.messageDetail && msgUuids.includes(this.messageDetail.uuid)) {
          this.messageDetail.is_read = markRead;
        }
        this.selectedMessages = [];
      } else if (action === 'star' || action === 'unstar') {
        const starred = action === 'star';
        for (const msg of affectedMsgs) msg.is_starred = starred;
        if (this.messageDetail && msgUuids.includes(this.messageDetail.uuid)) {
          this.messageDetail.is_starred = starred;
        }
        this.selectedMessages = [];
      }

      const request = action === 'move'
        ? { action: 'edit', data: { folder: targetFolderId } }
        : MAIL_BATCH_REQUESTS[action];
      try {
        const changed = await this._batchMessages(request, msgUuids);
        if (changed.length < msgUuids.length) {
          if (action === 'move') {
            window.AppAlert.error(gettext('Some messages could not be moved.'));
            await this.loadMessages();
          } else if (action === 'delete') {
            window.AppAlert.error(gettext('Some messages could not be deleted.'));
            await this.loadMessages();
          } else {
            this._warnServerRefused();
          }
        }
      } catch (e) {
        // Rolling back optimistic flag/remove changes for an arbitrary batch
        // is fragile; reload from the server to reconcile.
        window.AppAlert.error(gettext('The action could not be applied.'));
        await this.loadMessages();
      } finally {
        this.batchInProgress = false;
      }
    },

    // ----- Message context menu -----
    openMessageContextMenu(event, msg) {
      event.preventDefault();
      const menu = document.getElementById('message-context-menu');
      if (!menu) return;

      this.msgCtx.msg = msg;
      this.msgCtx.open = true;

      this.$nextTick(() => {
        const rect = menu.getBoundingClientRect();
        let x = event.clientX;
        let y = event.clientY;
        if (x + rect.width > window.innerWidth) x = window.innerWidth - rect.width - 10;
        if (y + rect.height > window.innerHeight) y = window.innerHeight - rect.height - 10;
        this.msgCtx.x = x;
        this.msgCtx.y = y;

      });
    },

    async msgCtxAction(action) {
      const msg = this.msgCtx.msg;
      if (!msg) return;
      this.msgCtx.open = false;

      switch (action) {
        case 'reply':
          this.replyTo(msg);
          break;
        case 'reply_all':
          this.replyAll(msg);
          break;
        case 'forward':
          this.forwardMessage(msg);
          break;
        case 'edit_draft':
          this.editDraft(msg);
          break;
        case 'toggle_read':
          await this.toggleRead(msg);
          break;
        case 'toggle_star':
          await this.toggleStar(msg);
          break;
        case 'move':
          await this._showMoveDialog(
            this.selectedMessages.length > 0 && this.selectedMessages.includes(msg.uuid)
              ? [...this.selectedMessages] : [msg.uuid]
          );
          break;
        case 'archive':
        case 'spam':
        case 'not_spam':
          await this.fileMessages(action, this._fileTargetIds(msg));
          break;
        case 'headers':
          await this.showHeaders(msg);
          break;
        case 'delete':
          await this.deleteMessage(msg);
          break;
        case 'create_rule_from_sender':
          await this.openRuleFromMessage(msg);
          break;
      }
    },

    _getMsgCtxTargetIds() {
      const msg = this.msgCtx.msg;
      if (!msg) return [];
      return this.selectedMessages.length > 0 && this.selectedMessages.includes(msg.uuid)
        ? [...this.selectedMessages] : [msg.uuid];
    },

    _getMsgCtxAccountLabels() {
      // Prefer the right-clicked message's account over the selection
      // context: in the unified ("All inboxes") view, both selectedFolder
      // and selectedLabel are null, so falling back to them would leave
      // the labels submenu empty. Each message carries its own account.
      const accountId = this.msgCtx.msg?.account?.uuid
        || this.selectedFolder?.account.uuid
        || this.selectedLabel?.account.uuid;
      return accountId ? (this.labels[accountId] || []) : [];
    },

    _msgCtxHasLabel(labelUuid) {
      const ids = this._getMsgCtxTargetIds();
      // Check if ALL targeted messages have the label
      return ids.every(id => {
        const msg = this.messages.find(m => m.uuid === id);
        return msg?.labels?.some(l => l.uuid === labelUuid);
      });
    },

    // ----- Move messages -----
    async moveMessages(msgUuids, targetFolder) {
      if (!msgUuids || !msgUuids.length || !targetFolder) return;
      this.batchInProgress = true;
      // Optimistic UI update
      this._optimisticRemoveMessages(msgUuids);
      try {
        const moved = await this._batchMessages(
          { action: 'edit', data: { folder: targetFolder.uuid } },
          msgUuids,
        );
        // One left where it was is missing from the answer, and was removed
        // from the list above. Put it back.
        if (moved.length < msgUuids.length) {
          window.AppAlert.error(gettext('Some messages could not be moved.'));
          await this.loadMessages();
        }
      } catch (e) {
        // Reinserting removed messages at their original positions in a paged
        // list is fragile; reload to reconcile with the server.
        window.AppAlert.error(gettext('The action could not be applied.'));
        await this.loadMessages();
      } finally {
        this.batchInProgress = false;
      }
    },

    _showMoveDialog(msgUuids) {
      if (!msgUuids || !msgUuids.length) return;
      const refMsg = this.messages.find(m => msgUuids.includes(m.uuid)) || msgUuids[0];
      const targets = this.getMoveTargetFolders(refMsg);
      if (!targets.length) return;

      this.moveTargets = targets;
      this.moveMsgUuids = [...msgUuids];
      this.moveCount = msgUuids.length;
      this.moveSelectedId = '';
      document.getElementById('mail-move-dialog').showModal();
    },

    moveCancel() {
      document.getElementById('mail-move-dialog').close();
    },

    async moveConfirm() {
      const targetFolder = this.moveTargets.find(f => f.uuid === this.moveSelectedId);
      document.getElementById('mail-move-dialog').close();
      if (targetFolder) {
        await this.moveMessages(this.moveMsgUuids, targetFolder);
      }
    },

    // ----- Archive, Report spam, Not spam -----
    // What the server will do with each message, as far as the loaded folders
    // tell: hidden folders are not loaded, and a hidden Archive or Spam only
    // makes the server more willing than this, never less.
    _messageFolderType(msg) {
      const accountId = msg.account?.uuid || this.selectedFolder?.account.uuid;
      return this._resolveFolderUuid(accountId, msg.folder?.uuid)?.type || null;
    },

    _accountHasFolderType(accountId, type) {
      return (this.folders[accountId] || []).some(f => f.type === type);
    },

    canArchive(msg) {
      if (!msg) return false;
      const type = this._messageFolderType(msg);
      if (this.filingRules.archive_refused_from.includes(type)) return false;
      const accountId = msg.account?.uuid || this.selectedFolder?.account.uuid;
      if (this._accountHasFolderType(accountId, 'archive')) return true;
      // Gmail keeps every message in All Mail: there, archiving is taking a
      // message out of the Inbox. Elsewhere the server creates the Archive.
      const account = this.accounts.find(a => a.uuid === accountId);
      return !account?.has_all_mail_archive || type === 'inbox';
    },

    canReportSpam(msg) {
      if (!msg) return false;
      const type = this._messageFolderType(msg);
      if (this.filingRules.spam_refused_from.includes(type)) return false;
      return this._accountHasFolderType(msg.account?.uuid || this.selectedFolder?.account.uuid, 'spam');
    },

    canMarkNotSpam(msg) {
      return !!msg && this._messageFolderType(msg) === 'spam';
    },

    canEditDraft(msg) {
      return !!msg && this._messageFolderType(msg) === 'drafts';
    },

    // `action` is one of the batch endpoint's filing actions: 'archive',
    // 'spam' or 'not_spam'. Each message goes to its own account's folder.
    async fileMessages(action, msgUuids) {
      if (!msgUuids || !msgUuids.length) return;
      this.actionsInFlight += 1;
      const accountIds = new Set(
        this.messages
          .filter(m => msgUuids.includes(m.uuid))
          .map(m => m.account?.uuid || this.selectedFolder?.account.uuid)
          .filter(Boolean),
      );
      if (this.messageDetail && msgUuids.includes(this.messageDetail.uuid)) {
        accountIds.add(this.messageDetail.account.uuid);
      }
      this._optimisticRemoveMessages(msgUuids);
      try {
        // One the server left where it was (refused, or nowhere to go) is
        // missing from the answer, and was removed from the list above. Put
        // it back.
        const moved = await this._batchMessages(MAIL_BATCH_REQUESTS[action], msgUuids);
        if (moved.length < msgUuids.length) {
          window.AppAlert.error(gettext('Some messages could not be moved.'));
          await this.loadMessages();
        }
      } catch (e) {
        window.AppAlert.error(gettext('Some messages could not be moved.'));
        await this.loadMessages();
      } finally {
        this.actionsInFlight -= 1;
      }
      // The target folders' counters moved, and a first archive created the
      // account's Archive folder on the server.
      await Promise.all([...accountIds].map(id => this.loadFolders(id)));
    },

    // The selected messages `check` ('canArchive', ...) allows, for the
    // batch bar: a mixed selection files what it can and leaves the rest.
    selectedFileable(check) {
      return this.messages
        .filter(m => this.selectedMessages.includes(m.uuid) && this[check](m))
        .map(m => m.uuid);
    },

    _fileTargetIds(msg) {
      return this.selectedMessages.length > 0 && this.selectedMessages.includes(msg.uuid)
        ? [...this.selectedMessages] : [msg.uuid];
    },

    // The keyboard acts on the open message, or on the selection when there
    // is one and no message is open.
    _keyboardFileTargets(allowed) {
      if (this.messageDetail) {
        return allowed(this.messageDetail) ? [this.messageDetail.uuid] : [];
      }
      return this.messages
        .filter(m => this.selectedMessages.includes(m.uuid) && allowed(m))
        .map(m => m.uuid);
    },

    // ----- Original message: headers and .eml -----
    originalUrl(msg) {
      return `/api/v1/mail/messages/${msg.uuid}/download`;
    },

    async showHeaders(msg) {
      if (!msg) return;
      this.headersDialog = { loading: true, text: '', error: '', subject: msg.subject || '' };
      document.getElementById('mail-headers-dialog')?.showModal();
      try {
        const res = await this._fetch(`/api/v1/mail/messages/${msg.uuid}/headers`);
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          this.headersDialog.error = data.detail || gettext('Failed to load the headers.');
          return;
        }
        this.headersDialog.text = data.headers;
      } catch (e) {
        this.headersDialog.error = gettext('Failed to load the headers.');
      } finally {
        this.headersDialog.loading = false;
      }
    },

    async copyHeaders() {
      try {
        await navigator.clipboard.writeText(this.headersDialog.text);
        window.AppAlert.success(gettext('Headers copied'));
      } catch (e) {
        window.AppAlert.error(gettext('Could not copy the headers.'));
      }
    },

    // ----- Save attachment to Files -----
    saveAttachmentToFiles(attachmentUuid) {
      return this.promptSaveAttachmentToFiles(
        `/api/v1/mail/attachments/${attachmentUuid}/save-to-files`,
      );
    },

    // ----- Message navigation -----
    _navigateMessages(direction) {
      if (!this.messages.length) return;
      const currentIdx = this.messages.findIndex(m => m.uuid === this.selectedMessage?.uuid);
      let nextIdx = currentIdx + direction;
      if (nextIdx < 0) nextIdx = 0;
      if (nextIdx >= this.messages.length) nextIdx = this.messages.length - 1;
      this.selectMessage(this.messages[nextIdx]);
    },
  };
};
