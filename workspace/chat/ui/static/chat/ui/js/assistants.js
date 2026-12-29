// The assistants the user may talk to, and asking one a question from any
// page: the command palette shows the answer without opening Chat.

(function () {
  const LAST_USED_KEY = 'workspace:lastAssistant';
  // The stream names a reply under way when it opens, then every minute: one
  // not heard of for longer is over, its end missed.
  const REPLY_SILENCE_MS = 90000;
  const READ_RETRY_MS = 5000;
  const PAGE_SIZE = 20;

  let listing = null;
  // Assistant id -> the conversation started for a question that was then
  // refused: asking again goes on in it rather than leave it behind empty.
  const unused = new Map();

  function lastUsed() {
    try {
      return localStorage.getItem(LAST_USED_KEY);
    } catch {
      return null;
    }
  }

  function remember(assistant) {
    try {
      localStorage.setItem(LAST_USED_KEY, String(assistant.id));
    } catch {
      // Storage is off: the list keeps its own order.
    }
  }

  async function read(url) {
    const response = await fetch(url, { credentials: 'same-origin' });
    if (!response.ok) throw Object.assign(new Error(`${url} responded ${response.status}`), { response });
    return response.json();
  }

  // Resolves to nothing for an answer without a body. Rejects with the
  // response as `error.response`, when there was one.
  async function post(url, body) {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
      credentials: 'same-origin',
      body: JSON.stringify(body),
    });
    if (!response.ok) throw Object.assign(new Error(`${url} responded ${response.status}`), { response });
    return response.status === 204 ? null : response.json();
  }

  function conversationUrl(conversation) {
    return `/api/v1/chat/conversations/${conversation.uuid}`;
  }

  // The one talked to last comes first. Asked of the server once per page.
  async function list() {
    listing ||= read('/api/v1/ai/bots');
    let assistants;
    try {
      assistants = await listing;
    } catch (error) {
      listing = null;
      throw error;
    }
    const last = lastUsed();
    const isLast = (assistant) => String(assistant.id) === last;
    return [
      ...assistants.filter(isLast),
      ...assistants.filter((assistant) => !isLast(assistant)),
    ];
  }

  // A conversation with an assistant is always a new one.
  async function start(assistant, options = {}) {
    const conversation = await post('/api/v1/chat/conversations', { members: [assistant.id], ...options });
    remember(assistant);
    return conversation;
  }

  // The effort kept from the composer. Only the chat pages hold it, so it is
  // read here; unread, it is left to the model like `auto`.
  async function reasoningFields() {
    const settings = await read('/api/v1/settings?module=chat').catch(() => []);
    const preferences = settings.find((setting) => setting.key === 'preferences')?.value;
    const effort = preferences?.reasoningEffort;
    return effort && effort !== 'auto' ? { reasoning_effort: effort } : {};
  }

  // Asks in *conversation*, or in a new one that Chat only lists once it is
  // opened there. Resolves to the conversation and the message asked.
  async function ask(assistant, body, conversation = null) {
    const [asked, reasoning] = await Promise.all([
      conversation || unused.get(assistant.id) || start(assistant, { is_temporary: true }),
      reasoningFields(),
    ]);
    if (!conversation) unused.set(assistant.id, asked);
    const message = await post(`${conversationUrl(asked)}/messages`, { body, ...reasoning });
    if (!conversation) unused.delete(assistant.id);
    remember(assistant);
    return { conversation: asked, message };
  }

  // Follows the answer to *message*, read from the server whenever the stream
  // says there may be one. While it is written, calls `onRound`,
  // `onToolStarted` and `onToolFinished` with what the stream says of it, for
  // an aiWorkMixin(); then `onAnswer(message)`, or `onEnd()` when none came.
  // Returns what stops it.
  function follow({ conversation, assistant, message }, handlers) {
    const { onRound, onToolStarted, onToolFinished, onAnswer, onEnd } = handlers;
    const listening = new AbortController();
    const listen = (type, handler) => window.addEventListener(type, handler, { signal: listening.signal });
    const isOurs = (event) => event.detail?.conversation === conversation.uuid;
    let nextRead = null;
    const readIn = (delay, options) => {
      clearTimeout(nextRead);
      nextRead = setTimeout(() => readAnswer(options), delay);
    };
    const awaitNews = () => readIn(REPLY_SILENCE_MS, { isOver: true });
    const stop = () => {
      clearTimeout(nextRead);
      listening.abort();
    };

    // What was posted after the question, the newest first. It can be far:
    // Chat may have gone on in the conversation, in another tab.
    async function readSince() {
      const since = [];
      for (;;) {
        const page = await read(
          `${conversationUrl(conversation)}/messages?limit=${PAGE_SIZE}&offset=${since.length}`,
        );
        const asked = page.findIndex((m) => m.uuid === message.uuid);
        if (asked >= 0) return [...since, ...page.slice(0, asked)];
        // Not there any more: nothing tells its answer from the others.
        if (page.length < PAGE_SIZE) return [];
        since.push(...page);
      }
    }

    async function readAnswer({ isOver = false } = {}) {
      const since = await readSince().catch(() => null);
      if (listening.signal.aborted) return;
      if (!since) {
        readIn(READ_RETRY_MS, { isOver });
        return;
      }
      const answer = since.reverse().find((m) => m.author?.id === assistant.id && !m.deleted_at);
      if (answer) {
        stop();
        onAnswer(answer);
      } else if (isOver) {
        stop();
        onEnd();
      } else {
        awaitNews();
      }
    }

    listen('sse:ai.generation.started', (event) => { if (isOurs(event)) awaitNews(); });

    for (const [type, tell] of [
      ['sse:ai.generation.progressed', onRound],
      ['sse:ai.tool_call.started', onToolStarted],
      ['sse:ai.tool_call.finished', onToolFinished],
    ]) {
      listen(type, (event) => {
        if (!isOurs(event)) return;
        awaitNews();
        tell(event.detail);
      });
    }
    listen('sse:chat.message.created', (event) => {
      if (isOurs(event) && event.detail.author?.id === assistant.id) readAnswer();
    });
    listen('sse:ai.generation.finished', (event) => {
      if (!isOurs(event)) return;
      // The end of another reply is no end of this one, yet it may have been
      // held back until then.
      const answered = event.detail.message;
      readAnswer({ isOver: !answered || answered === message.uuid });
    });
    listen('sse:reconnect', () => readAnswer());
    // It may have come before anyone listened.
    readAnswer();
    return stop;
  }

  // Stops the reply under way: it ends without a message.
  function cancel(conversation) {
    return post(`${conversationUrl(conversation)}/cancel-reply`, {});
  }

  // Clears the notification of the answer, for one read outside Chat.
  function markRead(conversation) {
    return post(`${conversationUrl(conversation)}/read`, {});
  }

  window.chatAssistants = { list, start, ask, reasoningFields, follow, cancel, markRead };
})();
