// Right-side panels: info panel (stats + shared media) and search panel
// (in-conversation message search with filters and scroll-to-message).
//
// Info, search and the thread panel (chatThreadsMixin) share one column, so at
// most one may be open. Every opener closes the other two; enforcing that in
// only one direction leaves two panels side by side on desktop.
window.chatPanelsMixin = function chatPanelsMixin() {
  return {
    // ── Info panel state ─────────────────────────────────────
    showInfoPanel: false,
    conversationStats: null,
    loadingStats: false,
    conversationMedia: [],
    conversationMediaTotal: 0,
    loadingMedia: false,
    loadingMoreMedia: false,
    mediaFilter: 'images',  // 'images', 'files', 'all'

    // ── Search panel state ───────────────────────────────────
    showSearchPanel: false,
    searchQuery: '',
    searchResults: [],
    searchLoading: false,
    searchHighlight: -1,
    searchFilterAuthor: '',
    searchFilterDateRange: '',
    searchFilterDateFrom: '',
    searchFilterDateTo: '',
    searchFilterHasFiles: false,
    searchFilterHasImages: false,
    searchFiltersExpanded: false,

    // ── Info panel ───────────────────────────────────────────
    // Single entry point for showing the panel: every section it renders is
    // populated here, so a new caller can never open a half-empty panel.
    openInfoPanel({ scrollTo = null } = {}) {
      this.showInfoPanel = true;
      this.closeSearchPanel();
      this.closeThread?.();
      if (this.activeConversation) {
        const conversationId = this.activeConversation.uuid;
        this.loadConversationStats(conversationId);
        this.loadPinnedMessages(conversationId);
        this.loadConversationMedia(conversationId);
        if (this.isBotConversation(this.activeConversation)) {
          this.loadBotMemories();
          this.loadAgentGoals(conversationId);
          this.loadScheduledMessages(conversationId);
        }
      }
      // The panel is rendered twice, docked beside the messages on a wide
      // screen and as an overlay on a narrow one: the section is the copy on
      // screen.
      if (scrollTo) {
        this.$nextTick(() => {
          const sections = document.querySelectorAll(`[data-info-section="${scrollTo}"]`);
          const shown = Array.from(sections).find((el) => el.getClientRects().length > 0);
          shown?.scrollIntoView({ behavior: 'smooth' });
        });
      }
    },

    toggleInfoPanel() {
      if (this.showInfoPanel) {
        this.showInfoPanel = false;
        return;
      }
      this.openInfoPanel();
    },

    async loadConversationStats(conversationId) {
      this.loadingStats = true;
      this.conversationStats = null;
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${conversationId}/stats`, {
          credentials: 'same-origin',
        });
        if (resp.ok) {
          this.conversationStats = await resp.json();
        }
      } catch (e) {
        console.error('Failed to load conversation stats', e);
      }
      this.loadingStats = false;
    },

    async loadConversationMedia(conversationId, append = false) {
      if (append) {
        this.loadingMoreMedia = true;
      } else {
        this.loadingMedia = true;
        this.conversationMedia = [];
        this.conversationMediaTotal = 0;
      }
      const params = new URLSearchParams({
        offset: append ? this.conversationMedia.length : 0,
        limit: 24,
        count: 'true',
      });
      // The panel's "all" is the list unfiltered.
      const type = { images: 'media', files: 'file' }[this.mediaFilter];
      if (type) params.set('type', type);
      try {
        const resp = await fetch(
          `/api/v1/chat/conversations/${conversationId}/attachments?${params}`,
          { credentials: 'same-origin' },
        );
        if (resp.ok) {
          const page = await resp.json();
          if (append) {
            this.conversationMedia.push(...page);
          } else {
            this.conversationMedia = page;
          }
          this.conversationMediaTotal = Number(resp.headers.get('X-Total-Count')) || 0;
        }
      } catch (e) {
        console.error('Failed to load conversation media', e);
      }
      this.loadingMedia = false;
      this.loadingMoreMedia = false;
    },

    loadMoreMedia() {
      if (!this.activeConversation || this.loadingMoreMedia) return;
      this.loadConversationMedia(this.activeConversation.uuid, true);
    },

    goalCheckInsLabel(count) {
      return interpolate(ngettext('%(count)s check-in', '%(count)s check-ins', count), { count }, true);
    },

    changeMediaFilter(filter) {
      this.mediaFilter = filter;
      if (this.activeConversation) {
        this.loadConversationMedia(this.activeConversation.uuid);
      }
    },

    // ── Search panel ─────────────────────────────────────────
    toggleSearchPanel() {
      this.showSearchPanel = !this.showSearchPanel;
      if (this.showSearchPanel) {
        this.showInfoPanel = false;
        this.closeThread?.();
        this.$nextTick(() => {
          this._visibleSearchPanelEl('[data-search-input]')?.focus();
        });
      } else {
        this.closeSearchPanel();
      }
    },

    closeSearchPanel() {
      this.showSearchPanel = false;
      this.searchQuery = '';
      this.searchResults = [];
      this.searchLoading = false;
      this.searchHighlight = -1;
      this.searchFilterAuthor = '';
      this.searchFilterDateRange = '';
      this.searchFilterDateFrom = '';
      this.searchFilterDateTo = '';
      this.searchFilterHasFiles = false;
      this.searchFilterHasImages = false;
      this.searchFiltersExpanded = false;
    },

    hasActiveSearchFilters() {
      return !!(this.searchFilterAuthor || this.searchFilterDateRange ||
        this.searchFilterDateFrom || this.searchFilterDateTo ||
        this.searchFilterHasFiles || this.searchFilterHasImages);
    },

    clearSearchFilters() {
      this.searchFilterAuthor = '';
      this.searchFilterDateRange = '';
      this.searchFilterDateFrom = '';
      this.searchFilterDateTo = '';
      this.searchFilterHasFiles = false;
      this.searchFilterHasImages = false;
      this.searchMessages();
    },

    // The first and last day the date filter asks for, in the reader's
    // timezone; either may be empty.
    _searchDays() {
      const range = this.searchFilterDateRange;
      if (range === 'custom') return [this.searchFilterDateFrom, this.searchFilterDateTo];
      const daysBack = { today: 0, '7d': 7, '30d': 30 }[range];
      if (daysBack === undefined) return ['', ''];
      return [window.userTzDayKey(new Date(Date.now() - daysBack * 86400000)), ''];
    },

    async searchMessages() {
      const q = (this.searchQuery || '').trim();
      const filtersActive = this.hasActiveSearchFilters();
      if (q.length < 2 && !filtersActive) {
        this.searchResults = [];
        return;
      }
      if (!this.activeConversation) return;

      this.searchLoading = true;
      try {
        // The search is the message list, filtered: what was deleted is left out.
        const params = new URLSearchParams({ deleted: 'false', limit: 50 });
        if (q.length >= 2) params.set('q', q);
        if (this.searchFilterAuthor) params.set('author', this.searchFilterAuthor);
        const [after, before] = this._searchDays();
        if (after) params.set('created_after', after);
        if (before) params.set('created_before', before);
        if (this.searchFilterHasFiles) params.set('has_attachments', 'true');
        if (this.searchFilterHasImages) params.set('attachment_type', 'media');

        const resp = await fetch(
          `/api/v1/chat/conversations/${this.activeConversation.uuid}/messages?${params}`,
          { credentials: 'same-origin' }
        );
        if (resp.ok) {
          this.searchResults = await resp.json();
          this.searchHighlight = -1;
        }
      } catch (e) {
        console.error('Failed to search messages', e);
      }
      this.searchLoading = false;
    },

    handleSearchKeydown(e) {
      if (!this.searchResults.length) return;

      if (e.key === 'ArrowDown') {
        e.preventDefault();
        this.searchHighlight = (this.searchHighlight + 1) % this.searchResults.length;
        this._scrollSearchResultIntoView();
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        this.searchHighlight = this.searchHighlight <= 0
          ? this.searchResults.length - 1
          : this.searchHighlight - 1;
        this._scrollSearchResultIntoView();
      } else if (e.key === 'Enter' && this.searchHighlight >= 0) {
        e.preventDefault();
        const hit = this.searchResults[this.searchHighlight];
        this.scrollToMessage(hit.uuid, hit.thread_root);
      }
    },

    _scrollSearchResultIntoView() {
      this.$nextTick(() => {
        this._visibleSearchPanelEl('[data-search-result-active="true"]')
          ?.scrollIntoView({ block: 'nearest' });
      });
    },

    // search_panel.html is rendered twice (side panel and mobile overlay) and
    // CSS shows one copy: an x-ref in it would name the hidden copy at one of
    // the two breakpoints.
    _visibleSearchPanelEl(selector) {
      return Array.from(this.$root.querySelectorAll(selector))
        .find((el) => el.offsetParent !== null) || null;
    },

    /**
     * @param {string} uuid
     * @param {string|null} threadRoot - set for a search hit that lives in a
     *   thread. Without it a threaded reply is unreachable: it is not in the
     *   main flow, so paging further back never finds it.
     */
    async scrollToMessage(uuid, threadRoot = null) {
      // A reply is shown in its thread, even when the inline preference puts
      // a copy of it in the flow. A thread already open on it is not rebuilt.
      if (threadRoot && typeof this.openThread === 'function') {
        if (this.openThreadRoot !== threadRoot || !this._highlightMessage(uuid, 'tmsg')) {
          this.openThread(threadRoot, { focus: uuid });
        }
        return;
      }

      if (this._highlightMessage(uuid)) return;

      // Not on screen: open the list on it, however far back it is.
      await this.showMessage(uuid);
    },
  };
};
