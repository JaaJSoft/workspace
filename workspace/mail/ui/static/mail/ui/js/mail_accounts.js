// Mail accounts: add / edit / remove, OAuth, sync, test, autodiscover,
// account context menu actions.
const SYNC_POLL_INTERVAL_MS = 2000;
const SYNC_POLL_ATTEMPTS = 150;

// The first sentence of a validation answer ({field: [sentence]}), or ''.
function mailFirstFieldError(data) {
  for (const messages of Object.values(data || {})) {
    if (Array.isArray(messages) && messages.length) return String(messages[0]);
  }
  return '';
}

window.mailAccountsMixin = function mailAccountsMixin() {
  return {
    // ----- Accounts -----
    showAddAccount() {
      this.newAccount = _defaultNewAccount();
      this.accountError = '';
      document.getElementById('mail-add-account-dialog').showModal();
    },

    async autodiscoverSettings() {
      const email = (this.newAccount.email || '').trim();
      if (!email) return;

      this.autoDiscovering = true;
      this.accountError = '';

      try {
        const res = await this._fetch('/api/v1/mail/autodiscover', {
          method: 'POST',
          body: { email },
        });

        // Every setting is null when the domain publishes nothing.
        const data = res.ok ? await res.json() : null;
        if (data && data.imap_host) {
          Object.assign(this.newAccount, data);
          if (!this.newAccount.username) {
            this.newAccount.username = email;
          }
        } else {
          this.accountError = gettext('Could not auto-detect settings for this email. Please fill in manually.');
        }
      } catch (e) {
        this.accountError = gettext('Auto-detection failed. Please fill in settings manually.');
      }

      this.autoDiscovering = false;

    },

    closeAddAccount() {
      document.getElementById('mail-add-account-dialog').close();
    },

    startOAuth(provider) {
      const w = 600, h = 700;
      const left = (screen.width - w) / 2;
      const top = (screen.height - h) / 2;
      window.open(
        `/mail/oauth2/authorize?provider=${encodeURIComponent(provider)}`,
        'oauth2',
        `width=${w},height=${h},left=${left},top=${top}`,
      );
    },

    async addAccount() {
      this.addingAccount = true;
      this.accountError = '';

      try {
        const res = await this._fetch('/api/v1/mail/accounts', {
          method: 'POST',
          body: this.newAccount,
        });

        if (res.ok) {
          const account = await res.json();
          this.accounts.push(account);
          this.expandedAccounts[account.uuid] = true;
          await this.loadFolders(account.uuid);
          await this.fetchLabels(account.uuid);
          this.closeAddAccount();

          // Trigger initial sync
          this.syncAccount(account.uuid);
        } else {
          const data = await res.json().catch(() => ({}));
          this.accountError = data.detail || mailFirstFieldError(data) || gettext('Failed to add account');
        }
      } catch (e) {
        this.accountError = gettext('Network error. Please check your connection and try again.');
      } finally {
        this.addingAccount = false;
      }
    },

    async syncAccount(uuid) {
      this.syncingAccounts[uuid] = true;
      try {
        // Read before queueing: the sync is over once the account has moved
        // past this, and a copy held by the page may be older than the row.
        const before = await this._fetch(`/api/v1/mail/accounts/${uuid}`);
        const queuedAt = before.ok ? (await before.json()).updated_at : null;
        const res = await this._fetch(`/api/v1/mail/accounts/${uuid}/sync`, { method: 'POST' });
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          await AppDialog.message({
            title: pgettext('dialog title', 'Sync'),
            message: data.detail || gettext('Failed to sync account'),
            icon: 'alert-triangle',
            iconClass: 'bg-error/10 text-error',
          });
          return;
        }
        if (queuedAt) await this._waitForAccountSync(uuid, queuedAt);
        await this.loadFolders(uuid);
        if (this.selectedFolder?.account.uuid === uuid) {
          await this.loadMessages();
        }
      } finally {
        this.syncingAccounts[uuid] = false;
      }
    },

    // The sync runs in a worker; it is over once the account row moves past
    // the updated_at the queueing request saw. Gives up after a few minutes
    // so a lost task cannot spin forever - the next periodic pass still lands.
    async _waitForAccountSync(uuid, queuedAt) {
      const since = new Date(queuedAt).getTime();
      for (let attempt = 0; attempt < SYNC_POLL_ATTEMPTS; attempt++) {
        if (attempt > 0) await this._syncPollDelay();
        let res;
        try {
          res = await this._fetch(`/api/v1/mail/accounts/${uuid}`);
        } catch (e) {
          continue;
        }
        if (res.status === 404) return;
        if (!res.ok) continue;
        const account = await res.json();
        if (new Date(account.updated_at).getTime() > since) {
          const idx = this.accounts.findIndex(a => a.uuid === uuid);
          if (idx !== -1) this.accounts[idx] = { ...this.accounts[idx], ...account };
          return;
        }
      }
    },

    _syncPollDelay() {
      return new Promise(resolve => setTimeout(resolve, SYNC_POLL_INTERVAL_MS));
    },

    async showSyncError(account) {
      await AppDialog.message({
        title: gettext('Last sync failed'),
        message: account.last_sync_error,
        icon: 'alert-triangle',
        iconClass: 'bg-warning/10 text-warning',
      });
    },

    async testAccount(uuid) {
      let res = null;
      try {
        res = await this._fetch(`/api/v1/mail/accounts/${uuid}/test`, { method: 'POST' });
      } catch (e) {}
      // The test answers 200 whatever the servers said: anything else is the
      // test itself that did not run.
      if (!res || !res.ok) {
        const data = res ? await res.json().catch(() => ({})) : {};
        await AppDialog.message({
          title: gettext('Connection Test'),
          message: data.detail || gettext('The connection test could not run.'),
          icon: 'alert-triangle',
          iconClass: 'bg-error/10 text-error',
        });
        return;
      }
      // The account, with what each server answered: null when it let it in.
      const account = await res.json();
      const idx = this.accounts.findIndex(a => a.uuid === uuid);
      if (idx !== -1) this.accounts[idx] = { ...this.accounts[idx], ...account };
      const status = (error) => (error === null
        ? 'OK'
        : interpolate(gettext('Failed: %(error)s'), { error }, true));
      const passed = account.imap_error === null && account.smtp_error === null;
      await AppDialog.message({
        title: gettext('Connection Test'),
        message: `IMAP: ${status(account.imap_error)}\nSMTP: ${status(account.smtp_error)}`,
        icon: passed ? 'check-circle' : 'alert-triangle',
        iconClass: passed ? 'bg-success/10 text-success' : 'bg-warning/10 text-warning',
      });
    },

    async removeAccount(uuid) {
      const ok = await AppDialog.confirm({
        title: gettext('Remove Account'),
        message: gettext('This will delete the account and all synced messages. Continue?'),
        okLabel: pgettext('mail account', 'Remove'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      let res;
      try {
        res = await this._fetch(`/api/v1/mail/accounts/${uuid}`, { method: 'DELETE' });
      } catch (e) {
        await AppDialog.message({
          title: gettext('Remove Account'),
          message: gettext('Network error. Please check your connection and try again.'),
          icon: 'alert-triangle',
          iconClass: 'bg-error/10 text-error',
        });
        return;
      }

      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        await AppDialog.message({
          title: gettext('Remove Account'),
          message: data.detail || gettext('Failed to remove account'),
          icon: 'alert-triangle',
          iconClass: 'bg-error/10 text-error',
        });
        return;
      }

      this.accounts = this.accounts.filter(a => a.uuid !== uuid);
      delete this.folders[uuid];
      if (this.selectedFolder?.account.uuid === uuid) {
        this.selectedFolder = null;
        this.messages = [];
        this.selectedMessage = null;
        this.messageDetail = null;
        window.navHistory.replace(this._mailUrl());
      }
    },

    showEditAccount(account) {
      this.editAccount = {
        uuid: account.uuid,
        email: account.email,
        display_name: account.display_name || '',
        imap_host: account.imap_host,
        imap_port: account.imap_port,
        has_imap_ssl: account.has_imap_ssl,
        smtp_host: account.smtp_host,
        smtp_port: account.smtp_port,
        has_smtp_starttls: account.has_smtp_starttls,
        username: account.username,
        password: '',
      };
      this.editAccountError = '';
      document.getElementById('mail-edit-account-dialog').showModal();
    },

    closeEditAccount() {
      document.getElementById('mail-edit-account-dialog').close();
      this.editAccount = null;
    },

    async saveAccount() {
      this.savingAccount = true;
      this.editAccountError = '';

      const payload = { ...this.editAccount };
      const uuid = payload.uuid;
      delete payload.uuid;
      delete payload.email;
      if (!payload.password) delete payload.password;

      try {
        const res = await this._fetch(`/api/v1/mail/accounts/${uuid}`, {
          method: 'PATCH',
          body: payload,
        });

        if (res.ok) {
          const updated = await res.json();
          const idx = this.accounts.findIndex(a => a.uuid === uuid);
          if (idx !== -1) this.accounts[idx] = updated;
          this.closeEditAccount();
        } else {
          const data = await res.json().catch(() => ({}));
          this.editAccountError = data.detail || mailFirstFieldError(data) || gettext('Failed to save account');
        }
      } catch (e) {
        this.editAccountError = gettext('Network error. Please check your connection and try again.');
      } finally {
        this.savingAccount = false;
      }
    },

    showSignature(account) {
      this.signatureEdit = {
        uuid: account.uuid,
        email: account.email,
        text: account.signature || '',
        saving: false,
      };
      this.signatureEditError = '';
      document.getElementById('mail-signature-dialog').showModal();
    },

    async saveSignature() {
      if (this.signatureEdit.saving) return;
      this.signatureEdit.saving = true;
      this.signatureEditError = '';
      try {
        const res = await this._fetch(`/api/v1/mail/accounts/${this.signatureEdit.uuid}`, {
          method: 'PATCH',
          body: { signature: this.signatureEdit.text },
        });
        if (res.ok) {
          const acc = this.accounts.find(a => a.uuid === this.signatureEdit.uuid);
          if (acc) acc.signature = this.signatureEdit.text;
          document.getElementById('mail-signature-dialog').close();
        } else {
          const data = await res.json().catch(() => ({}));
          this.signatureEditError = data.detail || gettext('Failed to save signature');
        }
      } catch (e) {
        this.signatureEditError = gettext('Failed to save signature');
      } finally {
        this.signatureEdit.saving = false;
      }
    },

    // ----- Account context menu -----
    openAccountContextMenu(event, account) {
      event.preventDefault();
      event.stopPropagation();
      const menu = document.getElementById('account-context-menu');
      if (!menu) return;

      this.accountCtx.account = account;
      this.accountCtx.open = true;

      this.$nextTick(() => {
        const rect = menu.getBoundingClientRect();
        let x = event.clientX;
        let y = event.clientY;
        if (x + rect.width > window.innerWidth) x = window.innerWidth - rect.width - 10;
        if (y + rect.height > window.innerHeight) y = window.innerHeight - rect.height - 10;
        this.accountCtx.x = x;
        this.accountCtx.y = y;

      });
    },

    accountCtxAction(action) {
      const account = this.accountCtx.account;
      this.accountCtx.open = false;
      if (!account) return;

      switch (action) {
        case 'sync':
          this.syncAccount(account.uuid);
          break;
        case 'edit':
          this.showEditAccount(account);
          break;
        case 'signature':
          this.showSignature(account);
          break;
        case 'test':
          this.testAccount(account.uuid);
          break;
        case 'hidden_folders':
          this._showHiddenFolders(account);
          break;
        case 'merged_folders':
          this._showMergedFolders(account);
          break;
        case 'filters_rules':
          this.showRules(account);
          break;
        case 'remove':
          this.removeAccount(account.uuid);
          break;
      }
    },
  };
};
