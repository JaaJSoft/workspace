// Shared UI helpers used by both the chat page (chatApp) and the voice room
// (chatRoomApp): viewport checks, the active composer ref, autoresize, and
// display/date formatting. Kept in a mixin so both factories expose them.

// The name to show for a user as the API and the stream describe one.
window.chatUserName = function chatUserName(user) {
  return `${user.first_name || ''} ${user.last_name || ''}`.trim() || user.username;
};

window.chatUiHelpersMixin = function chatUiHelpersMixin() {
  return {
    isMobile() {
      return window.matchMedia('(max-width: 1023px)').matches;
    },

    isSmallScreen() {
      return window.matchMedia('(max-width: 639px)').matches;
    },

    // The element the user types the message in: the mobile textarea below
    // `sm`, otherwise the formatted editor or the markdown textarea,
    // whichever mode the composer is in.
    getMessageInput() {
      if (this.isSmallScreen()) return this.$refs.messageInputMobile;
      if (this.richComposerActive?.()) return this.richComposerElement();
      return this.$refs.messageInput;
    },

    // ── Generic helpers (shared across mixins) ──────────────
    formatDate(iso) {
      if (!iso) return '';
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      const d = new Date(iso);
      return d.toLocaleDateString(window.getUserLocale(), { timeZone: tz, year: 'numeric', month: 'long', day: 'numeric' });
    },

    formatDateTime(iso) {
      if (!iso) return '';
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      const d = new Date(iso);
      return d.toLocaleDateString(window.getUserLocale(), { timeZone: tz, year: 'numeric', month: 'short', day: 'numeric', ...window.userClockOptions() });
    },

    memberDisplayName(member) {
      const u = member.user;
      const full = ((u.first_name || '') + ' ' + (u.last_name || '')).trim();
      return full || u.username;
    },

    // "N pins" badge of the pinned-messages banner.
    pinnedCountLabel(count) {
      return interpolate(ngettext('%(count)s pin', '%(count)s pins', count), { count }, true);
    },

    // Text of the join-call banner, with the participant count once known.
    callBannerLabel(participantCount) {
      if (!participantCount) return gettext('Call in progress');
      return interpolate(
        ngettext(
          'Call in progress - %(count)s participant',
          'Call in progress - %(count)s participants',
          participantCount,
        ),
        { count: participantCount },
        true,
      );
    },

    autoResize(el) {
      el.style.height = 'auto';
      el.style.height = Math.min(el.scrollHeight, 128) + 'px';
    },
  };
};
