// The calls API, as the pages that open a call or test the connection use it.
window.callsApi = {
  // The answer to a request, null when none came back.
  send(path, { method = 'POST', body, keepalive = false } = {}) {
    return fetch(`/api/v1/calls${path}`, {
      method,
      keepalive,
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
      body: JSON.stringify(body),
    }).catch(() => null);
  },

  // What is at `path`, null when it cannot be read.
  async read(path) {
    const response = await callsApi.send(path, { method: 'GET' });
    return response?.ok ? response.json().catch(() => null) : null;
  },
};
