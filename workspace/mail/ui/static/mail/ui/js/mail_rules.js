// Mail rules: list view, open dialog, load/toggle/delete.
// Form-side methods (mode switching, payload building, save) live in
// mail_rules_form.js. State is shared on the root mailApp object
// (rulesAccount, rulesList, rulesEditing, rulesForm).
window.mailRulesMixin = function mailRulesMixin() {
  return {
    async showRules(account) {
      this.rulesAccount = account;
      this.rulesEditing = null;
      this.rulesCancelApply();
      this.rulesList = [];
      this.rulesSearch = '';

      const loads = [];
      if (!this.folders[account.uuid]) loads.push(this.loadFolders(account.uuid));
      if (!this.labelsLoaded) loads.push(this.fetchLabels());
      await Promise.all(loads);

      await this._loadRules();
      document.getElementById('mail-rules-dialog').showModal();
    },

    // Open the rules dialog and pre-fill the form with a "from = sender"
    // condition derived from the given message. The account is resolved
    // from msg.account so the new rule is created on the right account.
    async openRuleFromMessage(msg) {
      if (!msg) return;
      const email = (msg.from_address && msg.from_address.email) || '';
      if (!email) return;
      const account = this.accounts.find(a => a.uuid === msg.account.uuid);
      if (!account) return;

      await this.showRules(account);
      this.rulesOpenForm();
      // Force simple mode: a single leaf condition + single action is
      // exactly what the simple form supports, so this stays editable
      // without dropping the user into raw JSON.
      this.rulesForm.mode = 'simple';
      this.rulesForm.simpleCondition = { field: 'from', op: 'equals', value: email };
      const senderName = (msg.from_address && msg.from_address.name) || email;
      this.rulesEditing.name = interpolate(gettext('From %(sender)s'), { sender: senderName }, true);
    },

    async _loadRules() {
      if (!this.rulesAccount) return;
      const resp = await fetch(`/api/v1/mail/rules?account=${this.rulesAccount.uuid}`);
      if (resp.ok) this.rulesList = await resp.json();
    },

    rulesToggleCompact() {
      window.updateMailPref('rulesCompact', !this.mailPrefs.rulesCompact);
    },

    filteredRulesList() {
      const q = (this.rulesSearch || '').trim().toLowerCase();
      if (!q) return this.rulesList;
      return this.rulesList.filter(r => {
        if ((r.name || '').toLowerCase().includes(q)) return true;
        // Also match on action types so users can find "all delete rules"
        // by typing 'delete', etc.
        const types = (r.actions || []).flatMap(a => [
          (a.type || '').toLowerCase(),
          this.rulesActionLabel(a.type).toLowerCase(),
        ]);
        return types.some(t => t.includes(q));
      });
    },

    rulesLabels() {
      return this.labels;
    },

    rulesAccountFolders() {
      // Same order as the sidebar (and `_depth` for indentation) so the apply
      // and move-to-folder dropdowns match the folder tree the user knows.
      return this.flatFolderOptions(this.rulesAccount?.uuid);
    },

    rulesActionLabel(type) {
      return {
        mark_read: gettext('Mark as read'),
        mark_unread: gettext('Mark as unread'),
        star: gettext('Star'),
        unstar: gettext('Unstar'),
        add_label: gettext('Add label'),
        remove_label: gettext('Remove label'),
        move_to_folder: gettext('Move to folder'),
        delete: gettext('Move to trash'),
      }[type] || type || '';
    },

    rulesDescribe(rule) {
      const actions = (rule.actions || []).map(a => this.rulesActionLabel(a.type)).join(', ');
      const condCount = this._rulesCountLeaves(rule.conditions);
      return interpolate(
        ngettext('%(count)s condition -> %(actions)s', '%(count)s conditions -> %(actions)s', condCount),
        { count: condCount, actions: actions || gettext('no actions') },
        true,
      );
    },

    _rulesCountLeaves(node) {
      if (!node || typeof node !== 'object') return 0;
      if (node.type === 'all' || node.type === 'any') {
        return (node.conditions || []).reduce((n, c) => n + this._rulesCountLeaves(c), 0);
      }
      return 1;
    },

    async rulesToggle(rule, enabled) {
      const previous = rule.is_enabled;
      rule.is_enabled = enabled;  // optimistic
      const resp = await fetch(`/api/v1/mail/rules/${rule.uuid}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
        body: JSON.stringify({ is_enabled: enabled }),
      });
      if (!resp.ok) {
        rule.is_enabled = previous;  // revert
      }
    },

    async rulesMove(rule, delta) {
      // The whole order of the account, as the list shows it: older rules
      // may all carry position 0, and naming every rule renumbers them.
      const idx = this.rulesList.findIndex(r => r.uuid === rule.uuid);
      const target = idx + delta;
      if (idx === -1 || target < 0 || target >= this.rulesList.length) return;
      const uuids = this.rulesList.map(r => r.uuid);
      uuids.splice(target, 0, uuids.splice(idx, 1)[0]);
      const resp = await fetch('/api/v1/mail/rules/reorder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
        body: JSON.stringify({ uuids }),
      });
      if (resp.ok) await this._loadRules();
    },

    rulesCanMoveUp(rule) {
      return this.rulesList.findIndex(r => r.uuid === rule.uuid) > 0;
    },

    rulesCanMoveDown(rule) {
      const idx = this.rulesList.findIndex(r => r.uuid === rule.uuid);
      return idx !== -1 && idx < this.rulesList.length - 1;
    },

    rulesOpenApply(rule) {
      this.rulesApplyView += 1;
      this.rulesApplying = rule;
      this.rulesApplyResult = null;
      this.rulesApplyBusy = false;
      // Default to the first folder of the account, if any.
      const folders = this.rulesAccountFolders();
      this.rulesApplyFolderId = folders.length ? folders[0].uuid : '';
    },

    rulesApplyText(kind, result = this.rulesApplyResult) {
      const r = result || {};
      if (kind === 'matched') {
        return interpolate(ngettext(
          '%(matched)s of %(scanned)s scanned message matches this rule.',
          '%(matched)s of %(scanned)s scanned messages match this rule.',
          r.scanned || 0,
        ), { matched: r.matched || 0, scanned: r.scanned || 0 }, true);
      }
      if (kind === 'applied') {
        return interpolate(ngettext(
          'Applied to %(count)s message.', 'Applied to %(count)s messages.', r.applied || 0,
        ), { count: r.applied || 0 }, true);
      }
      if (kind === 'failed') {
        return interpolate(ngettext(
          '%(count)s action failed on the mail server (IMAP).',
          '%(count)s actions failed on the mail server (IMAP).',
          r.imap_failed || 0,
        ), { count: r.imap_failed || 0 }, true);
      }
      return interpolate(
        gettext('Folder has %(total)s messages; only the 500 most recent were scanned.'),
        { total: r.total || 0 }, true,
      );
    },

    rulesCancelApply() {
      this.rulesApplyView += 1;
      this.rulesApplying = null;
      this.rulesApplyResult = null;
      this.rulesApplyBusy = false;
      this.rulesApplyFolderId = '';
    },

    // The dialog can be closed and another rule opened while the request
    // runs: its answer is shown only in the view, and for the folder, that
    // asked for it. That of a real apply is told in a toast otherwise.
    async _rulesApplyRequest(dryRun) {
      if (!this.rulesApplying || !this.rulesApplyFolderId) return null;
      const rule = this.rulesApplying;
      const view = this.rulesApplyView;
      const folder = this.rulesApplyFolderId;
      // Track *which* action is running so the preview button knows its
      // spinner from the real apply's, which follows rulesApplyRunning.
      // Truthy in both cases, so the shared :disabled bindings still work;
      // reset to false (falsy) when done.
      this.rulesApplyBusy = dryRun ? 'preview' : 'run';
      try {
        const resp = await fetch(`/api/v1/mail/rules/${rule.uuid}/apply`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ folder, is_dry_run: dryRun }),
        });
        if (!resp.ok) return null;
        const result = await resp.json();
        const isOnScreen = document.getElementById('mail-rules-dialog').open
          && view === this.rulesApplyView
          && folder === this.rulesApplyFolderId;
        if (isOnScreen) this.rulesApplyResult = { ...result, applied_run: !dryRun };
        else if (!dryRun) this._rulesTellApplied(rule, result);
        return result;
      } finally {
        if (view === this.rulesApplyView) this.rulesApplyBusy = false;
      }
    },

    _rulesTellApplied(rule, result) {
      const lines = [this.rulesApplyText('applied', result)];
      if (result.imap_failed > 0) lines.push(this.rulesApplyText('failed', result));
      if (result.is_capped) lines.push(this.rulesApplyText('capped', result));
      AppAlert.show({
        type: result.imap_failed > 0 ? 'warning' : 'success',
        title: rule.name,
        message: lines.join(' '),
        // The dialog, when open, covers the toasts: it waits to be read.
        duration: 0,
      });
    },

    async rulesPreviewApply() {
      await this._rulesApplyRequest(true);
    },

    async rulesRunApply() {
      // Each run picks the messages of the folder afresh, so a second one
      // would act on others than the first.
      if (this.rulesApplyRunning) return;
      const ok = await AppDialog.confirm({
        title: gettext('Apply rule'),
        message: interpolate(
          gettext('Apply rule "%(name)s" to the selected folder now? Actions like move and delete cannot be undone.'),
          { name: this.rulesApplying.name },
          true,
        ),
        okLabel: gettext('Apply'),
        okClass: 'btn-warning',
        icon: 'play',
        iconClass: 'bg-warning/10 text-warning',
      });
      if (!ok) return;
      // Drop any stale dry-run preview the user may have requested earlier so
      // the panel doesn't show old "X of Y match" numbers while the real
      // apply runs (and in case the apply itself returns null).
      this.rulesApplyResult = null;
      const accountId = this.rulesAccount && this.rulesAccount.uuid;
      this.rulesApplyRunning = true;
      let result;
      try {
        result = await this._rulesApplyRequest(false);
      } finally {
        this.rulesApplyRunning = false;
      }
      if (!result) return;
      // A real apply can move/delete/relabel messages, so the sidebar folder
      // counts and the open message list are now stale. Refresh both when
      // something actually changed.
      if (result.applied > 0) {
        if (accountId) await this.loadFolders(accountId);
        await this.loadMessages();
      }
    },

    async rulesDelete(rule) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete rule'),
        message: interpolate(gettext('Delete rule "%(name)s"? This cannot be undone.'), { name: rule.name }, true),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      const resp = await fetch(`/api/v1/mail/rules/${rule.uuid}`, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
      });
      if (resp.ok) this.rulesList = this.rulesList.filter(r => r.uuid !== rule.uuid);
    },
  };
};
