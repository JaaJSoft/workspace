// "Shared by me": the shares the user made and the public links on their
// files, each changed or revoked in place (shared_by_me.html).
window.sharedByMe = function sharedByMe() {
  return {
    // A revocation is on its way: the other ones wait for it.
    busy: false,

    // Opens the file in the viewer over the page. A click asking for a new
    // tab keeps the link's own address.
    openFile(event, file) {
      if (event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      window.dispatchEvent(new CustomEvent('open-file-viewer', { detail: file }));
    },

    copyLink(path) {
      return navigator.clipboard.writeText(window.location.origin + path)
        .then(() => AppAlert.success(gettext('Link copied to clipboard'), { duration: 2000 }))
        .catch(() => AppAlert.error(gettext('The link could not be copied.')));
    },

    async changePermission(select, uuid) {
      const permission = select.value;
      select.disabled = true;
      const resp = await this._send(`/api/v1/files/shares/${uuid}`, {
        method: 'PATCH',
        body: { permission },
        failure: gettext('The permission could not be changed.'),
      });
      select.disabled = false;
      if (!resp?.ok) {
        select.value = select.dataset.permission;
        return;
      }
      select.dataset.permission = permission;
      // The lists rendered again meanwhile may still show the former one.
      if (!select.isConnected) this.refresh();
      AppAlert.success(gettext('Sharing updated'));
      window.dispatchEvent(new CustomEvent('shares-changed'));
    },

    revokeShare(uuid, name) {
      return this._revoke({
        title: gettext('Revoke access?'),
        message: interpolate(gettext('"%(name)s" will no longer be shared with them.'), { name }, true),
        url: `/api/v1/files/shares/${uuid}`,
        method: 'DELETE',
        failure: gettext('The access could not be revoked.'),
      });
    },

    revokeLink(uuid, name) {
      return this._revoke({
        title: gettext('Revoke link?'),
        message: interpolate(gettext('This public link to "%(name)s" will stop working.'), { name }, true),
        url: `/api/v1/files/share-links/${uuid}`,
        method: 'DELETE',
        failure: gettext('The link could not be revoked.'),
      });
    },

    revokeExpired(count) {
      return this._revoke({
        title: gettext('Revoke expired links?'),
        message: interpolate(ngettext(
          '%(count)s expired link will be removed.',
          '%(count)s expired links will be removed.',
          count,
        ), { count }, true),
        url: '/api/v1/files/share-links/revoke-expired',
        method: 'POST',
        failure: gettext('The expired links could not be revoked.'),
      });
    },

    async _revoke({ title, message, url, method, failure }) {
      if (this.busy) return;
      const confirmed = await AppDialog.confirm({
        title,
        message,
        okLabel: gettext('Revoke'),
        okClass: 'btn-error',
        icon: 'link-2-off',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      this.busy = true;
      const resp = await this._send(url, { method, failure });
      this.busy = false;
      if (!resp) return;
      // Refused as well: the row may be about something no longer there.
      this.refresh();
      if (resp.ok) window.dispatchEvent(new CustomEvent('shares-changed'));
    },

    // Narrows both lists to what is typed, each from its first rows.
    search(input) {
      // Left for another view before the typing settled: the address is its.
      if (!input.isConnected) return;
      const url = new URL(window.location.href);
      const query = input.value.trim();
      if (query === (url.searchParams.get('q') || '')) return;
      for (const key of ['q', 'shares', 'links']) url.searchParams.delete(key);
      if (query) url.searchParams.set('q', query);
      window.navHistory.replace(url.pathname + url.search, window.navHistory.state());
      this.refresh();
    },

    // Renders both lists again, as the address asks for them.
    refresh() {
      this.$ajax(window.location.pathname + window.location.search, { target: 'shared-by-me-lists', focus: false });
    },

    // The answer, null without any. A refusal is shown to the user.
    async _send(url, { method, body, failure }) {
      let resp = null;
      try {
        resp = await fetch(url, {
          method,
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: body ? JSON.stringify(body) : undefined,
        });
      } catch (_) {}
      if (!resp?.ok) {
        // A 404 only says "Not found.", never what the user asked for.
        const readable = resp?.status === 404 ? null : resp;
        AppAlert.error(await window.apiErrorFrom(readable, failure));
      }
      return resp;
    },
  };
};
