// Mail AI features: summarize a message, dismiss summary, AI-assisted compose,
// background polling for AI tasks.
window.mailAiMixin = function mailAiMixin() {
  return {
    // A summary belongs to the message it was asked for: opening another one
    // supersedes it, whether it is still being queued or already polling.
    _aiSummaries: window.latestOnly(),

    // ----- AI features -----
    async summarizeMessage(message) {
      const summary = this._aiSummaries.start();
      this.aiSummarizing = true;
      this.aiSummary = null;
      try {
        const resp = await fetch('/api/v1/ai/tasks', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          body: JSON.stringify({ type: 'summarize', message: message.uuid }),
        });
        if (!resp.ok) {
          throw new Error(await window.apiErrorFrom(resp, gettext('Failed to start summarization')));
        }
        const task = await resp.json();
        if (!summary.isCurrent()) return;
        this._pollAITask(task.uuid, summary);
      } catch (e) {
        if (!summary.isCurrent()) return;
        this.aiSummarizing = false;
        AppDialog.error({ message: e.message });
      }
    },

    async _pollAITask(taskId, summary) {
      if (this._aiPollInterval) clearInterval(this._aiPollInterval);
      const isCurrent = () => summary.isCurrent();

      let intervalId = null;
      const stop = () => { if (intervalId) clearInterval(intervalId); };

      let attempts = 0;
      const maxAttempts = 30; // 60s max
      const poll = async () => {
        if (!isCurrent()) { stop(); return; }
        if (++attempts > maxAttempts) {
          stop();
          this.aiSummarizing = false;
          AppDialog.error({ message: gettext('AI task timed out') });
          return;
        }
        try {
          const resp = await fetch(`/api/v1/ai/tasks/${taskId}`);
          if (!isCurrent()) { stop(); return; }
          if (!resp.ok) return;
          const task = await resp.json();
          if (!isCurrent()) { stop(); return; }
          if (task.status === 'completed') {
            // Shown as HTML, so never the raw result: the model wrote it from
            // the text of the email, whose sender may have asked for a script.
            this.aiSummary = task.result_html || null;
            if (!this.aiSummary) AppDialog.error({ message: gettext('AI task failed') });
            this.aiSummarizing = false;
            stop();
          } else if (task.status === 'failed') {
            AppDialog.error({ message: task.error || gettext('AI task failed') });
            this.aiSummarizing = false;
            stop();
          }
        } catch (e) {
          // silent retry
        }
      };
      intervalId = setInterval(poll, 2000);
      this._aiPollInterval = intervalId;
      poll();
    },

    async dismissSummary(message) {
      this.aiSummary = null;
      try {
        await fetch(`/api/v1/mail/messages/${message.uuid}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ ai_summary: '' }),
        });
      } catch (e) {
        // silent - summary already hidden locally
      }
    },

    async aiCompose() {
      if (!this.aiComposePrompt.trim()) return;
      this.aiComposing = true;

      const isReply = this.compose.is_reply && this.compose.in_reply_to;
      const body = isReply
        ? { type: 'reply', message: this.compose.in_reply_to, instructions: this.aiComposePrompt }
        : {
          type: 'compose',
          instructions: this.aiComposePrompt,
          context: this.compose.body,
          account: this.compose.account || null,
        };

      try {
        const resp = await fetch('/api/v1/ai/tasks', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          body: JSON.stringify(body),
        });
        if (!resp.ok) {
          throw new Error(await window.apiErrorFrom(resp, gettext('Failed to start AI composition')));
        }
        const task = await resp.json();
        this._pollAIComposeTask(task.uuid);
      } catch (e) {
        this.aiComposing = false;
        AppDialog.error({ message: e.message });
      }
    },

    async _pollAIComposeTask(taskId) {
      // Supersede any in-flight poll from a previous compose request so a
      // late-arriving result can't be prepended on top of a newer draft.
      if (this._aiComposePollInterval) clearInterval(this._aiComposePollInterval);
      this._aiComposePollToken = (this._aiComposePollToken || 0) + 1;
      const token = this._aiComposePollToken;
      const isCurrent = () => this._aiComposePollToken === token;

      let intervalId = null;
      const stop = () => { if (intervalId) clearInterval(intervalId); };

      let attempts = 0;
      const maxAttempts = 30; // 60s max
      const poll = async () => {
        if (!isCurrent()) { stop(); return; }
        if (++attempts > maxAttempts) {
          stop();
          this.aiComposing = false;
          AppDialog.error({ message: gettext('AI composition timed out') });
          return;
        }
        try {
          const resp = await fetch(`/api/v1/ai/tasks/${taskId}`);
          if (!isCurrent()) { stop(); return; }
          if (!resp.ok) return;
          const task = await resp.json();
          if (!isCurrent()) { stop(); return; }
          if (task.status === 'completed') {
            if (this.compose.is_reply && this.compose.body) {
              // Prepend AI response before the quoted original
              this.compose.body = task.result + '\n\n' + this.compose.body;
            } else {
              this.compose.body = task.result;
            }
            this.aiComposing = false;
            this.showAICompose = false;
            this.aiComposePrompt = '';
            stop();
          } else if (task.status === 'failed') {
            AppDialog.error({ message: task.error || gettext('AI composition failed') });
            this.aiComposing = false;
            stop();
          }
        } catch (e) {
          // silent retry
        }
      };
      intervalId = setInterval(poll, 2000);
      this._aiComposePollInterval = intervalId;
      poll();
    },
  };
};
