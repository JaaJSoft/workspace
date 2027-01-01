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
  // To the Trash, and never for good, wherever the message is by then.
  trash: { action: 'delete', data: { trash_only: true } },
  // For good from the Trash, or on an account that has none.
  delete: { action: 'delete' },
  archive: { action: 'archive' },
  spam: { action: 'spam' },
  not_spam: { action: 'not_spam' },
};

let mailRefusedAlert = null;

// What a search can list a message for, and the page can change.
function _mailListedState(msg) {
  return [!!msg.is_read, !!msg.is_starred, ...(msg.labels || []).map(l => l.uuid)].join();
}

window.mailMessagesMixin = function mailMessagesMixin() {
  return {
    // The message being opened, so a late answer is told from the current one.
    _messageOpenings: window.latestOnly(),
    // The requests that change what the badges count: those the server has
    // not answered, and how many were sent.
    _writesInFlight: new Set(),
    _writesSent: 0,

    async _trackWrite(request) {
      this._writesSent += 1;
      this._writesInFlight.add(request);
      try {
        return await request;
      } finally {
        this._writesInFlight.delete(request);
      }
    },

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
    // messages no longer exists, with the server's reason in `reason` ('' when
    // it gave none).
    async _batchMessages(request, uuids) {
      const res = await this._trackWrite(this._fetch('/api/v1/mail/messages/batch', {
        method: 'POST',
        body: { ...request, uuids },
      }));
      if (!res.ok) {
        const error = new Error('Batch refused');
        error.reason = await window.apiErrorFrom(res, '');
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

    // The message as the server holds it now, with its body, or null when it
    // cannot be read, for want of a connection included. Not the row of the
    // list: a summary or an event card dismissed since the list was read is
    // still on it.
    async _fetchMessage(uuid) {
      try {
        const [res, bodyRes] = await Promise.all([
          this._fetch(`/api/v1/mail/messages/${uuid}`),
          this._fetch(`/api/v1/mail/messages/${uuid}/body`),
        ]);
        if (!res.ok || !bodyRes.ok) return null;
        return { ...(await res.json()), body: await bodyRes.json() };
      } catch (e) {
        return null;
      }
    },

    // ----- Messages -----
    _getAccountEmail(accountId) {
      const acc = this.accounts.find(a => a.uuid === accountId);
      return acc ? (acc.display_name || acc.email) : '';
    },

    // The rows from `offset` on. Counting costs a COUNT over the whole
    // listing: only the first page of a load asks for it.
    _buildMessagesUrl(offset, { counted = false } = {}) {
      const params = new URLSearchParams();
      if (this.filters.everywhere) {
        // No place named: every folder but Spam, Trash and the hidden ones.
      } else if (this.unifiedInbox) {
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
      params.set('offset', offset);
      if (counted) params.set('count', 'true');
      return `/api/v1/mail/messages?${params}`;
    },

    // A page of the list: its rows, how many the list holds (first page
    // only), whether one follows.
    async _readMessagePage(res) {
      const rows = await res.json();
      for (const msg of rows) msg._listedAs = _mailListedState(msg);
      return {
        rows,
        total: Number(res.headers.get('X-Total-Count')) || 0,
        hasMore: res.headers.get('X-Has-More') === 'true',
      };
    },

    // How many of the rows on screen the server still lists, which is where
    // the next page starts. A message read under the Unread filter stays on
    // screen and leaves the listing. Only the server reads a search, so any
    // row changed since is taken for gone there: counting too few only asks
    // again for rows the list holds, counting too many would skip messages.
    _rowsStillListed() {
      const f = this.filters;
      const label = f.everywhere ? null : this.selectedLabel;
      return this.messages.filter(m => (
        !(f.unread && m.is_read)
        && !(f.starred && !m.is_starred)
        && !(label && !(m.labels || []).some(l => l.uuid === label.uuid))
        && !(f.search && m._listedAs !== _mailListedState(m))
      )).length;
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
      // A page being added is superseded, and leaves its spinner to this load.
      this.loadingMoreMessages = false;
      try {
        const rows = [];
        const seen = new Set();
        let kept = 0;
        let total = 0;
        let last = null;
        for (let page = 1; page <= pagesLoaded; page++) {
          let res;
          try {
            res = await this._fetch(this._buildMessagesUrl((page - 1) * MAIL_PAGE_SIZE, { counted: page === 1 }));
          } catch (e) {
            if (!kept) throw e;
            break;
          }
          if (!isCurrent()) return;
          // A query the server cannot read (`before:soon`) lists nothing,
          // and says why.
          if (page === 1 && res.status === 400) {
            const reason = await window.apiErrorFrom(res, gettext('This search cannot be read.'));
            if (!isCurrent()) return;
            this.searchError = reason;
            this.messages = [];
            this.currentPage = 1;
            this.totalMessages = 0;
            this.hasMoreMessages = false;
            return;
          }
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
        this.searchError = '';
        this.messages = rows;
        // What acts on the selection reads its rows: one the list no longer
        // holds cannot be moved or filed.
        this.selectedMessages = this.selectedMessages.filter(uuid => seen.has(uuid));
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
      let offset = this._rowsStillListed();
      this.loadingMoreMessages = true;
      try {
        // Mail that arrived since pushes rows the list holds into the page.
        // One that brings nothing else is followed by the next.
        while (true) {
          const res = await this._fetch(this._buildMessagesUrl(offset));
          if (!isCurrent() || !res.ok) return;
          const data = await this._readMessagePage(res);
          if (!isCurrent()) return;
          const held = new Set(this.messages.map(m => m.uuid));
          const older = data.rows.filter(m => !held.has(m.uuid));
          if (!older.length && data.rows.length && data.hasMore) {
            offset += data.rows.length;
            continue;
          }
          this.messages = [...this.messages, ...older];
          this.currentPage = Math.max(1, Math.ceil(this.messages.length / MAIL_PAGE_SIZE));
          this.hasMoreMessages = data.hasMore;
          return;
        }
      } finally {
        if (isCurrent()) this.loadingMoreMessages = false;
      }
    },

    // ----- Filters -----
    _hasActiveFilters() {
      const f = this.filters;
      return !!(f.search || f.unread || f.starred || f.attachments || f.everywhere);
    },

    _resetFilters() {
      this.filters = { search: '', unread: false, starred: false, attachments: false, everywhere: false };
      this.searchError = '';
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
      const opening = this._messageOpenings.start();
      this._resetAi();
      this.selectedMessage = msg;
      this.loadingDetail = true;
      const url = this._mailUrl(msg.uuid);
      if (wasOpen) window.navHistory.replace(url);
      else window.navHistory.push(url);
      const data = await this._fetchMessage(msg.uuid);
      // Bail if another message, or this one again, was opened in the
      // meantime: a late answer must not overwrite messageDetail/aiSummary for
      // a different selection, mark the wrong message read via toggleRead, nor
      // close what the later request opened.
      if (!opening.isCurrent()) return;
      if (!data) {
        // The pane still shows the message open before, and its buttons
        // would act on that one.
        this.closeMessage();
        window.AppAlert.error(gettext('This message could not be opened.'));
        return;
      }
      this.messageDetail = data;
      if (data.ai_summary_html) this.aiSummary = data.ai_summary_html;
      if (!msg.is_read) this.toggleRead(this.messageDetail, true);
      this.loadingDetail = false;
    },

    // Shows a message known only by its uuid (a link, back or forward).
    // Writes no history. adoptFolder lists the message's own folder.
    // Answers the opening, for a caller that goes on with it.
    async _openMessageById(uuid, { adoptFolder = false } = {}) {
      this._clearMessage();
      this._resetAi();
      const opening = this._messageOpenings.start();
      const data = isValidUuid(uuid) ? await this._fetchMessage(uuid) : null;
      // A later open, close or restore took over while this one was in flight.
      if (!opening.isCurrent()) return opening;
      if (data) {
        this.messageDetail = data;
        this.selectedMessage = data;
        if (data.ai_summary_html) this.aiSummary = data.ai_summary_html;
      }
      if (!adoptFolder) return opening;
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
      return opening;
    },

    // Back to the list. Undoes the entry the opening added when there is
    // one, so the list is never stacked twice in history.
    closeMessage() {
      this._clearMessage();
      window.navHistory.returnTo(this._mailUrl());
    },

    _clearMessage() {
      this._messageOpenings.cancel();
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
      const accountId = msg.account?.uuid || this.selectedFolder?.account.uuid;
      // The message's own folder, its merge group's canonical included: the
      // open message is not always of the folder listed.
      const folder = this._resolveFolderUuid(accountId, msg.folder?.uuid);
      if (folder) folder.unread_count = Math.max(0, (folder.unread_count || 0) + delta);
      // Label unread counts
      for (const ml of msg.labels || []) {
        const lbl = this.labels.find(l => l.uuid === ml.uuid);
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

    // The accounts of these messages, listed or open.
    _accountIdsOf(msgUuids) {
      const held = this.messages.filter(m => msgUuids.includes(m.uuid));
      if (this.messageDetail && msgUuids.includes(this.messageDetail.uuid)) held.push(this.messageDetail);
      return [...new Set(
        held.map(m => m.account?.uuid || this.selectedFolder?.account.uuid).filter(Boolean),
      )];
    },

    // The badges as the server counts them, for what the page cannot count:
    // messages that changed folder, or one it shows both read and unread. An
    // answer that a change overtook is dropped and asked again, once the
    // server has taken that change: it would put the badge back.
    async _reloadCounts(accountIds) {
      let isCurrent;
      do {
        while (this._writesInFlight.size) await Promise.allSettled([...this._writesInFlight]);
        const sent = this._writesSent;
        isCurrent = () => sent === this._writesSent;
        await Promise.all([
          this.fetchLabels({ isCurrent }),
          ...accountIds.map(id => this.loadFolders(id, { isCurrent })),
        ]);
      } while (!isCurrent());
    },

    // ----- Flags -----
    // Every object the page shows this message from.
    _shownCopies(msg) {
      const shown = [...this.messages, this.messageDetail, this.selectedMessage]
        .filter(m => m?.uuid === msg.uuid);
      return [...new Set([...shown, msg])];
    },

    async toggleRead(msg, forceRead) {
      this.actionsInFlight += 1;
      const newVal = forceRead !== undefined ? forceRead : !msg.is_read;
      const copies = this._shownCopies(msg);
      const before = copies.map(m => m.is_read);
      // Copies read at different times may disagree, and nothing tells which
      // of them the badges counted.
      const disagree = new Set(before).size > 1;
      const changed = !disagree && before[0] !== newVal;
      // Optimistic UI update
      for (const copy of copies) copy.is_read = newVal;
      if (changed) this._adjustUnreadCount(copies[0], newVal ? -1 : 1);
      try {
        await this._flagMessages([msg.uuid], { is_read: newVal });
      } catch (e) {
        // Rollback the optimistic mutation so the UI doesn't lie.
        copies.forEach((copy, i) => { copy.is_read = before[i]; });
        if (changed) this._adjustUnreadCount(copies[0], newVal ? 1 : -1);
      } finally {
        this.actionsInFlight -= 1;
      }
      if (disagree) await this._reloadCounts(this._accountIdsOf([msg.uuid]));
    },

    async toggleStar(msg) {
      this.actionsInFlight += 1;
      const newVal = !msg.is_starred;
      const copies = this._shownCopies(msg);
      const before = copies.map(m => m.is_starred);
      // Optimistic UI update
      for (const copy of copies) copy.is_starred = newVal;
      try {
        await this._flagMessages([msg.uuid], { is_starred: newVal });
      } catch (e) {
        copies.forEach((copy, i) => { copy.is_starred = before[i]; });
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
      // Folders that did not load cannot tell whether a Trash is there.
      if (!folders) return true;
      const folder = this._resolveFolderUuid(accountId, msg.folder?.uuid);
      if (folder?.type === 'trash') return true;
      return !folders.some(f => f.type === 'trash');
    },

    // Whether the user goes on with deleting `count` messages, of which
    // `permanentCount` for good. A delete that cannot be undone asks whatever
    // the preference says. The caller sends the request that matches what was
    // asked here: the messages may have changed folder while the dialog was
    // open.
    async _confirmDelete(count, permanentCount) {
      if (!permanentCount && this.mailPrefs.confirmBeforeDelete === false) return true;
      let message;
      if (!permanentCount) {
        message = ngettext('Move this message to trash?', 'Move %(count)s messages to trash?', count);
      } else if (permanentCount === count) {
        message = ngettext(
          'Permanently delete this message? It cannot be recovered.',
          'Permanently delete %(count)s messages? They cannot be recovered.',
          count,
        );
      } else {
        message = gettext(
          'Some of these messages will be deleted permanently and cannot be recovered. The others will be moved to trash.',
        );
      }
      return AppDialog.confirm({
        title: count === 1 ? gettext('Delete message') : gettext('Delete messages'),
        message: interpolate(message, { count }, true),
        okLabel: permanentCount ? gettext('Delete permanently') : gettext('Move to trash'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
    },

    async deleteMessage(msg) {
      const permanent = this._deleteIsPermanent(msg);
      if (!await this._confirmDelete(1, permanent ? 1 : 0)) return;

      this.actionsInFlight += 1;
      const accountIds = this._accountIdsOf([msg.uuid]);
      // Optimistic UI update
      this._optimisticRemoveMessages([msg.uuid]);
      try {
        const url = `/api/v1/mail/messages/${msg.uuid}`;
        const res = await this._trackWrite(
          this._fetch(permanent ? url : `${url}?trash_only=true`, { method: 'DELETE' }),
        );
        if (!res.ok) throw new Error('DELETE failed');
      } catch (e) {
        // Reinserting a removed message at its original position in a paged
        // list is fragile; reload to reconcile with the server.
        await this.loadMessages();
      } finally {
        this.actionsInFlight -= 1;
      }
      await this._reloadCounts(accountIds);
    },

    // Deletes the messages of a selection, for good only those the user was
    // told about. Answers those that went, as `_batchMessages` does.
    async _deleteMessages(uuids, permanentUuids) {
      const gone = [];
      const trashed = uuids.filter(uuid => !permanentUuids.includes(uuid));
      if (trashed.length) gone.push(...await this._batchMessages(MAIL_BATCH_REQUESTS.trash, trashed));
      if (permanentUuids.length) gone.push(...await this._batchMessages(MAIL_BATCH_REQUESTS.delete, permanentUuids));
      return gone;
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
      const msgUuids = [...this.selectedMessages];
      const affectedMsgs = this.messages.filter(m => msgUuids.includes(m.uuid));
      const permanentUuids = action === 'delete'
        ? affectedMsgs.filter(m => this._deleteIsPermanent(m)).map(m => m.uuid)
        : [];
      if (action === 'delete' && !await this._confirmDelete(affectedMsgs.length, permanentUuids.length)) return;
      this.batchInProgress = true;
      const accountIds = this._accountIdsOf(msgUuids);
      let recount = action === 'delete' || action === 'move';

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
        const changed = action === 'delete'
          ? await this._deleteMessages(msgUuids, permanentUuids)
          : await this._batchMessages(request, msgUuids);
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
        recount = true;
        window.AppAlert.error(e.reason || gettext('The action could not be applied.'));
        await this.loadMessages();
      } finally {
        this.batchInProgress = false;
      }
      if (recount) await this._reloadCounts(accountIds);
    },

    // ----- Message context menu -----
    openMessageContextMenu(event, msg) {
      event.preventDefault();
      if (!document.getElementById('message-context-menu')) return;

      this.msgCtx.msg = msg;
      this.msgCtx.x = event.clientX;
      this.msgCtx.y = event.clientY;
      this.msgCtx.open = true;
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

    _getMsgCtxLabels() {
      return this.labels;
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
      const accountIds = this._accountIdsOf(msgUuids);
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
        window.AppAlert.error(e.reason || gettext('The action could not be applied.'));
        await this.loadMessages();
      } finally {
        this.batchInProgress = false;
      }
      await this._reloadCounts(accountIds);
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
      const accountIds = this._accountIdsOf(msgUuids);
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
        window.AppAlert.error(e.reason || gettext('Some messages could not be moved.'));
        await this.loadMessages();
      } finally {
        this.actionsInFlight -= 1;
      }
      // A first archive also created the account's Archive folder.
      await this._reloadCounts(accountIds);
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
        if (!res.ok) {
          this.headersDialog.error = await window.apiErrorFrom(res, gettext('Failed to load the headers.'));
          return;
        }
        this.headersDialog.text = (await res.json()).headers;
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
