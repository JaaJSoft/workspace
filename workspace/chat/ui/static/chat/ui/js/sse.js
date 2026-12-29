// SSE event handlers + conversation list helpers triggered by server events.

// How long someone reads as typing after their last signal. The composer
// sends one every 3 seconds while they write.
const TYPING_SHOWN_MS = 5000;
// A reply under way is announced again every minute. One not heard of for
// longer than this when the stream reopens ended while it was closed.
const GENERATION_SILENCE_MS = 90000;
// Members coming and going in a burst (a group attached to a conversation)
// share one reload of it.
const CONVERSATION_RELOAD_MS = 300;

// Whether *round* is newer than *known*: a later reply first (replies of one
// conversation can follow each other with no end announced between them),
// then a later round of the same reply. A reply's start is an ISO string in
// an event and milliseconds once shown.
function isLaterRound(known, round) {
  if (!known) return true;
  const startOf = (r) => (typeof r.started === 'number' ? r.started : Date.parse(r.started));
  const knownStart = startOf(known);
  const start = startOf(round);
  if (start !== knownStart) return start > knownStart;
  return round.round >= known.round;
}

window.chatSseMixin = function chatSseMixin() {
  return {
    // Conversations with a bot reply under way. Kept because a page load
    // races the stream: the announcement can land before a conversation is
    // selected, and selectConversation reads this back once it has one.
    generatingConversations: new Set(),
    // When each one was last heard of (a start, its repetition, a tool).
    _generationHeardAt: {},
    // The latest round of each, so that selecting the conversation shows
    // its status line without waiting for the next round.
    _generationRounds: {},
    // Who is typing, per conversation.
    typingUsers: {},
    _typingTimers: {},
    // Conversation that received messages while it was open but nobody was
    // looking at the page. Marked read by catchUpUnreadOnReturn.
    unreadWhileAway: null,
    // The same for a thread open in the panel.
    threadUnreadWhileAway: null,
    _sseRefreshTimer: null,
    _sseRefreshPins: false,
    _sseRefreshConv: null,
    // The messages the events of a burst changed, and whether one of them
    // calls for the whole list (_scheduleSseRefresh).
    _sseRefreshUuids: new Set(),
    // Deleted messages whose quotes are drawn again with them.
    _sseRefreshQuoted: new Set(),
    _sseRefreshWhole: false,
    _conversationReloadTimers: {},
    // The latest reload asked of each conversation: an answer that comes
    // back after a later one is dropped.
    _conversationReloadSeq: {},
    // How many times this user went out of each conversation: one read
    // from before a departure is not listed when its answer lands.
    _departures: {},

    // An open tab is not someone reading: marking a message read clears its
    // notification, and the push task drops read notifications, so a tab left
    // open on an idle PC would silence the phone.
    _pageIsWatched() {
      return window.pageAttention.isAttended();
    },

    async catchUpUnreadOnReturn() {
      if (!this._pageIsWatched()) return;
      const rootUuid = this.threadUnreadWhileAway;
      this.threadUnreadWhileAway = null;
      if (rootUuid && this.openThreadRoot === rootUuid) this.markThreadRead(rootUuid);
      const convId = this.unreadWhileAway;
      if (!convId) return;
      // Claimed before the await so a second trigger does not post twice.
      this.unreadWhileAway = null;
      if (this.activeConversation?.uuid !== convId) return;
      if (!(await this.markAsRead(convId))) {
        // Kept for the next return to the page to retry.
        this.unreadWhileAway ??= convId;
        return;
      }
      const conv = this.conversations.find(c => c.uuid === convId);
      if (conv) conv.unread_count = 0;
      this.refreshConversationItems([convId], { bump: false });
    },

    async handleSSEMessage(detail) {
      if (detail.kind === 'system') return this._followSystemLine(detail);
      const isViewing = this.activeConversation && detail.conversation === this.activeConversation.uuid;
      // Only the bot's own message ends a generation; a human writing while
      // the bot works must not clear the announcement.
      if (this.isBotMessage(detail)) {
        this._endGeneration(detail.conversation);
      }
      // Whoever was typing it has sent it.
      this._typingStopped(detail.conversation, detail.author?.id);

      // One's own message reaches every page of its author. The one that
      // sent it shows it already; another one catches up. Nothing in it is
      // unread, and reading it marks nothing.
      const author = detail.author?.id;
      if (author != null && author === this.currentUserId) return this._followOwnMessage(detail);

      // Where this message belongs. A thread reply skips the main flow unless
      // the user asked to see replies inline, and reaches the panel through a
      // window event rather than by being appended here: the panel owns its
      // own container and reloads itself.
      const route = window.chatThreadRouteTargets(detail, {
        openThreadRoot: this.openThreadRoot,
        showInline: !!this.chatPrefs?.showThreadRepliesInline,
      });
      if (route.bumpRoot) {
        this._bumpRenderedReplyCount(route.bumpRoot);
        if (route.panel) {
          // The thread is on screen, so the reply must not survive as unread
          // once someone looks: the server already counted it on both the
          // participant row and the conversation badge, and only the read
          // endpoint moves those back. Fire-and-forget, same as openThread's
          // call. Not before then: the read clears the notification, and its
          // push with it.
          if (this._pageIsWatched()) this.markThreadRead(route.bumpRoot);
          else this.threadUnreadWhileAway = route.bumpRoot;
          window.dispatchEvent(
            new CustomEvent('thread-reply-received', {
              detail: { root: route.bumpRoot, uuid: detail.uuid },
            }),
          );
        } else {
          this.bumpThreadUnread(route.bumpRoot);
        }
      }

      if (isViewing && route.mainFlow) {
        // Hide bot typing indicator if the incoming message is from a bot
        if (this.botTyping && this.isBotMessage(detail)) {
          this.botTyping = false;
          this.clearBotStep();
        }
        if (!document.getElementById(`${this._messageIdPrefix()}-${detail.uuid}`)) {
          if (this.hasNewerMessages) {
            // Away from the present the message lands past the end of what
            // is on screen; the newer pages bring it in when the reader gets
            // there. It is still counted read or unread below.
            this._missedLive = true;
          } else {
            const wasAtBottom = this._isNearBottom();
            await this._showLive(detail.uuid);
            this._animateMessageEntry(detail.uuid);
            if (wasAtBottom) this.scrollToBottom();
          }
          if (this._pageIsWatched()) {
            await this.markAsRead(detail.conversation);
          } else {
            this.unreadWhileAway = detail.conversation;
            const conv = this.conversations.find(c => c.uuid === detail.conversation);
            if (conv) conv.unread_count = (conv.unread_count || 0) + 1;
          }
        }
      }

      await this._listConversation(detail.conversation);
      // Only bump unread if the user is NOT currently viewing this conversation
      if (!isViewing) {
        this._bumpConversationUnread(detail.conversation);
      }
      this.refreshConversationItems([detail.conversation]);
    },

    // The line a conversation keeps of a call or of a change to a group is
    // nobody's message: it shows, counts as unread for no one and leaves the
    // conversation where it is in the list.
    async _followSystemLine(detail) {
      const shown = document.getElementById(`${this._messageIdPrefix()}-${detail.uuid}`);
      if (this._isOpenConversation(detail) && !shown) {
        if (this.hasNewerMessages) this._missedLive = true;
        else await this._showLatestPreservingScroll(detail.uuid);
      }
      await this._listConversation(detail.conversation);
      this.refreshConversationItems([detail.conversation], { bump: false });
    },

    async _followOwnMessage(detail) {
      const isViewing = this._isOpenConversation(detail);
      // A bubble still pending is a send of this page under way: the event
      // often beats the answer to the request, which shows the message.
      const sending = !!document.querySelector('chat-message-group[pending]');
      if (isViewing && !sending && !this._messageEls(detail.uuid).length) {
        const route = window.chatThreadRouteTargets(detail, {
          openThreadRoot: this.openThreadRoot,
          showInline: !!this.chatPrefs?.showThreadRepliesInline,
        });
        if (route.panel) {
          window.dispatchEvent(
            new CustomEvent('thread-reply-received', {
              detail: { root: route.bumpRoot, uuid: detail.uuid },
            }),
          );
        }
        // The flow shows the message, and its thread's root its count of
        // replies.
        if (!route.mainFlow) {
          // Not in the flow: nothing arrives past its end.
        } else if (this.hasNewerMessages) {
          this._missedLive = true;
        } else {
          await this._showLatestPreservingScroll(detail.uuid);
        }
        if (route.bumpRoot) await this._rerenderMessages([route.bumpRoot]);
      }
      await this._listConversation(detail.conversation);
      this.refreshConversationItems([detail.conversation]);
    },

    // The event says a message was edited, not what it says now: that is
    // read from the server, for a message on screen only.
    async handleSSEMessageEdited(detail) {
      if (!this._isOpenConversation(detail)) return;
      if (!this._messageEls(detail.uuid).length) {
        // No bubble to paint: a line about a call is drawn again, a message
        // that is not on screen is not.
        this._scheduleSseRefresh({ uuids: [detail.uuid] });
        return;
      }
      let message;
      try {
        const resp = await fetch(`/api/v1/chat/messages/${detail.uuid}`, { credentials: 'same-origin' });
        if (!resp.ok) return;
        message = await resp.json();
      } catch (e) {
        // The next load of the conversation shows the edit.
        return;
      }
      // Whatever came and went while it was read: a copy that shows a later
      // edit by now keeps it (_showEdit).
      this._showEdit(message);
    },

    // A reload for an SSE event that keeps a reader at the end there, so a
    // live conversation keeps scrolling with new messages. A reader further
    // up is put back on their message by _refreshCurrentMessages itself.
    async _refreshMessagesPreservingScroll() {
      return this._keepingBottom(() => this._refreshCurrentMessages());
    },

    // The same for messages that arrived: nothing above the end moves.
    async _showLatestPreservingScroll(uuid) {
      return this._keepingBottom(() => this._showLive(uuid));
    },

    // The messages past the end of the list, for a live message that has to
    // be among them. One saved after a message sent later sorts before it,
    // and so before where the catch-up starts: drawn nowhere, it calls for
    // a reload, which puts it in its place.
    async _showLive(uuid) {
      const conversation = this.activeConversation?.uuid;
      await this._showLatestMessages();
      if (!uuid || this.hasNewerMessages || this._surfaceGone?.()) return;
      if (this.activeConversation?.uuid !== conversation) return;
      if (!document.getElementById(`${this._messageIdPrefix()}-${uuid}`)) await this._refreshCurrentMessages();
    },

    _isOpenConversation(detail) {
      return !!this.activeConversation && detail.conversation === this.activeConversation.uuid;
    },

    // One SSE poll can carry a burst of reactions, pins, deletions and reads:
    // they share one render of the items of the messages they changed, or
    // one reload when one of them changed the whole list.
    _scheduleSseRefresh({ pins = false, uuids = [], quotedBy = [], whole = false } = {}) {
      this._sseRefreshConv = this.activeConversation.uuid;
      this._sseRefreshPins ||= pins;
      this._sseRefreshWhole ||= whole;
      for (const uuid of uuids) {
        if (uuid) this._sseRefreshUuids.add(uuid);
      }
      for (const uuid of quotedBy) {
        if (uuid) this._sseRefreshQuoted.add(uuid);
      }
      if (this._sseRefreshTimer) return;
      this._sseRefreshTimer = setTimeout(() => {
        const refreshPins = this._sseRefreshPins;
        const reload = this._sseRefreshWhole;
        const changed = [...this._sseRefreshUuids];
        const quotedBy = [...this._sseRefreshQuoted];
        this._sseRefreshTimer = null;
        this._sseRefreshPins = false;
        this._sseRefreshWhole = false;
        this._sseRefreshUuids.clear();
        this._sseRefreshQuoted.clear();
        // A conversation opened since then was loaded fresh.
        if (this.activeConversation?.uuid !== this._sseRefreshConv) return;
        if (refreshPins) this.loadPinnedMessages(this._sseRefreshConv);
        if (reload) this._refreshMessagesPreservingScroll();
        else this._rerenderPreservingScroll(changed, { quotedBy });
      }, 300);
    },

    // A deleted message splits its group, and every quote of it says so;
    // a reply takes a reply off its thread's count. The quotes are looked
    // up when the render runs, once a load in flight has drawn its own.
    handleSSEMessageDeleted(detail) {
      if (!this._isOpenConversation(detail)) return;
      // A server that does not say which thread the message was in leaves
      // the root's count of replies to a reload.
      if (!('thread_root' in detail)) {
        this._scheduleSseRefresh({ pins: true, whole: true });
        return;
      }
      this._scheduleSseRefresh({
        pins: true,
        uuids: [detail.uuid, detail.thread_root],
        quotedBy: [detail.uuid],
      });
    },

    handleSSEReaction(detail) {
      if (this._isOpenConversation(detail)) this._scheduleSseRefresh({ uuids: [detail.message] });
    },

    handleSSEUnread(detail) {
      for (const conv of this.conversations) {
        const count = detail.conversations[conv.uuid] || 0;
        // The open conversation reads as caught up, unless its read is
        // waiting for the user to come back.
        const isOpen = this.activeConversation && conv.uuid === this.activeConversation.uuid;
        if (isOpen && conv.uuid !== this.unreadWhileAway) {
          conv.unread_count = 0;
        } else {
          conv.unread_count = count;
        }
      }
    },

    // A server that does not say which message has its preview reloads.
    handleSSELinkPreview(detail) {
      if (!this._isOpenConversation(detail)) return;
      if (detail.message) this._scheduleSseRefresh({ uuids: [detail.message] });
      else this._scheduleSseRefresh({ whole: true });
    },

    handleSSEMessagePinned(detail) {
      if (this._isOpenConversation(detail)) this._scheduleSseRefresh({ pins: true, uuids: [detail.uuid] });
    },

    handleSSEMessageUnpinned(detail) {
      if (this._isOpenConversation(detail)) this._scheduleSseRefresh({ pins: true, uuids: [detail.uuid] });
    },

    // A read only changes a receipt on the user's own messages that is still
    // waiting on readers (_read_receipt.html marks it): the groups holding
    // one are drawn again. A load in flight was answered before this read,
    // so the receipts are judged once it has landed, and the render they
    // call for is a request of its own.
    async handleSSERead(detail) {
      const isOpen = () => this.activeConversation?.uuid === detail.uuid;
      if (!isOpen()) return;
      if (this._messagesRefreshing) {
        await this._messagesIdle();
        if (!isOpen()) return;
      }
      const list = document.getElementById(this._messageListItemsId());
      const waiting = Array.from(list?.querySelectorAll('[data-read-pending]') || [], (receipt) => {
        const item = receipt.closest('[data-list-item]');
        return item ? this._itemMessages(item)[0] : null;
      }).filter(Boolean);
      if (!waiting.length) return;
      this._scheduleSseRefresh({ uuids: waiting });
    },

    // A conversation's title changed server-side (AI regeneration, rename by
    // another member): sync the reactive state, stop the regenerate loader,
    // and re-render the sidebar row in place (no bump to the top - the
    // conversation didn't receive a new message).
    handleSSEConversationUpdated(detail) {
      const listed = this.conversations.find(c => c.uuid === detail.uuid);
      const open = this.activeConversation?.uuid === detail.uuid ? this.activeConversation : null;
      for (const conv of [listed, open]) {
        if (!conv) continue;
        conv.title = detail.title;
        conv.description = detail.description;
      }
      if (this.titleRegeneratingUuid === detail.uuid) {
        clearTimeout(this._titleRegenTimer);
        this.titleRegeneratingUuid = null;
      }
      this.refreshConversationItems([detail.uuid], { bump: false });
      // The initials of its avatar follow from the title, and are the
      // server's to work out.
      this._scheduleConversationReload(detail.uuid, { row: false });
    },

    // A conversation was made with this user in it, by someone else or from
    // another page, or a temporary one was kept: it joins the list before
    // anyone writes in it.
    handleSSEConversationCreated(detail) {
      return this._enteredConversation(detail.uuid);
    },

    // Someone was brought into a conversation. For this user it is a
    // conversation that appears; for the others, a member more.
    handleSSEMemberAdded(detail) {
      if (detail.user.id === this.currentUserId) return this._enteredConversation(detail.conversation);
      this._scheduleConversationReload(detail.conversation);
    },

    // Someone was taken out of a conversation. For this user it is gone,
    // and the page says why when it closes under them.
    handleSSEMemberRemoved(detail) {
      const wasOpen = this.activeConversation?.uuid === detail.conversation;
      if (this._memberGone(detail) && wasOpen) {
        window.AppAlert.info(gettext('You are no longer in this conversation.'));
      }
    },

    // Someone left a conversation. This user leaving, from this page or
    // another of theirs, needs no telling.
    handleSSEMemberLeft(detail) {
      this._memberGone(detail);
    },

    // True when this user's conversation was taken off the page.
    _memberGone(detail) {
      if (detail.user.id !== this.currentUserId) {
        this._scheduleConversationReload(detail.conversation);
        return false;
      }
      this._departures[detail.conversation] = (this._departures[detail.conversation] || 0) + 1;
      return this._dropConversation(detail.conversation);
    },

    handleSSEMemberUpdated(detail) {
      this._scheduleConversationReload(detail.conversation);
    },

    async _enteredConversation(uuid) {
      if (this.conversations.some(c => c.uuid === uuid)) return;
      await this._listConversation(uuid);
      if (this.conversations.some(c => c.uuid === uuid)) this.refreshConversationList();
    },

    // `row` also redraws the row of the list, for a change the caller has
    // not redrawn it for.
    _scheduleConversationReload(uuid, { row = true } = {}) {
      clearTimeout(this._conversationReloadTimers[uuid]);
      this._conversationReloadTimers[uuid] = setTimeout(async () => {
        delete this._conversationReloadTimers[uuid];
        const reloaded = await this._reloadConversation(uuid);
        if (reloaded && row) this.refreshConversationItems([uuid], { bump: false });
      }, CONVERSATION_RELOAD_MS);
    },

    // What the server works out for a conversation, asked again: who is in
    // it, what this user may do there, the initials of its avatar. The
    // member panel, the admin controls and the header read them. False when
    // nothing could be read.
    async _reloadConversation(uuid) {
      const shown = () => [
        this.conversations.find(c => c.uuid === uuid),
        this.activeConversation?.uuid === uuid ? this.activeConversation : null,
      ].filter(Boolean);
      if (!shown().length) return false;
      const asked = (this._conversationReloadSeq[uuid] || 0) + 1;
      this._conversationReloadSeq[uuid] = asked;
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${uuid}`, { credentials: 'same-origin' });
        // Gone meanwhile: the event that says so takes it off the page.
        if (!resp.ok) return false;
        const fresh = await resp.json();
        if (this._conversationReloadSeq[uuid] !== asked) return false;
        for (const conv of shown()) {
          conv.members = fresh.members;
          conv.my_role = fresh.my_role;
          conv.avatar_initial = fresh.avatar_initial;
        }
      } catch (e) {
        return false;
      }
      return true;
    },

    // A bot started a reply. Said when it starts, to a page that arrives
    // while it runs, and again every minute until it ends: a reload raises
    // the indicator without waiting for the next tool, and the repeats keep
    // the failsafe below from firing while the model composes a long reply
    // with no tool to report.
    handleSSEGenerationStarted(detail) {
      this.generatingConversations.add(detail.conversation);
      this._generationHeardAt[detail.conversation] = Date.now();
      if (!this._isOpenConversation(detail)) return;
      this._followBotWork(() => { this.botTyping = true; });
      this._armBotStepFailsafe();
    },

    // The bubble a reply's tool calls stack in sits at the end of the
    // conversation, so a reader there follows it the way they follow a
    // message that arrives. One further up, or on an older page, stays put.
    // A single scroll, not scrollToBottom(): its follow would also chase a
    // row the reader opens. The bubble has its full size once drawn.
    _followBotWork(change) {
      const container = this.$refs.messagesContainer;
      const following = !!container && !this.hasNewerMessages && this._isNearBottom();
      const top = container?.scrollTop;
      change();
      if (!following) return;
      this.$nextTick(() => {
        // Scrolled up while the change was being drawn: they left the end.
        if (container.scrollTop < top) return;
        container.scrollTop = container.scrollHeight;
      });
    },

    // Selecting a conversation whose reply is under way: its status line
    // comes back with the indicator.
    restoreBotStatus(conversation) {
      const latest = this._generationRounds[conversation];
      if (latest) this.setBotStatus(latest);
    },

    _endGeneration(conversation) {
      this.generatingConversations.delete(conversation);
      delete this._generationRounds[conversation];
    },

    // The reply is over, posted or not: a cancelled one ends without a
    // message to lower the indicator.
    handleSSEGenerationFinished(detail) {
      this._endGeneration(detail.conversation);
      if (!this._isOpenConversation(detail) || !this.botTyping) return;
      this.botTyping = false;
      this.clearBotStep();
    },

    // The stream opened again, and the end of a reply may have gone by while
    // it was closed. One still under way was heard of within the last
    // minute, closed stream or not; any other is over. Should that be wrong,
    // the start the new stream opens with raises the indicator again.
    dropSilentGenerations() {
      const cutoff = Date.now() - GENERATION_SILENCE_MS;
      const silent = (conversation) => (this._generationHeardAt[conversation] || 0) < cutoff;
      for (const conversation of [...this.generatingConversations]) {
        if (silent(conversation)) this._endGeneration(conversation);
      }
      const open = this.activeConversation?.uuid;
      if (open && this.botTyping && silent(open)) {
        this.botTyping = false;
        this.clearBotStep();
      }
    },

    _armBotStepFailsafe() {
      clearTimeout(this._botStepTimer);
      this._botStepTimer = setTimeout(() => {
        this.clearBotStep();
        this.botTyping = false;
      }, 180000);
    },

    // The reply starts another round of tools: its number, when the reply
    // started, and what the model said or thought as it asked for them.
    // Rounds arrive in order, except the one a stream replays when it opens,
    // which may be older than one already shown.
    handleSSEGenerationProgressed(detail) {
      this._generationHeardAt[detail.conversation] = Date.now();
      if (isLaterRound(this._generationRounds[detail.conversation], detail)) {
        this._generationRounds[detail.conversation] = detail;
      }
      if (!this._isOpenConversation(detail)) return;
      this._followBotWork(() => {
        this.botTyping = true;
        if (isLaterRound(this.botStatus, detail)) this.setBotStatus(detail);
      });
      this._armBotStepFailsafe();
    },

    // A bot generation progress step (tool execution) arrived. Steps also
    // reach members who didn't send the triggering message (group
    // conversations), so raise the typing indicator for them too. The
    // failsafe timer hides everything again if the generation is cancelled
    // server-side and no completion message ever lands.
    //
    // Two events arrive per call: its start, naming the tool and what it
    // was called with, and its end, carrying its id alone. A round runs
    // independent tools together, so the one that ends is not necessarily
    // the last one shown.
    handleSSEToolCallStarted(detail) {
      this._generationHeardAt[detail.conversation] = Date.now();
      if (!this._isOpenConversation(detail)) return;
      this._followBotWork(() => {
        this.botTyping = true;
        // A step can arrive twice: a tab joining a stream already open is
        // handed the queued steps, and gets the stream's copy of one queued
        // at that moment.
        if (!this.botSteps.some(s => s.id === detail.uuid)) {
          this.botSteps.push({
            id: detail.uuid,
            running: true,
            ...window.chatToolCall.attributesFor(detail.tool, detail.arguments),
          });
          if (this.botSteps.length > 30) this.botSteps.shift();
        }
      });
      this._armBotStepFailsafe();
    },

    // It ends its row, and raises nothing: a tool still running when the
    // reply is cancelled returns after the reply was said over, and nothing
    // would lower the indicator again.
    handleSSEToolCallFinished(detail) {
      this._generationHeardAt[detail.conversation] = Date.now();
      if (!this._isOpenConversation(detail)) return;
      // Its start may have fallen out of the capped mailbox, or been queued
      // before this connection opened: there is then no row to end.
      // The last one to end brings back the thinking dots below the rows.
      const step = this.botSteps.find(s => s.id === detail.uuid);
      if (step) this._followBotWork(() => { step.running = false; });
    },

    // Someone is typing. Nobody says when they stop: they read as typing
    // until their message arrives, or for a few seconds after their last
    // signal.
    handleSSETypingStarted(detail) {
      const { conversation, user } = detail;
      const others = (this.typingUsers[conversation] || []).filter(u => u.id !== user.id);
      this.typingUsers = { ...this.typingUsers, [conversation]: [...others, user] };
      const key = `${conversation}:${user.id}`;
      clearTimeout(this._typingTimers[key]);
      this._typingTimers[key] = setTimeout(
        () => this._typingStopped(conversation, user.id),
        TYPING_SHOWN_MS,
      );
    },

    _typingStopped(conversation, userId) {
      const typing = this.typingUsers[conversation];
      if (!typing?.some(u => u.id === userId)) return;
      clearTimeout(this._typingTimers[`${conversation}:${userId}`]);
      this.typingUsers = { ...this.typingUsers, [conversation]: typing.filter(u => u.id !== userId) };
    },

    // Every message of a conversation was removed, from another page.
    handleSSEConversationCleared(detail) {
      if (this.activeConversation?.uuid === detail.uuid) this._scheduleSseRefresh({ pins: true, whole: true });
      this.refreshConversationItems([detail.uuid], { bump: false });
    },

    // A conversation started while the page is open is missing from the list
    // the page was served with, and its row reads its unread dot from there.
    async _listConversation(convId) {
      if (this.conversations.some(c => c.uuid === convId)) return;
      const departures = this._departures[convId] || 0;
      try {
        const resp = await fetch(`/api/v1/chat/conversations/${convId}`, { credentials: 'same-origin' });
        if (!resp.ok) return;
        const conv = await resp.json();
        // Its user went out of it while it was being read. Whichever event
        // started this read, an arrival or a message, the answer is from
        // before, and a later arrival reads it again.
        if ((this._departures[convId] || 0) !== departures) return;
        if (conv.is_temporary) return;
        if (!this.conversations.some(c => c.uuid === conv.uuid)) this.conversations.unshift(conv);
      } catch (e) {
        // The row still shows; only its dot waits for the next page load.
      }
    },

    _bumpConversationUnread(convId) {
      if (this.activeConversation && this.activeConversation.uuid === convId) return;
      const conv = this.conversations.find(c => c.uuid === convId);
      if (conv) {
        conv.unread_count = (conv.unread_count || 0) + 1;
      }
    },
  };
};
