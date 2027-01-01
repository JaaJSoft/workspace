/**
 * Mail application - Alpine.js component
 *
 * The main app object is composed from domain mixins (defined in their own
 * files and loaded BEFORE this script in the template). Each mixin returns
 * an object literal which is spread into the root, so all mixins share the
 * same `this`. State stays here; methods live in the mixins.
 */
function _pageData(id, fallback) {
  try {
    const el = document.getElementById(id);
    if (el) return JSON.parse(el.textContent);
  } catch (e) {}
  return fallback;
}

function mailApp() {
  return {
    // State
    accounts: _pageData('accounts-data', []),
    // Server-side definitions (services/rules/choices.py, services/triage.py).
    rulesConditionFields: _pageData('mail-rule-condition-fields-data', []),
    filingRules: _pageData('mail-filing-rules-data', { archive_refused_from: [], spam_refused_from: [] }),
    searchOperators: _pageData('mail-search-operators-data', []),
    folders: {},        // { accountUuid: [folder, ...] }
    messages: [],
    selectedFolder: null,
    selectedMessage: null,
    messageDetail: null,
    imagesShownFor: null,  // uuid of the message whose images the user showed
    selectedMessages: [],
    expandedAccounts: {},

    // UI
    ...window.sidebarPreference.drawerMixin('mail'),
    loadingMessages: false,
    loadingMoreMessages: false,
    loadingDetail: false,
    syncingAccounts: {},  // { accountUuid: true }
    // Message actions (read, star, delete) may overlap: busy until the last ends.
    actionsInFlight: 0,
    batchInProgress: false,
    classifyingFolder: false,
    hasMoreMessages: false,
    currentPage: 1,
    totalMessages: 0,
    _messagesRequestId: 0,

    // Add / Edit account
    newAccount: _defaultNewAccount(),
    accountError: '',
    addingAccount: false,
    autoDiscovering: false,
    oauthProviders: [],
    editAccount: null,
    editAccountError: '',
    savingAccount: false,
    signatureEdit: { uuid: null, email: '', text: '', saving: false },
    signatureEditError: '',

    // Preferences (reactive copy)
    mailPrefs: { ...window._mailPrefsCache },

    // Filters
    filters: {
      search: '',
      unread: false,
      starred: false,
      attachments: false,
      // Every folder of every account rather than the open one.
      everywhere: false,
    },
    // Why the server refused the search, '' when it did not.
    searchError: '',
    _searchTimer: null,

    // Account context menu
    accountCtx: { open: false, x: 0, y: 0, account: null },

    // Folder context menu
    folderCtx: { open: false, x: 0, y: 0, folder: null },

    // Message context menu
    msgCtx: { open: false, x: 0, y: 0, msg: null },

    // Drag & drop
    dragOverFolder: null,
    _draggingMsgIds: null,

    // Folder tree
    expandedFolders: {},

    // Folder icon edit
    folderIconEdit: { uuid: null, name: '', icon: null, color: null },

    // Hidden folders
    hiddenFolders: [],
    hiddenFoldersSearch: '',

    // Merged folders
    mergedGroups: [],
    mergedGroupsAccount: null,

    // Compose
    compose: _defaultCompose(),
    showCcBcc: false,

    // Labels: the person's, shared by every account
    labels: [],
    labelsLoaded: false,
    labelsCollapsed: false,
    selectedLabel: null,
    unifiedInbox: false,
    labelModal: { uuid: null, name: '', description: '', color: 'ghost', icon: '', saving: false, error: '' },
    labelCtx: { open: false, x: 0, y: 0, label: null },
    dragOverLabel: null,

    // Mail rules (per-account, opened via account context menu)
    rulesAccount: null,
    rulesList: [],
    rulesSearch: '',
    rulesEditing: null,
    rulesForm: {
      mode: 'simple',
      simpleCondition: { field: 'from', op: 'contains', value: '' },
      simpleAction: { type: 'mark_read' },
      advancedConditionsText: '',
      advancedActionsText: '',
      error: '',
      saving: false,
    },
    rulesShowAdvancedHelp: false,

    // Apply-a-rule-to-a-folder sub-view (sibling of the edit form)
    rulesApplying: null,
    rulesApplyFolderId: '',
    rulesApplyResult: null,
    rulesApplyBusy: false,
    rulesApplyView: 0,  // counts the views opened and left, see _rulesApplyRequest
    rulesApplyRunning: false,  // a real apply is in flight, whatever the view

    // Move-messages-to-a-folder dialog (right-click / bulk toolbar)
    moveTargets: [],
    moveSelectedId: '',
    moveMsgUuids: [],
    moveCount: 0,

    // Show headers dialog: the raw header block, fetched from the server
    headersDialog: { loading: false, text: '', error: '', subject: '' },

    // AI features
    aiSummarizing: false,
    aiSummary: null,
    _aiPollInterval: null,
    showAICompose: false,
    aiComposePrompt: '',
    aiComposing: false,
    _aiComposePollInterval: null,

    // Autocomplete
    _autocomplete: { results: [], highlight: -1, show: false, loading: false, field: null, _timer: null, _requestId: 0 },

    // ── Compose mailApp from domain mixins ─────────────────
    // Each mixin returns an object literal with its own methods. They all
    // share the same `this` at runtime - state stays in this root object.
    ...window.attachmentInputMixin({
      pickerMessage: gettext('Select files to attach to the email.'),
    }),
    ...mailAccountsMixin(),
    ...mailFoldersMixin(),
    ...mailMessagesMixin(),
    ...mailBodyFrameMixin(),
    ...mailComposeMixin(),
    ...mailLabelsMixin(),
    ...mailAiMixin(),
    ...mailRulesMixin(),
    ...mailRulesFormMixin(),

    // ── Computed ───────────────────────────────────────────
    // Defined on the root (not a mixin) so the getter survives object spread -
    // `{...mixin()}` copies a getter as a fixed value at spread time, but a
    // getter declared directly on the literal stays a getter on the result,
    // which Alpine can react to when its dependencies change.
    get filteredHiddenFolders() {
      const q = (this.hiddenFoldersSearch || '').toLowerCase();
      if (!q) return this.hiddenFolders;
      return this.hiddenFolders.filter(f => f.display_name.toLowerCase().includes(q));
    },

    get actionInProgress() {
      return this.actionsInFlight > 0;
    },

    async init() {
      window.addEventListener('mail:preferences-changed', (e) => {
        this.mailPrefs = { ...e.detail };
      });

      // Load accounts from embedded data
      try {
        const el = document.getElementById('accounts-data');
        if (el) this.accounts = JSON.parse(el.textContent);
      } catch (e) {}

      try {
        const el = document.getElementById('labels-collapsed-data');
        if (el) this.labelsCollapsed = JSON.parse(el.textContent) === true;
      } catch (e) {}

      // Load all folders and labels, then restore URL state
      const loads = [this.fetchLabels()];
      for (const acc of this.accounts) {
        this.expandedAccounts[acc.uuid] = true;
        this.syncingAccounts[acc.uuid] = false;
        loads.push(this.loadFolders(acc.uuid));
      }
      await Promise.all(loads);

      // Back or forward: the folder or label and the open message follow the
      // URL. Everything is rendered client-side, so an entry left by an
      // earlier page load is rebuilt here instead of reloading the page.
      window.addEventListener('nav:restore', (event) => {
        if (event.detail.stale) event.preventDefault();
        this._showUrlState({ reload: event.detail.stale });
      });

      const landingParams = new URLSearchParams(window.location.search);
      const composeRequested = landingParams.has('compose');
      const composeTo = landingParams.get('compose');
      await this._showUrlState({ landing: true });
      // Rewrites the landing entry to what is on screen: a bare ?message=
      // gains its folder, and ?compose= is dropped.
      window.navHistory.replace(this._mailUrl(this.selectedMessage?.uuid));
      if (composeRequested) {
        this.$nextTick(() => this.showCompose({ to: composeTo }));
      }

      // Catch up on mail that landed while the stream was down (resumed tab,
      // or a bfcache restore after a mobile back).
      window.addEventListener('sse:reconnect', () => this.resync());

      // A draft save is answered before the mail server has its say.
      for (const news of ['sse:mail.draft.saved', 'sse:mail.draft.save_failed']) {
        window.addEventListener(news, (e) => this.settleDraft(e.detail.uuid));
      }
      // A blank composer opening settles them itself.
      if (!composeRequested || composeTo) this.settleDraftCopies();

      // Listen for mail:compose events from contact card popovers
      document.addEventListener('mail:compose', (e) => {
        this.showCompose(e.detail || {});
      });

      // Load OAuth providers
      const oauthEl = document.getElementById('oauth-providers-data');
      if (oauthEl) {
        try { this.oauthProviders = JSON.parse(oauthEl.textContent); } catch(e) {}
      }

      // Listen for OAuth2 popup result
      const handleOAuth2Result = async (data) => {
        if (data?.type === 'oauth2-success' && data.account) {
          // Signing in again to an account already listed answers that one.
          const idx = this.accounts.findIndex(a => a.uuid === data.account.uuid);
          if (idx === -1) this.accounts.push(data.account);
          else this.accounts[idx] = data.account;
          this.expandedAccounts[data.account.uuid] = true;
          await this.loadFolders(data.account.uuid);
          // A first account brings the default labels.
          await this.fetchLabels();
          this.closeAddAccount();
          this.syncAccount(data.account.uuid);

        } else if (data?.type === 'oauth2-error') {
          this.accountError = data.error || gettext('OAuth2 connection failed');
        }
      };

      // BroadcastChannel: works even when window.opener is null (cross-origin redirects)
      try {
        const bc = new BroadcastChannel('oauth2');
        bc.onmessage = (event) => handleOAuth2Result(event.data);
      } catch(e) {}

      // Fallback: postMessage via opener (same-origin popups)
      window.addEventListener('message', (event) => {
        if (event.origin !== window.location.origin) return;
        handleOAuth2Result(event.data);
      });
    },

    // ── Resync ─────────────────────────────────────────────
    async resync() {
      await Promise.all([
        this.fetchLabels(),
        ...this.accounts.map((acc) => this.loadFolders(acc.uuid)),
      ]);
      // Self-guards when nothing is selected yet.
      await this.loadMessages();
      await this.settleDraftCopies();
    },

    // ── Shared HTTP helper ─────────────────────────────────
    async _fetch(url, opts = {}) {
      opts.headers = {
        ...opts.headers,
        'X-CSRFToken': getCSRFToken(),
      };
      if (opts.body && !(opts.body instanceof FormData)) {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(opts.body);
      }
      opts.credentials = 'same-origin';
      const res = await fetch(url, opts);
      return res;
    },

    // ── Keyboard ───────────────────────────────────────────
    handleKeydown(e) {
      // Don't handle if in an input/textarea
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
      // Don't handle if a dialog is open
      if (document.querySelector('dialog[open]')) return;
      // Don't intercept browser shortcuts (Ctrl/Cmd+key)
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      switch (e.key) {
        case 'j': this._navigateMessages(1); break;
        case 'k': this._navigateMessages(-1); break;
        case 'c': e.preventDefault(); this.showCompose(); break;
        case 'r':
          if (this.messageDetail) { e.preventDefault(); this.replyTo(this.messageDetail); }
          break;
        case 'a':
          if (this.messageDetail) { e.preventDefault(); this.replyAll(this.messageDetail); }
          break;
        case 'f':
          if (this.messageDetail) { e.preventDefault(); this.forwardMessage(this.messageDetail); }
          break;
        case 's':
          if (this.messageDetail) { e.preventDefault(); this.toggleStar(this.messageDetail); }
          break;
        case 'u':
          if (this.messageDetail) { e.preventDefault(); this.toggleRead(this.messageDetail); }
          break;
        case '#':
          if (this.messageDetail) { e.preventDefault(); this.deleteMessage(this.messageDetail); }
          break;
        case 'e': {
          const ids = this._keyboardFileTargets(m => this.canArchive(m));
          if (ids.length) { e.preventDefault(); this.fileMessages('archive', ids); }
          break;
        }
        case '!': {
          // Report spam, or Not spam on what is in Spam already.
          const ref = this.messageDetail
            || this.messages.find(m => this.selectedMessages.includes(m.uuid));
          const action = ref && this.canMarkNotSpam(ref) ? 'not_spam' : 'spam';
          const allowed = action === 'not_spam'
            ? m => this.canMarkNotSpam(m) : m => this.canReportSpam(m);
          const ids = this._keyboardFileTargets(allowed);
          if (ids.length) { e.preventDefault(); this.fileMessages(action, ids); }
          break;
        }
        case 'Escape':
          if (this.selectedMessage) this.closeMessage();
          break;
        case '?':
          e.preventDefault();
          {
            const dlg = document.getElementById('mail-help-dialog');
            if (dlg) { dlg.showModal(); }
          }
          break;
      }
    },

    // ── URL state sync ─────────────────────────────────────
    // The address of the list on screen (no folder nor label is the unified
    // inbox), with the open message when given one.
    _mailUrl(messageUuid) {
      const url = new URL(window.location.href);
      url.search = '';
      if (this.selectedFolder) {
        url.searchParams.set('folder', this.selectedFolder.uuid);
      } else if (this.selectedLabel) {
        url.searchParams.set('label', this.selectedLabel.uuid);
      }
      if (messageUuid) url.searchParams.set('message', messageUuid);
      return url.pathname + url.search;
    },

    // Shows what the URL names. Never writes history: it runs on init and on
    // nav:restore, where the entry already holds this address.
    async _showUrlState({ reload = false, landing = false } = {}) {
      if (!this.accounts.length) return;
      const params = new URLSearchParams(window.location.search);
      const folderId = params.get('folder');
      const labelId = params.get('label');
      const msgId = params.get('message');
      const folder = folderId ? this._findFolderById(folderId) : null;
      const label = !folder && labelId ? this._findLabelById(labelId) : null;
      // A link to a bare message lists the message's own folder, known once
      // it is fetched. An entry mail wrote itself without a folder or label
      // is the unified inbox.
      const adoptFolder = landing && !!msgId && !folder && !label;

      const sameScope = !reload
        && this.selectedFolder?.uuid === folder?.uuid
        && this.selectedLabel?.uuid === label?.uuid
        && this.unifiedInbox === (!folder && !label);
      const listing = adoptFolder || sameScope ? null : this._enterScope(folder, label);

      let opening = null;
      if (!msgId) {
        this._clearMessage();
      } else if (reload || this.messageDetail?.uuid !== msgId) {
        opening = await this._openMessageById(msgId, { adoptFolder });
      }
      if (landing && opening) {
        // Once the list is there, whose answer may predate the flag. Not on
        // back or forward: a message marked unread since would be read again.
        await Promise.allSettled([listing]);
        // Another message may have been opened in the meantime.
        if (!opening.isCurrent()) return;
        const open = this.messageDetail;
        if (open && !open.is_read) this.toggleRead(open, true);
      }
    },

    _findFolderById(uuid) {
      for (const accId in this.folders) {
        const found = this._resolveFolderUuid(accId, uuid);
        if (found) return found;
      }
      return null;
    },

    _findLabelById(uuid) {
      return this.labels.find(l => l.uuid === uuid) || null;
    },

    // ── UI helpers ─────────────────────────────────────────
    cleanName(raw) {
      return _cleanName(raw);
    },

    // The words of the search, without its operators (`from:alice`), which
    // the server matches against fields rather than text. Any other
    // `name:value` (`10:30`, a link) is words to the server too.
    highlightSearch(text) {
      let words = this.filters.search || '';
      if (this.searchOperators.length) {
        const names = this.searchOperators.join('|');
        words = words.replace(new RegExp(`(?<!\\S)(?:${names}):("[^"]*"|\\S+)`, 'gi'), ' ');
      }
      return highlightMatch(text, words.replace(/\s+/g, ' ').trim());
    },

    _closeDrawerOnMobile() {
      if (this.isMobile()) {
        const toggle = document.getElementById('mail-drawer');
        if (toggle) toggle.checked = false;
      }
    },

    countLabel(kind, count) {
      const n = count || 0;
      const forms = {
        results: ngettext('%(count)s result', '%(count)s results', n),
        selected: npgettext('messages', '%(count)s selected', '%(count)s selected', n),
        messages: ngettext('%(count)s message', '%(count)s messages', n),
        unread: npgettext('messages', '%(count)s unread', '%(count)s unread', n),
      };
      return interpolate(forms[kind], { count: n }, true);
    },

    formatDate(dateStr) {
      if (!dateStr) return '';
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      const d = new Date(dateStr);
      const now = new Date();
      const diff = now - d;
      const sameDay = window.userTzDayKey
        ? window.userTzDayKey(d) === window.userTzDayKey(now)
        : d.getDate() === now.getDate();
      if (diff < 86400000 && sameDay) {
        return d.toLocaleTimeString(window.getUserLocale(), { timeZone: tz, ...window.userClockOptions() });
      }
      if (diff < 604800000) {
        return d.toLocaleDateString(window.getUserLocale(), { timeZone: tz, weekday: 'short' });
      }
      const opts = { timeZone: tz, month: 'short', day: 'numeric' };
      const yearKey = (x) => window.userTzDayKey
        ? window.userTzDayKey(x).slice(0, 4)
        : String(x.getFullYear());
      if (yearKey(d) !== yearKey(now)) opts.year = 'numeric';
      return d.toLocaleDateString(window.getUserLocale(), opts);
    },

    // An all-day event's start is a bare 'YYYY-MM-DD' day label: it names a
    // calendar day, so it is shown in UTC (where it parses) with no time.
    formatEventDate(event) {
      if (!event?.start) return '';
      if (!event.is_all_day) return this.formatFullDate(event.start);
      return new Date(event.start).toLocaleDateString(window.getUserLocale(), {
        timeZone: 'UTC', weekday: 'long', year: 'numeric', month: 'long', day: 'numeric',
      });
    },

    formatFullDate(dateStr) {
      if (!dateStr) return '';
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      return new Date(dateStr).toLocaleString(window.getUserLocale(), {
        timeZone: tz,
        weekday: 'long', year: 'numeric', month: 'long', day: 'numeric',
        ...window.userClockOptions(),
      });
    },

  };
}

