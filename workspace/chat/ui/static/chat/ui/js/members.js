// Conversation management actions: members, group avatar (with cropper),
// rename / description / clear / leave.
window.chatMembersMixin = function chatMembersMixin() {
  return {
    // ── Add member dialog state ──────────────────────────────
    addMemberSearchQuery: '',
    addMemberResults: [],
    addMemberSelected: [],
    addMemberLoading: false,
    addMemberShowDropdown: false,
    addMemberHighlight: -1,
    addMemberSaving: false,
    // The conversation the dialog was opened for.
    addMemberConversation: null,

    // ── Group avatar cropper state ───────────────────────────
    _cropper: null,
    _cropFile: null,
    // The conversation the picture was picked for.
    _cropConversation: null,
    _cropUploading: false,

    _linkCopied: false,

    // The conversation an action began on, as the page holds it: open, and in
    // the list. Another one may be open by the time a dialog or the server
    // answers: an action keeps the uuid it started from, and changes these.
    _copiesOf(uuid) {
      return [
        this.activeConversation?.uuid === uuid ? this.activeConversation : null,
        this.conversations.find(c => c.uuid === uuid),
      ].filter(Boolean);
    },

    // ── Roles ────────────────────────────────────────────────
    // The server is the gate: these only hide what it would refuse. In a group
    // the name, description, avatar and members are its admins' to change.
    isGroupAdmin(conv = this.activeConversation) {
      return conv?.kind === 'group' && conv.my_role === 'admin';
    },

    canEditConversationDetails(conv = this.activeConversation) {
      return Boolean(conv) && (conv.kind !== 'group' || conv.my_role === 'admin');
    },

    groupAdminCount() {
      return (this.activeConversation?.members || []).filter(m => m.role === 'admin').length;
    },

    // A membership the server answered: it takes its place among the
    // members of its conversation.
    _applyMember(uuid, member) {
      for (const conv of this._copiesOf(uuid)) {
        const others = (conv.members || []).filter(m => m.user.id !== member.user.id);
        const at = (conv.members || []).findIndex(m => m.user.id === member.user.id);
        conv.members = at === -1
          ? [...others, member]
          : [...conv.members.slice(0, at), member, ...conv.members.slice(at + 1)];
        if (member.user.id === this.currentUserId) conv.my_role = member.role;
      }
    },

    async setMemberRole(userId, role) {
      if (!this.isGroupAdmin()) return;
      const { uuid } = this.activeConversation;
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/members/${userId}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: JSON.stringify({ role }),
        });
        if (resp.ok) {
          this._applyMember(uuid, await resp.json());
        }
      } catch (e) {
        console.error('Failed to change member role', e);
      }
    },

    // ── Conversation rename / description / clear / leave ───
    async renameConversation() {
      if (!this.activeConversation) return;
      const { uuid, is_bot_conversation: isBot } = this.activeConversation;
      if (!isBot && !this.isGroupAdmin()) return;
      const current = this.activeConversation.title || '';
      const title = await AppDialog.prompt({
        title: isBot ? gettext('Rename conversation') : gettext('Rename group'),
        message: isBot ? gettext('Enter a new name for this conversation:') : gettext('Enter a new name for this group:'),
        value: current,
        placeholder: isBot ? gettext('Conversation name') : gettext('Group name'),
        okLabel: gettext('Rename'),
        icon: 'pencil',
        iconClass: 'bg-module/15 text-module',
      });
      if (title === null) return;
      const trimmed = title.trim();
      if (!trimmed || trimmed === current) return;

      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: JSON.stringify({ title: trimmed }),
        });
        if (resp.ok) {
          for (const conv of this._copiesOf(uuid)) conv.title = trimmed;
          this.refreshConversationList();
        }
      } catch (e) {
        console.error('Failed to rename conversation', e);
      }
    },

    async editDescription() {
      if (!this.canEditConversationDetails()) return;
      const { uuid } = this.activeConversation;
      const current = this.activeConversation.description || '';
      const description = await AppDialog.prompt({
        title: gettext('Edit description'),
        message: gettext('Enter a description for this conversation:'),
        value: current,
        placeholder: gettext('Add a description...'),
        okLabel: gettext('Save'),
        inputSize: 'textarea',
        icon: 'text',
        iconClass: 'bg-module/15 text-module',
      });
      if (description === null) return;
      const trimmed = description.trim();
      if (trimmed === current) return;

      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: JSON.stringify({ description: trimmed }),
        });
        if (resp.ok) {
          for (const conv of this._copiesOf(uuid)) conv.description = trimmed;
        }
      } catch (e) {
        console.error('Failed to update description', e);
      }
    },


    async clearConversation() {
      if (!this.activeConversation?.can_clear) return;
      const { uuid } = this.activeConversation;
      const ok = await AppDialog.confirm({
        title: gettext('Clear conversation'),
        message: gettext('This will permanently delete all messages and media in this conversation. This cannot be undone.'),
        okLabel: gettext('Clear all'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/messages`, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          if (this.activeConversation?.uuid === uuid) await this._refreshCurrentMessages();
          this.refreshConversationList();
        }
      } catch (e) {
        console.error('Failed to clear conversation', e);
      }
    },

    // Membership of a group-linked conversation follows its auth groups; the
    // backend rejects manual mutations, these guards just hide the affordances.
    isGroupLinkedConversation() {
      return Boolean(this.activeConversation?.groups?.length);
    },

    async leaveConversation() {
      if (!this.activeConversation) return;
      if (this.isGroupLinkedConversation()) return;
      const { uuid } = this.activeConversation;
      const ok = await AppDialog.confirm({
        title: gettext('Leave conversation'),
        message: interpolate(
          gettext('Are you sure you want to leave the conversation "%(name)s"?'),
          { name: this.conversationName(this.activeConversation) },
          true,
        ),
        okLabel: pgettext('conversation', 'Leave'),
        okClass: 'btn-error',
        icon: 'log-out',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      try {
        // Leaving is taking oneself off the members.
        const resp = await fetch(
          `/api/v1/chat/conversations/${uuid}/members/${this.currentUserId}`,
          {
            method: 'DELETE',
            headers: { 'X-CSRFToken': getCSRFToken() },
            credentials: 'same-origin',
          },
        );
        if (resp.ok) this._dropConversation(uuid);
      } catch (e) {
        console.error('Failed to leave conversation', e);
      }
    },

    // Take a conversation this user is no longer in off the page. False
    // when it was not there.
    _dropConversation(uuid) {
      if (!this.conversations.some(c => c.uuid === uuid) && this.activeConversation?.uuid !== uuid) {
        return false;
      }
      this.conversations = this.conversations.filter(c => c.uuid !== uuid);
      if (this.activeConversation?.uuid === uuid) {
        // Cleared first so closing saves no draft for a conversation left for good.
        this.activeConversation = null;
        this.showInfoPanel = false;
        this.closeConversation();
      }
      this.refreshConversationList();
      return true;
    },

    // ── Member management (group only) ────────────────────────
    async addMembersToConversation() {
      if (!this.isGroupAdmin()) return;
      if (this.isGroupLinkedConversation()) return;
      this.addMemberConversation = this.activeConversation;
      this.addMemberSelected = [];
      this.addMemberSearchQuery = '';
      this.addMemberResults = [];
      this.addMemberShowDropdown = false;
      this.addMemberHighlight = -1;
      this.$refs.addMemberDialog.showModal();
      this.$nextTick(() => {
        this.$refs.addMemberSearchInput?.focus();
      });
    },

    async searchUsersForAdd() {
      const q = (this.addMemberSearchQuery || '').trim();
      if (q.length < 2) {
        this.addMemberResults = [];
        this.addMemberShowDropdown = false;
        return;
      }
      this.addMemberLoading = true;
      try {
        // One row more than shown: the caller may be one of them.
        const resp = await fetch(`/api/v1/users?q=${encodeURIComponent(q)}&limit=11`, {
          credentials: 'same-origin',
        });
        if (resp.ok) {
          const users = await resp.json();
          const existingIds = new Set((this.addMemberConversation.members || []).map(m => m.user.id));
          const selectedIds = new Set(this.addMemberSelected.map(u => u.id));
          this.addMemberResults = (users || [])
            .filter(u => u.id !== this.currentUserId)
            .slice(0, 10)
            .filter(u => !existingIds.has(u.id) && !selectedIds.has(u.id));
          this.addMemberHighlight = -1;
          this.addMemberShowDropdown = true;
        }
      } catch (e) {
        console.error('User search failed', e);
      }
      this.addMemberLoading = false;
    },

    handleAddMemberKeydown(e) {
      const results = this.addMemberResults;
      const dropdownOpen = this.addMemberShowDropdown && results.length > 0;

      if (e.key === 'ArrowDown' && dropdownOpen) {
        e.preventDefault();
        this.addMemberHighlight = (this.addMemberHighlight + 1) % results.length;
      } else if (e.key === 'ArrowUp' && dropdownOpen) {
        e.preventDefault();
        this.addMemberHighlight = this.addMemberHighlight <= 0 ? results.length - 1 : this.addMemberHighlight - 1;
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (dropdownOpen && this.addMemberHighlight >= 0 && this.addMemberHighlight < results.length) {
          this.selectAddMember(results[this.addMemberHighlight]);
          this.$refs.addMemberSearchInput?.focus();
        } else if (this.addMemberSelected.length > 0 && !this.addMemberSearchQuery?.trim()) {
          this.confirmAddMembers();
        }
      }
    },

    selectAddMember(user) {
      if (!this.addMemberSelected.find(u => u.id === user.id)) {
        this.addMemberSelected.push(user);
      }
      this.addMemberSearchQuery = '';
      this.addMemberResults = [];
      this.addMemberHighlight = -1;
      this.addMemberShowDropdown = false;
    },

    removeAddMember(userId) {
      this.addMemberSelected = this.addMemberSelected.filter(u => u.id !== userId);
    },

    async confirmAddMembers() {
      if (!this.addMemberSelected.length || !this.addMemberConversation) return;
      const { uuid } = this.addMemberConversation;
      this.addMemberSaving = true;
      // One request per person: each answers the membership it made.
      const url = `/api/v1/chat/conversations/${uuid}/members`;
      const refused = [];
      // What the server said of the first person it refused.
      let refusal = null;
      for (const user of this.addMemberSelected) {
        try {
          const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            credentials: 'same-origin',
            body: JSON.stringify({ user: user.id }),
          });
          if (resp.ok) {
            this._applyMember(uuid, await resp.json());
          } else {
            refused.push(user);
            refusal ??= await resp.json().catch(() => null);
          }
        } catch (e) {
          console.error('Failed to add a member', e);
          refused.push(user);
        }
      }
      // Whoever could not be added stays selected, to be tried again.
      this.addMemberSelected = refused;
      if (refused.length === 0) this.$refs.addMemberDialog.close();
      else window.AppAlert.error(window.apiErrorMessage(refusal, gettext('Some people could not be added')));
      this.refreshConversationList();
      this.addMemberSaving = false;
    },

    async removeMember(userId) {
      if (!this.isGroupAdmin()) return;
      if (this.isGroupLinkedConversation()) return;
      const { uuid } = this.activeConversation;
      const member = this.activeConversation.members?.find(m => m.user.id === userId);
      const ok = await AppDialog.confirm({
        title: gettext('Remove member'),
        message: member
          ? interpolate(gettext('Remove %(name)s from this group?'), { name: this.memberDisplayName(member) }, true)
          : gettext('Remove this member from this group?'),
        okLabel: pgettext('confirm button', 'Remove'),
        okClass: 'btn-error',
        icon: 'user-minus',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/members/${userId}`, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          for (const conv of this._copiesOf(uuid)) {
            conv.members = (conv.members || []).filter(m => m.user.id !== userId);
          }
          this.refreshConversationList();
        }
      } catch (e) {
        console.error('Failed to remove member', e);
      }
    },

    // ── Group avatar (with cropper) ──────────────────────────
    uploadGroupAvatar(fileInput) {
      if (!this.isGroupAdmin()) return;
      const file = fileInput.files?.[0];
      if (!file) return;
      this._cropFile = file;
      this._cropConversation = this.activeConversation;

      const reader = new FileReader();
      reader.onload = async (e) => {
        if (this._cropper) {
          this._cropper.destroy();
          this._cropper = null;
        }
        this.$refs.cropperImage.src = e.target.result;
        this.$refs.cropperDialog.showModal();

        try {
          const cropper = await window.avatarCropper.create(this.$refs.cropperImage);
          // Cancelled, or another file picked, while the picture was decoding.
          if (this._cropFile !== file) {
            cropper.destroy();
            return;
          }
          this._cropper = cropper;
        } catch (err) {
          console.error('Failed to read the group avatar picture', err);
          if (this._cropFile === file) this.cancelAvatarCrop();
        }
      };
      reader.readAsDataURL(file);
      fileInput.value = '';
    },

    async confirmAvatarCrop() {
      if (!this._cropper || !this._cropFile || !this._cropConversation) return;
      const { uuid } = this._cropConversation;
      this._cropUploading = true;

      const data = window.avatarCropper.crop(this._cropper);
      const formData = new FormData();
      formData.append('file', this._cropFile);
      formData.append('crop_x', data.x);
      formData.append('crop_y', data.y);
      formData.append('crop_w', data.width);
      formData.append('crop_h', data.height);

      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/avatar`, {
          method: 'PUT',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: formData,
        });
        if (resp.ok) {
          const bust = String(Date.now());
          for (const conv of this._copiesOf(uuid)) {
            conv.has_avatar = true;
            conv._avatar_bust = bust;
          }
          this.refreshConversationList();
        }
      } catch (e) {
        console.error('Failed to upload group avatar', e);
      } finally {
        this._cropUploading = false;
        this.$refs.cropperDialog.close();
        if (this._cropper) {
          this._cropper.destroy();
          this._cropper = null;
        }
        this._cropFile = null;
        this._cropConversation = null;
      }
    },

    cancelAvatarCrop() {
      this.$refs.cropperDialog.close();
      if (this._cropper) {
        this._cropper.destroy();
        this._cropper = null;
      }
      this._cropFile = null;
      this._cropConversation = null;
    },

    async removeGroupAvatar() {
      if (!this.isGroupAdmin()) return;
      const { uuid } = this.activeConversation;

      const ok = await AppDialog.confirm({
        title: gettext('Remove avatar'),
        message: gettext('Remove the group avatar?'),
        okLabel: pgettext('confirm button', 'Remove'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;

      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}/avatar`, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (resp.ok) {
          for (const conv of this._copiesOf(uuid)) {
            conv.has_avatar = false;
            conv._avatar_bust = null;
          }
          this.refreshConversationList();
        }
      } catch (e) {
        console.error('Failed to remove group avatar', e);
      }
    },

    copyConversationLink(uuid) {
      const id = uuid || this.activeConversation?.uuid;
      if (!id) return;
      const url = `${window.location.origin}/chat/${id}`;
      navigator.clipboard.writeText(url).then(() => {
        this._linkCopied = true;
        setTimeout(() => { this._linkCopied = false; }, 2000);
      });
    },
  };
};
