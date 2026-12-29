// The assistants the user may talk to, and asking one a question from any
// page: the command palette starts a conversation without opening Chat first.

(function () {
  const LAST_USED_KEY = 'workspace:lastAssistant';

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

  // Rejects with the response as `error.response`, when there was one.
  async function post(url, body) {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
      credentials: 'same-origin',
      body: JSON.stringify(body),
    });
    if (!response.ok) throw Object.assign(new Error(`${url} responded ${response.status}`), { response });
    return response.json();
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
  async function start(assistant) {
    const conversation = await post('/api/v1/chat/conversations', { members: [assistant.id] });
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

  // Resolves to the conversation the answer is being written in.
  async function ask(assistant, body) {
    const [conversation, reasoning] = await Promise.all([
      unused.get(assistant.id) || start(assistant),
      reasoningFields(),
    ]);
    unused.set(assistant.id, conversation);
    await post(`/api/v1/chat/conversations/${conversation.uuid}/messages`, { body, ...reasoning });
    unused.delete(assistant.id);
    remember(assistant);
    return conversation;
  }

  window.chatAssistants = { list, start, ask };
})();
