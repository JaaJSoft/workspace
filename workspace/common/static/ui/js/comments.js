// ── Shared comments component ──────────────────────────────
// Backs the comment thread UI (files properties panel, task panel).
// `urls` names the three endpoints of a thread: `list` (the collection, a
// bare array that may be paged), `item` (one comment is at `${item}/<uuid>`)
// and `mentions` (the users who can be mentioned).
// Pair with the "ui/partials/comments.html" template partial.

window.commentsComponent = function commentsComponent(urls, currentUserId, canComment) {
  const PAGE = 200;
  return {
    urls,
    currentUserId,
    canComment,
    comments: [],
    mentionUsers: [],
    mentionUsersAsked: false,
    loading: true,
    newBody: '',
    sending: false,
    editingId: null,
    editBody: '',
    composerFocused: false,
    mentionActive: false,
    mentionQuery: '',
    mentionResults: [],
    mentionHighlight: -1,
    mentionStartPos: -1,
    mentionField: 'new',
    mentionEl: null,

    async init() {
      this.$watch('composerFocused', (focused) => {
        if (focused) this.loadMentionUsers();
      });
      await this.loadComments();
    },

    // Text a re-render of the thread would throw away.
    hasDraft() {
      return this.newBody.trim() !== '' || this.editingId !== null;
    },

    _url(commentUuid) {
      return commentUuid ? `${this.urls.item}/${commentUuid}` : this.urls.list;
    },

    // Every page of the thread, or nothing: half a thread would read as the
    // whole of it.
    async _fetchComments() {
      const comments = [];
      for (let offset = 0; ; offset += PAGE) {
        const resp = await fetch(`${this._url()}?limit=${PAGE}&offset=${offset}`, {
          credentials: 'same-origin',
        });
        if (!resp.ok) return null;
        comments.push(...(await resp.json()));
        if (resp.headers.get('X-Has-More') !== 'true') return comments;
      }
    },

    async loadComments() {
      this.loading = true;
      try {
        const comments = await this._fetchComments();
        if (comments) this.comments = comments;
      } catch (e) { /* ignore */ }
      this.loading = false;
    },

    // Who can be mentioned changes with who has access, not with the thread:
    // asked once, the first time someone writes. A page re-renders its thread
    // after each of its own saves (the task panel), and most never write.
    async loadMentionUsers() {
      if (this.mentionUsersAsked || !this.urls.mentions) return;
      this.mentionUsersAsked = true;
      try {
        const resp = await fetch(this.urls.mentions, { credentials: 'same-origin' });
        if (resp.ok) this.mentionUsers = await resp.json();
        else this.mentionUsersAsked = false;
      } catch (e) {
        // The composer works without the autocomplete; the next try asks again.
        this.mentionUsersAsked = false;
      }
      // An @ typed while the list was on its way offers it now.
      if (this.mentionActive) this.filterMentionResults();
    },

    async addComment() {
      if (!this.canComment || !this.newBody.trim() || this.sending) return;
      this.sending = true;
      try {
        const resp = await fetch(this._url(), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: JSON.stringify({ body: this.newBody.trim() }),
        });
        if (resp.ok) {
          this.newBody = '';
          if (this.$refs.composer) {
            this.$refs.composer.style.height = '';
            this.$refs.composer.blur();
          }
          await this.loadComments();
        }
      } catch (e) { /* ignore */ }
      this.sending = false;
    },

    autoGrow(el) {
      el.style.height = 'auto';
      // scrollHeight excludes borders (border-box), hence the offset delta.
      el.style.height = `${el.scrollHeight + el.offsetHeight - el.clientHeight}px`;
    },

    startEdit(comment) {
      this.editingId = comment.uuid;
      this.editBody = comment.body;
    },

    cancelEdit() {
      this.editingId = null;
      this.editBody = '';
    },

    async saveEdit(commentUuid) {
      if (!this.canComment || !this.editBody.trim()) return;
      try {
        const resp = await fetch(this._url(commentUuid), {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: JSON.stringify({ body: this.editBody.trim() }),
        });
        if (resp.ok) {
          this.editingId = null;
          this.editBody = '';
          await this.loadComments();
        }
      } catch (e) { /* ignore */ }
    },

    async deleteComment(commentUuid) {
      if (!this.canComment) return;
      try {
        const resp = await fetch(this._url(commentUuid), {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          await this.loadComments();
        }
      } catch (e) { /* ignore */ }
    },

    // ── Mention autocomplete (composer + edit textareas) ─────
    handleMentionInput(el, field) {
      const pos = el.selectionStart;
      const text = el.value.substring(0, pos);
      // A mention starts at the beginning of the text or after whitespace, and
      // spans Django's username charset so typing a dotted name keeps filtering.
      const match = text.match(/(?:^|\s)@([\w.@+-]*)$/);
      if (match) {
        this.loadMentionUsers();
        this.mentionActive = true;
        this.mentionField = field;
        this.mentionEl = el;
        this.mentionQuery = match[1].toLowerCase();
        this.mentionStartPos = pos - match[1].length - 1;
        this.filterMentionResults();
      } else {
        this.closeMentionDropdown();
      }
    },

    filterMentionResults() {
      const q = this.mentionQuery;
      const results = [];
      for (const u of this.mentionUsers) {
        if (u.id === this.currentUserId) continue;
        const searchStr = `${u.username} ${u.first_name || ''} ${u.last_name || ''}`.toLowerCase();
        if (!q || searchStr.includes(q)) results.push(u);
      }
      this.mentionResults = results.slice(0, 8);
      this.mentionHighlight = this.mentionResults.length > 0 ? 0 : -1;
    },

    handleMentionKeydown(e) {
      if (!this.mentionActive || this.mentionResults.length === 0) return;
      // Ctrl/meta+enter keeps its submit meaning even with the dropdown open.
      if (e.ctrlKey || e.metaKey) return;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        this.mentionHighlight = (this.mentionHighlight + 1) % this.mentionResults.length;
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        this.mentionHighlight = this.mentionHighlight <= 0
          ? this.mentionResults.length - 1
          : this.mentionHighlight - 1;
      } else if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        if (this.mentionHighlight >= 0) {
          this.insertMention(this.mentionResults[this.mentionHighlight]);
        }
      }
    },

    insertMention(user) {
      const el = this.mentionEl;
      const field = this.mentionField;
      const value = field === 'edit' ? this.editBody : this.newBody;
      const caret = el ? el.selectionStart : value.length;
      const before = value.substring(0, this.mentionStartPos);
      const after = value.substring(caret);
      const mention = `@${user.username} `;
      const next = before + mention + after;
      if (field === 'edit') {
        this.editBody = next;
      } else {
        this.newBody = next;
      }
      this.closeMentionDropdown();
      if (el && typeof this.$nextTick === 'function') {
        this.$nextTick(() => {
          const newPos = before.length + mention.length;
          el.setSelectionRange(newPos, newPos);
          el.focus();
        });
      }
    },

    closeMentionDropdown() {
      this.mentionActive = false;
      this.mentionQuery = '';
      this.mentionResults = [];
      this.mentionHighlight = -1;
      this.mentionStartPos = -1;
      this.mentionEl = null;
    },
  };
};
