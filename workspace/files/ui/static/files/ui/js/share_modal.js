// The public-link form both share modals have (this one and the album one,
// photos/album_share.js): an optional expiry day and password, a link to copy.
// Pairs with the public_link_fields.html partial.
window.publicLinkFormMixin = function publicLinkFormMixin() {
  return {
    showLinkForm: false,
    creatingLink: false,
    newLinkExpiry: '',
    newLinkPassword: '',
    // The field is masked until the sender asks otherwise.
    linkPasswordRevealed: false,

    resetLinkFields() {
      this.newLinkExpiry = '';
      this.newLinkPassword = '';
      this.linkPasswordRevealed = false;
    },

    // The request fields for what the form holds. The picked day means
    // "valid through that day" in the user's zone.
    linkFieldsBody() {
      const body = {};
      if (this.newLinkExpiry) {
        const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
        body.expires_at = window.wallClockToIso(this.newLinkExpiry + 'T23:59:59', tz);
      }
      if (this.newLinkPassword) body.password = this.newLinkPassword;
      return body;
    },

    // The day a link expires. Expiry is stored as end-of-day in the user's
    // zone: formatting in that zone shows the day the user picked.
    linkExpiryDay(expiresAt) {
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      const locale = window.getUserLocale ? window.getUserLocale() : undefined;
      return new Date(expiresAt).toLocaleDateString(locale, { timeZone: tz });
    },

    copyLinkUrl(url) {
      navigator.clipboard.writeText(url)
        .then(() => window.AppAlert.success(gettext('Link copied to clipboard'), { duration: 2000 }))
        .catch(() => {});
    },
  };
};

