function chatApp(currentUserId) {
  return {
    // ── Identity + persistent UI state ──────────────────────
    currentUserId: currentUserId,
    // The stored desktop preference, the one the server sized the aside
    // with. Below `lg` the sidebar is the full-width conversation list
    // whatever it says: `narrow` tracks the viewport so the bindings that
    // ask sidebarCollapsed() follow a resize across `lg`.
    collapsed: window.sidebarPreference.initial(),
    narrow: window.matchMedia(window.sidebarPreference.narrowQuery).matches,

    // Reactive copy of chat preferences. The global cache is seeded
    // synchronously from the server-embedded json_script, so the first
    // Alpine paint already has the right density flags.
    chatPrefs: { ...window._chatPrefsCache },

    // ── Compose chatApp from domain mixins ──────────────────
    // Each mixin returns an object literal with its own state and
    // methods, and we spread them so they all share `this` at runtime.
    // Order matters when two mixins define the same key - later spreads
    // override earlier ones. Today no mixin intentionally overrides
    // another's keys.
    ...chatUiHelpersMixin(),
    ...chatConversationsMixin(),
    ...chatMessagesMixin(),
    ...chatSseMixin(),
    ...chatMembersMixin(),
    ...chatPanelsMixin(),
    ...chatThreadsMixin(),
    ...chatBotMixin(),
    ...chatInputMixin(),
    ...chatCallMixin(),
    ...chatCallDiagnosticMixin(),
    ...chatRecorderMixin(),

    // ── Init: orchestrates first paint and global listeners ─
    async init() {
      // Probes MediaRecorder support once so the mic button can hide itself
      // on browsers that cannot record.
      this.initRecorder();

      // React to room presence from other tabs of this browser: re-sync the
      // banner so Join/Return reflects reality immediately.
      try {
        this._callChannel = new BroadcastChannel('chat-call');
        this._callChannel.onmessage = (e) => {
          const d = e.data || {};
          if (d.type === 'room-open' || d.type === 'room-closed') {
            if (this.activeConversation && this.activeConversation.uuid === d.conversationId && typeof this._refreshCallState === 'function') {
              this._refreshCallState();
              if (d.type === 'room-closed') {
                // The server-side leave may still be in-flight; re-check after a
                // short delay so the banner clears without waiting on SSE.
                setTimeout(() => { try { this._refreshCallState(); } catch (e) {} }, 1200);
              }
            }
          }
        };
      } catch (e) { /* unsupported: server state still drives the banner */ }

      // Whenever the open conversation changes (initial load, F5, navigation),
      // sync the call banner so an already-ongoing call is joinable - SSE events
      // only fire for calls that start while you are already here.
      this.$watch('activeConversation', () => this._syncCallBanner?.());

      // Clean up an in-progress call when the page goes away (navigating to
      // another module, reload, tab close) so others are not left waiting for
      // the ~1 min stale-call sweep.
      window.addEventListener('pagehide', () => { if (this.inCall) this._leaveBeacon?.(); });

      // Apply the user's call-sound preference to the audio engine.
      this._initCallSounds?.();

      // Keep listening for cross-component updates fired by the
      // preferences popover/dialog.
      window.addEventListener('chat:preferences-changed', (e) => {
        const animationChanged = e.detail.messageAnimation !== this.chatPrefs.messageAnimation;
        this.chatPrefs = { ...e.detail };
        if (animationChanged) this.$nextTick(() => this.replayMessageAnimation());
      });

      // Load conversations from embedded JSON (fast first paint)
      const dataEl = document.getElementById('conversations-data');
      if (dataEl) {
        try {
          this.conversations = JSON.parse(dataEl.textContent);
        } catch (e) {
          console.error('Failed to parse embedded conversations', e);
          await this.loadConversations();
        }
      } else {
        await this.loadConversations();
      }

      const groupsEl = document.getElementById('chat-groups-data');
      this.chatGroups = window.markOwnChatGroups(
        groupsEl ? JSON.parse(groupsEl.textContent) : []
      );

      window.matchMedia(window.sidebarPreference.narrowQuery).addEventListener('change', (e) => {
        this.narrow = e.matches;
        // The new chat sheet is phone-only: hidden but still modal on a wide screen, it would block the page.
        if (!e.matches) document.getElementById('chat-new-sheet')?.close();
      });

      window.addEventListener('nav:restore', (e) => this.onRestore(e));

      // Messages that arrived while nobody was looking stay unread until the
      // user actually comes back to them.
      window.addEventListener('page:attended', () => this.catchUpUnreadOnReturn());

      // Save draft on page unload
      window.addEventListener('beforeunload', () => this._saveDraft());

      window.addEventListener('sse:reconnect', () => this.catchUpAfterReconnect());

      this.listenToConversationPane();

      // ?action=new - open new conversation dialog from command palette
      const params = new URLSearchParams(window.location.search);
      const action = params.get('action');
      if (action === 'new') {
        this.$nextTick(() => this.showNewConversationDialog());
        const url = new URL(window.location);
        url.searchParams.delete('action');
        window.navHistory.replace(url.pathname + url.search + url.hash);
      }

      // Auto-open DM from query param (e.g. /chat?dm=42)
      const dmParam = params.get('dm');
      if (dmParam) {
        await this._openDmByUserId(parseInt(dmParam, 10));
      }

      // Auto-select conversation from URL (e.g. /chat/<uuid>). The UUID was
      // already read synchronously in chatConversationsMixin (and stashed in
      // `pendingInitialConvUuid`) so the first paint can hide the mobile
      // drawer; here we just trigger the actual fetch + selection.
      if (!dmParam && this.pendingInitialConvUuid) {
        const uuid = this.pendingInitialConvUuid;
        window.navHistory.replace(`/chat/${uuid}`);
        // ?message=<uuid> - a link to one message (search result, Copy link).
        // A malformed one is passed on as is, to be answered like an unknown
        // message rather than silently dropped.
        const message = params.get('message');
        await this.selectConversationById(uuid, false, { message: message || null });

        // ?thread=<root> - a thread-reply notification lands here. The reply
        // is not in the main flow (default preference), so without opening the
        // panel the page would show nothing new. `params` was captured before
        // the replace above stripped the query string.
        const threadParam = params.get('thread');
        if (threadParam && this.activeConversation?.uuid === uuid) {
          this.openThread(threadParam);
        }
      }
      this.pendingInitialConvUuid = null;

      this.fetchBots();
    },

    // Events pushed while the stream was down are lost once they expire from
    // the server's queue, so everything they would have changed is asked for
    // again: the list, the open conversation and its call.
    catchUpAfterReconnect() {
      this.dropSilentGenerations();
      this.resyncConversations();
      if (!this.activeConversation) return;
      // An unpin made while the stream was down is not replayed to it.
      this.loadPinnedMessages(this.activeConversation.uuid);
      this._refreshCurrentMessages();
      this._syncCallBanner();
    },

    // ── Sidebar collapse ───────────────────────────────────
    sidebarCollapsed() {
      return !this.narrow && this.collapsed;
    },

    // A conversation takes the whole screen below `lg`, where the list and
    // the open conversation cannot sit side by side.
    conversationShown() {
      return Boolean(this.activeConversation || this.pendingInitialConvUuid);
    },

    toggleCollapse() {
      if (this.narrow) return;
      this.collapsed = !this.collapsed;
      window.sidebarPreference.save('chat', this.collapsed);
    },
  };
}
