// Conversation list + selection + drafts + new-conversation dialog
// (with user search), conversation pin / unpin / drag-drop reorder,
// list-level context menu, conversation display helpers (name, avatar,
// member list).

// ConversationMember.NotificationLevel values with their labels, embedded by
// the conversation pane.
function chatNotificationLevels() {
  const el = document.getElementById('chat-notification-levels-data');
  return el ? JSON.parse(el.textContent) : [];
}

// Human label for a notification level. Unknown and missing values read as
// 'all', matching the model default, so a conversation serialized before the
// field existed does not render a blank menu.
function chatNotificationLevelLabel(level) {
  const levels = chatNotificationLevels();
  const match = levels.find((l) => l.value === level) || levels.find((l) => l.value === 'all');
  return match ? match.label : '';
}
window.chatNotificationLevelLabel = chatNotificationLevelLabel;

// The groups a conversation can follow, each of the user's own carrying the
// hint the group picker shows beside a name.
function markOwnChatGroups(groups) {
  const hint = pgettext('group the user belongs to', 'Member');
  return groups.map(g => (g.mine ? { ...g, hint } : g));
}
window.markOwnChatGroups = markOwnChatGroups;

// The conversation of *order* with unread messages that comes after
// *current* (before it when *step* is -1), round the end of the list. Null
// when no other one has any.
function chatNextUnread(order, isUnread, current, step = 1) {
  const count = order.length;
  const start = order.indexOf(current);
  for (let i = 1; i <= count; i++) {
    // Without a current one, the first step lands on either end of the list.
    const at = start === -1
      ? (step > 0 ? i - 1 : count - i)
      : (((start + step * i) % count) + count) % count;
    const uuid = order[at];
    if (uuid !== current && isUnread(uuid)) return uuid;
  }
  return null;
}
window.chatNextUnread = chatNextUnread;

