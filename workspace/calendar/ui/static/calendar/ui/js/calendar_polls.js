// Polls UI: list, create, edit, detail (voting grid), finalize, share,
// and invitee management. Backend already lives in calendar/views/polls.py.
// Calls into pollUtils helpers from polls.js for vote-class/icon and
// slot date/time formatting (kept in polls.js because they're shared with
// the standalone /polls/<token> guest-vote page).
window.calendarPollsMixin = function calendarPollsMixin() {
  const POLL_PAGE_SIZE = 200;

  return {
    _pollLoads: window.latestOnly(),

    // Note: must be a method (not a getter). Mixins are spread into the data
    // object via `...calendarPollsMixin()`, and spreading evaluates getters
    // at composition time - which both crashes (this.pollSearch is undefined
    // at spread time) and loses reactivity. Methods are evaluated per render
    // against the merged `this`, so they see live state.
    filteredPolls() {
      const search = (this.pollSearch || '').trim();
      if (!search) return this.polls;
      const q = search.toLowerCase();
      return this.polls.filter(p => p.title.toLowerCase().includes(q));
    },

    openPollList() {
      this.showPollListModal = true;
      this.pollSearch = '';
      this.loadPolls();

    },

    async loadPolls() {
      const requestId = this.pollsRequestId = (this.pollsRequestId || 0) + 1;
      this.pollsLoading = true;
      try {
        // Read whole, a page at a time: the search box filters what is on
        // screen, so a poll left on a later page would never be found.
        const polls = [];
        let complete = false;
        for (let offset = 0; ; offset += POLL_PAGE_SIZE) {
          const params = new URLSearchParams({
            scope: this.pollFilter,
            limit: String(POLL_PAGE_SIZE),
            offset: String(offset),
          });
          if (!this.pollShowClosed) params.set('status', 'open');
          const resp = await fetch(`/api/v1/calendar/polls?${params}`, { credentials: 'same-origin' });
          if (requestId !== this.pollsRequestId) return;
          if (!resp.ok) break;
          polls.push(...await resp.json());
          if (requestId !== this.pollsRequestId) return;
          if (resp.headers.get('X-Has-More') !== 'true') { complete = true; break; }
        }
        if (complete) this.polls = polls;
      } catch (e) {}
      if (requestId === this.pollsRequestId) {
        this.pollsLoading = false;
      }
    },

    setPollFilter(filter) {
      this.pollFilter = filter;
      this.loadPolls();
    },

    togglePollShowClosed() {
      this.pollShowClosed = !this.pollShowClosed;
      this.loadPolls();
    },

    openPollCreate() {
      this.showPollListModal = false;
      this.showPollCreateModal = true;
      this.pollForm = { title: '', description: '', slots: [{ start: '', end: '', showEnd: false }, { start: '', end: '', showEnd: false }] };
      this.pollFormError = null;

    },

    addPollSlot() {
      this.pollForm.slots.push({ start: '', end: '', showEnd: false });

    },

    removePollSlot(i) {
      if (this.pollForm.slots.length > 2) {
        this.pollForm.slots.splice(i, 1);

      }
    },

    async submitPoll() {
      if (!this.pollForm.title.trim()) return;
      const validSlots = this.pollForm.slots.filter(s => s.start);
      if (validSlots.length < 2) {
        this.pollFormError = gettext('At least 2 time slots with a start time are required.');
        return;
      }
      this.pollCreating = true;
      this.pollFormError = null;
      try {
        const resp = await fetch('/api/v1/calendar/polls', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({
            title: this.pollForm.title.trim(),
            description: this.pollForm.description,
            slots: validSlots.map(s => ({
              start: window.wallClockToIso(s.start, window.getUserTimeZone ? window.getUserTimeZone() : undefined),
              end: s.end ? window.wallClockToIso(s.end, window.getUserTimeZone ? window.getUserTimeZone() : undefined) : null,
            })),
          }),
        });
        if (resp.ok) {
          const created = await resp.json();
          this.showPollCreateModal = false;
          this.openPollDetail(created.uuid);
        } else {
          this.pollFormError = await window.apiErrorFrom(resp, gettext('Failed to create poll.'));
        }
      } catch (e) {
        this.pollFormError = gettext('Network error. Please try again.');
      }
      this.pollCreating = false;
    },

    // `restoring`: a back or forward already put the URL in place.
    async openPollDetail(uuid, restoring = false) {
      this.showPollListModal = false;
      this.showPollDetailModal = true;
      this.currentPoll = null;
      this.currentPollLoading = true;
      this.pollMyVotes = {};
      this.pollFinalizeSlotId = null;
      if (!restoring) this._setPollUrl(uuid);
      await this.loadPoll(uuid);

    },

    closePollDetail() {
      this._pollLoads.cancel();
      this.currentPollLoading = false;
      this.showPollDetailModal = false;
      this._setPollUrl(null);
    },

    // Rewrites the entry it opens over: the poll modal adds no entry of its own.
    _setPollUrl(pollId) {
      const params = new URLSearchParams(window.location.search);
      if (pollId) {
        params.set('poll', pollId);
      } else {
        params.delete('poll');
      }
      const qs = params.toString();
      const url = window.location.pathname + (qs ? '?' + qs : '');
      window.navHistory.replace(url);
    },

    // An answer for another poll than the one on screen must not land on it.
    _isPollShown(uuid) {
      return this.currentPoll?.uuid === uuid;
    },

    async loadPoll(uuid) {
      const load = this._pollLoads.start();
      if (!isValidUuid(uuid)) {
        // Bail without leaving the modal stuck on its loading spinner if the
        // ?poll= query param was malformed.
        this.currentPollLoading = false;
        this.showPollDetailModal = false;
        this._setPollUrl(null);
        return;
      }
      this.currentPollLoading = true;
      this.currentPollError = null;
      let loaded = false;
      try {
        const resp = await fetch(`/api/v1/calendar/polls/${uuid}`, { credentials: 'same-origin' });
        if (!load.isCurrent()) return;
        if (resp.ok) {
          const poll = await resp.json();
          if (!load.isCurrent()) return;
          // Pre-populate my votes
          const userId = String(document.body.dataset.userId);
          const myVotes = {};
          for (const vote of (poll.votes || [])) {
            if (vote.user && String(vote.user.id) === userId) {
              myVotes[vote.slot] = vote.choice;
            }
          }
          this.currentPoll = poll;
          this.pollMyVotes = myVotes;
          loaded = true;
        }
      } catch (e) {}
      if (!load.isCurrent()) return;
      this.currentPollLoading = false;
      if (!loaded) this.currentPollError = gettext('Failed to load poll.');
    },

    pollCycleVote(slotId) {
      const cycle = ['yes', 'maybe', 'no'];
      const current = this.pollMyVotes[slotId];
      const idx = cycle.indexOf(current);
      const next = cycle[(idx + 1) % cycle.length];
      this.pollMyVotes = { ...this.pollMyVotes, [slotId]: next };
    },

    async submitPollVotes() {
      if (!this.currentPoll) return;
      const votes = Object.entries(this.pollMyVotes).map(([slot, choice]) => ({ slot, choice }));
      if (votes.length === 0) return;
      const pollUuid = this.currentPoll.uuid;
      this.pollVoting = true;
      try {
        const resp = await fetch(`/api/v1/calendar/polls/${pollUuid}/vote`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ votes }),
        });
        if (resp.ok) {
          const poll = await resp.json();
          if (this._isPollShown(pollUuid)) this.currentPoll = poll;
          if (window.AppAlert) window.AppAlert.success(gettext('Votes saved!'), { duration: 2000 });
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not save your votes.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not save your votes.'));
      }
      this.pollVoting = false;
    },

    async finalizePoll() {
      if (!this.currentPoll || !this.pollFinalizeSlotId) return;
      const pollUuid = this.currentPoll.uuid;
      this.pollFinalizing = true;
      try {
        const resp = await fetch(`/api/v1/calendar/polls/${pollUuid}/finalize`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ slot: this.pollFinalizeSlotId }),
        });
        if (resp.ok) {
          const poll = await resp.json();
          if (this._isPollShown(pollUuid)) this.currentPoll = poll;
          if (this.calendar) this.calendar.refetchEvents();
          this.refetchAgenda();
          if (window.AppAlert) window.AppAlert.success(gettext('Poll finalized! Event created.'), { duration: 3000 });
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not finalize the poll.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not finalize the poll.'));
      }
      this.pollFinalizing = false;
    },

    async deletePoll(uuid) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete poll'),
        message: gettext('Delete this poll and all its votes?'),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        const resp = await fetch(`/api/v1/calendar/polls/${uuid}`, {
          method: 'DELETE',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (resp.ok) {
          if (this.showPollDetailModal) {
            this.closePollDetail();
            this.openPollList();
          } else {
            this.loadPolls();
          }
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not delete the poll.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not delete the poll.'));
      }
    },

    copyPollShareLink() {
      if (!this.currentPoll?.share_url) return;
      navigator.clipboard.writeText(this.currentPoll.share_url).then(() => {
        if (window.AppAlert) window.AppAlert.success(gettext('Share link copied!'), { duration: 2000 });
      }).catch(() => {
        if (window.AppAlert) window.AppAlert.error(gettext('Failed to copy link'));
      });
    },

    pollParticipants() {
      if (!this.currentPoll?.votes) return [];
      const currentUserId = String(document.body.dataset.userId);
      const map = new Map();
      for (const vote of this.currentPoll.votes) {
        if (vote.user && String(vote.user.id) === currentUserId) continue;
        const key = vote.user ? `u-${vote.user.id}` : `g-${vote.guest_name}`;
        if (!map.has(key)) {
          map.set(key, {
            key,
            name: vote.user ? vote.user.username : vote.guest_name,
            isUser: !!vote.user,
            userId: vote.user?.id,
            votes: {},
          });
        }
        map.get(key).votes[vote.slot] = vote.choice;
      }
      return Array.from(map.values());
    },

    pollVoteClass(choice) { return pollUtils.voteClass(choice); },
    pollVoteIcon(choice) { return pollUtils.voteIcon(choice); },
    pollChosenSlot() { return pollUtils.chosenSlot(this.currentPoll); },
    isPollChosenSlot(slotUuid) { return pollUtils.isChosenSlot(this.currentPoll, slotUuid); },
    formatPollSlotDate(slot) { return pollUtils.formatSlotDate(slot); },
    formatPollSlotTime(slot) { return pollUtils.formatSlotTime(slot); },

    // The invitees of a poll are one field of it, sent whole. The list is
    // read again first: sent from the one this tab holds, it would drop an
    // invitee added from another tab since, and the votes they cast with it.
    // Resolves to null once saved, else to what to tell the user: why the
    // server refused, or `failure`.
    async _changePollInvitees(change, failure) {
      const uuid = this.currentPoll.uuid;
      const url = `/api/v1/calendar/polls/${uuid}`;
      try {
        const fresh = await fetch(url, { credentials: 'same-origin' });
        if (!fresh.ok) return await window.apiErrorFrom(fresh, failure);
        const invited = (await fresh.json()).invitees.map(i => i.id);
        const resp = await fetch(url, {
          method: 'PATCH',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ invitees: change(invited) }),
        });
        if (!resp.ok) return await window.apiErrorFrom(resp, failure);
        const poll = await resp.json();
        if (this._isPollShown(uuid)) this.currentPoll = poll;
        return null;
      } catch (e) {
        return failure;
      }
    },

    async addPollInvitee(event) {
      const user = event.detail.user;
      if (!this.currentPoll) return;
      if ((this.currentPoll.invitees || []).some(i => i.id === user.id)) return;
      const refusal = await this._changePollInvitees(
        ids => (ids.includes(user.id) ? ids : [...ids, user.id]),
        interpolate(gettext('Could not invite %(name)s.'), { name: user.username }, true),
      );
      if (refusal) {
        window.AppAlert?.error(refusal);
      } else {
        window.AppAlert?.success(interpolate(gettext('%(name)s invited!'), { name: user.username }, true), { duration: 2000 });
      }
    },

    async removePollInvitee(userId) {
      if (!this.currentPoll) return;
      const refusal = await this._changePollInvitees(
        ids => ids.filter(id => id !== userId),
        gettext('Could not remove the invitation.'),
      );
      if (refusal) {
        window.AppAlert?.error(refusal);
      } else {
        window.AppAlert?.success(gettext('Invitation removed'), { duration: 2000 });
      }
    },

    pollCreatorLabel() {
      if (!this.currentPoll) return '';
      return interpolate(gettext('by %(name)s'), { name: this.currentPoll.created_by?.username || '' }, true);
    },

    isPollCreator() {
      if (!this.currentPoll) return false;
      return String(this.currentPoll.created_by?.id) === String(document.body.dataset.userId);
    },

    openPollEdit() {
      if (!this.currentPoll) return;
      this.showPollDetailModal = false;
      this.pollForm = {
        title: this.currentPoll.title,
        description: this.currentPoll.description || '',
        slots: (this.currentPoll.slots || []).map(s => ({
          uuid: s.uuid || null,
          start: this.toLocalDatetime(s.start),
          end: s.end ? this.toLocalDatetime(s.end) : '',
          showEnd: !!s.end,
        })),
      };
      // Ensure at least 2 slots
      while (this.pollForm.slots.length < 2) {
        this.pollForm.slots.push({ start: '', end: '', showEnd: false });
      }
      this.pollFormError = null;
      this.showPollEditModal = true;

    },

    async savePollEdit() {
      if (!this.currentPoll || !this.pollForm.title.trim()) return;
      const validSlots = this.pollForm.slots.filter(s => s.start);
      if (validSlots.length < 2) {
        this.pollFormError = gettext('At least 2 time slots with a start time are required.');
        return;
      }
      this.pollEditSaving = true;
      this.pollFormError = null;
      try {
        const resp = await fetch(`/api/v1/calendar/polls/${this.currentPoll.uuid}`, {
          method: 'PATCH',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({
            title: this.pollForm.title.trim(),
            description: this.pollForm.description,
            slots: validSlots.map(s => ({
              ...(s.uuid ? { uuid: s.uuid } : {}),
              start: window.wallClockToIso(s.start, window.getUserTimeZone ? window.getUserTimeZone() : undefined),
              end: s.end ? window.wallClockToIso(s.end, window.getUserTimeZone ? window.getUserTimeZone() : undefined) : null,
            })),
          }),
        });
        if (resp.ok) {
          this.currentPoll = await resp.json();
          this.showPollEditModal = false;
          this.showPollDetailModal = true;
          // Re-populate my votes (slots changed, old votes are gone)
          const userId = String(document.body.dataset.userId);
          const myVotes = {};
          for (const vote of (this.currentPoll.votes || [])) {
            if (vote.user && String(vote.user.id) === userId) {
              myVotes[vote.slot] = vote.choice;
            }
          }
          this.pollMyVotes = myVotes;
          if (window.AppAlert) window.AppAlert.success(gettext('Poll updated!'), { duration: 2000 });

        } else {
          this.pollFormError = await window.apiErrorFrom(resp, gettext('Failed to update poll.'));
        }
      } catch (e) {
        this.pollFormError = gettext('Network error. Please try again.');
      }
      this.pollEditSaving = false;
    },
  };
};
