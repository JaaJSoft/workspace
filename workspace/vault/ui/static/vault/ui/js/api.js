// Every request the vault makes, in one place. No response is ever cached and
// no error is swallowed: a failed call throws with the status attached, and
// the controller decides what the user is told.
//
// `body` is what the server answered the refusal with, parsed, or null. Its
// text is in the reader's language: a caller branches on `status`, never on it.
//
// `unanswered` is a request that got no answer: the connection failed, or the
// deadline passed first. A write in that state may still have been applied,
// so a caller never reads it as a refusal: it looks at what the server holds
// before it says what happened.
function VaultApiError(message, status, body, unanswered) {
  const error = new Error(message);
  error.name = 'VaultApiError';
  error.status = status;
  error.body = body === undefined ? null : body;
  error.unanswered = !!unanswered;
  return error;
}

window.vaultApi = (function () {
  const ROOT = '/api/v1/vault';
  // The most rows the server hands out in one page.
  const PAGE_SIZE = 1000;
  // How many times a list is read again after it moved under the read.
  const READ_ATTEMPTS = 3;
  // How long a request may go unanswered, body included. A connection a proxy
  // holds open, or a network that drops packets without closing it, would
  // otherwise keep the caller's busy state for as long as the browser waits.
  // Long enough for the largest write: a migration batch, a folder deleted
  // with every entry it held re-signed.
  const DEADLINE_MS = 30 * 1000;

  function deadline() {
    return AbortSignal.timeout(DEADLINE_MS);
  }

  function unanswered(cause) {
    const error = VaultApiError('the vault did not answer', 0, null, true);
    error.cause = cause;
    return error;
  }

  // `read` turns the response into the result. It runs under the same
  // deadline as the request: the headers can arrive and the body never.
  async function send(url, options, read) {
    const settings = options || {};
    const method = settings.method || 'GET';
    // The token goes on every unsafe method, not on every request with a
    // body: DELETE has no body and Django refuses it just the same.
    const headers = { Accept: 'application/json' };
    if (method !== 'GET') headers['X-CSRFToken'] = getCSRFToken();
    if (settings.body) headers['Content-Type'] = 'application/json';
    const signal = deadline();
    let response;
    try {
      response = await fetch(url, {
        method: method,
        headers: headers,
        body: settings.body ? JSON.stringify(settings.body) : undefined,
        signal: signal,
      });
      if (response.ok) return await read(response);
    } catch (err) {
      throw unanswered(err);
    }
    let refusal = null;
    try {
      refusal = await response.json();
    } catch (err) {
      // A proxy's error page is not JSON; the status still says enough.
    }
    throw VaultApiError('the vault API refused the request', response.status, refusal);
  }

  function request(url, options) {
    return send(url, options, function (response) {
      return response.status === 204 ? null : response.json();
    });
  }

  // One pass over a paged list of rows that carry a uuid, or null when the
  // list moved under it.
  //
  // The pages are cut by offset over a list that can change between two of
  // them: a row leaving ahead of the next page pulls every later row one
  // place forward, and the row that crossed the cut would never be read. So
  // each page after the first starts on the last row of the one before, and
  // that row has to be there again. When it is not, the list shifted and the
  // pass is void.
  async function readOnce(url) {
    const separator = url.includes('?') ? '&' : '?';
    const rows = [];
    for (let offset = 0; ; offset = rows.length - 1) {
      const { response, page } = await send(
        url + separator + 'limit=' + PAGE_SIZE + '&offset=' + offset,
        null,
        async function (answer) { return { response: answer, page: await answer.json() }; }
      );
      if (rows.length) {
        const overlap = page.shift();
        if (!overlap || overlap.uuid !== rows[rows.length - 1].uuid) return null;
      }
      rows.push(...page);
      if (response.headers.get('X-Has-More') !== 'true') return rows;
      // More is promised and nothing new came: the list is moving.
      if (!page.length) return null;
    }
  }

  // A paged list read to its end: every row that stayed in it for the whole
  // read. A list that keeps moving is refused rather than returned with a
  // hole in it, because an export or a deletion would be built on the hole.
  async function listAll(url) {
    for (let attempt = 0; attempt < READ_ATTEMPTS; attempt += 1) {
      const rows = await readOnce(url);
      if (rows) return rows;
    }
    throw VaultApiError('the list kept changing while it was read', 0, null);
  }

  // A uuid listed twice is refused, whatever its spelling.
  function distinct(uuids) {
    return Array.from(new Set(uuids.map(function (uuid) {
      return String(uuid).toLowerCase();
    })));
  }

  function ofVault(path, vaultUuid) {
    return ROOT + path + '?vault=' + encodeURIComponent(vaultUuid);
  }

  return {
    Error: VaultApiError,
    // The signal a request outside this client (the onboarding's own calls)
    // passes to fetch, so every vault request has the same deadline.
    deadline: deadline,
    fetchEnvelope: function () {
      return request(ROOT + '/account');
    },
    // Every envelope write: the unlock's re-wrap, the password change and the
    // recovery key replacement. The server applies it only against the
    // envelope named as expected.
    rotateEnvelope: function (body) {
      return request(ROOT + '/account/rotate', { method: 'POST', body: body });
    },
    confirmEnvelope: function (wrappedKexPriv) {
      return request(ROOT + '/account/confirm', {
        method: 'POST',
        body: { wrapped_kex_priv: wrappedKexPriv },
      });
    },
    // What this account still has under a superseded algorithm, one row per
    // vault. A shortcut, not a guarantee: the client only ever rewrites what
    // it verified.
    listMigrations: function () {
      return request(ROOT + '/migrations');
    },
    migrateVault: function (uuid, items) {
      return request(ROOT + '/vaults/' + uuid + '/migrate', {
        method: 'POST',
        body: { items: items },
      });
    },
    listVaults: function () {
      return request(ROOT + '/vaults');
    },
    createVault: function (body) {
      return request(ROOT + '/vaults', { method: 'POST', body: body });
    },
    // The attributes that change, and the signature of the vault as it will
    // be stored: the server lays the body over the row before it verifies.
    updateVault: function (uuid, body) {
      return request(ROOT + '/vaults/' + uuid, { method: 'PATCH', body: body });
    },
    deleteVault: function (uuid) {
      return request(ROOT + '/vaults/' + uuid, { method: 'DELETE' });
    },
    listFolders: function (vaultUuid) {
      return request(ofVault('/folders', vaultUuid));
    },
    createFolder: function (body) {
      return request(ROOT + '/folders', { method: 'POST', body: body });
    },
    updateFolder: function (uuid, body) {
      return request(ROOT + '/folders/' + uuid, { method: 'PATCH', body: body });
    },
    // Not a DELETE: the entries of the folders have to be re-signed with no
    // folder, and they travel with the deletion so the two cannot
    // half-happen. `uuids` names every folder that goes, subfolders included,
    // so none goes unseen.
    deleteFolders: function (uuids, entries) {
      return request(ROOT + '/folders/batch', {
        method: 'POST',
        body: { action: 'delete', uuids: distinct(uuids), data: { entries: entries } },
      });
    },
    listTags: function (vaultUuid) {
      return request(ofVault('/tags', vaultUuid));
    },
    createTag: function (body) {
      return request(ROOT + '/tags', { method: 'POST', body: body });
    },
    updateTag: function (uuid, body) {
      return request(ROOT + '/tags/' + uuid, { method: 'PATCH', body: body });
    },
    // Not a DELETE: every entry carrying one of the tags is re-signed without
    // it, and the signatures travel with the removal so the two cannot
    // half-happen.
    deleteTags: function (uuids, entries) {
      return request(ROOT + '/tags/batch', {
        method: 'POST',
        body: { action: 'delete', uuids: distinct(uuids), data: { entries: entries } },
      });
    },
    // The entries out of the trash, every one of them.
    listEntries: function (vaultUuid) {
      return listAll(ofVault('/entries', vaultUuid));
    },
    // Ordered like the entries out of it: the listing shows both the same way.
    listTrash: function (vaultUuid) {
      return listAll(ofVault('/entries/trash', vaultUuid) + '&ordering=-created_at');
    },
    getEntry: function (uuid) {
      return request(ROOT + '/entries/' + uuid);
    },
    createEntry: function (body) {
      return request(ROOT + '/entries', { method: 'POST', body: body });
    },
    // The whole entry, as the form rewrites it: every signed attribute.
    updateEntry: function (uuid, body) {
      return request(ROOT + '/entries/' + uuid, { method: 'PUT', body: body });
    },
    // The attributes that change, and the signature of the entry as it will
    // be stored. A signature over a row that changed since it was read is
    // refused rather than laid over the change.
    patchEntry: function (uuid, body) {
      return request(ROOT + '/entries/' + uuid, { method: 'PATCH', body: body });
    },
    // `trash`, `restore` or `delete`, on up to a thousand entries: all of
    // them or none. The trash is a view, not a rewrite: the server sets
    // deleted_at and leaves metadata_sig alone, so nothing here is signed.
    // `delete` destroys entries that are in the trash.
    batchEntries: function (action, uuids) {
      return request(ROOT + '/entries/batch', {
        method: 'POST',
        body: { action: action, uuids: distinct(uuids) },
      });
    },
    // How many entries of these vaults went to the trash on `day`
    // (YYYY-MM-DD) or before.
    countTrashedBefore: function (day, vaultUuids) {
      const query = new URLSearchParams({
        vault: vaultUuids.join(','), deleted_at_before: day, limit: 1, count: true,
      });
      return send(ROOT + '/entries/trash?' + query, null, function (response) {
        return Number(response.headers.get('X-Total-Count'));
      });
    },
    // A whole trash, named by its vault rather than by its rows: a list of
    // rows is capped, and a trash is not.
    emptyTrash: function (vaultUuid) {
      return request(ofVault('/entries/trash', vaultUuid), { method: 'DELETE' });
    },
    // Answers a map of uuid to action list, keyed by the lowercase spelling.
    // An entry the caller cannot reach comes back as an empty list, never as
    // a missing key, so a caller reads the answer without checking whether
    // the key is there.
    fetchEntryActions: function (uuids) {
      return request(ROOT + '/entries/available-actions', {
        method: 'POST',
        body: { uuids: distinct(uuids) },
      });
    },
    // A vault carries no trash state and no fields, so its answer is decided
    // by the caller's role alone.
    fetchVaultActions: function (uuids) {
      return request(ROOT + '/vaults/available-actions', {
        method: 'POST',
        body: { uuids: distinct(uuids) },
      });
    },
  };
})();
