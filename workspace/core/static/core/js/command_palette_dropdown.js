// Shared by every palette of the page: scope writes are chained so rapid
// toggles reach the server in click order and the last one is what stays saved.
let searchScopeWrite = Promise.resolve();

// The element of an answer of the exchange, by the id of its message.
const PALETTE_ANSWER_ID_PREFIX = 'answer-';

// alpine-ajax would remove the answer on screen when the server no longer has
// it: what is drawn stays.
document.addEventListener('ajax:missing', (event) => {
  if (event.detail?.target?.id?.startsWith(PALETTE_ANSWER_ID_PREFIX)) event.preventDefault();
});

window.commandPaletteDropdown = function () {
  const STORAGE_KEY = 'workspace:recentCommands';
  const MAX_QUICK_ACTIONS = 5;
  // VS Code's idiom: a leading `>` narrows the palette to actions and apps,
  // whatever comes after it is matched against the command list alone.
  const COMMAND_PREFIX = '>';
  // A leading `?` leaves the search out: what follows is for an assistant.
  const ASK_PREFIX = '?';
  const MIN_SEARCH_LENGTH = 2;
  const SCOPE_MINE = 'mine';
  const SCOPE_ALL = 'all';
  // The desktop, mobile and dashboard palettes each hold their own copy of the
  // scope; this event keeps them in step when one of them flips it.
  const SCOPE_EVENT = 'search-scope-changed';
  const allCommands = JSON.parse(
    document.getElementById('workspace-commands')?.textContent || '[]'
  );

  function initialScope() {
    try {
      const value = JSON.parse(document.getElementById('search-scope-data')?.textContent || 'null');
      return value === SCOPE_MINE ? SCOPE_MINE : SCOPE_ALL;
    } catch {
      return SCOPE_ALL;
    }
  }

  function getRecentCommands() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]')
        .sort((a, b) => b.ts - a.ts);
    } catch {
      return [];
    }
  }

  function computeQuickActions() {
    const recent = getRecentCommands();
    const seen = new Set();
    const result = [];

    for (const entry of recent) {
      const cmd = allCommands.find(c => c.url === entry.url);
      if (cmd && !seen.has(cmd.url)) {
        result.push(cmd);
        seen.add(cmd.url);
      }
      if (result.length >= MAX_QUICK_ACTIONS) break;
    }

    for (const cmd of allCommands) {
      if (result.length >= MAX_QUICK_ACTIONS) break;
      if (!seen.has(cmd.url)) {
        result.push(cmd);
        seen.add(cmd.url);
      }
    }

    return result;
  }

  // Same ranking as ModuleRegistry.search_commands: name hits first, keyword
  // hits after, each group in registration order (allCommands is pre-sorted).
  function filterCommands(term) {
    const q = foldText(term);
    if (!q) return allCommands.slice();
    const nameMatches = [];
    const keywordMatches = [];
    for (const cmd of allCommands) {
      if (foldText(cmd.name).includes(q)) {
        nameMatches.push(cmd);
      } else if ((cmd.keywords || []).some(kw => foldText(kw).includes(q))) {
        keywordMatches.push(cmd);
      }
    }
    return nameMatches.concat(keywordMatches);
  }

  return {
    open: false,
    query: '',
    commands: [],
    results: [],
    loading: false,
    error: false,
    searchQuery: '',
    scope: initialScope(),
    // Bumped per search(); a response whose id no longer matches is stale.
    _searchRequestId: 0,
    activeIndex: -1,
    quickActions: [],
    // The assistants that can be asked, the last used first; null until known.
    assistants: window.chatAssistants ? null : [],
    asking: false,
    askError: '',
    // The questions asked from here and their answers: { assistant,
    // conversation, isUnread, turns }. Kept once left, to come back to.
    exchange: null,
    // Whether it takes the place of the search.
    inExchange: false,
    _stopFollowing: null,
    _root: null,
    // The work on the last question, in ui/partials/ai_work_bubble.html.
    ...window.aiWorkMixin?.(),
    _cachedItems: null,
    _cacheKey: '',

    init() {
      // Held from here: a method a click calls gets $root and $refs from the
      // element clicked, and they find nothing once that row has left the page.
      this._root = this.$root;
      this.quickActions = computeQuickActions();

      this._onScopeChanged = (e) => {
        if (e.detail?.scope === this.scope) return;
        this.scope = e.detail.scope;
        if (this.open) this.search();
      };
      window.addEventListener(SCOPE_EVENT, this._onScopeChanged);
      this._onAttended = () => this._noteAnswerRead();
      window.addEventListener('page:attended', this._onAttended);
      // Each width has its own palette: one comes back on screen with it.
      window.addEventListener('resize', this._onAttended);
      // On the palette and not on its exchange, which may be left for the
      // search while an option is on its way.
      this._interactionListeners = Object.entries({
        'chat:interaction-answering': (e) => this.onInteractionAnswering(e.detail, true),
        'chat:interaction-failed': (e) => this.onInteractionAnswering(e.detail, false),
        'chat:interaction-answered': (e) => this.onInteractionAnswered(e.detail),
      });
      for (const [type, listener] of this._interactionListeners) window.addEventListener(type, listener);

      if (!window.__commandPaletteShortcutBound) {
        document.addEventListener('keydown', (e) => {
          // Shift makes the browser report 'K', hence the case fold.
          if (!(e.metaKey || e.ctrlKey) || (e.key || '').toLowerCase() !== 'k') return;
          e.preventDefault();
          const input = document.getElementById('dashboard-search')?.querySelector('input')
            || document.querySelector('[x-data*="commandPaletteDropdown"]')?.querySelector('input');
          if (!input) return;
          if (e.shiftKey) {
            // The listener is bound once for the page, so it cannot reach the
            // component's state directly; the input's own palette picks the
            // event up through @palette:commands.
            input.dispatchEvent(new CustomEvent('palette:commands'));
            return;
          }
          input.focus();
          input.select?.();
        });
        window.__commandPaletteShortcutBound = true;
      }

      this.$watch('open', (value) => {
        this._cachedItems = null;
        this._cacheKey = '';
        if (value) {
          this.activeIndex = -1;
          this.quickActions = computeQuickActions();
          this.loadAssistants();
          this._noteAnswerRead();
        }
      });

      this.$watch('query', () => {
        this._cachedItems = null;
        this._cacheKey = '';
        this.activeIndex = -1;
        this.askError = '';
      });

      this.$watch('commands', () => {
        this._cachedItems = null;
        this._cacheKey = '';
      });

      this.$watch('results', () => {
        this._cachedItems = null;
        this._cacheKey = '';
        this.activeIndex = -1;
      });
    },

    destroy() {
      window.removeEventListener(SCOPE_EVENT, this._onScopeChanged);
      window.removeEventListener('page:attended', this._onAttended);
      window.removeEventListener('resize', this._onAttended);
      for (const [type, listener] of this._interactionListeners) window.removeEventListener(type, listener);
      this._stopFollowing?.();
      this.clearBotWork?.();
    },

    _input() {
      return this._root.querySelector('input');
    },

    isMineOnly() {
      return this.scope === SCOPE_MINE;
    },

    // Saved through the settings API and never awaited: the results already
    // follow the new scope, a refused write only costs it on the next load.
    setMineOnly(mineOnly) {
      const scope = mineOnly ? SCOPE_MINE : SCOPE_ALL;
      if (scope === this.scope) return;
      this.scope = scope;
      searchScopeWrite = searchScopeWrite.then(() => window.saveUserSetting('core', 'search_scope', scope).catch(() => {}));
      window.dispatchEvent(new CustomEvent(SCOPE_EVENT, { detail: { scope } }));
      this.search();
      this.$nextTick(() => this._input()?.focus());
    },

    trackCommand(url) {
      try {
        let recent = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
        recent = recent.filter(e => e.url !== url);
        recent.unshift({ url, ts: Date.now() });
        recent = recent.slice(0, 20);
        localStorage.setItem(STORAGE_KEY, JSON.stringify(recent));
      } catch {}
    },

    isCommandMode() {
      return !this.inExchange && this.query.startsWith(COMMAND_PREFIX);
    },

    commandTerm() {
      return this.query.slice(COMMAND_PREFIX.length).trim();
    },

    async loadAssistants() {
      if (!window.chatAssistants) return;
      try {
        this.assistants = await window.chatAssistants.list();
      } catch {
        this.assistants = [];
      }
      // A `?` typed meanwhile is plain text when there is nobody to ask.
      if (this.assistants.length === 0 && this.query.startsWith(ASK_PREFIX)) this.search();
    },

    canAsk() {
      return this.assistants === null || this.assistants.length > 0;
    },

    isAskMode() {
      return !this.inExchange && this.query.startsWith(ASK_PREFIX) && this.canAsk();
    },

    // What an assistant would be asked for what is typed.
    question() {
      if (this.isCommandMode()) return '';
      return this.isAskMode() ? this.query.slice(ASK_PREFIX.length).trim() : this.searchTerm();
    },

    // The assistants on offer: all of them in ask mode, the last used one
    // next to the results of a search.
    shownAssistants() {
      const assistants = this.assistants || [];
      if (this.isAskMode()) return assistants;
      return this.showResults() && !this.isCommandMode() ? assistants.slice(0, 1) : [];
    },

    askLabel(assistant) {
      return interpolate(gettext('Ask %(name)s'), { name: window.userDisplayName(assistant) }, true);
    },

    // Shows the answer in place of the search. An assistant picked before
    // anything is typed opens in Chat, on an empty conversation.
    async askAssistant(assistant = null) {
      const question = this.question();
      if (this.asking || this.isAnswering() || (!question && !assistant)) return;
      const ongoing = this.inExchange ? this.exchange : null;
      const typed = this.query;
      this.asking = true;
      this.askError = '';
      try {
        if (this.assistants === null) await this.loadAssistants();
        const asked = ongoing?.assistant || assistant || this.assistants[0];
        if (!asked) return;
        if (!question) {
          const conversation = await window.chatAssistants.start(asked);
          this.close();
          window.location.assign(`/chat/${conversation.uuid}`);
          return;
        }
        const { conversation, message } = await window.chatAssistants.ask(asked, question, ongoing?.conversation);
        this._showTurn(ongoing || { assistant: asked, conversation, isUnread: false, turns: [] }, question, message);
      } catch (error) {
        const reason = await window.apiErrorFrom(
          error.response,
          gettext('The assistant could not be reached. Try again.'),
        );
        // A click outside may have closed the palette meanwhile.
        if (this.query !== typed) {
          this.query = typed;
          this.search();
        }
        this.open = true;
        // The mobile palette sits in an overlay that has a state of its own.
        this._root.dispatchEvent(new CustomEvent('palette:reopen'));
        // After the query's watcher, which clears it.
        this.$nextTick(() => { this.askError = reason; });
      } finally {
        this.asking = false;
      }
    },

    _showTurn(exchange, question, message) {
      this._addTurn(exchange, question, message);
      this.inExchange = true;
      this.query = '';
      this.search();
      this._scrollToLastTurn();
      this.$nextTick(() => { if (this.open) this._input()?.focus(); });
    },

    _addTurn(exchange, question, message) {
      this._stopFollowing?.();
      this.clearBotWork();
      exchange.turns.push({
        uuid: message.uuid,
        question,
        isPending: true,
        isCancelled: false,
        answer: null,
      });
      this.exchange = exchange;
      const { assistant, conversation } = exchange;
      const settle = (answer) => {
        const turn = this._lastTurn();
        this.clearBotWork();
        turn.isPending = false;
        turn.answer = answer;
        this.exchange.isUnread = Boolean(answer);
        this._noteAnswerRead();
        this._scrollToLastTurn();
      };
      this._stopFollowing = window.chatAssistants.follow({ conversation, assistant, message }, {
        onRound: (round) => this._followWork(() => this.showBotRound(round)),
        onToolStarted: (call) => this._followWork(() => this.startBotStep(call)),
        onToolFinished: (call) => this.finishBotStep(call),
        onAnswer: settle,
        onEnd: () => settle(null),
      });
    },

    // The bubble of a reply under way grows at the end of the exchange.
    _followWork(change) {
      change();
      this._scrollToLastTurn();
    },

    // The server stops every reply under way in the conversation, so the next
    // question waits for it, even past the end of this one: sent before, its
    // reply could be stopped too.
    async cancelBotResponse() {
      const turn = this._lastTurn();
      if (!turn?.isPending || turn.isCancelled) return;
      turn.isCancelled = true;
      this.asking = true;
      try {
        await window.chatAssistants.cancel(this.exchange.conversation);
      } catch (error) {
        // Still followed: it goes on, or has just ended.
        turn.isCancelled = false;
        if (error.response?.status === 409) return;
        this.askError = await window.apiErrorFrom(error.response, gettext('The reply could not be stopped. Try again.'));
        return;
      } finally {
        this.asking = false;
      }
      if (!turn.isPending || turn !== this._lastTurn()) return;
      this._stopFollowing?.();
      this.clearBotWork();
      turn.isPending = false;
    },

    _turnThatAsked(question) {
      return this.exchange?.turns.find((turn) => turn.answer?.uuid === question);
    },

    // An option picked in an answer that asked something is a question on its
    // way like any other: nothing else is asked meanwhile.
    onInteractionAnswering({ question }, isUnderWay) {
      if (this._turnThatAsked(question)) this.asking = isUnderWay;
    },

    // The question is drawn again with the option picked, and the reply to it
    // is followed like any other.
    onInteractionAnswered({ question, answer }) {
      const asked = this._turnThatAsked(question);
      if (!asked) return;
      this.asking = false;
      if (this.inExchange) this.drawAnswer(asked.answer, { scroll: false });
      if (!answer) return;
      if (this.inExchange) this._showTurn(this.exchange, answer.body, answer);
      else this._addTurn(this.exchange, answer.body, answer);
    },

    _lastTurn() {
      return this.exchange?.turns.at(-1);
    },

    isAnswering() {
      return this.inExchange && Boolean(this._lastTurn()?.isPending);
    },

    // An answer on screen is read, and rings nowhere else. One that came with
    // nobody looking stays unread until someone does.
    async _noteAnswerRead() {
      const exchange = this.exchange;
      if (!exchange?.isUnread || !this.open || !this.inExchange) return;
      if (!window.pageAttention.isAttended() || !this._root.checkVisibility()) return;
      exchange.isUnread = false;
      try {
        await window.chatAssistants.markRead(exchange.conversation);
      } catch {
        // Said again the next time it is looked at.
        exchange.isUnread = true;
      }
    },

    // From its question, for an answer taller than the palette.
    _scrollToLastTurn() {
      this.$nextTick(() => {
        const turns = this._root.querySelectorAll('[data-palette-turn]');
        turns[turns.length - 1]?.scrollIntoView({ block: 'nearest' });
      });
    },

    // Puts the answer as Chat shows it (its steps, files, links and options)
    // in place of its text alone, which stays when this fails.
    async drawAnswer(answer, { scroll = true } = {}) {
      const url = `/chat/${this.exchange.conversation.uuid}/messages/${answer.uuid}`;
      try {
        await this.$ajax(url, { target: `${PALETTE_ANSWER_ID_PREFIX}${answer.uuid}`, focus: false });
      } catch {
        return;
      }
      if (scroll) this._scrollToLastTurn();
    },

    // The attachment of an answer opens in Chat, which has the viewer for it.
    // Every exchange on the page hears of the click: only the one showing the
    // file follows it.
    openAttachment(uuid) {
      const previews = Array.from(this._root.querySelectorAll('[data-palette-turn] file-preview'));
      if (!previews.some((preview) => preview.getAttribute('uuid') === uuid)) return;
      window.location.assign(`/chat/${this.exchange.conversation.uuid}`);
    },

    lastQuestion() {
      return this._lastTurn()?.question || '';
    },

    resumeExchange() {
      this.inExchange = true;
      this.query = '';
      this._noteAnswerRead();
      this._scrollToLastTurn();
      this.$nextTick(() => this._input()?.focus());
    },

    leaveExchange() {
      this.inExchange = false;
      this.query = '';
      this.search();
      this.$nextTick(() => this._input()?.focus());
    },

    enterAskMode() {
      const question = this.question();
      this.inExchange = false;
      this.query = `${ASK_PREFIX} ${question}`;
      this.open = true;
      this.search();
      this.$nextTick(() => {
        const input = this._input();
        if (!input) return;
        input.focus();
        input.setSelectionRange?.(this.query.length, this.query.length);
      });
    },

    showQuickActions() {
      return !this.inExchange && this.query.length === 0;
    },

    // What is searched for: the query without the spaces around it.
    searchTerm() {
      return this.query.trim();
    },

    showResults() {
      if (this.inExchange || this.isAskMode()) return false;
      return this.isCommandMode() || this.searchTerm().length >= MIN_SEARCH_LENGTH;
    },

    // Skeletons stand in for a panel that would otherwise collapse to nothing.
    // Refining a query keeps the previous hits on screen - the progress bar
    // carries the signal there, so the list never flickers between keystrokes.
    showSkeleton() {
      return this.loading && this.commands.length === 0 && this.results.length === 0;
    },

    showEmptyState() {
      return !this.loading && !this.error
        && this.commands.length === 0 && this.results.length === 0;
    },

    emptyStateMessage() {
      if (this.isCommandMode()) return gettext('No matching action');
      if (this.isMineOnly()) return gettext('No results in your own items');
      return gettext('No results found');
    },

    resultsHeading() {
      const count = this.results.length;
      return interpolate(ngettext('%(count)s result', '%(count)s results', count), { count }, true);
    },

    // An empty list under "Mine only" offers the way out, so a forgotten
    // switch never reads as a search that lost the user's files.
    showMineOnlyHint() {
      return this.showEmptyState() && !this.isCommandMode() && this.isMineOnly();
    },

    showMinLengthHint() {
      return !this.inExchange && !this.isCommandMode() && !this.isAskMode()
        && this.query.length > 0 && this.searchTerm().length < MIN_SEARCH_LENGTH;
    },

    enterCommandMode() {
      this.inExchange = false;
      this.query = COMMAND_PREFIX;
      this.open = true;
      this.search();
      this.$nextTick(() => {
        const input = this._input();
        if (!input) return;
        input.focus();
        input.setSelectionRange?.(COMMAND_PREFIX.length, COMMAND_PREFIX.length);
      });
    },

    search() {
      const requestId = ++this._searchRequestId;
      this.error = false;
      if (this.isCommandMode()) {
        this.searchQuery = this.commandTerm();
        this.commands = filterCommands(this.searchQuery);
        this.results = [];
        this.activeIndex = -1;
        this.loading = false;
        return;
      }
      this.searchQuery = this.inExchange || this.isAskMode() ? '' : this.searchTerm();
      if (this.searchQuery.length < MIN_SEARCH_LENGTH) {
        this.commands = [];
        this.results = [];
        this.activeIndex = -1;
        this.loading = false;
        return;
      }

      this.loading = true;
      const q = encodeURIComponent(this.searchQuery);
      fetch(`/api/v1/search?q=${q}&scope=${this.scope}`, { credentials: 'same-origin' })
        .then(response => {
          if (requestId !== this._searchRequestId) return null;
          if (!response.ok) throw new Error(`search responded ${response.status}`);
          return response.json();
        })
        .then(results => {
          if (results === null || requestId !== this._searchRequestId) return;
          // The page holds every command the user can run: no second request.
          this.commands = filterCommands(this.searchQuery);
          this.results = results;
          this.loading = false;
        })
        .catch(() => {
          if (requestId !== this._searchRequestId) return;
          this.commands = [];
          this.results = [];
          this.error = true;
          this.loading = false;
        });
    },

    // The next opening starts on a search again, unless an answer is still to
    // come or to be read.
    close() {
      this.open = false;
      if (!this.isAnswering() && !this.exchange?.isUnread) this.inExchange = false;
      this.query = '';
      this.commands = [];
      this.results = [];
      this.error = false;
      this.askError = '';
      this.loading = false;
      this.activeIndex = -1;
      this._cachedItems = null;
      this._cacheKey = '';
    },

    navigate(direction) {
      if (!this.open) return;

      const itemCount = this.getItemCount();
      if (itemCount === 0) return;

      this.activeIndex += direction;
      if (this.activeIndex < 0) {
        this.activeIndex = itemCount - 1;
      } else if (this.activeIndex >= itemCount) {
        this.activeIndex = 0;
      }

      this.$nextTick(() => {
        const allItems = this.getAllItems();
        const activeEl = allItems[this.activeIndex];
        if (activeEl) {
          activeEl.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
      });
    },

    select() {
      if (this.activeIndex < 0) return;
      this.getAllItems()[this.activeIndex]?.click();
    },

    // Enter runs the highlighted row and nothing without one, so that a search
    // never reaches a model by accident; `?` and Ctrl/Cmd+Enter say it is meant.
    onEnter(event) {
      if (event.isComposing) return;
      const picked = this.shownAssistants().find((_, index) => this.isAssistantActive(index));
      if (this.inExchange) this.askAssistant();
      else if (event.ctrlKey || event.metaKey) this.askAssistant(picked);
      else if (this.isAskMode() && !picked) this.askAssistant();
      else this.select();
    },

    getAllItems() {
      if (!this.open) return [];

      const cacheKey = `${this.query.length}-${this.commands.length}-${this.results.length}-${this.shownAssistants().length}-${this.quickActionsOffset()}`;
      if (this._cachedItems && this._cacheKey === cacheKey) {
        return this._cachedItems;
      }

      const root = this._root;
      const allItems = Array.from(root.querySelectorAll('a[href], button[data-palette-item]'));
      const visibleItems = allItems.filter(el => {
        let current = el;
        while (current && current !== root) {
          const style = window.getComputedStyle(current);
          if (style.display === 'none') {
            return false;
          }
          current = current.parentElement;
        }
        return true;
      });

      this._cachedItems = visibleItems;
      this._cacheKey = cacheKey;
      return visibleItems;
    },

    getItemCount() {
      if (this.showResults()) {
        return this.commands.length + this.results.length + this.shownAssistants().length;
      }
      if (this.isAskMode()) {
        return this.shownAssistants().length;
      }
      if (this.showQuickActions()) {
        return this.quickActionsOffset() + this.quickActions.length;
      }
      return 0;
    },

    // The way back to an exchange comes before the quick actions.
    quickActionsOffset() {
      return this.exchange ? 1 : 0;
    },

    isResumeActive() {
      return this.open && this.showQuickActions() && Boolean(this.exchange) && this.activeIndex === 0;
    },

    isCommandActive(index) {
      if (!this.open) return false;
      if (this.activeIndex < 0) return false;
      return this.showResults() && this.activeIndex === index;
    },

    isResultActive(index) {
      if (!this.open) return false;
      if (this.activeIndex < 0) return false;
      return this.showResults() && this.activeIndex === this.commands.length + index;
    },

    // Where the first assistant stands among the rows, after every result.
    assistantsOffset() {
      return this.isAskMode() ? 0 : this.commands.length + this.results.length;
    },

    isAssistantActive(index) {
      if (!this.open || this.activeIndex < 0) return false;
      return this.activeIndex === this.assistantsOffset() + index;
    },

    isQuickActionActive(index) {
      if (!this.open) return false;
      if (this.activeIndex < 0) return false;
      return this.showQuickActions() && this.activeIndex === this.quickActionsOffset() + index;
    },

    isActive(el) {
      if (!this.open) return false;
      if (this.activeIndex < 0) return false;
      return this.getAllItems().indexOf(el) === this.activeIndex;
    }
  };
};
