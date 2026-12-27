// Message lifecycle: load, paginate, send (with optimistic UI), edit,
// delete, reply, reactions, mark-as-read, scroll, pin / unpin messages,
// "edit last own message" shortcut.

// When a message was edited, in microseconds, 0 for no date. The server
// tells it that finely, and Date.parse stops at the millisecond, where two
// edits a script makes in a row can meet.
function chatEditedMicros(instant) {
  const milliseconds = Date.parse(instant);
  if (Number.isNaN(milliseconds)) return 0;
  const fraction = /\.(\d+)/.exec(instant);
  const micros = fraction ? Number(fraction[1].padEnd(6, '0').slice(3, 6)) : 0;
  return milliseconds * 1000 + micros;
}

window.chatMessagesMixin = function chatMessagesMixin() {
  const joinTexts = (...texts) => texts.map((text) => (text || '').trim()).filter(Boolean).join('\n\n');
  // The local pictures of files on their way: they show in the pending
  // bubble, then in the composer again when the message fails.
  const releasePreviews = (files) => {
    for (const f of files) if (f._preview) URL.revokeObjectURL(f._preview);
  };
  // How long the view keeps following the end of the list once it stops
  // growing, and how far above the end a scroll has to land to mean the
  // reader has left it.
  const FOLLOW_SETTLE_MS = 3000;
  const FOLLOW_SLACK_PX = 8;
  // Rows per page, and the most one request may ask for (the shared
  // paginator's max_limit).
  const PAGE_SIZE = 50;
  const MAX_LIMIT = 1000;
  // The most items one request draws again, and the most messages they
  // hold (MAX_ITEMS and MAX_ITEM_MESSAGES in chat/ui/views.py).
  const MAX_ITEMS = 50;
  const MAX_ITEM_MESSAGES = 100;
  // Gunicorn refuses a request line past 4094 bytes (limit_request_line)
  // before the view runs: a longer URL reloads the list instead.
  const MAX_URL_LENGTH = 4000;

  return {
    // ── State ────────────────────────────────────────────────
    messageBody: '',
    loadingMessages: false,
    // Loads of the message list still waiting on the server, full ones and
    // refreshes alike, and who waits for the last of them to land.
    _messagesRefreshing: 0,
    _messagesIdleWaiters: [],
    // URL -> the list request still out for it (_ajaxList).
    _listRequestsOut: new Map(),
    loadingMoreMessages: false,
    hasMoreMessages: false,
    // Set while the list shows a stretch of the past cut off from the
    // present (a link to an old message): newer pages load below it, and a
    // refresh never reaches past its end.
    hasNewerMessages: false,
    loadingNewerMessages: false,
    // The rows on screen, as offsets counted from the oldest message of the
    // list: [_windowStart, _windowEnd). The server's offsets never move while
    // the conversation lives (new messages land past the end), so they stay
    // valid from one page to the next.
    _windowStart: 0,
    _windowEnd: 0,
    // Where an older or newer page merges into the items wrapper: read by
    // its x-merge:dynamic binding (message_list.html).
    itemsMerge: 'prepend',
    // A live message arrived while the window was away from the present and
    // was not shown: the newer page that reaches the present may have been
    // cut before it, so one more is asked for then.
    _missedLive: false,
    // Set while a refresh away from the present is out; the message being
    // read is taken when its rows land (_vetoStaleMerge), since the reader
    // may scroll while the request is out.
    _anchorOnMerge: false,
    _refreshAnchor: null,
    // The renders in place, one after the other (_inPlaceTurn).
    _inPlaceQueue: Promise.resolve(),
    // The bringing in of the latest messages under way, and whether another
    // is asked for once it lands (_showLatestMessages).
    _latestRun: null,
    _latestAgain: false,
    // Whether one of the calls it serves wants the latest rows on a reload.
    _latestToEnd: false,
    editingMessageUuid: null,
    replyingTo: null,
    pinnedMessages: [],
    _unfollowBottom: null,
    msgMenu: {
      open: false, x: 0, y: 0, uuid: null, authorName: '', body: '',
      own: false, deletable: false, pinned: false, regenerable: false,
    },

    // ── Surface hooks ────────────────────────────────────────
    // The mixin is spread into more than one component per page (the
    // conversation pane and the thread panel), so every DOM id and endpoint it
    // touches has to be instance-scoped. Defaults are the main conversation
    // surface; the thread panel overrides all of them.
    _messagesContainerId() { return 'messages-container'; },
    _messageListId() { return 'message-list'; },
    // Children the server partial renders inside the list: a state element
    // carrying where the page sits and an items wrapper holding the message
    // groups. Derived from _messageListId() so overriding surfaces get them
    // for free.
    _messageListStateId() { return `${this._messageListId()}-state`; },
    _messageListItemsId() { return `${this._messageListId()}-items`; },
    // Document ids a full load replaces. The thread panel adds the root
    // message, which the server renders outside the paginated list.
    _loadTargets() { return [this._messageListId()]; },
    _messageIdPrefix() { return 'msg'; },
    _messagesBaseUrl() { return `/chat/${this.activeConversation.uuid}/messages`; },
    // query: { limit, offset } for a page, { limit, message } for the page
    // holding a message; without an offset the list opens on its last page.
    _messagesUrl(query = {}) {
      const search = Object.entries(query || {})
        .map(([key, value]) => `${key}=${encodeURIComponent(value)}`)
        .join('&');
      return search ? `${this._messagesBaseUrl()}?${search}` : this._messagesBaseUrl();
    },
    _replyTarget() { return this.replyingTo?.uuid || null; },

    // Every rendered copy of a message, across surfaces. With the inline
    // preference on and the thread panel open, one message is on screen twice,
    // so a state change (edit, delete, reaction) has to reach both. Use this
    // for updates; use `_messageIdPrefix()` + getElementById when you mean
    // "the copy on THIS surface", such as a scroll target.
    _messageEls(uuid) {
      return document.querySelectorAll(`[data-message-uuid="${uuid}"]`);
    },

    // Whether this component's surface has been torn down. A component can
    // outlive its DOM for a moment (an awaited chain resuming after the
    // panel was destroyed): issuing a request then would merge content into
    // whatever NEW panel owns the ids by now, so every load below checks
    // this before asking alpine-ajax for anything. The thread panel flips it
    // in destroy(). Responses already in flight need no guard here:
    // alpine-ajax resolved their target elements when the request was
    // issued, and skips a target that has left the DOM.
    _surfaceGone() { return false; },

    // ── Server-rendered swaps (alpine-ajax) ──────────────────
    // Every load below goes through $ajax (by way of _ajaxList): the server
    // partial is merged into per-surface targets and Alpine initializes the
    // swapped subtree itself. Overlapping requests need no generation token -
    // for a given target element alpine-ajax only merges the most recently
    // issued request, and a full reload replaces the list wholesale,
    // orphaning any pending pagination merge aimed inside it. The guards that
    // stay on our side are _ajaxList and _vetoStaleMerge below.

    // alpine-ajax answers a GET to a URL it is still fetching with that
    // fetch's response: a refresh asked for right after a post, while the
    // first load of the same list is out, would show the list as it was
    // before the post. A request waits for an identical one still out, then
    // goes to the server itself - unless the user left the conversation
    // meanwhile: sent then, it would take the shared targets from the load
    // of the conversation now open, and be refused by _vetoStaleMerge.
    async _ajaxList(url, options) {
      const out = this._listRequestsOut.get(url);
      if (out) {
        const conversation = this.activeConversation?.uuid;
        try { await out; } catch { /* the caller of that request reports it */ }
        if (this._surfaceGone() || this.activeConversation?.uuid !== conversation) return [];
      }
      const request = this.$ajax(url, options);
      this._listRequestsOut.set(url, request);
      try {
        return await request;
      } finally {
        if (this._listRequestsOut.get(url) === request) this._listRequestsOut.delete(url);
      }
    },

    // Bound to @ajax:merge on the surface's messages container. A response
    // rendered for another conversation must not land in this one: the pane
    // is NOT torn down on a conversation switch, so alpine-ajax's own
    // bookkeeping (newest request per element wins, disconnected targets are
    // skipped) cannot see the mismatch during the switch itself. The server
    // stamps data-conversation-uuid on every mergeable element; content
    // without a stamp is let through.
    _vetoStaleMerge(event) {
      const stamped = event.detail?.content?.getAttribute?.('data-conversation-uuid');
      if (stamped && stamped !== this.activeConversation?.uuid) {
        event.preventDefault();
        return;
      }
      if (this._anchorOnMerge && !this._refreshAnchor) {
        this._refreshAnchor = this._visibleMessage();
      }
    },

    // Bound to @ajax:missing on the surface's root element. alpine-ajax's
    // default for a 2xx response that lacks the target id is to REMOVE the
    // live target - a redirect to the login page would silently delete the
    // list. Cancelling keeps it, and turns an error response into "nothing
    // merged" instead of a thrown RenderError.
    _onAjaxMissing(event) {
      if (event.detail?.target?.closest?.(`#${this._messagesContainerId()}`)) {
        event.preventDefault();
      }
    },

    // message: open the list on that message instead of the latest page.
    // Resolves to what the server said about it - { targetUuid,
    // targetThreadRoot } - with targetUuid null when the message is unknown
    // or out of reach, which answer alike and fall back to the latest page.
    async loadMessages({ message = null } = {}) {
      const none = { targetUuid: null, targetThreadRoot: null };
      if (this._surfaceGone()) return none;
      this.loadingMessages = true;
      // Drop the previous content so a conversation switch does not show the
      // old conversation under the spinner. Only the items are cleared: the
      // list element itself is a merge target and has to stay in the DOM.
      document.getElementById(this._messageListItemsId())?.replaceChildren();
      this.hasNewerMessages = false;
      this._missedLive = false;

      const query = message ? { limit: PAGE_SIZE, message } : { limit: PAGE_SIZE };
      let shown = none;
      this._messagesLoadStarted();
      try {
        const render = await this._ajaxList(this._messagesUrl(query), {
          targets: this._loadTargets(),
          focus: false,
        });
        // A vetoed or superseded response merges nothing; leave the state
        // and scroll position to the request that won.
        if ((render || []).some(Boolean)) {
          shown = this._readPaginationState('full');
          if (message && shown.targetUuid) {
            this._unfollowBottom?.();
          } else {
            // Right after the merge: scrollToBottom keeps up as the
            // attachments take their size.
            this.scrollToBottom();
          }
        }
      } catch (e) {
        console.error('Failed to load messages', e);
      } finally {
        this._messagesLoadSettled();
      }
      this.loadingMessages = false;
      return shown;
    },

    // Reads the state element the last merge left. merged says which part of
    // the window the page was: the whole of it ('full'), or a page added
    // above ('older') or below ('newer') the rows already on screen.
    _readPaginationState(merged = 'full') {
      const state = document.getElementById(this._messageListStateId());
      if (!state) return { targetUuid: null, targetThreadRoot: null };
      const data = state.dataset;
      const offset = parseInt(data.offset, 10) || 0;
      const end = parseInt(data.end, 10) || 0;
      if (merged !== 'newer') {
        this._windowStart = offset;
        this.hasMoreMessages = offset > 0;
      }
      if (merged !== 'older') {
        this._windowEnd = end;
        this.hasNewerMessages = data.hasNewer === 'true';
      }
      return {
        targetUuid: data.targetUuid || null,
        targetThreadRoot: data.targetThreadRoot || null,
      };
    },

    // Day separators the merges left out of step. A day split across two
    // pages gets a separator from each: the first is kept, its messages all
    // come after it. An item drawn again with nothing left in it can leave
    // its day without a message: that separator goes.
    _tidyDays() {
      const items = document.getElementById(this._messageListItemsId());
      let previous = null;
      for (const divider of items?.querySelectorAll?.(':scope > [data-day]') || []) {
        let next = divider.nextElementSibling;
        while (next && !next.hasAttribute('data-day') && !next.hasAttribute('data-list-item')) {
          next = next.nextElementSibling;
        }
        if (divider.dataset.day === previous || !next?.hasAttribute('data-list-item')) divider.remove();
        else previous = divider.dataset.day;
      }
    },

    async loadMoreMessages() {
      if (!this.activeConversation || !this.hasMoreMessages || this.loadingMoreMessages) return;
      if (this._surfaceGone() || this._windowStart <= 0) return;

      // The page right above the window, never overlapping it.
      const offset = Math.max(0, this._windowStart - PAGE_SIZE);
      const limit = this._windowStart - offset;

      this.loadingMoreMessages = true;
      const scrollContainer = this.$refs.messagesContainer;
      const prevScrollHeight = scrollContainer.scrollHeight;

      // A load in flight like any other: a render in place waits for the
      // page, which may draw what it is about (a quote of a deleted message).
      this._messagesLoadStarted();
      try {
        // Two targets: the state element is replaced, and the older groups
        // are prepended into the items wrapper. Both live inside the list, so
        // a full reload issued meanwhile replaces the list and orphans this
        // request before it can prepend a stale page into fresh content.
        this.itemsMerge = 'prepend';
        const render = await this._ajaxList(this._messagesUrl({ limit, offset }), {
          targets: [this._messageListStateId(), this._messageListItemsId()],
          focus: false,
        });
        if ((render || []).some(Boolean)) {
          this._readPaginationState('older');
          this._tidyDays();
          // Maintain scroll position
          this.$nextTick(() => {
            scrollContainer.scrollTop = scrollContainer.scrollHeight - prevScrollHeight;
          });
        }
      } catch (e) {
        console.error('Failed to load more messages', e);
      } finally {
        this._messagesLoadSettled();
      }
      this.loadingMoreMessages = false;
    },

    // The page right below the window. It lands at the end of the items,
    // below the viewport, so the scroll position needs no correction.
    async loadNewerMessages() {
      if (!this.activeConversation || !this.hasNewerMessages || this.loadingNewerMessages) return;
      if (this._surfaceGone()) return;

      this.loadingNewerMessages = true;
      let catchUp = false;
      this._messagesLoadStarted();
      try {
        this.itemsMerge = 'append';
        const render = await this._ajaxList(
          this._messagesUrl({ limit: PAGE_SIZE, offset: this._windowEnd }),
          { targets: [this._messageListStateId(), this._messageListItemsId()], focus: false },
        );
        if ((render || []).some(Boolean)) {
          this._readPaginationState('newer');
          this._tidyDays();
          catchUp = !this.hasNewerMessages && this._missedLive;
        }
      } catch (e) {
        console.error('Failed to load newer messages', e);
      } finally {
        this._messagesLoadSettled();
      }
      this.loadingNewerMessages = false;
      if (catchUp) {
        this._missedLive = false;
        this.hasNewerMessages = true;
        await this.loadNewerMessages();
      }
    },

    // Back to the latest page, from a stretch of the past.
    jumpToPresent() {
      return this.loadMessages();
    },

    handleScroll() {
      const container = this.$refs.messagesContainer;
      if (!container) return;
      if (container.scrollTop < 50 && this.hasMoreMessages && !this.loadingMoreMessages) {
        this.loadMoreMessages();
      }
      if (this.hasNewerMessages && !this.loadingNewerMessages && this._isNearBottom(50)) {
        this.loadNewerMessages();
      }
    },

    // The message at the top of the viewport and how far below the top of
    // the container it sits, for putting it back after a refresh.
    _visibleMessage() {
      const container = this.$refs.messagesContainer;
      if (!container?.getBoundingClientRect) return null;
      const top = container.getBoundingClientRect().top;
      const prefix = `${this._messageIdPrefix()}-`;
      for (const el of container.querySelectorAll(`[id^="${prefix}"][data-message-uuid]`)) {
        const rect = el.getBoundingClientRect();
        if (rect.bottom > top) {
          return { uuid: el.dataset.messageUuid, offset: rect.top - top };
        }
      }
      return null;
    },

    _restoreVisibleMessage({ uuid, offset }) {
      const container = this.$refs.messagesContainer;
      const el = document.getElementById(`${this._messageIdPrefix()}-${uuid}`);
      if (!container || !el) return;
      const top = container.getBoundingClientRect().top;
      container.scrollTop += el.getBoundingClientRect().top - top - offset;
    },

    // Scroll to a message on this surface and flash it. Returns whether it
    // is on screen to be found. A list just opened on the message jumps
    // ('instant'): gliding from the top of a fresh list takes long enough
    // to read as the wrong place.
    _highlightMessage(uuid, prefix = this._messageIdPrefix(), behavior = 'smooth') {
      const el = document.getElementById(`${prefix}-${uuid}`);
      if (!el) return false;
      el.scrollIntoView({ behavior, block: 'center' });
      el.classList.add('ring-2', 'ring-warning', 'ring-offset-2', 'ring-offset-base-100');
      setTimeout(() => {
        el.classList.remove('ring-2', 'ring-warning', 'ring-offset-2', 'ring-offset-base-100');
      }, 2000);
      return true;
    },

    _isNearBottom(threshold = 150) {
      const container = this.$refs.messagesContainer;
      if (!container) return true;
      return container.scrollHeight - container.scrollTop - container.clientHeight < threshold;
    },

    scrollToBottom() {
      const container = this.$refs.messagesContainer;
      if (!container) return;
      container.scrollTop = container.scrollHeight;
      this._followBottom(container);
    },

    // Keep the newest message in view while the list grows under it: file
    // previews and their pictures take their size after the list is drawn,
    // and each one pushes the end of the conversation further down. Lets go
    // as soon as a scroll moves up away from the end, whatever moved it
    // (wheel, keys, a script), or once the list has kept the same size for
    // FOLLOW_SETTLE_MS. The browser's own scroll anchoring only moves down
    // when content above grows, and a list that shrinks clamps the scroll to
    // its end: neither lets go.
    _followBottom(container) {
      if (this._unfollowBottom) this._unfollowBottom();
      if (typeof ResizeObserver === 'undefined') return;
      let settle = null;
      let observer = null;
      let lastTop = container.scrollTop;
      const onScroll = () => {
        const top = container.scrollTop;
        const fromEnd = container.scrollHeight - top - container.clientHeight;
        if (top < lastTop && fromEnd > FOLLOW_SLACK_PX) unfollow();
        lastTop = top;
      };
      const unfollow = () => {
        if (observer) observer.disconnect();
        clearTimeout(settle);
        container.removeEventListener('scroll', onScroll);
        if (this._unfollowBottom === unfollow) this._unfollowBottom = null;
      };
      observer = new ResizeObserver(() => {
        container.scrollTop = container.scrollHeight;
        lastTop = container.scrollTop;
        clearTimeout(settle);
        settle = setTimeout(unfollow, FOLLOW_SETTLE_MS);
      });
      for (const child of container.children) observer.observe(child);
      container.addEventListener('scroll', onScroll, { passive: true });
      this._unfollowBottom = unfollow;
    },

    // ── Sending messages ───────────────────────────────────
    async sendOrEdit() {
      if (this.messageTooLong()) return;
      if (this.editingMessageUuid) {
        await this.saveEdit();
      } else {
        await this.sendMessage();
      }
    },

    async sendMessage() {
      const body = this.messageBody.trim();
      const files = [...this.pendingFiles];
      const wsFiles = [...(this.pendingPickedFiles || [])];
      if ((!body && files.length === 0 && wsFiles.length === 0) || !this.activeConversation) return;

      const convUuid = this.activeConversation.uuid;
      const replyToUuid = this._replyTarget();
      const replyInfo = this.replyingTo ? { ...this.replyingTo } : null;

      this.messageBody = '';
      this.pendingFiles = [];
      this.pendingPickedFiles = [];
      this._lastTypingSent = 0;
      this._clearDraft(this._draftId(convUuid));
      this.cancelReply();

      // ── Optimistic UI: inject temporary message immediately ──
      const tempId = '_optimistic_' + Date.now();
      const hasFiles = files.length > 0 || wsFiles.length > 0;
      const isBotConv = this.isBotConversation(this.activeConversation);
      const reasoning = isBotConv ? window.chatReasoningFields() : {};
      this._injectOptimisticMessage(tempId, body, replyInfo, hasFiles ? files : null);
      if (isBotConv) {
        this.botTyping = true;
        this.clearBotStep?.();
      }
      this.$nextTick(() => this.scrollToBottom());

      let payload;
      if (files.length > 0) {
        payload = new FormData();
        payload.append('body', body);
        if (replyToUuid) payload.append('reply_to', replyToUuid);
        for (const [name, value] of Object.entries(reasoning)) payload.append(name, value);
        for (const f of files) payload.append('file', f);
        for (const wf of wsFiles) payload.append('files', wf.uuid);
      } else {
        payload = { body, ...reasoning };
        if (replyToUuid) payload.reply_to = replyToUuid;
        if (wsFiles.length > 0) payload.files = wsFiles.map(f => f.uuid);
      }

      const resp = await this._postMessage(convUuid, payload);
      if (resp?.ok) {
        await this._messageSent(convUuid, tempId);
        releasePreviews(files);
        // If bot already replied during the round-trip, hide typing immediately
        if (isBotConv && this._conversationOpen(convUuid)) {
          const groups = document.getElementById(this._messagesContainerId())?.querySelectorAll('.msg-group');
          const lastGroup = groups?.[groups.length - 1];
          if (lastGroup && lastGroup.classList.contains('msg-group-start')) {
            this.botTyping = false;
            this.clearBotStep?.();
          }
        }
        return;
      }

      this._dropPending(convUuid, tempId);
      if (this._conversationOpen(convUuid) && !this._surfaceGone()) {
        this._restoreUnsent({ body, files, wsFiles, replyInfo });
      } else {
        const draftId = this._draftId(convUuid);
        this._writeDraft(draftId, joinTexts(body, this._restoreDraft(draftId)));
        releasePreviews(files);
      }
      window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Failed to send the message.')));
    },

    // The user may open another conversation while a message is on its way:
    // what its answer changes on screen is only for the one it was sent to.
    _conversationOpen(convUuid) {
      return this.activeConversation?.uuid === convUuid;
    },

    // Where the text of this surface is kept when it cannot stay in its
    // composer (the thread panel has its own).
    _draftId(convUuid) { return convUuid; },

    // payload: a FormData when there are bytes to upload, an object
    // otherwise. Resolves to the response, or null when none came back.
    async _postMessage(convUuid, payload) {
      const upload = payload instanceof FormData;
      const headers = { 'X-CSRFToken': getCSRFToken() };
      if (!upload) headers['Content-Type'] = 'application/json';
      try {
        return await fetch(`/api/v1/chat/conversations/${convUuid}/messages`, {
          method: 'POST',
          headers,
          credentials: 'same-origin',
          body: upload ? payload : JSON.stringify(payload),
        });
      } catch (e) {
        console.error('Failed to send message', e);
        return null;
      }
    },

    async _messageSent(convUuid, tempId) {
      // The sender is excluded from the SSE broadcast, so the send path
      // refreshes its own sidebar row (and bubbles it to the top).
      this.refreshConversationItems([convUuid]);
      if (!this._conversationOpen(convUuid)) return;
      await this._showSent(tempId);
      if (this._conversationOpen(convUuid)) this.$nextTick(() => this.scrollToBottom());
    },

    // Takes back what was shown while a message that failed was on its way.
    _dropPending(convUuid, tempId) {
      this._removeOptimisticMessage(tempId);
      if (!this._conversationOpen(convUuid)) return;
      this.botTyping = false;
      this.clearBotStep?.();
    },

    // Puts a message that failed back in the composer, ahead of what was
    // written there meanwhile. An edit begun meanwhile is given up: its
    // message is still in the conversation, the unsent text is nowhere else.
    _restoreUnsent({ body, files, wsFiles, replyInfo }) {
      if (this.editingMessageUuid) this.cancelEdit();
      this.messageBody = joinTexts(body, this.messageBody);
      this.pendingFiles = [...files, ...this.pendingFiles];
      const picked = new Set(wsFiles.map((f) => f.uuid));
      this.pendingPickedFiles = [
        ...wsFiles,
        ...(this.pendingPickedFiles || []).filter((f) => !picked.has(f.uuid)),
      ];
      this.replyingTo = this.replyingTo || replyInfo;
    },

    // A voice recording is sent on its own: the API pairs `duration` with a
    // single uploaded file, and the recorder replaces the composer while
    // active so there is nothing else pending. Returns whether the message
    // reached the server: the recorder keeps the blob when it did not, so the
    // user can retry.
    async sendVoiceMessage(file, duration) {
      if (!this.activeConversation) return false;
      const convUuid = this.activeConversation.uuid;
      const replyToUuid = this._replyTarget();
      const replyInfo = this.replyingTo ? { ...this.replyingTo } : null;
      const isBotConv = this.isBotConversation(this.activeConversation);
      this.cancelReply();

      const tempId = '_optimistic_' + Date.now();
      this._injectOptimisticMessage(tempId, '', replyInfo, [file]);
      if (isBotConv) {
        this.botTyping = true;
        this.clearBotStep?.();
      }
      this.$nextTick(() => this.scrollToBottom());

      const formData = new FormData();
      formData.append('body', '');
      formData.append('file', file);
      formData.append('duration', String(duration));
      if (replyToUuid) formData.append('reply_to', replyToUuid);
      if (isBotConv) {
        for (const [name, value] of Object.entries(window.chatReasoningFields())) formData.append(name, value);
      }

      const resp = await this._postMessage(convUuid, formData);
      if (resp?.ok) {
        await this._messageSent(convUuid, tempId);
        return true;
      }
      this._dropPending(convUuid, tempId);
      if (this._conversationOpen(convUuid)) this.replyingTo = this.replyingTo || replyInfo;
      window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Failed to send the voice message.')));
      return false;
    },

    _getCurrentUser() {
      if (!this.activeConversation?.members) return null;
      return this.activeConversation.members.find(m => m.user.id === this.currentUserId)?.user;
    },

    // The bubble markup is built by the <chat-message-group> shell element
    // (message_shell.js) - the same element message_group.html writes for
    // server-rendered messages, here with its `pending` attribute (reduced
    // opacity, spinner instead of the timestamp). Attributes and properties
    // must all be set BEFORE insertion: the element reads them once, on
    // connect.
    _injectOptimisticMessage(tempId, body, replyInfo, files) {
      // Into the items wrapper, not the container: the message drawn in its
      // place lands there, right before it (_showSent).
      const container = document.getElementById(this._messageListItemsId());
      if (!container) return;

      const group = document.createElement('chat-message-group');
      group.id = tempId;
      group.setAttribute('own', '');
      group.setAttribute('pending', '');
      const user = this._getCurrentUser();
      if (user) {
        group.setAttribute('author-id', user.id);
        group.setAttribute('author-username', user.username);
      }
      group.body = body || '';
      group.replyInfo = replyInfo || null;
      group.pendingFiles = files || [];
      // The server-rendered bubble that replaces this one does not animate:
      // the entrance was already played here.
      group.classList.add('msg-enter');
      container.appendChild(group);
    },

    // Play the entrance animation on one bubble. Called right after the merge
    // that inserted it: the merge draws its whole group again, so the class
    // has to be put on the bubble that is actually new, never on the group.
    _animateMessageEntry(uuid) {
      document.getElementById(`${this._messageIdPrefix()}-${uuid}`)?.classList.add('msg-enter');
    },

    // Restart the entrance animation on the last bubble on screen, so a
    // change of animation preference shows itself without a new message.
    // Reading layout between the removal and the re-add is what makes the
    // browser treat the second add as a fresh animation.
    replayMessageAnimation() {
      const bubbles = document.getElementById(this._messageListItemsId())?.querySelectorAll('.msg-bubble');
      const last = bubbles?.[bubbles.length - 1];
      if (!last) return;
      last.classList.remove('msg-enter');
      void last.offsetWidth;
      last.classList.add('msg-enter');
    },

    _removeOptimisticMessage(tempId) {
      const el = document.getElementById(tempId);
      if (el) el.remove();
    },

    async _refreshCurrentMessages({ latest = false } = {}) {
      // Reload the surface in place. Unlike loadMessages this never clears
      // first: the replace merge swaps old content for new in one step, so
      // the container cannot flash empty mid-refresh. Resolves to whether
      // the list took the answer. latest: the latest rows, wherever the
      // reader is.
      if (!this.activeConversation || this._surfaceGone()) return false;
      // The rows on screen stay on screen. A reader following the end gets
      // as many of the latest rows as the window held, so whatever arrived
      // meanwhile shows. Anyone else gets the same rows from the same start,
      // plus room for what arrived when the window reaches the present, and
      // the message being read is put back where it was.
      const away = !latest && this.hasNewerMessages;
      const following = latest || (!away && this._isNearBottom());
      const rows = Math.max(this._windowEnd - this._windowStart, 1);
      let query;
      if (following) {
        query = { limit: Math.min(Math.max(rows, PAGE_SIZE), MAX_LIMIT) };
      } else {
        const limit = away ? rows : rows + PAGE_SIZE;
        query = { offset: this._windowStart, limit: Math.min(limit, MAX_LIMIT) };
      }
      if (!away) this._missedLive = false;
      this._anchorOnMerge = !following;
      this._refreshAnchor = null;
      let merged = false;
      this._messagesLoadStarted();
      try {
        const render = await this._ajaxList(this._messagesUrl(query), {
          targets: this._loadTargets(),
          focus: false,
        });
        if ((render || []).some(Boolean)) {
          this._readPaginationState('full');
          if (this._refreshAnchor) this._restoreVisibleMessage(this._refreshAnchor);
          merged = true;
        }
      } catch (e) {
        console.error('Failed to refresh messages', e);
      } finally {
        this._messagesLoadSettled();
      }
      this._anchorOnMerge = false;
      this._refreshAnchor = null;
      return merged;
    },

    _messagesLoadStarted() {
      this._messagesRefreshing++;
    },

    _messagesLoadSettled() {
      this._messagesRefreshing--;
      if (!this._messagesRefreshing) this._messagesIdleWaiters.splice(0).forEach((resolve) => resolve());
    },

    // Resolves once no load of the message list is in flight.
    _messagesIdle() {
      if (!this._messagesRefreshing) return Promise.resolve();
      return new Promise((resolve) => { this._messagesIdleWaiters.push(resolve); });
    },

    // ── Drawing items again in place ─────────────────────────
    // The list is made of items, a message group or a system line each,
    // whose id comes from their first message (_message_groups.html). A
    // change to a message draws its item again, and new messages are drawn
    // after the last item, itself drawn again since they may join its group.
    // The answer holds an element with the item's id whose content lands
    // after the item before the item goes (its x-merge="after"): every other
    // element of the list stays as it is.

    // The thread panel's endpoint only draws pages: it reloads instead.
    _rendersInPlace() { return true; },

    _itemPrefix() { return `${this._messageIdPrefix()}-item-`; },

    // The item showing a message on this surface, or null.
    _itemOf(uuid) {
      const el = document.getElementById(`${this._messageIdPrefix()}-${uuid}`);
      return el?.closest('[data-list-item]') || null;
    },

    // The messages an item shows, the one its id names first.
    _itemMessages(item) {
      const key = item.id.slice(this._itemPrefix().length);
      const shown = Array.from(item.querySelectorAll('[data-message-uuid]'), (el) => el.dataset.messageUuid);
      return [key, ...new Set(shown.filter((uuid) => uuid !== key))];
    },

    _lastItem() {
      const items = document.getElementById(this._messageListItemsId());
      const all = items?.querySelectorAll(':scope > [data-list-item]') || [];
      return all.length ? all[all.length - 1] : null;
    },

    // Whether no other item of the list is on screen above this one. Drawn
    // again, it then repeats its author as it did when the window was
    // drawn, whatever came before it out of the window (?top=).
    _opensWindow(item) {
      for (let el = item.previousElementSibling; el; el = el.previousElementSibling) {
        if (el.hasAttribute?.('data-list-item')) return false;
      }
      return true;
    },

    // An answer counts once every target took its part: a server that
    // answers a plain page lacks the items, and a refused merge leaves one
    // out.
    _allMerged(render, targets) {
      return Array.isArray(render) && render.length === targets.length && render.every(Boolean);
    },

    // Renders in place take turns, behind any load of the whole list in
    // flight: answered after them, that load would put back what they
    // changed. Resolves to what the run resolved to, false for a turn that
    // failed or was reached once the conversation changed (it does nothing).
    _inPlaceTurn(run) {
      const conversation = this.activeConversation?.uuid;
      const turn = this._inPlaceQueue.then(async () => {
        await this._messagesIdle();
        if (this._surfaceGone() || this.activeConversation?.uuid !== conversation) return false;
        this._messagesLoadStarted();
        try {
          return await run();
        } catch (e) {
          console.error('Failed to update messages', e);
          return false;
        } finally {
          this._messagesLoadSettled();
        }
      });
      this._inPlaceQueue = turn;
      return turn;
    },

    // The items showing these messages, drawn again. A message that is not
    // on screen has nothing to show. quotedBy names messages whose quotes
    // are drawn again too, looked up once the loads in flight have landed.
    _rerenderMessages(uuids, { quotedBy = [] } = {}) {
      if (!this._rendersInPlace()) return this._refreshCurrentMessages();
      return this._inPlaceTurn(async () => {
        const list = document.getElementById(this._messageListItemsId());
        const quoting = quotedBy.filter(Boolean).flatMap((uuid) => Array.from(
          list?.querySelectorAll(`[data-reply-uuid="${uuid}"][data-message-uuid]`) || [],
          (el) => el.dataset.messageUuid,
        ));
        const items = [...new Set([...uuids, ...quoting].map((uuid) => uuid && this._itemOf(uuid)).filter(Boolean))];
        if (!items.length) return true;
        const named = items.map((item) => this._itemMessages(item));
        const params = named.map((messages) => `item=${messages.join(',')}`);
        const top = items.find((item) => this._opensWindow(item));
        if (top) params.push(`top=${top.id.slice(this._itemPrefix().length)}`);
        const url = `${this._messagesBaseUrl()}?${params.join('&')}`;
        if (named.length > MAX_ITEMS || named.flat().length > MAX_ITEM_MESSAGES || url.length > MAX_URL_LENGTH) {
          return this._refreshCurrentMessages();
        }
        const targets = items.map((item) => item.id);
        const conversation = this.activeConversation.uuid;
        const render = await this._ajaxList(url, { targets, focus: false });
        if (this._allMerged(render, targets)) {
          this._tidyDays();
          return true;
        }
        if (this._surfaceGone() || this.activeConversation?.uuid !== conversation) return false;
        return this._refreshCurrentMessages();
      });
    },

    // Runs an update, and keeps a reader who was at the end there when the
    // list grows under them, unless they scrolled up meanwhile.
    async _keepingBottom(run) {
      const container = this.$refs.messagesContainer;
      if (!container || !this._isNearBottom()) return run();
      const conversation = this.activeConversation?.uuid;
      let left = false;
      let lastTop = container.scrollTop;
      const onScroll = () => {
        const top = container.scrollTop;
        if (top < lastTop && !this._isNearBottom()) left = true;
        lastTop = top;
      };
      container.addEventListener?.('scroll', onScroll, { passive: true });
      try {
        return await run();
      } finally {
        // Judged when the scroll would happen, after the merge has rendered.
        this.$nextTick(() => {
          container.removeEventListener?.('scroll', onScroll);
          if (!left && !this._surfaceGone() && this.activeConversation?.uuid === conversation) {
            this.scrollToBottom();
          }
        });
      }
    },

    async _rerenderPreservingScroll(uuids, options) {
      return this._keepingBottom(() => this._rerenderMessages(uuids, options));
    },

    // Brings in the messages past the last item on screen. Away from the
    // present the list is reloaded, as it is when there is no item to go on
    // from. Calls made while one is out share the one after it, which sees
    // what they were about. Resolves to whether the list now reaches the
    // present. latest: a reload falling back for it takes the latest rows,
    // not the reader's.
    _showLatestMessages({ latest = false } = {}) {
      this._latestToEnd ||= latest;
      if (this._latestRun) {
        this._latestAgain = true;
        return this._latestRun;
      }
      this._latestRun = (async () => {
        let shown = false;
        try {
          do {
            this._latestAgain = false;
            shown = await this._showLatestOnce();
          } while (this._latestAgain);
        } finally {
          this._latestRun = null;
          this._latestToEnd = false;
        }
        return shown;
      })();
      return this._latestRun;
    },

    _showLatestOnce() {
      if (!this._rendersInPlace() || this.hasNewerMessages) return this._reloadToPresent();
      return this._inPlaceTurn(async () => {
        const last = this._lastItem();
        // Away from the present, or emptied, while it waited its turn.
        if (this.hasNewerMessages || !last) return this._reloadToPresent();
        const conversation = this.activeConversation.uuid;
        const since = last.id.slice(this._itemPrefix().length);
        // As many rows as one request takes: the last group alone can fill
        // a page, and what arrived after it has to come with it.
        const query = { since, limit: MAX_LIMIT };
        if (this._opensWindow(last)) query.top = since;
        const targets = [this._messageListStateId(), last.id];
        const render = await this._ajaxList(this._messagesUrl(query), { targets, focus: false });
        if (this._surfaceGone() || this.activeConversation?.uuid !== conversation) return false;
        if (this._allMerged(render, targets)) {
          this._readPaginationState('newer');
          this._tidyDays();
          if (!this.hasNewerMessages) return true;
        }
        // Refused, its first message out of the flow by now, or cut short
        // of the present: the whole list, from the present.
        this.hasNewerMessages = false;
        return this._reloadToPresent();
      });
    },

    // A reload, and whether the list it left reaches the present: one
    // keeping a reader's rows above can stop short of it. Its rows are the
    // latest ones once a send asked for them, even one that joined the run
    // after this pass began.
    async _reloadToPresent() {
      const latest = this._latestToEnd;
      return (await this._refreshCurrentMessages({ latest })) && !this.hasNewerMessages;
    },

    // A message this page sent, shown in place of its pending bubble. Sent
    // from a stretch of the past, or past what the update in place can
    // reach, it takes the list to its latest rows, which replace the bubble
    // with the rest. The bubble stays when the message could not be drawn
    // (it was saved): no reload replaces the list before one that shows it.
    async _showSent(tempId) {
      if (!this.hasNewerMessages && this._rendersInPlace()) {
        if (await this._showLatestMessages({ latest: true })) this._removeOptimisticMessage(tempId);
        return;
      }
      // Cleared here, right before the reload, and not when the send began:
      // a newer page landing meanwhile sets it again, and a failed send
      // keeps the past on screen as it was.
      this.hasNewerMessages = false;
      await this._refreshCurrentMessages({ latest: true });
    },

    // ── Replying ───────────────────────────────────────────
    startReply(uuid, author, body) {
      this.editingMessageUuid = null;
      this.replyingTo = { uuid, author, body };
      this.$nextTick(() => this.getMessageInput()?.focus());
    },

    cancelReply() {
      this.replyingTo = null;
    },

    // ── Editing ────────────────────────────────────────────
    startEdit(msgUuid) {
      const el = this._messageEls(msgUuid)[0];
      if (!el) return;
      this.editingMessageUuid = msgUuid;
      this.messageBody = el.dataset.body || '';
      this.$nextTick(() => {
        const ta = this.getMessageInput();
        if (!ta) return;
        ta.focus();
        // The formatted editor already puts the caret at the end when it
        // loads the message.
        if (!ta.setSelectionRange) return;
        // Where the caret lands after a programmatic value change is browser
        // dependent, and ArrowUp's own default action pulls it to the start.
        const end = ta.value.length;
        ta.setSelectionRange(end, end);
      });
    },

    cancelEdit() {
      this.editingMessageUuid = null;
      this.messageBody = '';
    },

    // Paint what an edited message says now on every copy of it: the main
    // flow and the thread panel can both show it. A copy that shows a later
    // edit keeps it. The answers to two reads can come back out of order,
    // and a conversation opened again was rendered after the read that is
    // only now answered.
    _showEdit(message) {
      const editedAt = chatEditedMicros(message.edited_at);
      this._messageEls(message.uuid).forEach((el) => {
        if (chatEditedMicros(el.dataset.editedAt) > editedAt) return;
        const bodyEl = el.querySelector('.msg-body');
        if (bodyEl) bodyEl.innerHTML = message.body_html;
        // data-body too, not just the rendered HTML: startEdit reads it
        // back to prefill the composer, so leaving it stale makes the next
        // edit start from the pre-edit text.
        el.dataset.body = message.body;
        if (message.edited_at) el.dataset.editedAt = message.edited_at;
        if (!el.querySelector('.edited-indicator')) {
          const indicator = document.createElement('span');
          indicator.className = 'text-[0.65rem] opacity-50 italic ml-1 edited-indicator';
          indicator.textContent = gettext('(edited)');
          el.appendChild(indicator);
        }
      });
    },

    async saveEdit() {
      const body = this.messageBody.trim();
      if (!body || !this.editingMessageUuid) return;

      let resp = null;
      try {
        resp = await fetch(
          `/api/v1/chat/messages/${this.editingMessageUuid}`,
          {
            method: 'PATCH',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': getCSRFToken(),
            },
            credentials: 'same-origin',
            body: JSON.stringify({ body }),
          }
        );
      } catch (e) {
        console.error('Failed to edit message', e);
      }

      if (resp && resp.ok) {
        this._showEdit(await resp.json());
        this.editingMessageUuid = null;
        this.messageBody = '';
        return;
      }
      // A refused edit stays open, so its text can be fixed and saved again.
      window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not edit the message.')));
    },

    // ── Deleting ───────────────────────────────────────────
    // Someone else's message (a group admin moderating, an assistant's
    // reply) is named by its author, so nobody removes the wrong one.
    _deleteConfirmation(msgUuid) {
      const bubble = this._messageEls(msgUuid)[0];
      const data = bubble ? bubble.dataset : {};
      if ('own' in data || !data.authorName) {
        return gettext('Are you sure you want to delete this message?');
      }
      return interpolate(
        gettext('Delete this message from %(name)s? It will be removed for everyone in the conversation.'),
        { name: data.authorName },
        true,
      );
    },

    async deleteMessage(msgUuid) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete message'),
        message: this._deleteConfirmation(msgUuid),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      try {
        const resp = await fetch(
          `/api/v1/chat/messages/${msgUuid}`,
          {
            method: 'DELETE',
            headers: { 'X-CSRFToken': getCSRFToken() },
            credentials: 'same-origin',
          }
        );

        if (resp.ok) {
          // Replace every rendered copy with a "deleted" placeholder, keeping
          // each one's own id so its surface's scroll anchors still resolve.
          this._messageEls(msgUuid).forEach((el) => {
            // Replace the entire row (parent .group/msg div) with a simple deleted indicator
            const row = el.closest('.group\\/msg') || el.parentElement;
            const placeholder = document.createElement('div');
            placeholder.className = 'msg-bubble rounded-2xl px-3 py-1.5 text-sm italic bg-base-200 text-base-content/40';
            placeholder.id = el.id;
            placeholder.dataset.messageUuid = msgUuid;
            placeholder.textContent = gettext('Message deleted');
            row.replaceWith(placeholder);
          });
        }
      } catch (e) {
        console.error('Failed to delete message', e);
      }
    },

    // ── Reactions ──────────────────────────────────────────
    // Whether the reader already put *emoji* on the message: its chip says so.
    _hasOwnReaction(messageId, emoji) {
      return Array.from(document.querySelectorAll('[data-reaction-of]')).some(
        chip => chip.dataset.reactionOf === messageId
          && chip.dataset.emoji === emoji && chip.dataset.mine === 'true',
      );
    },

    // Puts the reaction, or takes it off when the reader already had it.
    async toggleReaction(messageId, emoji) {
      try {
        const resp = await fetch(
          `/api/v1/chat/messages/${messageId}/reactions/${encodeURIComponent(emoji)}`,
          {
            method: this._hasOwnReaction(messageId, emoji) ? 'DELETE' : 'PUT',
            headers: { 'X-CSRFToken': getCSRFToken() },
            credentials: 'same-origin',
          }
        );

        if (resp.ok) {
          await this._rerenderPreservingScroll([messageId]);
          // Then whatever other surface shows a copy of this message: the
          // render above only repaints the surface the click landed on.
          this._notifyPeerSurface();
        }
      } catch (e) {
        console.error('Failed to toggle reaction', e);
      }
    },

    // Fan-out of a reaction or pin change to the other surface. The main flow
    // tells the thread panel; the panel overrides this to a no-op because its
    // own _refreshCurrentMessages already asks the main flow to repaint.
    _notifyPeerSurface() {
      window.dispatchEvent(new CustomEvent('chat:refresh-thread'));
    },

    // ── Read status ────────────────────────────────────────
    // Resolves to whether the server recorded the read.
    async markAsRead(conversationId) {
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${conversationId}/read`, {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        return resp.ok;
      } catch (e) {
        console.error('Failed to mark as read', e);
        return false;
      }
    },

    // ── Message pinning ──────────────────────────────────────
    async loadPinnedMessages(conversationId) {
      try {
        const resp = await fetch(
          // The last one pinned first, whatever the age of the messages.
          `/api/v1/chat/conversations/${conversationId}/messages?pinned=true&ordering=-pinned_at&limit=1000`,
          { credentials: 'same-origin' },
        );
        if (resp.ok) this.pinnedMessages = await resp.json();
      } catch (e) {
        console.error('Failed to load pinned messages', e);
      }
    },

    async pinMessage(messageId) {
      if (!this.activeConversation) return;
      try {
        const resp = await fetch(`/api/v1/chat/messages/${messageId}/pin`, {
          method: 'PUT',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          await this.loadPinnedMessages(this.activeConversation.uuid);
          await this._rerenderPreservingScroll([messageId]);
          this._notifyPeerSurface();
        }
      } catch (e) {
        console.error('Failed to pin message', e);
      }
    },

    async unpinMessage(messageId) {
      if (!this.activeConversation) return;
      try {
        const resp = await fetch(`/api/v1/chat/messages/${messageId}/pin`, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          await this.loadPinnedMessages(this.activeConversation.uuid);
          await this._rerenderPreservingScroll([messageId]);
          this._notifyPeerSurface();
        }
      } catch (e) {
        console.error('Failed to unpin message', e);
      }
    },

    // ── Message context menu ─────────────────────────────────
    // Bound once on the surface's messages container: bubbles are swapped in
    // by alpine-ajax, so a per-bubble listener would have to be re-bound on
    // every load. The bubble's data-* attributes (message_group.html) carry
    // everything the menu needs.
    openMessageContextMenu(event) {
      const bubble = event.target.closest('[data-message-uuid]');
      if (!bubble || !('authorName' in bubble.dataset)) return;
      // The browser's own menu stays reachable where it does something ours
      // cannot: links, media, a text selection, and Shift+right-click.
      if (event.shiftKey || event.target.closest('a, img, video, audio')) return;
      const selection = window.getSelection();
      // containsNode(_, true), not the anchor: a drag started above the bubble
      // anchors outside it yet still selects its text.
      if (selection && !selection.isCollapsed && selection.containsNode(bubble, true)) return;
      event.preventDefault();

      // The main flow and the thread panel each own a menu; right-click does
      // not trigger the other one's click-outside, so close it by hand.
      const previous = window._chatMessageMenuOwner;
      if (previous && previous !== this) previous.msgMenu.open = false;
      window._chatMessageMenuOwner = this;

      const data = bubble.dataset;
      Object.assign(this.msgMenu, {
        uuid: data.messageUuid,
        authorName: data.authorName,
        body: data.body || '',
        own: 'own' in data,
        deletable: 'deletable' in data,
        pinned: 'pinned' in data,
        regenerable: this.canRegenerate(bubble),
        x: event.clientX,
        y: event.clientY,
        open: true,
      });
    },

    // The address that opens the conversation on this message, for anyone
    // who can read it. A thread reply needs nothing more: the server knows
    // its thread and the page opens it.
    messageLink(uuid) {
      return `${window.location.origin}/chat/${this.activeConversation.uuid}?message=${encodeURIComponent(uuid)}`;
    },

    messageMenuAction(action, event) {
      const { uuid, authorName, body } = this.msgMenu;
      this.msgMenu.open = false;
      switch (action) {
        case 'reply':
          // Same preview the hover toolbar passes (Django's truncatechars:100).
          this.startReply(uuid, authorName, body.length > 100 ? `${body.slice(0, 99)}…` : body);
          break;
        case 'react':
          this.openEmojiPicker('reaction', event, uuid);
          break;
        case 'copy':
          navigator.clipboard.writeText(body)
            .then(() => window.AppAlert?.success(gettext('Message copied'), { duration: 2000 }))
            .catch(() => window.AppAlert?.error(gettext('Failed to copy message')));
          break;
        case 'copy-link':
          navigator.clipboard.writeText(this.messageLink(uuid))
            .then(() => window.AppAlert?.success(gettext('Link copied'), { duration: 2000 }))
            .catch(() => window.AppAlert?.error(gettext('Failed to copy link')));
          break;
        case 'pin':
          this.pinMessage(uuid);
          break;
        case 'unpin':
          this.unpinMessage(uuid);
          break;
        case 'edit':
          this.startEdit(uuid);
          break;
        case 'regenerate':
          this.regenerateReply(uuid);
          break;
        case 'delete':
          this.deleteMessage(uuid);
          break;
      }
    },

    // ── Edit last own message shortcut ───────────────────────
    editLastOwnMessage() {
      // Find the last message bubble authored by the current user
      const container = document.getElementById(this._messagesContainerId());
      if (!container) return;

      const bubbles = container.querySelectorAll('.msg-bubble[data-body]');
      // Walk backwards to find the last one from current user
      for (let i = bubbles.length - 1; i >= 0; i--) {
        const bubble = bubbles[i];
        // msg-group-end marks own messages (chat-end / right-aligned)
        if (bubble.closest('.msg-group-end')) {
          // The surface's own prefix: a hard-coded 'msg-' would mangle the
          // thread panel's tmsg- ids into t<uuid> and the edit would no-op.
          const msgId = bubble.id?.replace(`${this._messageIdPrefix()}-`, '');
          if (msgId) {
            this.startEdit(msgId);
            return;
          }
        }
      }
    },
  };
};

// Alpine component for the AI question buttons rendered by
// chat/ui/partials/_message_interaction.html. The template instantiates this
// via x-data="messageInteraction()". On click: inject an optimistic message
// bubble for the chosen option, POST to the answer endpoint, then dispatch
// chat:refresh-messages so the chatApp reloads the partial in its answered
// state.
window.messageInteraction = function messageInteraction() {
  return {
    loading: false,
    pendingIndex: null,

    async answer(messageUuid, optionIndex, optionLabel) {
      if (this.loading) return;
      this.loading = true;
      this.pendingIndex = optionIndex;

      const tempId = '_optimistic_answer_' + Date.now();
      window.dispatchEvent(new CustomEvent('chat:answer-optimistic', {
        detail: { tempId, body: optionLabel },
      }));

      try {
        const resp = await fetch(`/api/v1/chat/messages/${messageUuid}/answer`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify({ option_index: optionIndex, ...window.chatReasoningFields() }),
        });

        if (resp.status === 409 || resp.ok) {
          window.dispatchEvent(new CustomEvent('chat:refresh-messages', {
            detail: { reason: 'interaction-answered' },
          }));
          return;
        }

        throw new Error(`HTTP ${resp.status}`);
      } catch (e) {
        console.error('Failed to answer question:', e);
        window.dispatchEvent(new CustomEvent('chat:answer-optimistic-rollback', {
          detail: { tempId },
        }));
        this.loading = false;
        this.pendingIndex = null;
      }
    },
  };
};