window.chatConversationsMixin = function chatConversationsMixin() {
  // Read the URL-targeted conversation UUID synchronously from the embedded
  // JSON so the first Alpine binding pass already knows we're going to have
  // an active conversation. Without this, on mobile, `/chat/<uuid>` paints
  // the drawer sidebar visible (because `activeConversation` is still null),
  // then `init()` awaits `selectConversationById`, sets `activeConversation`,
  // and the `:style` binding finally hides the drawer - visible flash. The
  // flag is consumed in init() right after the conversation is loaded.
  let pendingUuid = null;
  try {
    const el = document.getElementById('initial-conversation');
    if (el) pendingUuid = JSON.parse(el.textContent) || null;
  } catch (_) {
    pendingUuid = null;
  }

  return {
    // ── State ────────────────────────────────────────────────
    conversations: [],
    activeConversation: null,
    pendingInitialConvUuid: pendingUuid,

    // New-conversation dialog state
    selectedUsers: [],
    newConvTitle: '',
    creatingConversation: false,
    // Why the server refused it. Shown in the dialog, which stays open over
    // everything else, toasts included.
    newConvError: '',
    // Counts the openings of the dialog: a refusal is about the one it was
    // sent from.
    _newConvOpening: 0,
    userSearchQuery: '',
    userSearchResults: [],
    userSearchLoading: false,
    userSearchShowDropdown: false,
    userSearchHighlight: -1,
    chatGroups: [],
    selectedGroups: [],
    newConvMode: 'people',

    // Pinned drag & drop
    draggingPinned: null,
    dragOverPinned: null,

    // Context menu
    ctxMenu: { open: false, x: 0, y: 0, uuid: null, kind: null, isPinned: false, isBot: false, isAdmin: false, isGroupLinked: false },

    // AI title regeneration in flight (drives the header/sidebar spinners)
    titleRegeneratingUuid: null,
    // The sidebar search field's query.
    conversationSearch: '',
    // The Unread tab of the list: the conversations with unread messages,
    // and the open one, which reading has just cleared.
    unreadOnly: false,
    // The tab's title without its unread count.
    _pageTitle: null,

    // ── List loading ─────────────────────────────────────────
    // The list is paged: every page is read, so the sidebar holds them all.
    async loadConversations() {
      const PAGE = 200;
      try {
        const loaded = [];
        for (;;) {
          const resp = await fetch(
            `/api/v1/chat/conversations?limit=${PAGE}&offset=${loaded.length}`,
            { credentials: 'same-origin' },
          );
          if (!resp.ok) return;
          const page = await resp.json();
          loaded.push(...page);
          if (resp.headers.get('X-Has-More') !== 'true' || page.length === 0) break;
        }
        this.conversations = loaded;
      } catch (e) {
        console.error('Failed to load conversations', e);
      }
    },

    // After a stream gap: the rows are server-rendered, so reloading the
    // data alone leaves them showing the previews and order of before.
    resyncConversations() {
      this.loadConversations();
      this.refreshConversationList();
    },

    refreshConversationList() {
      this.$el.addEventListener('ajax:after', () => {
        const target = document.getElementById('conversation-list');
        if (!target) return;
        // The server-rendered rows know nothing of an upload that happened
        // after the page load, so re-stamp the cache-busting token the
        // element builds its image URL from.
        for (const conv of this.conversations) {
          if (conv._avatar_bust) {
            const avatar = target.querySelector(`conversation-avatar[uuid="${conv.uuid}"]`);
            if (avatar) avatar.setAttribute('bust', conv._avatar_bust);
          }
        }
      }, { once: true });
      // Every refresh keeps the sidebar search: one that dropped it would put
      // the whole list back under a query still showing in the field.
      const query = this.conversationSearch.trim();
      const url = '/chat/conversations' + (query ? '?q=' + encodeURIComponent(query) : '');
      this.$ajax(url, { target: 'conversation-list' });
    },

    // ── Unread ───────────────────────────────────────────────
    _hasUnread(uuid) {
      return this.conversations.find(c => c.uuid === uuid)?.unread_count > 0;
    },

    listsConversation(uuid) {
      return !this.unreadOnly || uuid === this.activeConversation?.uuid || this._hasUnread(uuid);
    },

    // Whether the rows under *el* (a section of the list, or all of it) keep
    // one in view. Read off the rendered rows: a search leaves some of
    // `conversations` out of the list.
    listsAnyRow(el) {
      const rows = el ? el.querySelectorAll('[data-conversation-row]') : [];
      return Array.from(rows).some(row => this.listsConversation(row.dataset.conversationRow));
    },

    hasUnreadConversations() {
      return this.conversations.some(c => c.unread_count > 0);
    },

    // What the tab title counts. A conversation set to notify of nothing
    // keeps its badge and stays out of the count, as it does from the
    // stream's total (get_unread_counts).
    unreadTotal() {
      return this.conversations
        .filter(c => this.notificationLevel(c) !== 'none')
        .reduce((total, c) => total + (c.unread_count || 0), 0);
    },

    showUnreadTotal() {
      this._pageTitle ??= document.title;
      const total = this.unreadTotal();
      document.title = total > 0 ? `(${total}) ${this._pageTitle}` : this._pageTitle;
    },

    // Alt+Shift+Down and Up: the next conversation with unread messages in
    // the order of the sidebar, then those the search leaves out of it.
    async openNextUnread(step = 1) {
      const rows = document.querySelectorAll('#conversation-list [data-conversation-row]');
      const order = [...new Set([
        ...Array.from(rows, row => row.dataset.conversationRow),
        ...this.conversations.map(c => c.uuid),
      ])];
      const next = window.chatNextUnread(
        order, uuid => this._hasUnread(uuid), this.activeConversation?.uuid ?? null, step,
      );
      if (!next) {
        window.AppAlert.info(gettext('No unread conversations'));
        return;
      }
      document.getElementById(`conv-item-${next}`)?.scrollIntoView({ block: 'nearest' });
      await this.selectConversationById(next);
    },

    // A count that moves while the request is out is newer than the read:
    // it is kept, and the server's next recount settles it.
    async markAllConversationsRead() {
      const asked = new Map(this.conversations.map(c => [c.uuid, c.unread_count || 0]));
      const askedThreads = { ...this.threadUnreadCounts };
      let resp = null;
      try {
        resp = await fetch('/api/v1/chat/conversations/mark-all-read', {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
      } catch (e) {
        // Reported below, like a refusal.
      }
      if (!resp?.ok) {
        window.AppAlert.error(
          await window.apiErrorFrom(resp, gettext('Could not mark the conversations as read')),
        );
        return;
      }
      for (const conv of this.conversations) {
        if ((conv.unread_count || 0) === asked.get(conv.uuid)) conv.unread_count = 0;
      }
      if (this.threadUnreadCounts) {
        this.threadUnreadCounts = Object.fromEntries(
          Object.entries(this.threadUnreadCounts)
            .map(([root, count]) => [root, count === askedThreads[root] ? 0 : count]),
        );
      }
      this.unreadWhileAway = null;
    },

    // Targeted refresh of individual sidebar rows after a message lands in a
    // conversation. Swaps only the affected `#conv-item-<uuid>` rows via a
    // dedicated partial endpoint, and falls back to the full-list refresh
    // when a row isn't in the DOM (brand-new conversation, or filtered out
    // by the sidebar search). Pass `bump: false` for updates that don't
    // change the conversation's recency (e.g. a title change).
    async refreshConversationItems(uuids, { bump = true } = {}) {
      const ids = [...new Set(uuids)].filter(Boolean);
      if (ids.length === 0) return;
      if (ids.some(u => !document.getElementById(`conv-item-${u}`))) {
        this.refreshConversationList();
        return;
      }
      try {
        const query = ids.map(u => `uuids=${encodeURIComponent(u)}`).join('&');
        await this.$ajax(`/chat/conversations/items?${query}`, {
          targets: ids.map(u => `conv-item-${u}`),
        });
      } catch (e) {
        // Swap failed (network error, row missing from the response because
        // membership changed mid-flight): recover with a full-list refresh
        // so the sidebar can't go stale.
        this.refreshConversationList();
        return;
      }
      if (bump) {
        for (const u of ids) this._moveConversationItemToTop(u);
      }
    },

    // The full list is server-ordered by -updated_at, but a targeted swap
    // replaces the row in place - reproduce the ordering by moving the
    // refreshed row to the top of its section. Pinned rows (they carry the
    // draggable attribute) keep their manual pin order.
    _moveConversationItemToTop(uuid) {
      const li = document.getElementById(`conv-item-${uuid}`);
      if (!li || li.hasAttribute('draggable')) return;
      const ul = li.parentElement;
      if (ul && ul.tagName === 'UL' && ul.firstElementChild !== li) {
        ul.prepend(li);
      }
    },

    async selectConversationById(uuid, updateUrl = true, options = {}) {
      let conv = this.conversations.find(c => c.uuid === uuid);
      if (!conv) {
        try {
          const resp = await fetch(`/api/v1/chat/conversations/${uuid}`, { credentials: 'same-origin' });
          if (!resp.ok) return;
          conv = await resp.json();
        } catch (e) {
          console.error('Failed to load conversation', e);
          return;
        }
      }
      await this.selectConversation(conv, updateUrl, options);
    },

    // Reload the open conversation on one message and show it. The list is
    // cut around it, so it is reached however old it is.
    async showMessage(uuid) {
      this._revealMessage(await this.loadMessages({ message: uuid }));
    },

    // What loadMessages({ message }) answered. An unknown message and one the
    // reader cannot see answer alike: the latest page, and this notice.
    _revealMessage({ targetUuid, targetThreadRoot }) {
      if (!targetUuid) {
        window.AppAlert?.warning(gettext('This message is not available.'));
        return;
      }
      this.$nextTick(() => {
        if (this._highlightMessage(targetUuid, undefined, 'instant') || !targetThreadRoot) return;
        // A reply outside the flow: the flow shows its root, the panel the
        // reply itself.
        document.getElementById(`${this._messageIdPrefix()}-${targetThreadRoot}`)
          ?.scrollIntoView({ behavior: 'instant', block: 'center' });
      });
      if (targetThreadRoot) this.openThread?.(targetThreadRoot, { focus: targetUuid });
    },

    // Steps back onto the list entry the conversation was opened from, so
    // closing undoes the opening instead of stacking an entry.
    closeConversation() {
      this._hideConversation();
      window.navHistory.returnTo('/chat');
    },

    _hideConversation() {
      this._saveDraft();
      this.activeConversation = null;
    },

    // Back or forward: the open conversation follows the URL. Never writes
    // history. Everything is rendered client-side, so a stale entry is
    // rebuilt in place rather than reloaded.
    onRestore(event) {
      if (event.detail.stale) event.preventDefault();
      return this.restoreConversationFromUrl();
    },

    async restoreConversationFromUrl() {
      const match = window.location.pathname.match(/^\/chat\/([^/]+)\/?$/);
      const uuid = match && window.isValidUuid(match[1]) ? match[1] : null;
      if (!uuid) {
        this._hideConversation();
      } else if (uuid !== this.activeConversation?.uuid) {
        await this.selectConversationById(uuid, false);
      }
    },

    // ── Drafts ───────────────────────────────────────────────
    _saveDraft() {
      if (!this.activeConversation) return;
      this._writeDraft(this.activeConversation.uuid, this.messageBody.trim());
    },

    _writeDraft(id, body) {
      const key = `chat_draft_${id}`;
      if (body) {
        localStorage.setItem(key, body);
      } else {
        localStorage.removeItem(key);
      }
    },

    _restoreDraft(convUuid) {
      const key = `chat_draft_${convUuid}`;
      return localStorage.getItem(key) || '';
    },

    _clearDraft(convUuid) {
      localStorage.removeItem(`chat_draft_${convUuid || this.activeConversation?.uuid}`);
    },

    // Opening from the list adds an entry, so back returns to the list;
    // switching from an open conversation only rewrites it. `message` opens
    // it on that message rather than on the latest one.
    async selectConversation(conv, updateUrl = true, { message = null } = {}) {
      // Save draft of current conversation before switching
      this._saveDraft();

      const focusedBefore = document.activeElement;
      const wasOpen = Boolean(this.activeConversation);
      this.activeConversation = conv;
      this.hasMoreMessages = false;
      this.hasNewerMessages = false;
      this.editingMessageUuid = null;
      this.replyingTo = null;
      this.messageBody = this._restoreDraft(conv.uuid);
      // Attachments belong to the conversation they were added in: left
      // staged, they would go out with the next message, to other people.
      this.clearAttachments();
      // A recording belongs to the conversation it was made in: sendRecording
      // would otherwise post it to the newly selected one, and an in-progress
      // recording would keep the microphone hot across the switch. Optional
      // call: this mixin is also spread into components without the recorder.
      this.cancelRecording?.();
      this.pinnedMessages = [];
      this.botTyping = false;
      this.clearBotStep?.();
      this.showInfoPanel = false;
      // A thread belongs to the conversation it was opened in: left open, the
      // panel would keep showing the previous conversation's thread, and
      // writing in it would post a reply into the wrong conversation.
      this.closeThread?.();
      this.conversationStats = null;
      this.conversationMedia = [];
      this.conversationMediaTotal = 0;
      this.mediaFilter = 'images';
      this.botMemories = [];
      this.memorySearch = '';
      this.agentGoals = [];
      this.scheduledMessages = [];
      this.closeSearchPanel?.();

      if (updateUrl) {
        if (wasOpen) window.navHistory.replace(`/chat/${conv.uuid}`);
        else window.navHistory.push(`/chat/${conv.uuid}`);
      }

      // Another one may be opened during any of the waits below: what is on
      // screen is then that one's.
      const isOpen = () => this.activeConversation?.uuid === conv.uuid;

      // Wait for Alpine to render the x-if="activeConversation" template
      // so that #messages-container exists in the DOM
      await this.$nextTick();

      const shown = isOpen() ? await this.loadMessages({ message }) : null;
      // Kept even when it was left at once: nothing else lists it.
      if (!isOpen()) {
        if (conv.is_temporary) await this._keepConversation(conv);
        return;
      }
      if (message) this._revealMessage(shown);

      // Restore bot typing indicator if there's an active AI task. The
      // server-rendered flag covers a fresh load; the set covers the stream
      // announcing a generation before this conversation was selected.
      const msgList = document.getElementById('message-list');
      if (
        msgList?.dataset.botProcessing === 'true'
        || this.generatingConversations?.has(conv.uuid)
      ) {
        this.botTyping = true;
        this.restoreBotStatus?.(conv.uuid);
      }

      if (conv.is_temporary) await this._keepConversation(conv);
      if (!isOpen()) return;
      await this.markAsRead(conv.uuid);
      conv.unread_count = 0;
      if (!isOpen()) return;
      await this.loadPinnedMessages(conv.uuid);
      if (!isOpen()) return;

      // Double $nextTick: first lets Alpine render, second lets the browser layout
      this.$nextTick(() => {
        this.$nextTick(() => {
          // The requests above took their time: a reader who went up the
          // conversation meanwhile, or loaded an older page, is no longer at
          // its end and must not be taken back there.
          if (!this.hasNewerMessages && this._isNearBottom()) this.scrollToBottom();
          // Nor may the composer take the focus from where they went: a thread
          // they write in, the search, a menu that closes when it loses it.
          const focused = document.activeElement;
          if (!focused || focused === document.body || focused === focusedBefore) {
            this.getMessageInput()?.focus();
          }
        });
      });
    },

    // A question asked in passing, opened here: from now on a conversation
    // like any other. It joins the list on the event that says so.
    async _keepConversation(conv) {
      let resp;
      try {
        resp = await fetch(`/api/v1/chat/conversations/${conv.uuid}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: JSON.stringify({ is_temporary: false }),
        });
      } catch (e) {
        console.error('Failed to keep conversation', e);
      }
      if (resp?.ok) {
        conv.is_temporary = false;
        return;
      }
      window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not keep this conversation. Open it again to retry.')));
    },

    // ── New conversation dialog + user search ────────────────
    showNewConversationDialog() {
      this.selectedUsers = [];
      this.newConvTitle = '';
      this.userSearchQuery = '';
      this.userSearchResults = [];
      this.userSearchShowDropdown = false;
      this.selectedGroups = [];
      this.newConvMode = 'people';
      this.newConvError = '';
      this._newConvOpening += 1;
      this.$refs.newConvDialog.showModal();
      this.$nextTick(() => {
        this.$refs.userSearchInput?.focus();
      });
    },

    async searchUsers() {
      const q = (this.userSearchQuery || '').trim();
      if (q.length < 2) {
        this.userSearchResults = [];
        this.userSearchShowDropdown = false;
        return;
      }
      this.userSearchLoading = true;
      try {
        // One row more than shown: the caller may be one of them.
        const resp = await fetch(`/api/v1/users?q=${encodeURIComponent(q)}&limit=11`, {
          credentials: 'same-origin',
        });
        if (resp.ok) {
          const users = await resp.json();
          const selectedIds = new Set(this.selectedUsers.map(u => u.id));
          this.userSearchResults = (users || [])
            .filter(u => u.id !== this.currentUserId)
            .slice(0, 10)
            .filter(u => !selectedIds.has(u.id));
          this.userSearchHighlight = -1;
          this.userSearchShowDropdown = true;
        }
      } catch (e) {
        console.error('User search failed', e);
      }
      this.userSearchLoading = false;
    },

    selectSearchedUser(user) {
      this.addSelectedUser(user);
      this.userSearchQuery = '';
      this.userSearchResults = [];
      this.userSearchHighlight = -1;
      this.userSearchShowDropdown = false;
    },

    handleUserSearchKeydown(e) {
      const results = this.userSearchResults;
      const dropdownOpen = this.userSearchShowDropdown && results.length > 0;

      if (e.key === 'ArrowDown' && dropdownOpen) {
        e.preventDefault();
        this.userSearchHighlight = (this.userSearchHighlight + 1) % results.length;
        this._scrollSearchHighlightIntoView();
      } else if (e.key === 'ArrowUp' && dropdownOpen) {
        e.preventDefault();
        this.userSearchHighlight = this.userSearchHighlight <= 0
          ? results.length - 1
          : this.userSearchHighlight - 1;
        this._scrollSearchHighlightIntoView();
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (dropdownOpen && this.userSearchHighlight >= 0 && this.userSearchHighlight < results.length) {
          this.selectSearchedUser(results[this.userSearchHighlight]);
          this.$refs.userSearchInput?.focus();
        } else if (this.selectedUsers.length > 0 && !this.userSearchQuery.trim()) {
          this.createConversation();
        }
      }
    },

    _scrollSearchHighlightIntoView() {
      this.$nextTick(() => {
        const el = this.$refs.userSearchList?.querySelector('[data-search-active="true"]');
        if (el) el.scrollIntoView({ block: 'nearest' });
      });
    },

    addSelectedUser(user) {
      if (user.id === this.currentUserId) return;
      if (this.selectedUsers.find(u => u.id === user.id)) return;
      this.selectedUsers.push(user);
    },

    removeSelectedUser(userId) {
      this.selectedUsers = this.selectedUsers.filter(u => u.id !== userId);
    },

    selectableGroups() {
      const selected = new Set(this.selectedGroups.map(g => g.id));
      return this.chatGroups.filter(g => !selected.has(g.id));
    },

    // Members follow the groups, so a conversation linked to none of the
    // creator's would not have its creator in it: the server refuses it.
    hasOwnGroupSelected() {
      return this.selectedGroups.some(g => g.mine);
    },

    addSelectedGroup(group) {
      if (this.selectedGroups.find(g => g.id === group.id)) return;
      this.selectedGroups.push(group);
    },

    removeSelectedGroup(groupId) {
      this.selectedGroups = this.selectedGroups.filter(g => g.id !== groupId);
    },

    async createConversation() {
      const fromGroups = this.newConvMode === 'groups';
      if (fromGroups ? !this.hasOwnGroupSelected() : this.selectedUsers.length === 0) return;
      const opening = this._newConvOpening;
      this.creatingConversation = true;
      this.newConvError = '';

      let payload;
      if (fromGroups) {
        payload = { groups: this.selectedGroups.map(g => g.id) };
        if (this.newConvTitle.trim()) payload.title = this.newConvTitle.trim();
      } else {
        payload = { members: this.selectedUsers.map(u => u.id) };
        if (this.selectedUsers.length >= 2 && this.newConvTitle.trim()) {
          payload.title = this.newConvTitle.trim();
        }
      }

      let resp = null;
      let conv = null;
      try {
        resp = await fetch('/api/v1/chat/conversations', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify(payload),
        });
        if (resp.ok) conv = await resp.json();
      } catch (e) {
        console.error('Failed to create conversation', e);
      }
      this.creatingConversation = false;
      if (!conv) {
        const reason = await window.apiErrorFrom(resp, gettext('Could not start the conversation.'));
        if (opening === this._newConvOpening) this.newConvError = reason;
        return;
      }

      this.$refs.newConvDialog.close();
      // A direct message that already existed comes back as it is.
      if (!this.conversations.find(c => c.uuid === conv.uuid)) {
        this.conversations.unshift(conv);
      }
      this.refreshConversationList();
      await this.selectConversation(conv);
    },

    async _openDmByUserId(userId) {
      try {
        const resp = await fetch('/api/v1/chat/conversations', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify({ members: [userId] }),
        });
        if (resp.ok) {
          const conv = await resp.json();
          if (!this.conversations.find(c => c.uuid === conv.uuid)) {
            this.conversations.unshift(conv);
            this.refreshConversationList();
          }
          window.navHistory.replace(`/chat/${conv.uuid}`);
          await this.selectConversationById(conv.uuid, false);
        }
      } catch (e) {
        console.error('Failed to open DM', e);
      }
    },

    // ── Display helpers ──────────────────────────────────────
    conversationName(conv) {
      if (conv.title) return conv.title;
      if (conv.kind === 'dm') {
        const other = conv.members?.find(m => m.user.id !== this.currentUserId);
        return other ? this.memberDisplayName(other) : gettext('Direct message');
      }
      const names = (conv.members || [])
        .filter(m => m.user.id !== this.currentUserId)
        .map(m => this.memberDisplayName(m))
        .slice(0, 3);
      if (names.length === 0) return gettext('Group');
      return names.join(', ');
    },

    // The other participant of a direct message - who the row's avatar and
    // name stand for. Null for a group, and for a DM nobody else is left in.
    // Read by <conversation-avatar> through _conversation_avatar.html.
    dmPartner(conv) {
      if (!conv || conv.kind !== 'dm') return null;
      return conv.members?.find(m => m.user.id !== this.currentUserId)?.user || null;
    },

    membersList(conv) {
      if (!conv.members) return '';
      if (conv.kind === 'dm') return gettext('Direct message');
      const others = conv.members.filter(m => m.user.id !== this.currentUserId).length;
      return this.memberCountLabel(others + 1);
    },

    memberCountLabel(count) {
      return interpolate(ngettext('%(count)s member', '%(count)s members', count), { count }, true);
    },

    // ── Notification level ───────────────────────────────────
    // The level is the reader's own: it sits on their membership.
    ownMembership(conv) {
      const members = (conv || this.activeConversation)?.members || [];
      return members.find(m => m.user.id === this.currentUserId) || null;
    },

    notificationLevel(conv) {
      return this.ownMembership(conv)?.notification_level || 'all';
    },

    notificationLevelLabel(conv) {
      return window.chatNotificationLevelLabel(this.notificationLevel(conv));
    },

    async setNotificationLevel(level) {
      const conv = this.activeConversation;
      const own = this.ownMembership(conv);
      if (!conv || !own) return;
      const previous = own.notification_level;
      // Optimistic: the dropdown closes on click, so a round trip before the
      // icon updates reads as a dead button.
      own.notification_level = level;
      let refusal = null;
      try {
        const resp = await fetch(
          `/api/v1/chat/conversations/${conv.uuid}/members/${this.currentUserId}`,
          {
            method: 'PATCH',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': getCSRFToken(),
            },
            credentials: 'same-origin',
            body: JSON.stringify({ notification_level: level }),
          },
        );
        if (resp.ok) {
          const listed = this.ownMembership(this.conversations.find(c => c.uuid === conv.uuid));
          if (listed) listed.notification_level = level;
          return;
        }
        refusal = await resp.json().catch(() => null);
      } catch (e) {
        console.error('Failed to set notification level', e);
      }
      own.notification_level = previous;
      window.AppAlert.error(window.apiErrorMessage(refusal, gettext('Could not change the notification level')));
    },

    // ── Conversation pinning ─────────────────────────────────
    async pinConversation(uuid) {
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/pin`, {
          method: 'PUT',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          const conv = this.conversations.find(c => c.uuid === uuid);
          if (conv) conv.is_pinned = true;
          this.refreshConversationList();
        }
      } catch (e) {
        console.error('Failed to pin conversation', e);
      }
    },

    async unpinConversation(uuid) {
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/pin`, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          const conv = this.conversations.find(c => c.uuid === uuid);
          if (conv) conv.is_pinned = false;
          this.refreshConversationList();
        }
      } catch (e) {
        console.error('Failed to unpin conversation', e);
      }
    },

    onPinnedDragStart(event, uuid) {
      this.draggingPinned = uuid;
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', uuid);
      event.target.classList.add('opacity-50');
    },

    onPinnedDragEnd(event) {
      this.draggingPinned = null;
      this.dragOverPinned = null;
      event.target.classList.remove('opacity-50');
    },

    onPinnedDragOver(event, uuid) {
      if (!this.draggingPinned || this.draggingPinned === uuid) return;
      event.dataTransfer.dropEffect = 'move';
      this.dragOverPinned = uuid;
    },

    async onPinnedDrop(event, targetUuid) {
      const srcUuid = this.draggingPinned;
      this.draggingPinned = null;
      this.dragOverPinned = null;

      if (!srcUuid || srcUuid === targetUuid) return;

      const failed = gettext('Could not reorder the pinned conversations');
      try {
        // Every pin, asked from the server: the rows on screen are only some
        // of them while the sidebar search is on, and a new order names all.
        const listed = await fetch(
          '/api/v1/chat/conversations?pinned=true&ordering=pin_position&limit=1000',
          { credentials: 'same-origin' },
        );
        if (!listed.ok) throw new Error(`HTTP ${listed.status}`);
        const order = (await listed.json()).map(c => c.uuid);
        const srcIdx = order.indexOf(srcUuid);
        if (srcIdx === -1 || !order.includes(targetUuid)) return;
        // Move srcUuid before targetUuid.
        order.splice(srcIdx, 1);
        order.splice(order.indexOf(targetUuid), 0, srcUuid);

        const resp = await fetch('/api/v1/chat/conversations/reorder', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify({ uuids: order }),
        });
        if (!resp.ok) window.AppAlert.error(await window.apiErrorFrom(resp, failed));
      } catch (e) {
        console.error('Failed to reorder pinned conversations', e);
        window.AppAlert.error(failed);
      }
      this.refreshConversationList();
    },

    // ── Conversation context menu ─────────────────────────────
    openConvContextMenu(event, uuid, kind, isPinned = false) {
      event.preventDefault();
      // The id sits on a wrapper that stays in the flow (pane width, no
      // height): the fixed panel inside it is the one with the menu's width.
      const menu = document.getElementById('conv-context-menu')?.firstElementChild;
      if (!menu) return;
      // A button opens the menu below itself: a keyboard click carries no
      // pointer position (0, 0). currentTarget is only set during dispatch,
      // so it is read before $nextTick.
      const anchor = event.type === 'click' && event.currentTarget instanceof Element
        ? event.currentTarget.getBoundingClientRect()
        : null;

      this.ctxMenu.uuid = uuid;
      this.ctxMenu.kind = kind;
      const conv = this.conversations.find(c => c.uuid === uuid);
      this.ctxMenu.isPinned = isPinned || conv?.is_pinned || false;
      this.ctxMenu.isBot = conv?.is_bot_conversation || false;
      // `?? null`: undefined would fall back to the open conversation's role.
      this.ctxMenu.isAdmin = this.isGroupAdmin(conv ?? null);
      this.ctxMenu.isGroupLinked = Boolean(conv?.groups?.length);
      this.ctxMenu.open = true;

      // Under a button the menu ends at the button's right edge, which takes
      // its width: measured once it is shown.
      this.$nextTick(() => {
        this.ctxMenu.x = anchor ? anchor.right - menu.getBoundingClientRect().width : event.clientX;
        this.ctxMenu.y = anchor ? anchor.bottom + 4 : event.clientY;
      });
    },

    async ctxMenuAction(action) {
      const uuid = this.ctxMenu.uuid;
      this.ctxMenu.open = false;

      // Ensure the conversation is selected first for actions that need activeConversation
      const needsActive = ['info', 'rename', 'add_members', 'leave'];
      if (needsActive.includes(action)) {
        if (!this.activeConversation || this.activeConversation.uuid !== uuid) {
          await this.selectConversationById(uuid);
          // It could not be opened, or another one was while it loaded: the
          // action was asked for this one only.
          if (this.activeConversation?.uuid !== uuid) return;
        }
      }

      switch (action) {
        case 'info':
          this.openInfoPanel();
          break;
        case 'copy_link':
          this.copyConversationLink(uuid);
          break;
        case 'pin':
          this.pinConversation(uuid);
          break;
        case 'unpin':
          this.unpinConversation(uuid);
          break;
        case 'rename':
          this.renameConversation();
          break;
        case 'regenerate_title':
          this.regenerateConversationTitle(uuid);
          break;
        case 'add_members':
          this.addMembersToConversation();
          break;
        case 'leave':
          this.leaveConversation();
          break;
      }
    },

    // The endpoint only enqueues the generation task (202); the new title
    // arrives through the chat.conversation.updated event, which also clears
    // the spinner. The timeout is a safety net for a task that fails
    // server-side (no SSE event is emitted in that case).
    async regenerateConversationTitle(uuid) {
      this.titleRegeneratingUuid = uuid;
      clearTimeout(this._titleRegenTimer);
      this._titleRegenTimer = setTimeout(() => { this.titleRegeneratingUuid = null; }, 30000);
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/regenerate-title`, {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (!resp.ok) throw new Error(`Regenerate title failed (${resp.status})`);
      } catch (e) {
        console.error('Failed to regenerate conversation title', e);
        clearTimeout(this._titleRegenTimer);
        this.titleRegeneratingUuid = null;
      }
    },
  };
};