function _defaultNewAccount() {
  return {
    email: '', display_name: '',
    imap_host: '', imap_port: 993, has_imap_ssl: true,
    smtp_host: '', smtp_port: 587, has_smtp_starttls: true,
    username: '', password: '',
  };
}

function _defaultCompose() {
  return {
    account: '', to: [], cc: [], bcc: [],
    subject: '', body: '', is_reply: false, in_reply_to: null,
    // Attachments of a stored message, sent by uuid (a forward's originals).
    mail_attachments: [],
    sending: false, error: '',
    // The stored draft of the Drafts folder this compose goes on with, until
    // a save starts the draft that does (`draft`, on `draft_account`).
    replaces: null, draft: null, draft_account: null,
    // `save_error` says why the last draft save failed, '' once one landed.
    saving: false, last_saved: null, save_error: '',
    closing: false, _discarded: false, _openedBlank: true,
    _saveTimer: null, _sigBlock: '',
    // What the last draft save stored, to skip saving it again unchanged.
    _savedFingerprint: null,
    // Names this compose among the copies kept in the browser.
    _copyId: null,
  };
}

/**
 * The addresses of a pasted or typed recipient list, split on commas, semicolons
 * and lines. A quoted name may hold a separator, and only the address of
 * `"Doe, John" <john@x.com>` is kept: it is all a message being written takes.
 */
