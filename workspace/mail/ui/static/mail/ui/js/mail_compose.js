// Mail compose: open / close / send / draft, reply / replyAll / forward,
// recipient tag input + autocomplete, attachment files, draft persistence
// (server + localStorage).
window.mailComposeMixin = function mailComposeMixin() {
  return {
    // ----- Compose -----
    // Bumped by every compose that starts: a reply still loading opens only
    // if nothing else was started while it loaded.
    _composeSession: 0,
    // Browser copies of the messages being sent: not offered to restore.
    _sendingCopies: [],
    // Drafts whose news came before the page could act on it.
    _earlyDraftNews: new Set(),

    async showCompose(defaults = {}) {
      const session = ++this._composeSession;
      let restored = false;
      this.compose = { ..._defaultCompose(), ...defaults };
      this.clearAttachments();
      // Normalize to/cc/bcc to arrays
      this.compose.to = _parseEmails(this.compose.to);
      this.compose.cc = _parseEmails(this.compose.cc);
      this.compose.bcc = _parseEmails(this.compose.bcc);
      if (this.accounts.length > 0 && !this.compose.account) {
        this.compose.account = this.accounts[0].uuid;
      }
      this.showCcBcc = !!(this.compose.cc.length || this.compose.bcc.length);

      // If no defaults (fresh compose), check localStorage for a saved draft
      if (!defaults.replaces && (!defaults.to || (Array.isArray(defaults.to) && !defaults.to.length)) && !defaults.subject && !defaults.body) {
        // Drops the copies that reached the Drafts folder since.
        await this.settleDraftCopies({ quiet: true });
        if (session !== this._composeSession) return;
        const saved = this._getLocalStorageDraft();
        if (saved && this._hasComposeContent(saved)) {
          const restore = await AppDialog.confirm({
            title: gettext('Restore draft'),
            message: gettext('You have an unsaved draft. Would you like to restore it?'),
            okLabel: gettext('Restore'),
            cancelLabel: gettext('Discard'),
            icon: 'file-edit',
            iconClass: 'bg-info/10 text-info',
          });
          if (restore) {
            this.compose.to = _parseEmails(saved.to);
            this.compose.cc = _parseEmails(saved.cc);
            this.compose.bcc = _parseEmails(saved.bcc);
            this.compose.subject = saved.subject || '';
            this.compose.body = saved.body || '';
            this.compose.replaces = saved.replaces || null;
            this.compose.draft = saved.draft || null;
            this.compose.draft_account = saved.draft_account || null;
            this.compose.is_reply = saved.is_reply || false;
            this.compose.in_reply_to = saved.in_reply_to || null;
            this.compose._sigBlock = saved._sigBlock || '';
            this.compose._copyId = saved._copyId;
            this.compose.mail_attachments = saved.mail_attachments || [];
            if (saved.account) this.compose.account = saved.account;
            if (saved.cc?.length || saved.bcc?.length) this.showCcBcc = true;
            restored = true;
          } else {
            this._clearLocalStorageDraft(saved);
          }
        }
      }

      // Pre-insert the active account's signature, but never on a restored
      // draft (the saved body already contains its signature) nor on a body
      // the server built, which comes signed with its block in _sigBlock.
      if (!restored && defaults._sigBlock === undefined) {
        const acc = this.accounts.find(a => a.uuid === this.compose.account);
        const r = window.mailSignature.applySignature(this.compose.body, acc && acc.signature);
        this.compose.body = r.body;
        this.compose._sigBlock = r.block;
      }

      this.compose._openedBlank = !this._hasComposeContent();
      document.getElementById('mail-compose-dialog').showModal();
    },

    async closeCompose() {
      // Escape leaves the focus in the field, so no blur has added what was
      // typed there.
      this._commitPendingRecipients();
      const closing = this.compose;
      if (closing.closing) return;
      closing.closing = true;
      if (closing._saveTimer) clearTimeout(closing._saveTimer);
      // A save already out stores what the composer held when it started.
      if (closing.saving && !closing.sending) await closing._savePromise;
      let stored = true;
      if (!this._hasComposeContent(closing)) {
        this._clearLocalStorageDraft(closing);
        // Emptied: the server still holds the text that was taken out. A
        // stored draft that opened blank may hold what the composer does not
        // show, and was not emptied here.
        if (!closing.sending && (closing.draft || !closing._openedBlank)) {
          await this._deleteDraft(closing);
        }
      } else if (!closing.sending) {
        stored = await this._saveDraft(closing);
      }
      if (closing._discarded) return;
      if (closing.sending) {
        // sendEmail takes over: it saves the draft if the send fails. The
        // copy is for a page that does not live until then.
        this._saveComposeToLocalStorage(closing);
      } else if (!stored) {
        const kept = this._saveComposeToLocalStorage(closing);
        if (!kept && this.compose === closing) {
          closing.error = closing.save_error;
          closing.closing = false;
          return;
        }
        this._reportKept(closing.save_error, { stored, kept });
      }
      // The browser closes the dialog by itself on a second Escape: another
      // message may have been started while the save was out.
      if (this.compose !== closing) return;
      document.getElementById('mail-compose-dialog').close();
      this.compose = _defaultCompose();
      this.clearAttachments();
    },

    // Drops what was written: nothing is saved, and a draft an earlier
    // autosave already stored on the server is deleted.
    async discardCompose() {
      const discarded = this.compose;
      discarded._discarded = true;
      if (discarded._saveTimer) clearTimeout(discarded._saveTimer);
      document.getElementById('mail-compose-dialog').close();
      this.compose = _defaultCompose();
      this.clearAttachments();
      // An autosave still in flight would store the draft after this point.
      if (discarded._savePromise) await discarded._savePromise;
      this._clearLocalStorageDraft(discarded);
      await this._deleteDraft(discarded);
    },

    onComposeAccountChange() {
      const acc = this.accounts.find(a => a.uuid === this.compose.account);
      const r = window.mailSignature.swapSignature(
        this.compose.body, this.compose._sigBlock, acc && acc.signature);
      this.compose.body = r.body;
      this.compose._sigBlock = r.block;
    },

    // Reply, reply all and forward are built by the server
    // (services/compose.py), the same builder the assistant drafts with, so
    // every entry point gets the full message whatever object it holds: the
    // open message, or a list row from the context menu.
    replyTo(msg) {
      return this._composeFrom(msg, 'reply');
    },

    replyAll(msg) {
      return this._composeFrom(msg, 'reply_all');
    },

    forwardMessage(msg) {
      return this._composeFrom(msg, 'forward');
    },

    // Goes on with a draft of the Drafts folder, whoever wrote it: saving
    // replaces it, sending deletes it.
    editDraft(msg) {
      return this._composeFrom(msg, 'draft');
    },

    async _composeFrom(msg, mode) {
      const session = ++this._composeSession;
      let prefill = null;
      let failure = gettext('Could not open the message');
      try {
        const res = await this._fetch(
          `/api/v1/mail/messages/${msg.uuid}/compose?mode=${mode}`);
        if (res.ok) prefill = await res.json();
        else failure = await window.apiErrorFrom(res, failure);
      } catch (e) {}
      if (session !== this._composeSession) return;
      if (!prefill) {
        AppAlert.error(failure);
        return;
      }
      await this.showCompose({
        to: prefill.to,
        cc: prefill.cc,
        bcc: prefill.bcc,
        subject: prefill.subject,
        body: prefill.body_text,
        _sigBlock: prefill.signature_block,
        account: prefill.account.uuid,
        is_reply: true,
        in_reply_to: prefill.in_reply_to,
        mail_attachments: prefill.attachments,
        replaces: prefill.replaces,
      });
      // A resumed draft is already stored as it opens: closing it untouched
      // must not write it again.
      if (prefill.replaces) this.compose._savedFingerprint = this._composeFingerprint(this.compose);
    },

    removeMailAttachment(idx) {
      this.compose.mail_attachments.splice(idx, 1);
    },

    // ----- Tag input helpers -----
    _tagInput: { to: '', cc: '', bcc: '' },

    addTag(field, value) {
      const v = (value || '').trim();
      if (!v) return;
      if (!this.compose[field].includes(v)) {
        this.compose[field].push(v);
      }
      this._tagInput[field] = '';
      this._acClose();
    },

    // Adds the addresses typed in the fields and not turned into tags yet.
    _commitPendingRecipients() {
      for (const field of ['to', 'cc', 'bcc']) {
        if (this._tagInput[field]) this.addTag(field, this._tagInput[field]);
      }
    },

    removeTag(field, index) {
      this.compose[field].splice(index, 1);
    },

    handleTagKeydown(event, field) {
      const val = this._tagInput[field];

      // Autocomplete navigation
      if (this._acIsOpen(field)) {
        if (event.key === 'ArrowDown') {
          event.preventDefault();
          this._autocomplete.highlight = Math.min(this._autocomplete.highlight + 1, this._autocomplete.results.length - 1);
          return;
        }
        if (event.key === 'ArrowUp') {
          event.preventDefault();
          this._autocomplete.highlight = Math.max(this._autocomplete.highlight - 1, -1);
          return;
        }
        if (event.key === 'Enter' && this._autocomplete.highlight >= 0) {
          event.preventDefault();
          this._acSelect(this._autocomplete.results[this._autocomplete.highlight], field);
          return;
        }
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          this._acClose();
          return;
        }
      }

      if ((event.key === 'Enter' || event.key === ',' || event.key === ';' || event.key === 'Tab') && val.trim()) {
        event.preventDefault();
        this.addTag(field, val);
      } else if (event.key === 'Backspace' && !val && this.compose[field].length) {
        this.compose[field].pop();
      }
    },

    handleTagPaste(event, field) {
      event.preventDefault();
      const text = (event.clipboardData || window.clipboardData).getData('text');
      const emails = _parseEmails(text);
      for (const e of emails) this.addTag(field, e);
    },

    // ----- Autocomplete -----
    _acSearch(field) {
      if (this._autocomplete._timer) clearTimeout(this._autocomplete._timer);
      const q = (this._tagInput[field] || '').trim();
      if (q.length < 2) {
        this._acClose();
        return;
      }
      this._autocomplete.field = field;
      // Bump the request token so an in-flight fetch from a previous keystroke
      // can detect it has been superseded and skip its state writes. Without
      // this, a slow response for "ab" can clobber the results displayed for
      // "abcd" if it resolves after the newer request.
      const token = ++this._autocomplete._requestId;
      const isCurrent = () => token === this._autocomplete._requestId;
      this._autocomplete._timer = setTimeout(async () => {
        if (!isCurrent()) return;
        this._autocomplete.loading = true;
        try {
          let url = `/api/v1/mail/recipients?q=${encodeURIComponent(q)}`;
          if (this.compose.account) url += `&account=${this.compose.account}`;
          const res = await this._fetch(url);
          if (!isCurrent()) return;
          if (res.ok) {
            const data = await res.json();
            if (!isCurrent()) return;
            const existing = new Set([
              ...this.compose.to, ...this.compose.cc, ...this.compose.bcc,
            ].map(e => e.toLowerCase()));
            this._autocomplete.results = _recipientRows(data, existing);
            this._autocomplete.highlight = -1;
            this._autocomplete.show = this._autocomplete.results.length > 0;
          }
        } catch (e) {
          if (!isCurrent()) return;
          this._autocomplete.show = false;
        }
        if (isCurrent()) this._autocomplete.loading = false;
      }, 300);
    },

    _acClose() {
      if (this._autocomplete._timer) clearTimeout(this._autocomplete._timer);
      // Mutate fields instead of reassigning the object so _requestId keeps
      // monotonically increasing - any in-flight fetch from before the close
      // will see a higher current id and bail out.
      this._autocomplete.results = [];
      this._autocomplete.highlight = -1;
      this._autocomplete.show = false;
      this._autocomplete.loading = false;
      this._autocomplete.field = null;
      this._autocomplete._timer = null;
      this._autocomplete._requestId = (this._autocomplete._requestId || 0) + 1;
    },

    _acSelect(row, field) {
      const f = field || this._autocomplete.field;
      if (f) this.addTag(f, row.email);
    },

    _acSectionLabel(kind) {
      return {
        person: gettext('Contacts'),
        account: gettext('Directory'),
        history: pgettext('recipient suggestions from past mail', 'Recent'),
      }[kind];
    },

    // Promote a directory account or a history correspondent to a person, or
    // find the one that already carries it. The row stays where it is and
    // links to that person from then on.
    async _acAddToContacts(row) {
      if (row.person_uuid || row.promoting) return;
      row.promoting = true;
      const body = row.kind === 'account'
        ? { user: row.user_id }
        : { email: row.email, name: row.name };
      try {
        const res = await this._fetch('/api/v1/people/promote', { method: 'POST', body });
        if (!res.ok) {
          AppAlert.error(await window.apiErrorFrom(res, gettext('Could not add to contacts')));
          return;
        }
        const person = await res.json();
        row.person_uuid = person.uuid;
        const open = [{ label: gettext('Open'), onClick: () => window.open(this._acPersonUrl(row), '_blank', 'noopener') }];
        if (res.status === 201) {
          AppAlert.success(interpolate(gettext('%(name)s added to contacts'), { name: person.display_name }, true), { actions: open });
        } else {
          AppAlert.info(interpolate(gettext('%(name)s is already in your contacts'), { name: person.display_name }, true), { actions: open });
        }
      } catch (e) {
        AppAlert.error(gettext('Could not add to contacts'));
      } finally {
        row.promoting = false;
      }
    },

    _acPersonUrl(row) {
      return `/people?person=${row.kind === 'person' ? row.uuid : row.person_uuid}`;
    },

    _acIsOpen(field) {
      return this._autocomplete.show && this._autocomplete.field === field;
    },

    async sendEmail() {
      this._commitPendingRecipients();

      if (!this.compose.to.length) {
        this.compose.error = gettext('Please add at least one recipient');
        return;
      }

      // The dialog stays usable while the send is pending: what follows the
      // await acts on this composer, never on one opened in the meantime.
      const sent = this.compose;
      sent.sending = true;
      sent.error = '';
      const copyId = this._localCopyId(sent);
      this._sendingCopies.push(copyId);

      const formData = new FormData();
      formData.append('account', sent.account);
      formData.append('subject', sent.subject);
      formData.append('body_text', sent.body);
      if (sent.in_reply_to) {
        formData.append('in_reply_to', sent.in_reply_to);
      }
      for (const addr of sent.to) formData.append('to', addr);
      for (const addr of sent.cc) formData.append('cc', addr);
      for (const addr of sent.bcc) formData.append('bcc', addr);
      this.appendAttachmentsTo(formData, 'file', 'files');

      try {
        // A save still out starts the draft the send deletes once it has
        // landed.
        if (sent._savePromise) await sent._savePromise;
        for (const a of sent.mail_attachments) formData.append('attachments', a.uuid);

        const res = await this._fetch('/api/v1/mail/messages/send', {
          method: 'POST',
          body: formData,
        });

        if (res.ok) {
          if (sent._saveTimer) clearTimeout(sent._saveTimer);
          // The server flags the message answered when it is one of the
          // sending account: a parent of another account is not answered.
          const answered = (m) => m && m.uuid === sent.in_reply_to
            && m.account?.uuid === sent.account;
          const listMsg = this.messages.find(answered);
          if (listMsg) listMsg.is_answered = true;
          if (answered(this.messageDetail)) this.messageDetail.is_answered = true;
          this._clearLocalStorageDraft(sent);
          if (this.compose === sent) {
            document.getElementById('mail-compose-dialog').close();
            this.compose = _defaultCompose();
            this.clearAttachments();
          }
          this._deleteDraft(sent);
        } else {
          sent.error = await window.apiErrorFrom(res, gettext('Failed to send email'));
        }
      } catch (e) {
        // Network failure (offline, DNS, CORS, abort) - fetch rejects without
        // ever touching res.ok. Without this catch, sending=true would stick
        // and lock the dialog spinner indefinitely.
        sent.error = gettext('Failed to send email');
      } finally {
        sent.sending = false;
      }
      if (sent.error && this.compose !== sent && !sent._discarded) {
        await this._keepUnsent(sent);
      }
      this._sendingCopies = this._sendingCopies.filter(id => id !== copyId);
      this._catchUpOnDraft(sent.draft);
    },

    // The send of a composer closed since failed: its dialog is not there to
    // say so, nor to hold the message.
    async _keepUnsent(sent) {
      const stored = await this._saveDraft(sent);
      const kept = stored || this._saveComposeToLocalStorage(sent);
      this._reportKept(sent.error, { stored, kept });
    },

    // What went wrong with a message no longer on screen, and where to find
    // it. Stays until dismissed: it may appear behind another composer.
    _reportKept(problem, { stored = false, kept = false, retried = false }) {
      let where = '';
      if (retried) where = gettext('Your message will be saved to your drafts once the server answers.');
      else if (stored) where = gettext('Your message is being saved to your drafts.');
      else if (kept) where = gettext('Your message is kept in this browser. Start a new one to restore it.');
      if (where) AppAlert.error(where, { title: problem, duration: 0 });
      else AppAlert.error(problem, { duration: 0 });
    },

    // ----- Drafts -----
    // The signature a new message opens with is not something written.
    _hasComposeContent(c = this.compose) {
      return !!(c.to.length || c.cc.length || c.bcc.length || c.subject
        || (c.body && c.body !== c._sigBlock) || c.mail_attachments.length);
    },

    _scheduleDraftSave() {
      const draft = this.compose;
      if (draft._saveTimer) clearTimeout(draft._saveTimer);
      // Closing saves by itself: a timer set meanwhile would outlive the
      // composer, and store again a message restored and sent since.
      if (draft.closing || !this._hasComposeContent(draft)) return;
      draft._saveTimer = setTimeout(() => this._saveDraft(draft), 30000);
    },

    // Bound to the compose it started from: the dialog may be closed or
    // discarded, and this.compose replaced, before the server answers.
    // Resolves to false when the server does not hold the draft.
    _saveDraft(draft = this.compose) {
      if (draft.saving || draft.sending) return draft._savePromise || Promise.resolve(false);
      if (draft._discarded || !this._hasComposeContent(draft)) return Promise.resolve(true);
      if (this._isOnServer(draft)) {
        draft.save_error = '';
        return Promise.resolve(true);
      }

      draft.saving = true;
      draft._savePromise = this._writeDraft(draft).finally(() => {
        draft.saving = false;
        this._catchUpOnDraft(draft.draft);
      });
      return draft._savePromise;
    },

    // What a draft save stores: unchanged since the last one, there is
    // nothing to write.
    _composeFingerprint(draft, attachmentUuids = draft.mail_attachments.map(a => a.uuid)) {
      return JSON.stringify([
        draft.account, draft.to, draft.cc, draft.bcc, draft.subject, draft.body,
        draft.in_reply_to, attachmentUuids,
      ]);
    },

    _isOnServer(draft) {
      return draft._savedFingerprint === this._composeFingerprint(draft);
    },

    async _writeDraft(draft) {
      // What this save stores, as it was when it started: the composer stays
      // editable while the request is out.
      const content = {
        account: draft.account,
        to: [...draft.to],
        cc: [...draft.cc],
        bcc: [...draft.bcc],
        subject: draft.subject,
        body: draft.body,
        in_reply_to: draft.in_reply_to,
      };
      const sentAttachments = draft.mail_attachments.map(a => a.uuid);
      const payload = {
        account: content.account,
        to: content.to,
        cc: content.cc,
        bcc: content.bcc,
        subject: content.subject,
        body_text: content.body,
        attachments: sentAttachments,
      };
      if (content.in_reply_to) payload.in_reply_to = content.in_reply_to;
      // A draft stays on the account it was started on: one moved to another
      // account starts another draft there, and the server deletes the first
      // once the new one is in its Drafts folder.
      const moved = draft.draft && draft.draft_account !== content.account
        ? draft.draft
        : null;

      let stored = false;
      try {
        let res = null;
        if (draft.draft && !moved) {
          res = await this._fetch(`/api/v1/mail/drafts/${draft.draft}`, {
            method: 'PUT',
            body: payload,
          });
          // Deleted meanwhile, from another tab: this save starts another.
          if (res.status === 404) res = null;
        }
        if (!res) {
          if (draft.replaces && !moved) payload.replaces = draft.replaces;
          if (moved) payload.supersedes = moved;
          res = await this._fetch('/api/v1/mail/drafts', {
            method: 'POST',
            body: payload,
          });
        }

        if (res.ok) {
          // The save is under way on the server: the copy it leaves in the
          // Drafts folder replaces the one the reader may still show.
          const data = await res.json();
          if (data.copy) this._closeDraftReader(data.copy.uuid);
          draft.draft = data.uuid;
          draft.draft_account = content.account;
          draft.replaces = null;
          draft.last_saved = Date.now();
          draft._savedFingerprint = this._composeFingerprint(content, sentAttachments);
          draft.save_error = '';
          stored = true;
        } else {
          draft.save_error = await window.apiErrorFrom(res, gettext('Draft not saved'));
        }
      } catch (e) {
        draft.save_error = gettext('Draft not saved');
      }

      // Kept in the browser too: the server only queued it for the mailbox.
      this._saveComposeToLocalStorage(draft);
      return stored;
    },

    // ----- Outcome of a queued save -----
    // Asks the server what became of a save it accepted, on its news
    // (`mail.draft.saved`, `mail.draft.save_failed`) or when they may have
    // been missed. In the mailbox, the browser copy has done its time. Not
    // there, the open composer says so, or an alert when it is closed.
    async settleDraft(uuid, { quiet = false } = {}) {
      const acceptedCopy = () => this._ownCopies().find(c => c.accepted && c.draft === uuid);
      const copy = acceptedCopy();
      const open = this.compose.draft === uuid ? this.compose : null;
      if (open?.saving || (!copy && !open) || this._sendingCopies.includes(copy?._copyId)) {
        this._earlyDraftNews.add(uuid);
        return;
      }
      const accepted = open?._savedFingerprint;
      let draft = null;
      try {
        const res = await this._fetch(`/api/v1/mail/drafts/${uuid}`);
        if (res.ok) draft = await res.json();
        // Sent or discarded since, from another page.
        else if (res.status !== 404) return;
      } catch (e) { return; }

      const current = acceptedCopy();
      const unchanged = copy && current?._copyId === copy._copyId && current.saved_at === copy.saved_at;
      if (!draft || draft.status === 'completed' || draft.failure === 'incomplete') {
        if (unchanged) this._clearLocalStorageDraft(copy);
        // A new attempt of the save reported below landed.
        if (open?._refusal && open.save_error === open._refusal.error) {
          open.save_error = '';
          open._savedFingerprint = open._refusal.fingerprint;
        }
        return;
      }
      if (draft.status !== 'failed') return;
      if (open && this.compose === open) {
        if (open.saving || open._savedFingerprint !== accepted) return;
        if (accepted) open._refusal = { error: draft.error, fingerprint: accepted };
        open.save_error = draft.error;
        // Closing saves again, unchanged or not.
        open._savedFingerprint = null;
        return;
      }
      if (!unchanged || copy.reported) return;
      this._storeCopy({ ...copy, reported: true });
      if (!quiet) this._reportKept(draft.error, { kept: true, retried: draft.failure === 'unreachable' });
    },

    async settleDraftCopies(options) {
      const drafts = new Set(this._ownCopies().filter(c => c.accepted).map(c => c.draft));
      await Promise.all([...drafts].map(uuid => this.settleDraft(uuid, options)));
    },

    _catchUpOnDraft(uuid) {
      if (this._earlyDraftNews.delete(uuid)) this.settleDraft(uuid);
    },

    // The reader still shows a draft that a save or a send has deleted.
    _closeDraftReader(draftId) {
      if (this.messageDetail?.uuid === draftId && typeof this.closeMessage === 'function') {
        this.closeMessage();
      }
    },

    // ----- Copies kept in the browser -----
    // One per message, until it is in the Drafts folder, sent or discarded, or
    // its restore refused.
    _localCopyId(draft) {
      if (!draft._copyId) draft._copyId = newUuid();
      return draft._copyId;
    },

    _localCopies() {
      try {
        const copies = JSON.parse(localStorage.getItem('mail_compose_draft'));
        return Array.isArray(copies) ? copies : [];
      } catch (e) { return []; }
    },

    // The browser may be shared: a copy written from an account that is not
    // this user's is left for its owner.
    _ownCopies() {
      return this._localCopies().filter(c => !c.account || this.accounts.some(a => a.uuid === c.account));
    },

    // Without what another composer had saved of the same draft, opened twice
    // from the Drafts folder: the server holds one version of it.
    _otherCopies(draft) {
      const id = this._localCopyId(draft);
      return this._localCopies().filter(c => c._copyId !== id
        && !(draft.draft && c.accepted && c.draft === draft.draft));
    },

    // False when the browser refuses it (storage full or blocked).
    _saveComposeToLocalStorage(draft = this.compose) {
      return this._storeCopy({
        _copyId: this._localCopyId(draft),
        // The server took it, and has yet to say it reached the mailbox.
        accepted: this._isOnServer(draft),
        account: draft.account,
        to: draft.to,
        cc: draft.cc,
        bcc: draft.bcc,
        subject: draft.subject,
        body: draft.body,
        replaces: draft.replaces,
        draft: draft.draft,
        draft_account: draft.draft_account,
        is_reply: draft.is_reply,
        in_reply_to: draft.in_reply_to,
        _sigBlock: draft._sigBlock,
        mail_attachments: draft.mail_attachments,
        saved_at: Date.now(),
      });
    },

    _storeCopy(copy) {
      try {
        localStorage.setItem('mail_compose_draft',
          JSON.stringify([...this._otherCopies(copy), copy]));
        return true;
      } catch (e) { return false; }
    },

    _clearLocalStorageDraft(draft) {
      const copies = this._otherCopies(draft);
      try {
        if (copies.length) localStorage.setItem('mail_compose_draft', JSON.stringify(copies));
        else localStorage.removeItem('mail_compose_draft');
      } catch (e) {}
    },

    // The last copy to offer.
    _getLocalStorageDraft() {
      return this._ownCopies().filter(c => !this._sendingCopies.includes(c._copyId)).pop() || null;
    },

    async _refreshDraftsFolderCounts(composeUuid = this.compose?.account) {
      // Refresh the Drafts folder of the account the draft was saved to, not
      // the first account that happens to have a Drafts folder. Otherwise a
      // user composing on a non-default account would see the badge update on
      // the wrong account and a stale badge on the right one.
      if (!composeUuid) return;
      const flds = this.folders[composeUuid] || [];
      const draftsFolder = flds.find(f => f.type === 'drafts');
      if (!draftsFolder) return;
      await this.loadFolders(composeUuid);
      if (this.selectedFolder?.uuid === draftsFolder.uuid) {
        await this.loadMessages();
      }
    },

    // Deletes the draft a compose holds on the server: the one its saves
    // started, or the stored draft it resumed and never saved again.
    async _deleteDraft({ draft, draft_account, replaces, account }) {
      if (!draft && !replaces) return;
      if (replaces) this._closeDraftReader(replaces);
      try {
        let uuid = draft;
        if (!uuid) {
          const res = await this._fetch('/api/v1/mail/drafts', {
            method: 'POST',
            body: { replaces },
          });
          if (!res.ok) return;
          uuid = (await res.json()).uuid;
        }
        await this._fetch(`/api/v1/mail/drafts/${uuid}`, { method: 'DELETE' });
        this._refreshDraftsFolderCounts(draft ? draft_account : account);
      } catch (e) {}
    },
  };
};
