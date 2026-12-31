// The album share modal (album_share_modal.html): who the album is shared
// with and in which role, whether viewers may download, and its public
// links. Member changes are staged and saved together, as in the Files share
// modal; a link is created or revoked at once.

// The roles a share grants, lowest first, each a { value, label, hint }
// (photos/services/album_sharing.py).
function albumShareRoles() {
  const el = document.getElementById('photos-album-share-roles');
  try {
    const data = el ? JSON.parse(el.textContent) : null;
    if (Array.isArray(data)) return data;
  } catch (_) {
    // Unreadable: the picker has no role to offer.
  }
  return [];
}

// A member is a user, a group or a project, and their ids overlap: every map
// and set below is keyed by both.
function albumShareKey(type, id) {
  return `${type}:${id}`;
}

// The request body naming a share target.
function albumShareTarget(type, id) {
  if (type === 'group') return { group: Number(id) };
  if (type === 'project') return { project: id };
  return { user: Number(id) };
}

// A share of the API as the modal lists a member: the user, the group or
// the project it names, with its role and the uuid it is changed through.
function albumShareEntry(share) {
  let target;
  if (share.user) target = { type: 'user', ...share.user };
  else if (share.group) target = { type: 'group', ...share.group };
  else target = { type: 'project', id: share.project.uuid, name: share.project.name };
  return { ...target, role: share.role, shareUuid: share.uuid };
}

// A link of the API with the address to hand out: the API gives its path.
function albumLinkRow(link) {
  return { ...link, url: new URL(link.url, window.location.origin).href };
}

const ALBUM_SHARES_API = '/api/v1/photos/albums/shares';
const ALBUM_LINKS_API = '/api/v1/photos/albums/links';