function _parseEmails(str) {
  if (Array.isArray(str)) return str.filter(Boolean);
  if (typeof str !== 'string') return [];
  const entries = [];
  // A name never runs over two lines, so a quote left open costs its line only.
  for (const line of str.split('\n')) {
    let entry = '';
    let quoted = false;
    let escaped = false;
    for (const char of line) {
      if (char === '"' && !escaped) quoted = !quoted;
      escaped = quoted && char === '\\' && !escaped;
      if (!quoted && (char === ',' || char === ';')) {
        entries.push(entry);
        entry = '';
      } else {
        entry += char;
      }
    }
    entries.push(entry);
  }
  return entries.map(_addressOf).filter(Boolean);
}

function _addressOf(entry) {
  const text = entry.trim();
  const start = text.lastIndexOf('<');
  return start >= 0 && text.endsWith('>') ? text.slice(start + 1, -1).trim() : text;
}

/**
 * Flatten recipient suggestions into dropdown rows: one row per address, a
 * person's addresses grouped under its name, addresses in `existing` (a Set of
 * lowercased emails already added) dropped. `kind` is the type of the
 * suggestion (person, account, history) and `type` the one of the address
 * (work, home). `sectionStart` marks the first row of each kind, where the
 * dropdown draws its heading.
 */
function _recipientRows(suggestions, existing) {
  const rows = [];
  for (const s of suggestions) {
    const emails = s.emails.filter(e => !existing.has(e.value.toLowerCase()));
    emails.forEach((e, i) => rows.push({
      kind: s.type, key: `${s.type}-${s.person || ''}-${e.value}`,
      uuid: s.person, name: s.name, email: e.value, type: e.type,
      user_id: s.user ? s.user.id : null, username: s.user ? s.user.username : '',
      avatar_url: s.avatar_url, count: s.count, first: i === 0,
      person_uuid: null, promoting: false,
    }));
  }
  rows.forEach((row, i) => { row.sectionStart = i === 0 || rows[i - 1].kind !== row.kind; });
  return rows;
}