window.shareModal = function shareModal() {
  return {
    ...publicLinkFormMixin(),
    fileUuid: null,
    fileName: '',
    nodeType: 'file',
    // Existing shares, each { uuid, type, target, permission }: `type` is
    // 'user', 'group' or 'project', `target` what the server says of it.
    shares: [],
    groups: [],        // every group, for the group picker
    pendingAdds: [],   // targets to add (staged), each { type, target, permission }
    pendingRemovals: new Set(), // entry keys to remove (staged)
    pendingPermissionChanges: new Map(), // entry key -> newPermission for existing shares
    loading: false,
    saving: false,
    // Share links state
    shareLinks: [],
    linksLoading: false,
    newLinkMode: 'read',
    newLinkMaxBytes: '',
    newLinkMaxCount: '',
    // The generator is mounted under x-if, so closing it tears the panel down
    // and its destroy() drops the value it drew.
    linkGeneratorOpen: false,
    // Whether the password field still holds the panel's value. A redraw after
    // Use rewrites the field only while this holds, so the link is never
    // created with one password while the panel shows, and copies, another.
    linkPasswordFollowsGenerator: false,
    // Reported beside the panel, not through AppAlert: the toasts render
    // under the dialog's backdrop, out of sight of whoever pressed Copy.
    linkGeneratorError: '',
    // A link that could not be created or revoked, reported the same way.
    linkError: '',
    // The link whose QR code is unfolded under its row, one at a time, and
    // whether its image failed to load.
    qrLinkUuid: null,
    qrFailed: false,

    // A user and a group are named by an id, a project by its uuid.
    targetId(entry) {
      return entry.type === 'project' ? entry.target.uuid : entry.target.id;
    },

    // A share is addressed to a user or a group, and the two id spaces
    // overlap, so every entry is keyed by both.
    entryKey(entry) {
      return entry.type + ':' + this.targetId(entry);
    },

    // The entry of a share as the server answers it: its one target that
    // is not null says who it is with.
    shareEntry(share) {
      const type = ['user', 'group', 'project'].find(name => share[name]);
      return { uuid: share.uuid, type, target: share[type], permission: share.permission };
    },

    get displayList() {
      const permChanges = this.pendingPermissionChanges;
      const existing = this.shares.map(s => {
        const key = this.entryKey(s);
        return {
          ...s,
          key,
          permission: permChanges.has(key) ? permChanges.get(key) : s.permission,
          _pending: false,
          _removed: this.pendingRemovals.has(key),
        };
      });
      const added = this.pendingAdds.map(t => ({
        ...t,
        key: this.entryKey(t),
        permission: t.permission || 'ro',
        _pending: true,
        _removed: false,
      }));
      return [...existing, ...added];
    },

    get hasChanges() {
      return this.pendingAdds.length > 0 || this.pendingRemovals.size > 0 || this.pendingPermissionChanges.size > 0;
    },

    init() {
      window.addEventListener('open-share-modal', (e) => {
        this.fileUuid = e.detail.uuid;
        this.fileName = e.detail.name;
        this.nodeType = e.detail.nodeType || 'file';
        this.pendingAdds = [];
        this.pendingRemovals = new Set();
        this.pendingPermissionChanges = new Map();
        this.linkError = '';
        this.loadShares();
        this.loadGroups();
        this.loadShareLinks();
        this.$nextTick(() => {
          const dlg = this.$refs.shareDialog;
          if (dlg && !dlg.open) dlg.showModal();
          // The header's close button comes first: the focus goes to the
          // first field shown, the search for someone to share with.
          const field = dlg && Array.from(dlg.querySelectorAll('input[type="text"], input[type="search"]'))
            .find((input) => input.offsetParent !== null);
          if (field) field.focus();
        });
      });

      window.addEventListener('share-user-selected', (e) => {
        this.stageAdd({ type: 'user', target: e.detail.user });
      });
      window.addEventListener('share-group-selected', (e) => {
        this.stageAdd({ type: 'group', target: e.detail.group });
      });
    },

    async loadShares() {
      if (!this.fileUuid) return;
      this.loading = true;
      try {
        const resp = await fetch(`/api/v1/files/${this.fileUuid}/shares`, {
          credentials: 'same-origin',
        });
        if (resp.ok) {
          this.shares = (await resp.json()).map(share => this.shareEntry(share));
        }
      } catch (e) {
        this.shares = [];
      } finally {
        this.loading = false;
      }
    },

    async loadGroups() {
      try {
        const resp = await fetch('/api/v1/groups', { credentials: 'same-origin' });
        this.groups = resp.ok ? await resp.json() : [];
      } catch (e) {
        this.groups = [];
      }
    },

    // Groups not already shared with or staged, for the group picker.
    selectableGroups() {
      const taken = new Set(
        this.displayList
          .filter(entry => entry.type === 'group' && !entry._removed)
          .map(entry => String(entry.target.id))
      );
      return this.groups.filter(g => !taken.has(String(g.id)));
    },

    stageAdd(entry) {
      if (!entry || !entry.type || !entry.target) return;
      const key = this.entryKey(entry);
      // Already in existing shares?
      if (this.shares.some(s => this.entryKey(s) === key)) {
        // If it was marked for removal, undo that
        if (this.pendingRemovals.has(key)) {
          this.pendingRemovals.delete(key);
          this.pendingRemovals = new Set(this.pendingRemovals);
        }
        return;
      }
      // Already in pending adds?
      if (this.pendingAdds.some(t => this.entryKey(t) === key)) return;
      this.pendingAdds = [...this.pendingAdds, { ...entry, permission: 'ro' }];
    },

    stageRemove(key) {
      // If it's a pending add, just remove from the list
      const idx = this.pendingAdds.findIndex(t => this.entryKey(t) === key);
      if (idx !== -1) {
        this.pendingAdds = this.pendingAdds.filter(t => this.entryKey(t) !== key);
        return;
      }
      // Otherwise mark existing share for removal
      this.pendingRemovals.add(key);
      this.pendingRemovals = new Set(this.pendingRemovals);
    },

    undoRemove(key) {
      this.pendingRemovals.delete(key);
      this.pendingRemovals = new Set(this.pendingRemovals);
    },

    stagePermissionChange(key, permission, isPending) {
      if (isPending) {
        // Update permission on pending add
        this.pendingAdds = this.pendingAdds.map(t =>
          this.entryKey(t) === key ? { ...t, permission } : t
        );
        return;
      }
      // For existing shares, check if it differs from original
      const original = this._shareAt(key);
      if (original && original.permission === permission) {
        this.pendingPermissionChanges.delete(key);
      } else {
        this.pendingPermissionChanges.set(key, permission);
      }
      this.pendingPermissionChanges = new Map(this.pendingPermissionChanges);
    },

    // The existing share behind an entry key.
    _shareAt(key) {
      return this.shares.find(s => this.entryKey(s) === key);
    },

    // Display name and kind label of an entry, whatever its target type.
    entryName(entry) {
      return entry.type === 'user' ? entry.target.username : entry.target.name;
    },

    entrySubtitle(entry) {
      if (entry.type === 'project') return gettext('Project');
      if (entry.type === 'group') return gettext('Group');
      return ((entry.target.first_name || '') + ' ' + (entry.target.last_name || '')).trim();
    },

    async save() {
      if (!this.fileUuid || !this.hasChanges) return;
      this.saving = true;
      const csrfToken = getCSRFToken();
      const headers = {
        'Content-Type': 'application/json',
        'X-CSRFToken': csrfToken,
      };
      let errors = 0;
      let refusal = null;
      const send = async (url, options) => {
        try {
          const resp = await fetch(url, { headers, ...options });
          if (!resp.ok) {
            errors++;
            refusal = refusal || await resp.json().catch(() => null);
          }
        } catch (e) { errors++; }
      };
      const shareUrl = (share) => `/api/v1/files/shares/${share.uuid}`;

      for (const entry of this.pendingAdds) {
        await send(`/api/v1/files/${this.fileUuid}/shares`, {
          method: 'POST',
          body: JSON.stringify({ [entry.type]: this.targetId(entry), permission: entry.permission || 'ro' }),
        });
      }

      for (const [key, permission] of this.pendingPermissionChanges) {
        await send(shareUrl(this._shareAt(key)), { method: 'PATCH', body: JSON.stringify({ permission }) });
      }

      for (const key of this.pendingRemovals) {
        await send(shareUrl(this._shareAt(key)), { method: 'DELETE' });
      }

      this.saving = false;

      if (errors > 0 && window.AppAlert) {
        const counted = interpolate(ngettext(
          'Some changes failed (%(count)s error)',
          'Some changes failed (%(count)s errors)',
          errors,
        ), { count: errors }, true);
        // One refused change says why; several keep their count.
        window.AppAlert.error(errors === 1 ? window.apiErrorMessage(refusal, counted) : counted);
      } else if (window.AppAlert) {
        window.AppAlert.success(gettext('Sharing updated'));
      }

      // Reset staged changes, reload, and close
      this.pendingAdds = [];
      this.pendingRemovals = new Set();
      this.pendingPermissionChanges = new Map();
      await this.loadShares();
      window.dispatchEvent(new CustomEvent('shares-changed'));
      // Refresh the folder browser so the shared badge updates. Photos
      // opens this modal on a page with no listing and no folder_nav.js.
      if (window.folderNav) window.folderNav.refreshListing(this.$ajax);
      this.closeModal();
    },

    closeModal() {
      const dlg = this.$refs.shareDialog;
      if (dlg && dlg.open) dlg.close();
      this.fileUuid = null;
      this.fileName = '';
      this.shares = [];
      this.pendingAdds = [];
      this.pendingRemovals = new Set();
      this.pendingPermissionChanges = new Map();
      this.shareLinks = [];
      this.qrLinkUuid = null;
      this.closeLinkForm();
    },

    closeLinkForm() {
      this.showLinkForm = false;
      this.resetLinkFields();
      this.newLinkMode = 'read';
      this.newLinkMaxBytes = '';
      this.newLinkMaxCount = '';
      this.linkGeneratorOpen = false;
      this.linkPasswordFollowsGenerator = false;
      this.linkGeneratorError = '';
    },

    // --- Link password generator ---

    toggleLinkGenerator() {
      this.linkGeneratorOpen = !this.linkGeneratorOpen;
      this.linkGeneratorError = '';
    },

    applyGeneratedLinkPassword(value) {
      if (!value) return;
      this.newLinkPassword = value;
      this.linkPasswordFollowsGenerator = true;
      this.linkPasswordRevealed = true;
      this.linkGeneratorOpen = false;
      this.linkGeneratorError = '';
    },

    // A failed draw announces an empty value; blanking a password the sender
    // already applied would silently drop the protection from the link.
    trackGeneratedLinkPassword(value) {
      if (!this.linkPasswordFollowsGenerator || !value) return;
      this.newLinkPassword = value;
    },

    noteLinkPasswordEdited() {
      this.linkPasswordFollowsGenerator = false;
    },

    // The plain clipboard, with no clearing timer: the sender is about to
    // paste this next to the link, and taking it back would lose it.
    async copyGeneratedLinkPassword(value) {
      if (!value) return;
      try {
        await navigator.clipboard.writeText(value);
        this.linkGeneratorError = '';
      } catch (err) {
        this.linkGeneratorError = gettext('That password could not be copied.');
      }
    },

    // --- Share Links ---

    canShareWithPeople() {
      return this.nodeType === 'file';
    },

    canChooseMode() {
      return this.nodeType === 'folder';
    },

    availableModes() {
      return [
        { value: 'read', label: gettext('Read only') },
        { value: 'drop', label: gettext('Upload only') },
        { value: 'both', label: gettext('Read and upload') },
      ];
    },

    showsCaps() {
      return this.newLinkMode === 'drop' || this.newLinkMode === 'both';
    },

    modeLabel(mode) {
      const found = this.availableModes().find(m => m.value === mode);
      return found ? found.label : mode;
    },

    async loadShareLinks() {
      if (!this.fileUuid) return;
      this.linksLoading = true;
      try {
        const resp = await fetch(`/api/v1/files/${this.fileUuid}/share-links`, {
          credentials: 'same-origin',
        });
        if (resp.ok) this.shareLinks = await resp.json();
      } catch (e) {
        this.shareLinks = [];
      }
      this.linksLoading = false;
    },

    async createShareLink() {
      if (!this.fileUuid) return;
      this.creatingLink = true;
      const csrfToken = getCSRFToken();
      const body = this.linkFieldsBody();
      if (this.canChooseMode()) body.mode = this.newLinkMode;
      if (this.showsCaps()) {
        if (this.newLinkMaxBytes) body.max_file_bytes = Number(this.newLinkMaxBytes);
        if (this.newLinkMaxCount) body.max_file_count = Number(this.newLinkMaxCount);
      }
      this.linkError = '';
      try {
        const resp = await fetch(`/api/v1/files/${this.fileUuid}/share-links`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
          body: JSON.stringify(body),
          credentials: 'same-origin',
        });
        if (resp.ok) {
          this.closeLinkForm();
          await this.loadShareLinks();
        } else {
          this.linkError = await window.apiErrorFrom(resp, gettext('The link could not be created.'));
        }
      } catch (e) {
        this.linkError = gettext('The link could not be created.');
      }
      this.creatingLink = false;
    },

    async deleteShareLink(linkUuid) {
      const csrfToken = getCSRFToken();
      this.linkError = '';
      try {
        const resp = await fetch(`/api/v1/files/share-links/${linkUuid}`, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': csrfToken },
          credentials: 'same-origin',
        });
        // Already gone is what was asked for.
        if (resp.ok || resp.status === 404) {
          this.shareLinks = this.shareLinks.filter(l => l.uuid !== linkUuid);
        } else {
          this.linkError = await window.apiErrorFrom(resp, gettext('The link could not be revoked.'));
        }
      } catch (e) {
        this.linkError = gettext('The link could not be revoked.');
      }
    },

    // --- Link QR code ---

    toggleLinkQr(linkUuid) {
      this.qrLinkUuid = this.qrLinkUuid === linkUuid ? null : linkUuid;
      this.qrFailed = false;
    },

    // svg on screen, png for a download that lands in a gallery or a print job.
    linkQrUrl(link, kind = 'svg') {
      return `${link.qrcode_url}?kind=${kind}`;
    },

    formatLinkExpiry(expiresAt) {
      return expiresAt ? this.linkExpiryDay(expiresAt) : gettext('Permanent');
    },
  };
};