// The link form comes from publicLinkFormMixin() (files/ui/js/share_modal.js).
window.albumShareModal = function albumShareModal() {
  return {
    ...publicLinkFormMixin(),
    roles: albumShareRoles(),
    // Every request is started for one opening of the dialog: it keeps the
    // album it began with, and writes nothing into the dialog once that was
    // closed or opened on another album.
    _openings: latestOnly(),
    // The loads of the links: one asked for again after a change is not
    // undone by the answer of an earlier one.
    _linkLoads: latestOnly(),
    // The albums whose changes are still being sent. `saving` says it of the
    // one on screen: its members are neither read nor changed until then.
    _savingAlbums: new Set(),
    albumUuid: null,
    albumTitle: '',
    owner: null,
    shares: [],
    groups: [],
    // The download setting as the server holds it, and the staged one
    // (null while unchanged).
    savedAllowDownload: true,
    pendingAllowDownload: null,
    pendingAdds: [],
    pendingRemovals: new Set(),
    pendingRoles: new Map(),
    loading: false,
    // Why the members could not be read, shown in place of the empty list.
    membersError: '',
    saving: false,
    links: [],
    linksLoading: false,
    linksError: '',
    newLinkAllowDownload: false,

    init() {
      window.addEventListener('open-album-share', (e) => this.openModal(e.detail));
      window.addEventListener('album-share-user-selected', (e) => {
        this.stageAdd({ type: 'user', ...e.detail.user });
      });
      window.addEventListener('album-share-group-selected', (e) => {
        this.stageAdd({ type: 'group', ...e.detail.group });
      });
    },

    _api(suffix = '') {
      return `/api/v1/photos/albums/${this.albumUuid}${suffix}`;
    },

    openModal(detail) {
      this._openings.start();
      this.albumUuid = detail.uuid;
      this.albumTitle = detail.title || '';
      this._resetStaged();
      this.closeLinkForm();
      this.owner = null;
      this.shares = [];
      this.links = [];
      this.savedAllowDownload = true;
      this.membersError = '';
      // A request of an album left behind no longer clears it.
      this.creatingLink = false;
      this.saving = this._savingAlbums.has(this.albumUuid);
      // The save reads the members itself once it is over.
      if (this.saving) this.loading = true;
      else this.loadMembers();
      this.loadGroups();
      this.loadLinks();
      const dialog = this.$refs.dialog;
      if (dialog && !dialog.open) dialog.showModal();
    },

    _resetStaged() {
      this.pendingAdds = [];
      this.pendingRemovals = new Set();
      this.pendingRoles = new Map();
      this.pendingAllowDownload = null;
    },

    async loadMembers() {
      const opening = this._openings.join();
      const failed = gettext('The members could not be loaded.');
      this.loading = true;
      this.membersError = '';
      let album = null;
      let shares = [];
      let error = '';
      try {
        // Who holds the album and whether viewers may download are the
        // album's own; who it is shared with is a list of its own.
        const responses = await Promise.all([
          fetch(this._api()),
          fetch(this._api('/shares')),
        ]);
        const refused = responses.find((response) => !response.ok);
        if (refused) error = await window.apiErrorFrom(refused, failed);
        else [album, shares] = await Promise.all(responses.map((response) => response.json()));
      } catch (_) {
        error = failed;
      }
      if (!opening.isCurrent()) return;
      if (error) {
        this.membersError = error;
        this.owner = null;
        this.shares = [];
      } else {
        this.owner = album.group
          ? { type: 'group', ...album.group }
          : { type: 'user', ...album.owner };
        this.shares = shares.map(albumShareEntry);
        this.savedAllowDownload = album.allow_download;
      }
      this.loading = false;
    },

    async loadGroups() {
      try {
        const response = await fetch('/api/v1/groups');
        this.groups = response.ok ? await response.json() : [];
      } catch (_) {
        this.groups = [];
      }
    },

    // Every member as the modal shows them: the saved ones with their
    // staged role or removal, then the staged additions.
    displayList() {
      const saved = this.shares.map((share) => {
        const key = albumShareKey(share.type, share.id);
        return {
          ...share,
          key,
          role: this.pendingRoles.has(key) ? this.pendingRoles.get(key) : share.role,
          _pending: false,
          _removed: this.pendingRemovals.has(key),
        };
      });
      const added = this.pendingAdds.map((target) => ({
        ...target,
        key: albumShareKey(target.type, target.id),
        _pending: true,
        _removed: false,
      }));
      return [...saved, ...added];
    },

    allowDownload() {
      return this.pendingAllowDownload === null ? this.savedAllowDownload : this.pendingAllowDownload;
    },

    hasChanges() {
      return this.pendingAdds.length > 0
        || this.pendingRemovals.size > 0
        || this.pendingRoles.size > 0
        || this.pendingAllowDownload !== null;
    },

    // Groups neither in the album nor staged, nor the one owning it.
    selectableGroups() {
      const taken = new Set(
        this.displayList()
          .filter((entry) => entry.type === 'group' && !entry._removed)
          .map((entry) => String(entry.id)),
      );
      if (this.owner && this.owner.type === 'group') taken.add(String(this.owner.id));
      return this.groups.filter((group) => !taken.has(String(group.id)));
    },

    stageAdd(target) {
      if (this.saving || !target || !target.type) return;
      if (this.owner && this.owner.type === target.type && String(this.owner.id) === String(target.id)) return;
      const key = albumShareKey(target.type, target.id);
      if (this.shares.some((share) => albumShareKey(share.type, share.id) === key)) {
        // Adding back a member staged for removal keeps them.
        this.undoRemove(key);
        return;
      }
      if (this.pendingAdds.some((t) => albumShareKey(t.type, t.id) === key)) return;
      this.pendingAdds = [...this.pendingAdds, { ...target, role: this.roles[0].value }];
    },

    stageRemove(key) {
      if (this.pendingAdds.some((t) => albumShareKey(t.type, t.id) === key)) {
        this.pendingAdds = this.pendingAdds.filter((t) => albumShareKey(t.type, t.id) !== key);
        return;
      }
      this.pendingRemovals = new Set([...this.pendingRemovals, key]);
    },

    undoRemove(key) {
      const removals = new Set(this.pendingRemovals);
      removals.delete(key);
      this.pendingRemovals = removals;
    },

    stageRoleChange(key, role, pending) {
      if (pending) {
        this.pendingAdds = this.pendingAdds.map((t) => (
          albumShareKey(t.type, t.id) === key ? { ...t, role } : t
        ));
        return;
      }
      const roles = new Map(this.pendingRoles);
      const saved = this.shares.find((share) => albumShareKey(share.type, share.id) === key);
      if (saved && saved.role === role) {
        roles.delete(key);
      } else {
        roles.set(key, role);
      }
      this.pendingRoles = roles;
    },

    stageAllowDownload(value) {
      this.pendingAllowDownload = value === this.savedAllowDownload ? null : value;
    },

    roleHint(role) {
      const found = this.roles.find((r) => r.value === role);
      return found ? found.hint : '';
    },

    entryName(entry) {
      return entry.type === 'user' ? entry.username : entry.name;
    },

    entrySubtitle(entry) {
      if (entry.type === 'project') return gettext('Project');
      if (entry.type === 'group') return gettext('Group');
      return `${entry.first_name || ''} ${entry.last_name || ''}`.trim();
    },

    // One request per change; a failure leaves the others in place and is
    // counted in the message, with the reason the first one gave. Every
    // request is built before the first one leaves: closing the dialog while
    // they run, or opening it on another album, changes none of them.
    async save() {
      if (!this.albumUuid || !this.hasChanges() || this.saving) return;
      const opening = this._openings.join();
      const { albumUuid } = this;
      const albumUrl = this._api();
      const sharesUrl = this._api('/shares');
      // Resolves to null when the change went through, else to why it did
      // not: empty when the server said nothing.
      const send = (method, url, body) => fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
        body: body === undefined ? undefined : JSON.stringify(body),
      }).then((response) => (response.ok ? null : window.apiErrorFrom(response, '')), () => '');
      const requests = [];
      for (const target of this.pendingAdds) {
        const body = { ...albumShareTarget(target.type, target.id), role: target.role };
        requests.push(() => send('POST', sharesUrl, body));
      }
      const saved = new Map(
        this.shares.map((share) => [albumShareKey(share.type, share.id), share.shareUuid]),
      );
      for (const [key, role] of this.pendingRoles) {
        requests.push(() => send('PATCH', `${ALBUM_SHARES_API}/${saved.get(key)}`, { role }));
      }
      for (const key of this.pendingRemovals) {
        requests.push(() => send('DELETE', `${ALBUM_SHARES_API}/${saved.get(key)}`));
      }
      if (this.pendingAllowDownload !== null) {
        const body = { allow_download: this.pendingAllowDownload };
        requests.push(() => send('PATCH', albumUrl, body));
      }
      this.saving = true;
      this._savingAlbums.add(albumUuid);
      let failed = 0;
      let reason = '';
      try {
        for (const request of requests) {
          const refusal = await request();
          if (refusal === null) continue;
          failed += 1;
          reason = reason || refusal;
        }
      } finally {
        this._savingAlbums.delete(albumUuid);
        if (this.albumUuid === albumUuid) this.saving = false;
      }
      if (failed) {
        const summary = interpolate(ngettext(
          'Some changes failed (%(count)s error)',
          'Some changes failed (%(count)s errors)',
          failed,
        ), { count: failed }, true);
        window.AppAlert.error(reason ? `${summary} - ${reason}` : summary);
      } else {
        window.AppAlert.success(gettext('Sharing updated'));
      }
      window.dispatchEvent(new CustomEvent('album-shares-changed', { detail: { uuid: albumUuid } }));
      if (opening.isCurrent()) this.closeModal();
      else if (this.albumUuid === albumUuid) await this.loadMembers();
    },

    closeModal() {
      this._openings.cancel();
      const dialog = this.$refs.dialog;
      if (dialog && dialog.open) dialog.close();
      this.albumUuid = null;
      this._resetStaged();
      this.closeLinkForm();
    },

    // ── Public links ────────────────────────────────────

    async loadLinks() {
      const opening = this._openings.join();
      const load = this._linkLoads.start();
      const failed = gettext('The public links could not be loaded.');
      this.linksLoading = true;
      this.linksError = '';
      let links = [];
      let error = '';
      try {
        const response = await fetch(this._api('/links'));
        if (response.ok) links = (await response.json()).map(albumLinkRow);
        else error = await window.apiErrorFrom(response, failed);
      } catch (_) {
        error = failed;
      }
      if (!opening.isCurrent() || !load.isCurrent()) return;
      this.links = links;
      this.linksError = error;
      this.linksLoading = false;
    },

    closeLinkForm() {
      this.showLinkForm = false;
      this.resetLinkFields();
      this.newLinkAllowDownload = false;
    },

    // A link of the album changed: its links are read again when the ones on
    // screen, or on their way, may date from before that, or are missing.
    async _refreshLinks(opening, albumUuid) {
      if (this.albumUuid !== albumUuid) return;
      if (!opening.isCurrent() || this.linksLoading || this.linksError) await this.loadLinks();
    },

    async createLink() {
      if (!this.albumUuid || this.creatingLink) return;
      const opening = this._openings.join();
      const { albumUuid } = this;
      this.creatingLink = true;
      const body = { allow_download: !!this.newLinkAllowDownload, ...this.linkFieldsBody() };
      try {
        const response = await fetch(this._api('/links'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify(body),
        });
        if (response.ok) {
          const link = albumLinkRow(await response.json());
          if (opening.isCurrent()) {
            this.links = [link, ...this.links];
            this.closeLinkForm();
            this.copyLinkUrl(link.url);
          }
          await this._refreshLinks(opening, albumUuid);
        } else {
          window.AppAlert.error(await window.apiErrorFrom(response, gettext('Failed to create the link')));
        }
      } catch (_) {
        window.AppAlert.error(gettext('Failed to create the link'));
      }
      if (opening.isCurrent()) this.creatingLink = false;
    },

    async revokeLink(linkUuid) {
      const opening = this._openings.join();
      const { albumUuid } = this;
      try {
        const response = await fetch(`${ALBUM_LINKS_API}/${linkUuid}`, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (!response.ok && response.status !== 404) {
          window.AppAlert.error(await window.apiErrorFrom(response, gettext('Failed to revoke the link')));
          return;
        }
        this.links = this.links.filter((link) => link.uuid !== linkUuid);
        await this._refreshLinks(opening, albumUuid);
      } catch (_) {
        window.AppAlert.error(gettext('Failed to revoke the link'));
      }
    },

    formatExpiry(expiresAt) {
      if (!expiresAt) return gettext('Permanent');
      return interpolate(gettext('Until %(date)s'), { date: this.linkExpiryDay(expiresAt) }, true);
    },

    viewsLabel(count) {
      const views = count || 0;
      return interpolate(ngettext('%(count)s view', '%(count)s views', views), { count: views }, true);
    },
  };
};
