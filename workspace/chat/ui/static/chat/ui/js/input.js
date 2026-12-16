// Composer input behavior: keyboard shortcuts, emoji picker, mention
// autocomplete, file attachments (upload + paste + drag-drop), typing
// indicator, save-attachment-to-files action.
//
// The desktop composer has two modes, kept in the `composerMode` chat
// preference: 'rendered' edits the message with its formatting applied (the
// rich editor bundle, loaded on demand), 'markdown' edits the raw text in a
// textarea. Both read and write `messageBody`, always markdown, so sending,
// editing and drafts never need to know which one is on screen.
window.chatInputMixin = function chatInputMixin() {
  const FORMAT_MARKERS = { bold: '**', italic: '*', strike: '~~', code: '`' };

  // The editor handle stays out of the component object: Alpine would wrap it
  // in a reactive proxy, and ProseMirror's state does not survive that.
  let rich = null;
  let richLoading = null;
  let richRoot = null;
  let onPrefsChanged = null;
  // One watch serves every editor the component builds in turn.
  let watchingBody = false;
  // The component the open emoji picker serves, when not this one: the page
  // has a single picker, and a thread panel borrows it (see threads.js).
  let emojiRequester = null;

  return {
    // ── Pending file uploads (shared dual-source input) ──────
    ...window.attachmentInputMixin({
      pickerMessage: gettext('Select files to attach to the message.'),
    }),

    // ── Typing indicator ─────────────────────────────────────
    _lastTypingSent: 0,

    // ── Emoji picker ─────────────────────────────────────────
    emojiPickerVisible: false,
    emojiPickerMode: null,       // 'input' | 'reaction'
    emojiPickerTargetMsg: null,  // message UUID for reaction mode
    emojiPickerX: 0,
    emojiPickerY: 0,
    _emojiSearchFocused: false,

    // ── Mention autocomplete ─────────────────────────────────
    mentionActive: false,
    mentionQuery: '',
    mentionResults: [],
    mentionHighlight: -1,
    mentionStartPos: -1,

    // ── Rendered / markdown mode ─────────────────────────────
    composerMode: (window._chatPrefsCache || {}).composerMode === 'markdown' ? 'markdown' : 'rendered',
    richReady: false,
    // Bumped on every editor update so the toolbar re-reads the marks at
    // the caret.
    richTick: 0,

    // Until the editor bundle has loaded (or when it failed to), the
    // textarea stands in, so the composer is never unusable.
    richComposerActive() {
      return this.composerMode === 'rendered' && this.richReady;
    },

    richComposerElement() {
      return rich ? rich.view.dom : null;
    },

    formatActive(name) {
      void this.richTick;
      return this.richComposerActive() && rich.isMarkActive(name);
    },

    // The pane's composer sits under x-if: closing a conversation removes its
    // root without a teardown, so the next mount drops the editor left on the
    // detached one before building its own.
    mountRichComposer(root) {
      if (richRoot && richRoot !== root) this.destroyRichComposer();
      richRoot = root;
      onPrefsChanged = (e) => this._applyComposerMode(e.detail?.composerMode);
      window.addEventListener('chat:preferences-changed', onPrefsChanged);
      if (this.composerMode === 'rendered') this._loadRichComposer();
    },

    destroyRichComposer() {
      if (onPrefsChanged) window.removeEventListener('chat:preferences-changed', onPrefsChanged);
      onPrefsChanged = null;
      rich?.destroy();
      rich = null;
      richRoot = null;
      this.richReady = false;
    },

    _loadRichComposer() {
      if (rich || !richRoot) return Promise.resolve();
      if (richLoading) return richLoading;
      const root = richRoot;
      richLoading = (async () => {
        try {
          const { createRichComposer } = await import(root.dataset.bundleUrl);
          // The surface may have closed (a thread panel) while it loaded.
          if (root !== richRoot || !root.isConnected) return;
          rich = await createRichComposer(root, {
            markdown: this.messageBody,
            placeholder: root.dataset.placeholder,
            onChange: (markdown) => {
              this.messageBody = markdown;
              this.handleMentionInput();
              this.sendTypingSignal();
            },
            onSelectionChange: () => { this.richTick++; },
            onKeydown: (e) => this.handleInputKeydown(e),
            onPaste: (e) => this.handlePaste(e),
          });
          // The page also rewrites the message itself: conversation switch,
          // draft restore, edit, send. The editor ignores the echo of its
          // own changes.
          if (!watchingBody) {
            watchingBody = true;
            this.$watch('messageBody', (value) => {
              if (this.composerMode === 'rendered') rich?.setMarkdown(value);
            });
          }
          // ...including while the editor was being created.
          rich.setMarkdown(this.messageBody);
          const textareaHadFocus = document.activeElement === this.$refs.messageInput;
          this.richReady = true;
          if (textareaHadFocus) this._focusInputOnceShown();
        } catch (e) {
          console.error('Formatted composer unavailable, staying on markdown', e);
        } finally {
          richLoading = null;
        }
      })();
      return richLoading;
    },

    async toggleComposerMode() {
      const mode = this.composerMode === 'rendered' ? 'markdown' : 'rendered';
      if (window.updateChatPref) {
        // Broadcasts to every composer on the page, this one included.
        window.updateChatPref('composerMode', mode);
      } else {
        this._applyComposerMode(mode);
      }
      // Focus whichever input is shown once the editor has settled: a load
      // finishing in between would hide the input that was just focused.
      if (this.composerMode === 'rendered') await this._loadRichComposer();
      this._focusInputOnceShown();
    },

    // x-show hides an element at once but reveals it on the next animation
    // frame, so the input swapped in by a mode change cannot take the focus
    // before that frame - focus() on it is a no-op until then, and the input
    // swapped out has already dropped the focus to <body>.
    _focusInputOnceShown() {
      this.$nextTick(() => requestAnimationFrame(() => this.getMessageInput()?.focus()));
    },

    _applyComposerMode(mode) {
      const next = mode === 'markdown' ? 'markdown' : 'rendered';
      if (next === this.composerMode) return;
      this.composerMode = next;
      if (next === 'rendered') {
        if (rich) rich.setMarkdown(this.messageBody);
        else this._loadRichComposer();
      } else {
        this.$nextTick(() => {
          if (this.$refs.messageInput) this.autoResize(this.$refs.messageInput);
        });
      }
    },

    // Anything the composer could send right now. A method, not a getter:
    // this object is spread into chatApp(), and spread copies a getter's
    // one-time value instead of the accessor.
    hasComposerContent() {
      return Boolean((this.messageBody || '').trim())
        || this.pendingFiles.length > 0
        || this.pendingPickedFiles.length > 0;
    },

    // ── Length limit ─────────────────────────────────────────
    messageMaxLength() {
      const el = document.getElementById('message-max-length-data');
      return el ? JSON.parse(el.textContent) : Infinity;
    },

    // Counted like the server counts, in code points, so an emoji is one
    // character and not the two UTF-16 units of `.length`. The body is sent
    // trimmed by String#trim, then trimmed again by Python's str.strip, which
    // also takes U+001C-U+001F and U+0085 and leaves U+FEFF.
    messageCharsLeft() {
      const pythonSpace = '[\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]';
      const pythonEnds = new RegExp(`^${pythonSpace}+|${pythonSpace}+$`, 'g');
      const body = (this.messageBody || '').trim().replace(pythonEnds, '');
      const surrogatePairs = body.match(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g);
      const length = body.length - (surrogatePairs ? surrogatePairs.length : 0);
      return this.messageMaxLength() - length;
    },

    messageTooLong() {
      return this.messageCharsLeft() < 0;
    },

    // The counter shows over the last tenth of the limit only.
    messageNearLimit() {
      const max = this.messageMaxLength();
      return Number.isFinite(max) && this.messageCharsLeft() <= max / 10;
    },

    messageLimitLabel() {
      const left = this.messageCharsLeft();
      const count = Math.abs(left).toLocaleString(window.getUserLocale());
      const text = left < 0
        ? ngettext('%(count)s character too many', '%(count)s characters too many', -left)
        : ngettext('%(count)s character left', '%(count)s characters left', left);
      return interpolate(text, { count }, true);
    },

    // Past the limit, a new message can go as a Markdown file instead. Not an
    // edit: an edited message cannot gain attachments.
    canSendBodyAsFile() {
      return this.messageTooLong() && !this.editingMessageUuid;
    },

    sendBodyAsFile() {
      if (!this.canSendBodyAsFile()) return;
      // addFiles drops a file whose name and size are already pending.
      const taken = new Set(this.pendingFiles.map((f) => f.name));
      let name = 'message.md';
      for (let n = 2; taken.has(name); n++) name = `message-${n}.md`;
      const file = new File([this.messageBody.trim()], name, { type: 'text/markdown' });
      this.addFiles([file]);
      // The body is the only copy of the text until the file holds it.
      if (!this.pendingFiles.includes(file)) return;
      this.messageBody = '';
      // Clearing the body runs no input handler, so a dropdown it ended in
      // would stay open and take the next Enter.
      this.closeMentionDropdown();
      this.$nextTick(() => {
        const input = this.getMessageInput();
        if (input?.tagName === 'TEXTAREA') this.autoResize(input);
        input?.focus();
      });
    },

    // ── Autoresize + emoji insert ────────────────────────────
    insertEmoji(emoji) {
      if (this._richInput()) {
        rich.insertText(emoji);
        return;
      }
      const ta = this.getMessageInput();
      if (!ta) {
        this.messageBody += emoji;
        return;
      }
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      this.messageBody = this.messageBody.slice(0, start) + emoji + this.messageBody.slice(end);
      this.$nextTick(() => {
        const pos = start + emoji.length;
        ta.setSelectionRange(pos, pos);
        ta.focus();
      });
    },

    // What the conversation pane needs wired once its host mounts, on the
    // chat page and in the call room alike: the emoji picker, Save to Files
    // from the attachment viewer, and the requests to repaint the messages.
    listenToConversationPane() {
      // Save-to-files from attachment viewer modal
      window.addEventListener('chat-save-attachment-to-files', (e) => {
        this.saveAttachmentToFiles(e.detail.uuid);
      });

      // Refresh messages after an interactive question is answered, so the
      // server-rendered partial re-paints in its answered state. Use the
      // incremental refresh (no container clear, preserves scroll position)
      // instead of the full loadMessages which flashes empty + forces scroll.
      window.addEventListener('chat:refresh-messages', () => {
        if (this.activeConversation?.uuid && typeof this._refreshCurrentMessages === 'function') {
          this._refreshCurrentMessages();
        }
      });

      // Optimistic UI for AI question answers: inject a temp message bubble +
      // bot typing indicator immediately on click. Matters in DEBUG mode where
      // CELERY_TASK_ALWAYS_EAGER blocks the POST until the LLM completes; the
      // optimistic bubble lets the user see their choice without waiting.
      window.addEventListener('chat:answer-optimistic', (e) => {
        const detail = e.detail || {};
        if (!detail.tempId || !detail.body) return;
        if (typeof this._injectOptimisticMessage === 'function') {
          this._injectOptimisticMessage(detail.tempId, detail.body, null, null);
          if (this.isBotConversation?.(this.activeConversation)) {
            this.botTyping = true;
            this.clearBotStep?.();
          }
          this.$nextTick(() => this.scrollToBottom?.());
        }
      });

      window.addEventListener('chat:answer-optimistic-rollback', (e) => {
        const detail = e.detail || {};
        if (detail.tempId && typeof this._removeOptimisticMessage === 'function') {
          this._removeOptimisticMessage(detail.tempId);
        }
        this.botTyping = false;
        this.clearBotStep?.();
      });

      window.addEventListener('sse:chat.interaction.updated', (e) => {
        const data = e.detail || {};
        if (data.conversation === this.activeConversation?.uuid) {
          window.dispatchEvent(new CustomEvent('chat:refresh-messages', {
            detail: { reason: 'sse-interaction-update' },
          }));
        }
      });

      // Emoji picker event listener
      this.$nextTick(() => {
        const picker = this.$refs.emojiPicker;
        if (picker) {
          picker.addEventListener('emoji-click', (e) => {
            const unicode = e.detail.unicode;
            const target = emojiRequester || this;
            if (this.emojiPickerMode === 'input') {
              target.insertEmoji(unicode);
            } else if (this.emojiPickerMode === 'reaction' && this.emojiPickerTargetMsg) {
              target.toggleReaction(this.emojiPickerTargetMsg, unicode);
            }
            this.closeEmojiPicker();
          });
        }
      });

      window.addEventListener('chat:open-emoji-picker', (e) => {
        const { mode, anchor, msgUuid, requester } = e.detail;
        this.openEmojiPicker(mode, { currentTarget: anchor }, msgUuid, requester);
      });
    },

    openEmojiPicker(mode, event, msgUuid, requester = null) {
      if (this.emojiPickerVisible && this.emojiPickerMode === mode
          && this.emojiPickerTargetMsg === msgUuid && emojiRequester === requester) {
        this.closeEmojiPicker();
        return;
      }

      this.emojiPickerMode = mode;
      this.emojiPickerTargetMsg = msgUuid || null;
      emojiRequester = requester;

      // Position relative to the trigger button
      const btn = event.currentTarget;
      const rect = btn.getBoundingClientRect();
      const pickerWidth = 320;
      const pickerHeight = 340;

      let x = rect.left;
      let y;

      if (mode === 'input') {
        // Open above the button
        y = rect.top - pickerHeight - 8;
      } else {
        // Open below the hover toolbar
        y = rect.bottom + 8;
      }

      // Keep within the viewport, clear of a phone's system bars
      const view = window.safeViewport();
      if (x + pickerWidth > view.right) {
        x = view.right - pickerWidth - 8;
      }
      if (x < view.left + 8) x = view.left + 8;
      if (y < view.top + 8) {
        y = rect.bottom + 8;
      }
      if (y + pickerHeight > view.bottom) {
        y = rect.top - pickerHeight - 8;
      }

      this.emojiPickerX = x;
      this.emojiPickerY = y;
      this.emojiPickerVisible = true;
      this.$nextTick(() => this.focusEmojiSearch());
    },

    // The picker is a singleton toggled with x-show, never re-created, so the
    // search field has to be focused on every open rather than once at mount.
    focusEmojiSearch() {
      // The field lives in the web component's shadow DOM, which only exists
      // once the component's module has loaded. Until then there is nothing
      // to focus and leaving focus where it is beats throwing.
      const search = this.$refs.emojiPicker?.shadowRoot?.querySelector('input.search');
      if (!search) return;
      search.focus();
      this._emojiSearchFocused = true;
    },

    closeEmojiPicker() {
      // Hiding the panel drops focus to <body>, so hand it back to the
      // composer - but only when the picker was the one holding it. This also
      // runs on click-outside, where focus already belongs to whatever the
      // user just clicked and stealing it would break their next keystroke.
      // Reactions are excluded: that flow never involved the composer, and
      // sending the caret there would raise the virtual keyboard on a phone
      // just for having reacted to a message.
      const active = document.activeElement;
      const restoreFocus = this.emojiPickerMode === 'input'
        && this._emojiSearchFocused
        && (active === this.$refs.emojiPicker || active === document.body);

      const target = emojiRequester || this;
      emojiRequester = null;
      this._emojiSearchFocused = false;
      this.emojiPickerVisible = false;
      this.emojiPickerMode = null;
      this.emojiPickerTargetMsg = null;

      if (restoreFocus) target.getMessageInput()?.focus();
    },

    // ── Input keyboard shortcuts ─────────────────────────────
    handleInputKeydown(e) {
      const ta = this.getMessageInput();

      // ── Mention autocomplete navigation ──
      // Only intercept nav and selection keys when there are results to act on.
      // Without this guard, ArrowDown/Up would compute (n+1) % 0 -> NaN, and
      // Enter/Tab would be swallowed even though there's nothing to insert
      // (so a regular Enter wouldn't send the message).
      if (this.mentionActive && this.mentionResults.length > 0) {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          this.mentionHighlight = (this.mentionHighlight + 1) % this.mentionResults.length;
          return;
        }
        if (e.key === 'ArrowUp') {
          e.preventDefault();
          this.mentionHighlight = this.mentionHighlight <= 0
            ? this.mentionResults.length - 1
            : this.mentionHighlight - 1;
          return;
        }
        if (e.key === 'Enter' || e.key === 'Tab') {
          e.preventDefault();
          if (this.mentionHighlight >= 0 && this.mentionHighlight < this.mentionResults.length) {
            this.insertMention(this.mentionResults[this.mentionHighlight]);
          }
          return;
        }
      }
      // Escape always dismisses the dropdown if it's open, even when empty.
      if (this.mentionActive && e.key === 'Escape') {
        e.preventDefault();
        this.closeMentionDropdown();
        return;
      }

      // Enter (without shift) → send / save edit
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        if (this.botTyping && this.isBotConversation(this.activeConversation)) return;
        this.sendOrEdit();
        return;
      }

      // Escape → close emoji picker first
      if (e.key === 'Escape' && this.emojiPickerVisible) {
        this.closeEmojiPicker();
        return;
      }

      // Escape → cancel reply, cancel edit, or blur
      if (e.key === 'Escape') {
        if (this.replyingTo) {
          this.cancelReply();
        } else if (this.editingMessageUuid) {
          this.cancelEdit();
        } else {
          ta?.blur();
        }
        return;
      }

      // Arrow Up when input is empty → edit last own message
      if (e.key === 'ArrowUp' && !this.messageBody) {
        e.preventDefault();
        this.editLastOwnMessage();
        return;
      }

      const isMod = e.ctrlKey || e.metaKey;

      // Ctrl/Cmd+B → bold
      if (isMod && e.key === 'b') {
        e.preventDefault();
        this.applyFormat('bold');
        return;
      }

      // Ctrl/Cmd+I → italic
      if (isMod && e.key === 'i') {
        e.preventDefault();
        this.applyFormat('italic');
        return;
      }

      // Ctrl/Cmd+E → inline code
      if (isMod && e.key === 'e') {
        e.preventDefault();
        this.applyFormat('code');
        return;
      }

      // Ctrl/Cmd+Shift+X → strikethrough
      if (isMod && e.shiftKey && e.key === 'X') {
        e.preventDefault();
        this.applyFormat('strike');
        return;
      }
    },

    // The rich editor, when it is the input the user is typing in. Below
    // `sm` the composer is the plain mobile textarea whatever the mode.
    _richInput() {
      return this.richComposerActive() && !this.isSmallScreen() ? rich : null;
    },

    // Toolbar buttons and shortcuts: toggle the style in the formatted
    // mode, wrap the selection in its markdown markers otherwise.
    applyFormat(name) {
      const editor = this._richInput();
      if (editor) {
        editor.toggleMark(name);
        return;
      }
      this.wrapSelection(FORMAT_MARKERS[name]);
    },

    wrapSelection(marker) {
      const ta = this.getMessageInput();
      if (!ta) return;
      ta.focus();

      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const text = this.messageBody;
      const selected = text.slice(start, end);

      if (selected) {
        // Wrap selected text
        const wrapped = marker + selected + marker;
        this.messageBody = text.slice(0, start) + wrapped + text.slice(end);
        this.$nextTick(() => {
          ta.setSelectionRange(start + marker.length, end + marker.length);
          ta.focus();
        });
      } else {
        // Insert empty markers with cursor between them
        this.messageBody = text.slice(0, start) + marker + marker + text.slice(end);
        this.$nextTick(() => {
          const pos = start + marker.length;
          ta.setSelectionRange(pos, pos);
          ta.focus();
        });
      }
    },

    insertLink() {
      if (this._richInput()) return this._insertRichLink();
      const ta = this.getMessageInput();
      if (!ta) return;
      ta.focus();

      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const text = this.messageBody;
      const selected = text.slice(start, end);

      if (selected) {
        // Use selected text as the link text
        const link = `[${selected}](url)`;
        this.messageBody = text.slice(0, start) + link + text.slice(end);
        this.$nextTick(() => {
          // Select "url" for quick replacement
          const urlStart = start + selected.length + 3; // [text](
          const urlEnd = urlStart + 3; // url
          ta.setSelectionRange(urlStart, urlEnd);
          ta.focus();
        });
      } else {
        // Insert template and select "text"
        const link = '[text](url)';
        this.messageBody = text.slice(0, start) + link + text.slice(end);
        this.$nextTick(() => {
          // Select "text" for quick replacement
          ta.setSelectionRange(start + 1, start + 5);
          ta.focus();
        });
      }
    },

    async _insertRichLink() {
      const editor = rich;
      const selected = editor.selectedText();
      const href = await AppDialog.prompt({
        title: gettext('Insert link'),
        message: selected ? interpolate(gettext('Link "%(text)s" to:'), { text: selected }, true) : '',
        placeholder: 'https://',
        okLabel: gettext('Insert'),
        icon: 'link',
      });
      if (editor !== rich) return;
      if (href === null || !href.trim()) {
        editor.focus();
        return;
      }
      editor.setLink(href.trim());
    },

    // ── Mention autocomplete ─────────────────────────────────
    handleMentionInput() {
      let text;
      if (this._richInput()) {
        text = rich.textBeforeCursor();
      } else {
        const ta = this.getMessageInput();
        if (!ta) return;
        text = ta.value.substring(0, ta.selectionStart);
      }

      // Find the last '@' that starts a mention (preceded by start-of-string or
      // whitespace), spanning Django's username charset so a dotted name keeps filtering.
      const match = text.match(/(?:^|\s)@([\w.@+-]*)$/);
      if (match) {
        this.mentionActive = true;
        this.mentionQuery = match[1].toLowerCase();
        this.mentionStartPos = text.length - match[1].length - 1; // position of '@'
        this.filterMentionResults();
      } else {
        this.closeMentionDropdown();
      }
    },

    filterMentionResults() {
      if (!this.activeConversation?.members) {
        this.mentionResults = [];
        return;
      }
      const q = this.mentionQuery;
      let results = [];

      // Add @everyone option for group conversations
      if (this.activeConversation.kind === 'group') {
        if (!q || 'everyone'.startsWith(q)) {
          results.push({ username: 'everyone', first_name: gettext('Notify everyone'), last_name: '', id: null });
        }
      }

      // Filter conversation members (exclude self)
      for (const m of this.activeConversation.members) {
        if (m.user.id === this.currentUserId) continue;
        const u = m.user;
        const searchStr = `${u.username} ${u.first_name || ''} ${u.last_name || ''}`.toLowerCase();
        if (!q || searchStr.includes(q)) {
          results.push({ username: u.username, first_name: u.first_name, last_name: u.last_name, id: u.id });
        }
      }

      this.mentionResults = results.slice(0, 8);
      this.mentionHighlight = results.length > 0 ? 0 : -1;
    },

    insertMention(user) {
      const mention = `@${user.username} `;
      if (this._richInput()) {
        rich.replaceBeforeCursor(this.mentionQuery.length + 1, mention);
        this.closeMentionDropdown();
        return;
      }
      const ta = this.getMessageInput();
      if (!ta) return;
      const before = ta.value.substring(0, this.mentionStartPos);
      const after = ta.value.substring(ta.selectionStart);
      this.messageBody = before + mention + after;
      this.closeMentionDropdown();
      this.$nextTick(() => {
        const newPos = before.length + mention.length;
        ta.setSelectionRange(newPos, newPos);
        ta.focus();
      });
    },

    closeMentionDropdown() {
      this.mentionActive = false;
      this.mentionQuery = '';
      this.mentionResults = [];
      this.mentionHighlight = -1;
      this.mentionStartPos = -1;
    },

    // ── File upload (composer) ────────────────────────────────
    // Staging, drag-drop, paste and the workspace picker come from
    // attachmentInputMixin (spread above).
    saveAttachmentToFiles(attachmentUuid) {
      return this.promptSaveAttachmentToFiles(
        `/api/v1/chat/attachments/${attachmentUuid}/save-to-files`
      );
    },

    // ── Typing indicator ─────────────────────────────────────
    sendTypingSignal() {
      if (!this.activeConversation) return;
      const now = Date.now();
      if (now - this._lastTypingSent < 3000) return;
      this._lastTypingSent = now;
      fetch(`/api/v1/chat/conversations/${this.activeConversation.uuid}/typing`, {
        method: 'POST',
        headers: { 'X-CSRFToken': getCSRFToken() },
        credentials: 'same-origin',
      }).catch(() => {});
    },

    activeTypingUsers() {
      if (!this.activeConversation) return [];
      return this.typingUsers[this.activeConversation.uuid] || [];
    },

    typingText() {
      const users = this.activeTypingUsers();
      if (users.length === 0) return '';
      const first = window.chatUserName(users[0]);
      if (users.length === 1) return interpolate(gettext('%(name)s is typing'), { name: first }, true);
      if (users.length === 2) {
        return interpolate(
          gettext('%(name)s and %(other)s are typing'),
          { name: first, other: window.chatUserName(users[1]) },
          true,
        );
      }
      const count = users.length - 1;
      return interpolate(
        ngettext('%(name)s and %(count)s other are typing', '%(name)s and %(count)s others are typing', count),
        { name: first, count },
        true,
      );
    },
  };
};
