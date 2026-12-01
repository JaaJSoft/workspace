// Every request the vault makes, in one place. No response is ever cached and
// no error is swallowed: a failed call throws with the status attached, and
// the controller decides what the user is told.
//
// `body` is what the server answered the refusal with, parsed, or null. Its
// text is in the reader's language: a caller branches on `status`, never on it.
function VaultApiError(message, status, body) {
  const error = new Error(message);
  error.name = 'VaultApiError';
  error.status = status;
  error.body = body === undefined ? null : body;
  return error;
}

window.vaultApi = (function () {
  const ROOT = '/api/v1/vault';
  // The most rows the server hands out in one page.
  const PAGE_SIZE = 1000;

  async function send(url, options) {
    const settings = options || {};
    const method = settings.method || 'GET';
    // The token goes on every unsafe method, not on every request with a
    // body: DELETE has no body and Django refuses it just the same.
    const headers = { Accept: 'application/json' };
    if (method !== 'GET') headers['X-CSRFToken'] = getCSRFToken();
    if (settings.body) headers['Content-Type'] = 'application/json';
    const response = await fetch(url, {
      method: method,
      headers: headers,
      body: settings.body ? JSON.stringify(settings.body) : undefined,
    });
    if (!response.ok) {
      let refusal = null;
      try {
        refusal = await response.json();
      } catch (err) {
        // A proxy's error page is not JSON; the status still says enough.
      }
      throw VaultApiError('the vault API refused the request', response.status, refusal);
    }
    return response;
  }

  async function request(url, options) {
    const response = await send(url, options);
    return response.status === 204 ? null : response.json();
  }

  // A paged list of rows that carry a uuid, read to its end. The pages are
  // cut by offset over a list that can change between two of them, so a row
  // pushed onto the next page comes back a second time: it is kept once.
  async function listAll(url) {
    const rows = [];
    const seen = new Set();
    const separator = url.includes('?') ? '&' : '?';
    for (let offset = 0; ; offset += PAGE_SIZE) {
      const response = await send(
        url + separator + 'limit=' + PAGE_SIZE + '&offset=' + offset
      );
      const page = await response.json();
      for (const row of page) {
        if (seen.has(row.uuid)) continue;
        seen.add(row.uuid);
        rows.push(row);
      }
      // An empty page is the end whatever the header says.
      if (!page.length || response.headers.get('X-Has-More') !== 'true') return rows;
    }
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
    fetchEnvelope: function () {
      return request(ROOT + '/account');
    },
    // Every envelope write: the unlock's re-wrap and the password change. The
    // server applies it only against the envelope named as expected.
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
