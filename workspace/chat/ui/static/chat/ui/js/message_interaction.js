// The options of a question an assistant asked, for
// chat/ui/partials/_message_interaction.html. Picking one posts it as a
// message, which the page around then shows:
//
// - in Chat, a bubble is there at once (chat:answer-optimistic), taken back if
//   the post fails, and chat:refresh-messages draws the question answered;
// - with `embedded`, the message is shown out of Chat, and its host is told:
//   chat:interaction-answering as it is sent, then chat:interaction-answered,
//   whose `answer` is null when somebody answered first, or
//   chat:interaction-failed.
window.messageInteraction = function messageInteraction({ embedded = false } = {}) {
  const tell = (type, detail) => window.dispatchEvent(new CustomEvent(type, { detail }));

  return {
    loading: false,
    pendingIndex: null,

    async answer(messageUuid, optionIndex, optionLabel) {
      if (this.loading) return;
      this.loading = true;
      this.pendingIndex = optionIndex;

      const tempId = '_optimistic_answer_' + Date.now();
      if (embedded) tell('chat:interaction-answering', { question: messageUuid });
      else tell('chat:answer-optimistic', { tempId, body: optionLabel });

      try {
        const reasoning = window.chatReasoningFields?.() ?? await window.chatAssistants.reasoningFields();
        const resp = await fetch(`/api/v1/chat/messages/${messageUuid}/answer`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          credentials: 'same-origin',
          body: JSON.stringify({ option_index: optionIndex, ...reasoning }),
        });
        if (!resp.ok && resp.status !== 409) throw new Error(`HTTP ${resp.status}`);

        if (embedded) tell('chat:interaction-answered', { question: messageUuid, answer: resp.ok ? await resp.json() : null });
        else tell('chat:refresh-messages', { reason: 'interaction-answered' });
      } catch (e) {
        console.error('Failed to answer question:', e);
        if (embedded) tell('chat:interaction-failed', { question: messageUuid });
        else tell('chat:answer-optimistic-rollback', { tempId });
        this.loading = false;
        this.pendingIndex = null;
      }
    },
  };
};
