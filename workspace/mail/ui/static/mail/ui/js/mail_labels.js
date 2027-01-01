// Mail labels: fetch, select, create / edit / delete (modal),
// label context menu, toggle on message via context menu, drag-drop targets.
// A label is the person's and holds messages of every account.
window.mailLabelsMixin = function mailLabelsMixin() {
  return {
    // ----- Labels -----
    async fetchLabels({ isCurrent = () => true } = {}) {
      try {
        const resp = await fetch('/api/v1/mail/labels', { credentials: 'same-origin' });
        const labels = resp.ok ? await resp.json() : null;
        if (labels && isCurrent()) {
          this.labels = labels;
          this.labelsLoaded = true;
        }
      } catch (e) {
        console.warn('Failed to fetch labels:', e);
      }
    },

    selectLabel(label) {
      this._switchScope(null, label);
    },

    labelsUnread() {
      return this.labels.reduce((total, label) => total + (label.unread_count || 0), 0);
    },

    toggleLabelsCollapsed() {
      this.labelsCollapsed = !this.labelsCollapsed;
      window.saveUserSetting('mail', 'labels_collapsed', this.labelsCollapsed).catch(() => {});
    },

    showLabelModal(label) {
      this.labelModal = {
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
      if (!m.name.trim()) return;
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
          body: JSON.stringify({
            name: m.name.trim(), description: m.description.trim(), color: m.color, icon: m.icon, is_notifying: m.notifyOnApply,
          }),
        });
        if (resp.ok) {
          await this.fetchLabels();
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
      m.error = '';
      let resp;
      try {
        const csrfToken = getCSRFToken();
        resp = await fetch(`/api/v1/mail/labels/${m.uuid}`, {
          method: 'DELETE',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': csrfToken },
        });
      } catch (e) {
        m.error = gettext('Network error.');
        return;
      }
      // A label another tab deleted is gone, as asked.
      if (!resp.ok && resp.status !== 404) {
        m.error = await window.apiErrorFrom(resp, gettext('Failed to delete label.'));
        return;
      }
      this.closeLabelModal();
      await this.fetchLabels();
      if (this.selectedLabel?.uuid === m.uuid) await this._leaveScope();
    },

    openLabelContextMenu(event, label) {
      event.preventDefault();
      if (!document.getElementById('label-context-menu')) return;

      this.labelCtx.label = label;
      this.labelCtx.x = event.clientX;
      this.labelCtx.y = event.clientY;
      this.labelCtx.open = true;
    },

    labelCtxAction(action) {
      const label = this.labelCtx.label;
      this.labelCtx.open = false;
      if (!label) return;

      if (action === 'edit') {
        this.showLabelModal(label);
      } else if (action === 'delete') {
        this.showLabelModal(label);
        this.$nextTick(() => this.deleteLabelConfirm());
      }
    },

    // Puts `label` on the messages `ids` names, or takes it off, showing the
    // change at once. A message that no longer exists refuses the lot, and
    // every message goes back to what it showed. The answer lists the
    // messages it changed, which leaves out one a stale list showed in the
    // old state: that one already is as shown.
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
        if (!changed) msg.labels = prevLabels;
        else if (changed.has(msg.uuid) && !msg.is_read) unreadChanged += 1;
      }
      label.unread_count = Math.max(0, prevUnreadCount + (adding ? unreadChanged : -unreadChanged));
      // The server's count also covers the messages the list does not hold.
      await this.fetchLabels();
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
