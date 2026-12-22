// Bot picker, retry/cancel, memories and scheduled-message management.
window.chatBotMixin = function chatBotMixin() {
  return {
    showBotPicker: false,
    availableBots: [],
    botFilter: '',
    botTyping: false,
    // Progress steps received for the active conversation's running
    // generation, in call order: [{ id, html, running }]. Each html is the
    // server-rendered tool summary row; `running` is turned off by the
    // matching completion step. Only rendered while botTyping is up.
    botSteps: [],
    _botStepTimer: null,
    // The round the reply is on: { round, started (ms), text, thinking },
    // null before its first round of tools. botNow ticks every second
    // while it is set, so the elapsed time it shows keeps counting.
    botStatus: null,
    botNow: 0,
    _botClock: null,

    botMemories: [],
    loadingBotMemories: false,
    memorySearch: '',

    scheduledMessages: [],
    loadingSchedules: false,

    agentGoals: [],
    loadingAgentGoals: false,

    // Draft for the optional "Agent mode" section of the bot picker.
    botGoalDraft: { enabled: false, goal: '', title: '', first_check_at: '', deadline: '' },

    // Full editor for an existing goal - the mission brief the agent reads at
    // every check-in, plus the schedule and its working notes.
    goalEditor: {
      open: false,
      saving: false,
      error: '',
      goal_uuid: null,
      title: '',
      goal: '',
      success_criteria: '',
      constraints: '',
      reporting: '',
      notes: '',
      deadline: '',
      next_check_at: '',
      check_count: 0,
      last_checked_at: null,
    },

    async fetchBots() {
      try {
        const resp = await fetch('/api/v1/ai/bots', { credentials: 'same-origin' });
        if (resp.ok) this.availableBots = await resp.json();
      } catch (e) {
        // AI may not be enabled - silently ignore
      }
    },

    // An assistant is shown under its full name, or its username without one.
    botName(bot) {
      return `${bot.first_name || ''} ${bot.last_name || ''}`.trim() || bot.username;
    },

    // The assistants the picker lists for what was typed in its filter.
    filteredBots() {
      const q = (this.botFilter || '').toLowerCase();
      if (!q) return this.availableBots;
      return this.availableBots.filter((bot) => (
        this.botName(bot).toLowerCase().includes(q)
        || (bot.description || '').toLowerCase().includes(q)
      ));
    },

    async startBotConversation(bot) {
      this.showBotPicker = false;
      try {
        const resp = await fetch('/api/v1/chat/conversations', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify({
            members: [bot.id],
          }),
        });
        if (!resp.ok) throw new Error('Failed to create conversation');
        const conv = await resp.json();
        if (!this.conversations.find(c => c.uuid === conv.uuid)) {
          this.conversations.unshift(conv);
          this.refreshConversationList();
        }
        await this._createDraftGoal(conv);
        await this.selectConversation(conv);
      } catch (e) {
        console.error('Failed to start bot conversation', e);
      }
    },

    // The datetime-local inputs hold wall-clock times in the user's
    // configured timezone - the one every date in the panel is shown in -
    // whatever zone the browser itself is in.
    localInputToIso(value) {
      if (!value) return null;
      try {
        return window.wallClockToIso(value, window.getUserTimeZone());
      } catch {
        return null; // RangeError: not a date
      }
    },

    isoToLocalInput(iso) {
      return window.isoToWallClock(iso, window.getUserTimeZone());
    },

    _goalDraftPayload() {
      const draft = this.botGoalDraft;
      const payload = { goal: draft.goal.trim() };
      if (draft.title.trim()) payload.title = draft.title.trim();
      const firstCheck = this.localInputToIso(draft.first_check_at);
      if (firstCheck) payload.next_check_at = firstCheck;
      const deadline = this.localInputToIso(draft.deadline);
      if (deadline) payload.deadline = deadline;
      return payload;
    },

    async _createDraftGoal(conv) {
      if (!this.botGoalDraft.enabled || !this.botGoalDraft.goal.trim()) {
        this.resetBotGoalDraft();
        return;
      }
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${conv.uuid}/goals`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify(this._goalDraftPayload()),
        });
        if (!resp.ok) throw new Error(`Goal creation failed (${resp.status})`);
      } catch (e) {
        console.error('Failed to create agent goal', e);
      }
      this.resetBotGoalDraft();
    },

    resetBotGoalDraft() {
      this.botGoalDraft = { enabled: false, goal: '', title: '', first_check_at: '', deadline: '' };
    },

    // Bots only answer in a direct conversation, so a group never shows the
    // bot panels (memory, goals, schedules) even if a stale payload still
    // lists a bot among its members.
    isBotConversation(conv) {
      if (!conv || conv.kind === 'group') return false;
      if (conv.is_bot_conversation) return true;
      if (!conv.members) return false;
      return conv.members.some(m => this.availableBots.some(b => b.id === m.user.id));
    },

    isBotMessage(msg) {
      return this.availableBots.some(b => b.id === msg.author?.id);
    },

    _getBotMember() {
      if (!this.activeConversation?.members) return null;
      return this.activeConversation.members.find(m =>
        this.availableBots.some(b => b.id === m.user.id)
      );
    },

    // A round dispatches independent tools together, so "is anything
    // still running" is not "is there a last step" - it has to be asked of
    // every row. Drives the thinking dots, which stand for the part of the
    // work no tool announces: the model composing the reply.
    botStepsRunning() {
      return this.botSteps.some(step => step.running);
    },

    clearBotStep() {
      clearTimeout(this._botStepTimer);
      this._botStepTimer = null;
      this.botSteps = [];
      this.botStatus = null;
      if (this._botClock) {
        clearInterval(this._botClock);
        this._botClock = null;
      }
    },

    setBotStatus({ round, started, text, thinking }) {
      this.botStatus = { round, started: Date.parse(started), text, thinking };
      this.botNow = Date.now();
      if (!this._botClock) this._botClock = setInterval(() => { this.botNow = Date.now(); }, 1000);
    },

    // "Round 3 · 4:07": how far the reply has come, and for how long.
    botStatusHeading() {
      if (!this.botStatus) return '';
      const seconds = Math.max(0, Math.floor((this.botNow - this.botStatus.started) / 1000));
      const pad = (n) => String(n).padStart(2, '0');
      const hours = Math.floor(seconds / 3600);
      const minutes = Math.floor(seconds / 60) % 60;
      const elapsed = hours
        ? `${hours}:${pad(minutes)}:${pad(seconds % 60)}`
        : `${minutes}:${pad(seconds % 60)}`;
      return interpolate(
        gettext('Round %(round)s · %(elapsed)s'),
        { round: this.botStatus.round, elapsed },
        true,
      );
    },

    // What the round is for: what the model said with it, or else the end
    // of its reasoning, which is where it names its next move.
    botStatusText() {
      return this.botStatus?.text || this.botStatus?.thinking || '';
    },

    // ── Reasoning effort ──────────────────────────────────────
    // Methods, not getters: the mixin is spread (see filteredBotMemories).
    reasoningLevels: window.chatReasoningLevels || [],
    // Up while the slider celebrates its top level; the animation's end clears it.
    reasoningBurst: false,

    // Where the level sits on the slider, -1 while it is left to the model.
    reasoningIndex() {
      return this.reasoningLevels.findIndex((level) => level.value === this.chatPrefs.reasoningEffort);
    },

    reasoningLabel() {
      return this.reasoningLevels[this.reasoningIndex()]?.label || '';
    },

    setReasoningEffort(value) {
      if (value === this.chatPrefs.reasoningEffort) return;
      window.updateChatPref('reasoningEffort', value);
      this.reasoningBurst = value === this.reasoningLevels.at(-1)?.value;
    },

    // ── Another answer ────────────────────────────────────────
    // Offered on the reply the conversation ends on, which chat.css finds: an
    // earlier one written again would answer out of turn.
    canRegenerate(bubble) {
      const button = bubble.parentElement?.querySelector('.msg-regenerate');
      return !!button && getComputedStyle(button).display !== 'none';
    },

    async regenerateReply(uuid) {
      // What its tools did stays done, and the new reply may do it again.
      if (Array.from(this._messageEls(uuid)).some((el) => 'usedTools' in el.dataset)) {
        const ok = await AppDialog.confirm({
          title: gettext('Regenerate the reply'),
          message: gettext('This reply used tools. What they did is not undone, and the new reply may do it a second time.'),
          okLabel: gettext('Regenerate'),
          icon: 'refresh-cw',
        });
        if (!ok) return;
      }
      // Another message may have come while the menu or the dialog was open.
      if (!Array.from(this._messageEls(uuid)).some((el) => this.canRegenerate(el))) {
        window.AppAlert.error(gettext('Only the last reply can be regenerated.'));
        return;
      }
      await this.retryBotResponse(uuid);
    },

    async retryBotResponse(uuid) {
      if (!this.activeConversation) return;

      // Off the page at once, in every surface that renders it. A message
      // that shares its group is only hidden: the group is drawn again when
      // the stream says the message is gone.
      this._messageEls(uuid).forEach((el) => {
        const group = el.closest('.msg-group');
        if (group?.querySelectorAll('.msg-item').length > 1) el.closest('.msg-item').classList.add('hidden');
        else group?.remove();
      });

      this.botTyping = true;
      this.clearBotStep();
      let res = null;
      try {
        res = await fetch(`/api/v1/chat/messages/${uuid}/retry`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify(window.chatReasoningFields()),
        });
      } catch (e) {
        console.error('Bot retry failed', e);
      }
      if (res?.ok) return;
      this.botTyping = false;
      window.AppAlert.error(await window.apiErrorFrom(res, gettext('Failed to ask for another reply.')));
      await this._refreshCurrentMessages();
    },

    async cancelBotResponse() {
      if (!this.activeConversation) return;
      const convId = this.activeConversation.uuid;
      this.botTyping = false;
      this.clearBotStep();
      try {
        await fetch(`/api/v1/chat/conversations/${convId}/cancel-reply`, {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
      } catch (e) {
        console.error('Bot cancel failed', e);
      }
    },

    botTypingAvatar() {
      const m = this._getBotMember();
      if (m) {
        return window.userAvatarTag(m.user.id, m.user.username, { size: 'sm' });
      }
      return '<div class="w-8 h-8 rounded-full bg-secondary flex items-center justify-center"><i data-lucide="sparkles" class="w-4 h-4 text-secondary-content"></i></div>';
    },

    // ── Bot memories ──────────────────────────────────────────
    // A method, not a getter: chatApp() composes its mixins with object
    // spread, and `{...mixin()}` copies a getter as the value it returned at
    // spread time - freezing the list to the empty array it held before the
    // fetch. A method keeps being re-evaluated, so Alpine tracks
    // botMemories / memorySearch and re-renders when they change.
    filteredBotMemories() {
      if (!this.memorySearch) return this.botMemories;
      const q = this.memorySearch.toLowerCase();
      return this.botMemories.filter(m =>
        m.key.toLowerCase().includes(q) || m.content.toLowerCase().includes(q)
      );
    },

    async loadBotMemories() {
      const botMember = this._getBotMember();
      if (!botMember) return;
      this.loadingBotMemories = true;
      this.botMemories = [];
      try {
        const resp = await fetch(`/api/v1/ai/memories?bot=${botMember.user.id}&limit=1000`, {
          credentials: 'same-origin',
        });
        if (resp.ok) this.botMemories = await resp.json();
      } catch (e) {
        console.error('Failed to load bot memories', e);
      }
      this.loadingBotMemories = false;
    },

    async editMemory(mem) {
      const content = await AppDialog.prompt({
        title: gettext('Edit memory'),
        message: mem.key,
        value: mem.content,
        placeholder: gettext('Memory content...'),
        okLabel: gettext('Save'),
        inputSize: 'textarea',
        icon: 'brain',
        iconClass: 'bg-secondary/10 text-secondary',
      });
      if (content === null || content.trim() === mem.content) return;
      const resp = await fetch(`/api/v1/ai/memories/${mem.uuid}`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCSRFToken(),
        },
        credentials: 'same-origin',
        body: JSON.stringify({ content: content.trim() }),
      });
      if (resp.ok) {
        mem.content = content.trim();
      }
    },

    async deleteMemory(mem) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete memory'),
        message: interpolate(gettext('Delete memory "%(key)s"?'), { key: mem.key }, true),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      const resp = await fetch(`/api/v1/ai/memories/${mem.uuid}`, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
        credentials: 'same-origin',
      });
      if (resp.ok) {
        this.botMemories = this.botMemories.filter(m => m.uuid !== mem.uuid);
      }
    },

    // ── Agent goals ─────────────────────────────────────────
    async loadAgentGoals(conversationId) {
      if (!this.activeConversation || !this.isBotConversation(this.activeConversation)) return;
      this.loadingAgentGoals = true;
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${conversationId}/goals`, {
          credentials: 'same-origin',
        });
        const goals = resp.ok ? await resp.json() : null;
        // A slow response must not clobber the goals of a conversation the
        // user switched to while this request was in flight.
        if (this.activeConversation?.uuid !== conversationId) return;
        if (goals) this.agentGoals = goals;
      } catch (e) {
        console.error('Failed to load agent goals', e);
      } finally {
        if (this.activeConversation?.uuid === conversationId) {
          this.loadingAgentGoals = false;
        }
      }
    },

    editGoal(goal) {
      this.goalEditor = {
        open: true,
        saving: false,
        error: '',
        goal_uuid: goal.uuid,
        title: goal.title || '',
        goal: goal.goal || '',
        success_criteria: goal.success_criteria || '',
        constraints: goal.constraints || '',
        reporting: goal.reporting || '',
        notes: goal.notes || '',
        deadline: this.isoToLocalInput(goal.deadline),
        next_check_at: this.isoToLocalInput(goal.next_check_at),
        check_count: goal.check_count || 0,
        last_checked_at: goal.last_checked_at || null,
      };
    },

    goalEditorCheckCountLabel() {
      const count = this.goalEditor.check_count;
      return interpolate(
        ngettext('%(count)s check-in so far', '%(count)s check-ins so far', count),
        { count },
        true,
      );
    },

    closeGoalEditor() {
      this.goalEditor.open = false;
    },

    goalEditorPayload() {
      const form = this.goalEditor;
      return {
        title: form.title.trim(),
        goal: form.goal.trim(),
        success_criteria: form.success_criteria.trim(),
        constraints: form.constraints.trim(),
        reporting: form.reporting.trim(),
        notes: form.notes.trim(),
        // Clearing a datetime input means "no deadline"; the API takes null.
        deadline: this.localInputToIso(form.deadline),
        next_check_at: this.localInputToIso(form.next_check_at),
      };
    },

    async saveGoalEdit() {
      const payload = this.goalEditorPayload();
      if (!payload.title || !payload.goal) {
        this.goalEditor.error = gettext('Title and objective are required.');
        return;
      }
      // next_check_at is non-nullable on the model: an emptied input keeps the
      // current schedule instead of sending null and getting a 400 back.
      if (payload.next_check_at === null) delete payload.next_check_at;

      this.goalEditor.saving = true;
      this.goalEditor.error = '';
      const { goal, refusal } = await this._patchGoal({ uuid: this.goalEditor.goal_uuid }, payload);
      this.goalEditor.saving = false;
      if (goal) {
        this.goalEditor.open = false;
      } else {
        this.goalEditor.error = window.apiErrorMessage(refusal, gettext('Could not save the goal. Please try again.'));
      }
    },

    async toggleGoalPause(goal) {
      await this._patchGoal(goal, {
        status: goal.status === 'paused' ? 'active' : 'paused',
      });
    },

    // { goal } as the server saved it, or { refusal }: the body of its answer,
    // null when there was none.
    async _patchGoal(goal, payload) {
      try {
        const resp = await fetch(
          `/api/v1/chat/goals/${goal.uuid}`,
          {
            method: 'PATCH',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': getCSRFToken(),
            },
            credentials: 'same-origin',
            body: JSON.stringify(payload),
          },
        );
        if (!resp.ok) return { refusal: await resp.json().catch(() => null) };
        const updated = await resp.json();
        const idx = this.agentGoals.findIndex(g => g.uuid === goal.uuid);
        if (idx !== -1) this.agentGoals[idx] = updated;
        return { goal: updated };
      } catch (e) {
        console.error('Failed to update agent goal', e);
        return { refusal: null };
      }
    },

    async stopGoal(goal) {
      const ok = await AppDialog.confirm({
        title: gettext('Stop goal'),
        message: interpolate(
          gettext('Stop the goal "%(title)s"? The bot will no longer work on it.'),
          { title: goal.title },
          true,
        ),
        okLabel: gettext('Stop'),
        okClass: 'btn-error',
        icon: 'octagon-x',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        const resp = await fetch(
          `/api/v1/chat/goals/${goal.uuid}`,
          {
            method: 'DELETE',
            headers: { 'X-CSRFToken': getCSRFToken() },
            credentials: 'same-origin',
          },
        );
        if (resp.ok) {
          this.agentGoals = this.agentGoals.filter(g => g.uuid !== goal.uuid);
        }
      } catch (e) {
        console.error('Failed to stop agent goal', e);
      }
    },

    // ── Scheduled messages ──────────────────────────────────
    async loadScheduledMessages(conversationId) {
      if (!this.activeConversation || !this.isBotConversation(this.activeConversation)) return;
      this.loadingSchedules = true;
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${conversationId}/schedules`, {
          credentials: 'same-origin',
        });
        if (resp.ok) {
          this.scheduledMessages = await resp.json();
        }
      } catch (e) {
        console.error('Failed to load schedules', e);
      }
      this.loadingSchedules = false;
    },

    scheduleTimingLabel(sched) {
      if (sched.kind === 'once') {
        return gettext('One-time');
      }
      const count = sched.recurrence_interval || 1;
      const time = sched.recurrence_time ? sched.recurrence_time.slice(0, 5) : '';
      let format;
      switch (sched.recurrence_unit) {
        case 'hours':
          format = time
            ? ngettext('Every hour at %(time)s', 'Every %(count)s hours at %(time)s', count)
            : ngettext('Every hour', 'Every %(count)s hours', count);
          break;
        case 'days':
          format = time
            ? ngettext('Every day at %(time)s', 'Every %(count)s days at %(time)s', count)
            : ngettext('Every day', 'Every %(count)s days', count);
          break;
        case 'weeks':
          format = time
            ? ngettext('Every week at %(time)s', 'Every %(count)s weeks at %(time)s', count)
            : ngettext('Every week', 'Every %(count)s weeks', count);
          break;
        case 'months':
          format = time
            ? ngettext('Every month at %(time)s', 'Every %(count)s months at %(time)s', count)
            : ngettext('Every month', 'Every %(count)s months', count);
          break;
        default:
          return gettext('Recurring');
      }
      return interpolate(format, { count, time }, true);
    },

    async editSchedule(sched) {
      const prompt = await AppDialog.prompt({
        title: gettext('Edit scheduled message'),
        message: gettext('Update the instruction for this schedule:'),
        value: sched.prompt,
        placeholder: gettext('Instruction...'),
        okLabel: gettext('Save'),
        inputSize: 'textarea',
        icon: 'clock',
        iconClass: 'bg-module/15 text-module',
      });
      if (prompt === null || prompt.trim() === sched.prompt) return;
      try {
        const resp = await fetch(
          `/api/v1/chat/schedules/${sched.uuid}`,
          {
            method: 'PATCH',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': getCSRFToken(),
            },
            credentials: 'same-origin',
            body: JSON.stringify({ prompt: prompt.trim() }),
          },
        );
        if (resp.ok) {
          const updated = await resp.json();
          const idx = this.scheduledMessages.findIndex(s => s.uuid === sched.uuid);
          if (idx !== -1) this.scheduledMessages[idx] = updated;
        }
      } catch (e) {
        console.error('Failed to edit schedule', e);
      }
    },

    async deleteSchedule(sched) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete scheduled message'),
        message: gettext('Delete this scheduled message?'),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        const resp = await fetch(
          `/api/v1/chat/schedules/${sched.uuid}`,
          {
            method: 'DELETE',
            headers: { 'X-CSRFToken': getCSRFToken() },
            credentials: 'same-origin',
          },
        );
        if (resp.ok) {
          this.scheduledMessages = this.scheduledMessages.filter(s => s.uuid !== sched.uuid);
        }
      } catch (e) {
        console.error('Failed to delete schedule', e);
      }
    },
  };
};
