// What the chat page shows of a call: whether there is one in the open
// conversation, and the tab it takes place in (the calls module's own page).

window.chatCallMixin = function chatCallMixin() {
  const requests = window.latestOnly();
  return {
    // The call of the open conversation while someone is in it, as the calls
    // API tells it.
    call: null,

    async refreshCall() {
      const request = requests.start();
      const conversation = this.activeConversation;
      // The one shown may be of the conversation that was open before.
      if (this.call?.source.uuid !== conversation?.uuid) this.call = null;
      // A conversation with a bot has no call.
      if (!conversation || this.isBotConversation(conversation)) return;
      const calls = await callsApi.read(`?source=${conversation.uuid}`);
      // Without an answer, what is shown stays.
      if (calls && request.isCurrent()) this.call = calls.find((call) => call.live_since) ?? null;
    },

    // A call began or ended, which names its conversation, or someone came in
    // or left, which names the call.
    onCallChanged({ source, call }) {
      const isShown = source
        ? source.uuid === this.activeConversation?.uuid
        : call === this.call?.uuid;
      if (isShown) this.refreshCall();
    },

    isInCall() {
      return Boolean(this.call?.participants.some(({ user }) => user.id === this.currentUserId));
    },

    callLabel() {
      const count = this.call?.participants.length ?? 0;
      return interpolate(
        ngettext(
          'Call in progress - %(count)s participant',
          'Call in progress - %(count)s participants',
          count,
        ),
        { count },
        true,
      );
    },

    // In a tab of its own, found again by its name: the call goes on whatever
    // is opened here.
    openCall() {
      const { uuid } = this.activeConversation;
      const path = `/calls/conversation/${uuid}`;
      const tab = window.open('', `call-${uuid}`);
      if (!tab) {
        window.AppAlert.warning(gettext('Allow pop-ups to open the call.'));
        return;
      }
      // Loading it again would take out of the call the tab that is in it.
      if (!this.isInCall() || tab.location.pathname !== path) tab.location = path;
      tab.focus();
    },
  };
};
