// Calendar entities (the user's calendar lists): owned/subscribed/external
// CRUD + external ICS feed handling. Visibility toggles still live in
// calendar.js itself since they cross-cut all calendar types.
window.calendarCalendarsMixin = function calendarCalendarsMixin() {
  return {
    // --- Calendar CRUD ---
    createCalendar() {
      const defaultColor = this.calendarColors[this.ownedCalendars.length % this.calendarColors.length];
      this.calendarModalMode = 'create';
      this.calendarForm = { uuid: null, name: '', color: defaultColor };
      this.showCalendarModal = true;
      this.$nextTick(() => {
        const input = document.getElementById('calendar-form-name');
        if (input) { input.focus(); input.select(); }
      });
    },

    editCalendar(cal) {
      this.calendarModalMode = 'edit';
      this.calendarForm = { uuid: cal.uuid, name: cal.name, color: cal.color };
      this._loadCalendarFeed(cal.uuid);
      this.showCalendarModal = true;
      this.$nextTick(() => {
        const input = document.getElementById('calendar-form-name');
        if (input) { input.focus(); input.select(); }
      });
    },

    async saveCalendar() {
      const { uuid, name, color } = this.calendarForm;
      if (!name.trim() || this.savingCalendar) return;

      this.savingCalendar = true;
      try {
        if (this.calendarModalMode === 'create') {
          const resp = await fetch('/api/v1/calendars', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify({ name: name.trim(), color }),
          });
          if (resp.ok) {
            const cal = await resp.json();
            this.ownedCalendars.push(cal);
            this.visibleCalendars[cal.uuid] = true;
            this._saveVisibility();
            this.showCalendarModal = false;
          } else {
            window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not save.')));
          }
        } else {
          const resp = await fetch(`/api/v1/calendars/${uuid}`, {
            method: 'PATCH',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify({ name: name.trim(), color }),
          });
          if (resp.ok) {
            const updated = await resp.json();
            const idx = this.ownedCalendars.findIndex(c => c.uuid === uuid);
            if (idx >= 0) this.ownedCalendars[idx] = updated;
            this.showCalendarModal = false;
            if (this.calendar) this.calendar.refetchEvents();
            this.refetchAgenda();
          } else {
            window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not save.')));
          }
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not save.'));
      } finally {
        this.savingCalendar = false;
      }
    },

    // --- ICS feed (read-only subscription link) ---
    _calendarFeedUrl(uuid) {
      return `/api/v1/calendars/${uuid}/feed`;
    },

    // Each opening of the dialog has a feed object of its own, so an answer
    // that comes late writes on the one it was asked for, not on the dialog
    // of another calendar.
    async _loadCalendarFeed(uuid) {
      this.calendarFeed = { loading: true, busy: false, failed: false, url: null };
      const feed = this.calendarFeed;
      try {
        const resp = await fetch(this._calendarFeedUrl(uuid), { credentials: 'same-origin' });
        if (resp.ok) feed.url = (await resp.json()).url;
        else feed.failed = true;
      } catch {
        feed.failed = true;
      }
      feed.loading = false;
    },

    // The link a write left calendar *uuid* with. A new object: a read sent
    // before the write, still on its way, would put the former link back.
    _setCalendarFeed(uuid, url) {
      if (this.calendarForm.uuid !== uuid) return;
      this.calendarFeed = { loading: false, busy: false, failed: false, url };
    },

    async enableCalendarFeed() {
      const uuid = this.calendarForm.uuid;
      const feed = this.calendarFeed;
      if (!uuid || feed.busy) return;
      if (feed.url) {
        const ok = await AppDialog.confirm({
          title: gettext('Replace the link'),
          message: gettext('Apps subscribed with the current link will stop receiving updates.'),
          okLabel: gettext('Replace'),
          icon: 'refresh-cw',
        });
        if (!ok) return;
      }
      feed.busy = true;
      try {
        const resp = await fetch(this._calendarFeedUrl(uuid), {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (resp.ok) this._setCalendarFeed(uuid, (await resp.json()).url);
        else window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not create the link')));
      } catch {
        window.AppAlert?.error(gettext('Could not create the link'));
      } finally {
        feed.busy = false;
      }
    },

    async disableCalendarFeed() {
      const uuid = this.calendarForm.uuid;
      const feed = this.calendarFeed;
      if (!uuid || feed.busy) return;
      const ok = await AppDialog.confirm({
        title: gettext('Turn off the link'),
        message: gettext('Apps subscribed with this link will stop receiving updates.'),
        okLabel: gettext('Turn off'),
        okClass: 'btn-error',
        icon: 'link-2-off',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      feed.busy = true;
      try {
        const resp = await fetch(this._calendarFeedUrl(uuid), {
          method: 'DELETE',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (resp.ok) this._setCalendarFeed(uuid, null);
        else window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not turn off the link')));
      } catch {
        window.AppAlert?.error(gettext('Could not turn off the link'));
      } finally {
        feed.busy = false;
      }
    },

    copyCalendarFeed() {
      if (!this.calendarFeed.url) return;
      // Undefined outside a secure context, e.g. plain HTTP on a LAN address.
      if (!navigator.clipboard) {
        if (window.AppAlert) window.AppAlert.error(gettext('Failed to copy link'));
        return;
      }
      navigator.clipboard.writeText(this.calendarFeed.url).then(() => {
        if (window.AppAlert) window.AppAlert.success(gettext('Link copied!'), { duration: 2000 });
      }).catch(() => {
        if (window.AppAlert) window.AppAlert.error(gettext('Failed to copy link'));
      });
    },

    async deleteCalendar(cal) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete calendar'),
        message: interpolate(gettext('Delete "%(name)s" and all its events?'), { name: cal.name }, true),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      try {
        const resp = await fetch(`/api/v1/calendars/${cal.uuid}`, {
          method: 'DELETE',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (resp.ok) {
          this.ownedCalendars = this.ownedCalendars.filter(c => c.uuid !== cal.uuid);
          delete this.visibleCalendars[cal.uuid];
          this._saveVisibility();
          if (this.calendar) this.calendar.refetchEvents();
          this.refetchAgenda();
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not delete the calendar.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not delete the calendar.'));
      }
    },

    // --- External Calendars ---
    createExternalCalendar() {
      const defaultColor = this.calendarColors[(this.ownedCalendars.length + this.externalCalendars.length) % this.calendarColors.length];
      this.externalForm = { name: '', url: '', color: defaultColor };
      this.showExternalModal = true;
      this.$nextTick(() => {
        const input = document.getElementById('external-form-url');
        if (input) { input.focus(); }
      });
    },

    async saveExternalCalendar() {
      const { name, url, color } = this.externalForm;
      if (!url.trim() || this.savingExternal) return;

      this.savingExternal = true;
      try {
        const resp = await fetch('/api/v1/calendars', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ name: (name.trim() || gettext('External calendar')), source_url: url.trim(), color }),
        });
        if (resp.ok) {
          const ext = await resp.json();
          this.externalCalendars.push(ext);
          this.visibleCalendars[ext.uuid] = true;
          this._saveVisibility();
          this.showExternalModal = false;
          // The sync runs async on the backend; refetch events after a short delay
          setTimeout(() => {
            if (this.calendar) this.calendar.refetchEvents();
            this.refetchAgenda();
          }, 3000);
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not add the calendar.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not add the calendar.'));
      } finally {
        this.savingExternal = false;
      }
    },

    async deleteExternalCalendar(ext) {
      const ok = await AppDialog.confirm({
        title: gettext('Remove external calendar'),
        message: interpolate(gettext('Remove "%(name)s" and all its synced events?'), { name: ext.name }, true),
        okLabel: pgettext('external calendar', 'Remove'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      try {
        const resp = await fetch(`/api/v1/calendars/${ext.uuid}`, {
          method: 'DELETE',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (resp.ok) {
          this.externalCalendars = this.externalCalendars.filter(c => c.uuid !== ext.uuid);
          delete this.visibleCalendars[ext.uuid];
          this._saveVisibility();
          if (this.calendar) this.calendar.refetchEvents();
          this.refetchAgenda();
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not remove the calendar.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not remove the calendar.'));
      }
    },

    async syncExternalCalendar(ext) {
      if (this.syncingExternal[ext.uuid]) return;
      this.syncingExternal = { ...this.syncingExternal, [ext.uuid]: true };
      try {
        const resp = await fetch(`/api/v1/calendars/${ext.uuid}/sync`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (!resp.ok) {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not sync the calendar.')));
          return;
        }
        // Refetch after a delay to allow backend sync
        setTimeout(() => {
          if (this.calendar) this.calendar.refetchEvents();
          this.refetchAgenda();
        }, 3000);
      } catch (e) {
        window.AppAlert?.error(gettext('Could not sync the calendar.'));
      } finally {
        // Keep spinner for a few seconds while backend syncs
        setTimeout(() => {
          this.syncingExternal = { ...this.syncingExternal, [ext.uuid]: false };
        }, 3000);
      }
    },
  };
};
