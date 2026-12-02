// Mail labels: fetch, select, create / edit / delete (modal),
// label context menu, toggle on message via context menu, drag-drop targets.
window.mailLabelsMixin = function mailLabelsMixin() {
  return {
    // ----- Labels -----
    async fetchLabels(accountId) {
      try {
        const resp = await fetch(`/api/v1/mail/labels?account=${accountId}`, { credentials: 'same-origin' });
        if (resp.ok) {
          this.labels[accountId] = await resp.json();
        }
      } catch (e) {
        console.warn('Failed to fetch labels:', e);
      }
    },

    selectLabel(label) {
      this._switchScope(null, label);
    },

    showLabelModal(accountId, label) {
      this.labelModal = {
        accountId: label ? label.account.uuid : accountId,
        uuid: label?.uuid || null,
        name: label?.name || '',
        description: label?.description || '',
        color: label?.color || 'ghost',
        icon: label?.icon || '',
        notifyOnApply: label?.is_notifying || false,
        saving: false,
        error: '',
      };
      const dlg = document.getElementById('mail-label-dialog');
      if (dlg) {
        dlg.showModal();
        this.$nextTick(() => {
          const input = dlg.querySelector('input[type="text"]');
          if (input) input.focus();
        });
      }
    },

    closeLabelModal() {
      document.getElementById('mail-label-dialog')?.close();
    },

    async saveLabelModal() {
      const m = this.labelModal;
      if (!m.name.trim() || !m.accountId) return;
      m.saving = true;
      m.error = '';
      try {
        const csrfToken = getCSRFToken();
        const isEdit = !!m.uuid;
        const url = isEdit ? `/api/v1/mail/labels/${m.uuid}` : '/api/v1/mail/labels';
        const resp = await fetch(url, {
          method: isEdit ? 'PATCH' : 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
          body: JSON.stringify(isEdit
            ? { name: m.name.trim(), description: m.description.trim(), color: m.color, icon: m.icon, is_notifying: m.notifyOnApply }
            : { account: m.accountId, name: m.name.trim(), description: m.description.trim(), color: m.color, icon: m.icon, is_notifying: m.notifyOnApply }
          ),
        });
        if (resp.ok) {
          await this.fetchLabels(m.accountId);
          this.closeLabelModal();
        } else {
          m.error = await window.apiErrorFrom(resp, gettext('Failed to save label.'));
        }
      } catch (e) {
        m.error = gettext('Network error.');
      } finally {
        m.saving = false;
      }
    },

    // The label colour is a Tailwind text class, and the dialog header tints
    // its icon square inline: resolve the class to the colour it paints.
    async deleteLabelConfirm() {
      const m = this.labelModal;
      if (!m.uuid) return;
      const confirmed = await AppDialog.confirm({
        title: gettext('Delete label'),
        message: interpolate(gettext('Delete label "%(name)s"? Messages won\'t be deleted.'), { name: m.name }, true),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      try {
        const csrfToken = getCSRFToken();
        const resp = await fetch(`/api/v1/mail/labels/${m.uuid}`, {
          method: 'DELETE',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': csrfToken },
        });
        if (resp.ok || resp.status === 204) {
          if (this.selectedLabel?.uuid === m.uuid) {
            this.selectedLabel = null;
          }
          await this.fetchLabels(m.accountId);
          this.closeLabelModal();
        }
      } catch (e) {
        console.warn('Delete label failed:', e);
      }
    },

    openLabelContextMenu(event, label) {
      event.preventDefault();
      const menu = document.getElementById('label-context-menu');
      if (!menu) return;

      this.labelCtx.label = label;
      this.labelCtx.open = true;

      this.$nextTick(() => {
        const rect = menu.getBoundingClientRect();
        let x = event.clientX;
        let y = event.clientY;
        if (x + rect.width > window.innerWidth) x = window.innerWidth - rect.width - 10;
        if (y + rect.height > window.innerHeight) y = window.innerHeight - rect.height - 10;
        this.labelCtx.x = x;
        this.labelCtx.y = y;

      });
    },

    labelCtxAction(action) {
      const label = this.labelCtx.label;
      this.labelCtx.open = false;
      if (!label) return;

      if (action === 'edit') {
        this.showLabelModal(null, label);
      } else if (action === 'delete') {
        this.showLabelModal(null, label);
        this.$nextTick(() => this.deleteLabelConfirm());
      }
    },

    // Puts `label` on the messages `ids` names, or takes it off, showing the
    // change at once. The batch skips a message of another account than the
    // label's, and one that no longer exists refuses the lot. Its answer
    // lists the messages it changed, which leaves out one a stale list showed
    // in the old state: that one already is as shown, so only another
    // account's messages go back to what they showed before.
    async _labelMessages(label, ids, adding) {
      const prevUnreadCount = label.unread_count || 0;
      const shown = [];
      for (const msgId of ids) {
        const msg = this.messages.find(m => m.uuid === msgId);
        if (!msg) continue;
        const holds = (msg.labels || []).some(l => l.uuid === label.uuid);
        if (holds === adding) continue;
        shown.push({ msg, prevLabels: msg.labels });
        msg.labels = adding
          ? [...(msg.labels || []), { uuid: label.uuid, name: label.name, color: label.color, icon: label.icon }]
          : msg.labels.filter(l => l.uuid !== label.uuid);
        if (!msg.is_read) label.unread_count = Math.max(0, (label.unread_count || 0) + (adding ? 1 : -1));
      }

      let changed = null;
      try {
        const rows = await this._batchMessages(
          { action: adding ? 'add_label' : 'remove_label', data: { label: label.uuid } },
          ids,
        );
        changed = new Set(Array.from(rows, row => row.uuid));
      } catch (e) {
        window.AppAlert.error(e.reason || gettext('The action could not be applied.'));
      }

      let unreadChanged = 0;
      for (const { msg, prevLabels } of shown) {
        if (!changed || msg.account?.uuid !== label.account.uuid) msg.labels = prevLabels;
        else if (changed.has(msg.uuid) && !msg.is_read) unreadChanged += 1;
      }
      label.unread_count = Math.max(0, prevUnreadCount + (adding ? unreadChanged : -unreadChanged));
      // The server's count also covers the messages the list does not hold.
      await this.fetchLabels(label.account.uuid);
    },

    // ----- Toggle label on a message (context menu) -----
    async toggleMsgLabel(label) {
      const ids = this._getMsgCtxTargetIds();
      if (!ids.length) return;
      await this._labelMessages(label, ids, !this._msgCtxHasLabel(label.uuid));
    },

    // ----- Drag & drop (labels) -----
    onLabelDragOver(event, label) {
      event.dataTransfer.dropEffect = 'copy';
      this.dragOverLabel = label;
    },

    onLabelDragLeave(event, label) {
      if (this.dragOverLabel?.uuid === label.uuid) {
        this.dragOverLabel = null;
      }
    },

    async onLabelDrop(event, label) {
      this.dragOverLabel = null;
      let ids = null;
      try {
        ids = JSON.parse(event.dataTransfer.getData('text/plain'));
      } catch (e) {
        // Something other than messages was dropped.
      }
      if (Array.isArray(ids) && ids.length) await this._labelMessages(label, ids, true);
      this._draggingMsgIds = null;
    },
  };
};
