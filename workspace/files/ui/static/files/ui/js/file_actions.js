/**
 * Shared file actions - dialog helpers and API calls.
 *
 * Returns promises so consumers can .then() for their own refresh logic.
 * Dialogs use $dispatch events; consumers listen for those events
 * and call these functions.
 *
 * Usage (in an Alpine component):
 *
 *   init() {
 *     window.addEventListener('create-folder', function(e) {
 *       window.fileActions.createFolder(e.detail.name, parentUuid)
 *         .then(function() { refreshSidebar(); });
 *     });
 *     window.addEventListener('rename-item', function(e) {
 *       window.fileActions.renameItem(e.detail.uuid, e.detail.name)
 *         .then(function() { refreshSidebar(); });
 *     });
 *   }
 */
window.fileActions = {
    // The most rows one page of a list answers, and the most uuids one
    // batch takes.
    REQUEST_LIMIT: 1000,

    // ── Lists ────────────────────────────────────────────

    // Every row GET /api/v1/files answers for `params` (anything
    // URLSearchParams takes), however many pages that is. Rejects when a
    // page is refused: half a folder must not read as the whole of it.
    listAll: async function(params) {
        const query = new URLSearchParams(params);
        query.set('limit', window.fileActions.REQUEST_LIMIT);
        const rows = [];
        for (;;) {
            query.set('offset', rows.length);
            const resp = await fetch('/api/v1/files?' + query, {
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
            });
            if (!resp.ok) throw new Error(gettext('Something went wrong'));
            const page = await resp.json();
            rows.push(...page);
            if (resp.headers.get('X-Has-More') !== 'true' || page.length === 0) return rows;
        }
    },

    // ── Available actions ────────────────────────────────

    // POST /api/v1/files/available-actions answers a catalogue of actions
    // plus, per file, the catalogue keys that apply. Callers get
    // { uuid: [action] } back, so the wire format stays a detail of this
    // helper.
    expandActions: function(payload) {
        const catalogue = payload.actions || {};
        const expanded = {};
        for (const [uuid, keys] of Object.entries(payload.files || {})) {
            expanded[uuid] = keys.map(function(key) { return catalogue[key]; }).filter(Boolean);
        }
        return expanded;
    },

    // Resolves to { uuid: [action, ...] }, or null when the server refused.
    fetchActions: function(uuids) {
        return fetch('/api/v1/files/available-actions', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify({ uuids: uuids }),
        }).then(function(resp) {
            if (!resp.ok) return null;
            return resp.json().then(function(payload) { return window.fileActions.expandActions(payload); });
        });
    },

    // DRF answers either {detail: "..."} or {field: ["..."]}, nested under
    // the index of an item in a list; surface the first human-readable
    // message from whichever shape came back, or `fallback` without one.
    firstErrorMessage: function(body, fallback = gettext('Unknown error')) {
        if (!body || typeof body !== 'object') return fallback;
        if (typeof body.detail === 'string') return body.detail;
        for (const value of Object.values(body)) {
            if (typeof value === 'string') return value;
            if (Array.isArray(value) && typeof value[0] === 'string') return value[0];
            if (value && typeof value === 'object') return window.fileActions.firstErrorMessage(value, fallback);
        }
        return fallback;
    },

    // Rejects with the reason a refused response gives, or `fallback`.
    _refuse: function(resp, fallback) {
        return resp.json().catch(function() { return null; }).then(function(body) {
            throw new Error(window.fileActions.firstErrorMessage(body, fallback));
        });
    },

    // ── Favorites, pins and sensitive files ──────────────

    // Each resolves to the uuids, all as asked, and rejects when the server
    // refused: with its reason as the message, empty when it gave none, and
    // in `done` the uuids of the slices that went through before.
    setFavorite: function(uuids, favorite) {
        return window.fileActions._batch(favorite ? 'favorite' : 'unfavorite', uuids);
    },

    setPinned: function(uuids, pinned) {
        return window.fileActions._batch(pinned ? 'pin' : 'unpin', uuids);
    },

    // Blurs the previews of the files for everyone who can open them, or
    // stops blurring them.
    setSensitive: function(uuids, sensitive) {
        return window.fileActions._batch('edit', uuids, { is_sensitive: sensitive });
    },

    // POST /api/v1/files/batch changes every row it is sent or none, and
    // takes REQUEST_LIMIT uuids: a larger selection goes in slices. A slice
    // refused after another went through rejects like any refusal, so a
    // caller that only handles success never takes half a selection for all
    // of it; `error.done` says how far it got.
    _batch: async function(action, uuids, data) {
        const done = [];
        for (let start = 0; start < uuids.length; start += window.fileActions.REQUEST_LIMIT) {
            const slice = uuids.slice(start, start + window.fileActions.REQUEST_LIMIT);
            const payload = { action: action, uuids: slice };
            if (data) payload.data = data;
            const resp = await fetch('/api/v1/files/batch', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify(payload),
            });
            if (!resp.ok) {
                const body = await resp.json().catch(function() { return null; });
                const error = new Error(window.fileActions.firstErrorMessage(body, ''));
                error.done = done;
                throw error;
            }
            done.push(...slice);
        }
        return done;
    },

    // ── Shortcuts ────────────────────────────────────────

    // Open what a shortcut points at, by the target's own uuid: the server
    // never follows a shortcut, so the target answers under the viewer's own
    // access to it. `node` carries what its row rendered - `opens` ('folder'
    // or 'viewer'), `targetUuid`, `targetName`, `targetFileType` - and the
    // row renders none of it for a shortcut that opens nothing. Returns
    // whether something was opened.
    openShortcutTarget: function(node) {
        if (!node || !node.targetUuid) return false;
        if (node.opens === 'folder') {
            window.folderNav.navigateTo('/files/' + node.targetUuid);
            return true;
        }
        if (node.opens === 'viewer') {
            window.dispatchEvent(new CustomEvent('open-file-viewer', {
                detail: { uuid: node.targetUuid, name: node.targetName || '', type: node.targetFileType || '' },
            }));
            return true;
        }
        return false;
    },

    // ── Dialog helpers ───────────────────────────────────

    showCreateFolderDialog: function() {
        const dialog = document.getElementById('create-folder-dialog');
        if (!dialog) return;
        const input = dialog.querySelector('input');
        if (input) input.value = '';
        dialog.showModal();
        setTimeout(function() { if (input) input.focus(); }, 100);
    },

    showRenameDialog: function(uuid, name) {
        const dialog = document.getElementById('rename-dialog');
        if (!dialog) return;
        window.dispatchEvent(new CustomEvent('open-rename', { detail: { uuid: uuid, name: name } }));
        dialog.showModal();
        setTimeout(function() {
            const input = dialog.querySelector('input');
            if (input) input.focus();
        }, 100);
    },

    // ── API calls (return promises) ──────────────────────

    /**
     * Create a folder. Resolves with the created file object, rejects on error.
     * Closes the dialog on success.
     */
    createFolder: function(name, parent) {
        return fetch('/api/v1/files', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCSRFToken(),
            },
            body: JSON.stringify({
                name: name,
                node_type: 'folder',
                parent: parent || null,
            }),
        }).then(function(resp) {
            if (!resp.ok) {
                return window.fileActions._refuse(resp, gettext('Failed to create folder'));
            }
            const dlg = document.getElementById('create-folder-dialog');
            if (dlg) dlg.close();
            return resp.json();
        });
    },

    /**
     * Create a group folder. Resolves with the created object, rejects on error.
     * Closes the dialog on success.
     */
    createGroupFolder: function(groupId, groupName) {
        return fetch('/api/v1/files', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCSRFToken(),
            },
            body: JSON.stringify({
                name: groupName,
                node_type: 'folder',
                group: groupId,
            }),
        }).then(function(resp) {
            if (!resp.ok) {
                return window.fileActions._refuse(resp, gettext('Failed to create group folder'));
            }
            const dlg = document.getElementById('create-group-folder-dialog');
            if (dlg) dlg.close();
            return resp.json();
        });
    },

    renameItem: function(uuid, newName) {
        return fetch('/api/v1/files/' + uuid, {
            method: 'PATCH',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCSRFToken(),
            },
            body: JSON.stringify({ name: newName }),
        }).then(function(resp) {
            if (!resp.ok) {
                return window.fileActions._refuse(resp, gettext('Failed to rename'));
            }
            const dlg = document.getElementById('rename-dialog');
            if (dlg) dlg.close();
            return resp.json();
        });
    },

    // Replaces the bytes of a file with `content` (a string or a Blob) and
    // resolves to the response: the file on success, 412 when it changed
    // since `baseHash` was read, 423 while someone else holds its lock.
    // The hash is always sent, quoted: an empty one (a row never hashed) is
    // a precondition too, where no header at all would let the write land
    // unchecked.
    saveContent: function(uuid, content, contentType, baseHash) {
        return fetch('/api/v1/files/' + uuid + '/content', {
            method: 'PUT',
            headers: {
                'Content-Type': contentType,
                'If-Match': '"' + (baseHash || '') + '"',
                'X-CSRFToken': getCSRFToken(),
            },
            body: content,
        });
    },

    // Saves the files as one ZIP archive. Nothing shows until the whole
    // archive has arrived, which takes a while for a large selection: the
    // notice waits a moment so a small one does not flash it.
    downloadArchive: async function(uuids, filename = 'download.zip') {
        if (!uuids || uuids.length === 0) return;
        let noticeEl = null;
        const noticeTimer = setTimeout(function() {
            noticeEl = window.AppAlert.show({
                message: interpolate(ngettext(
                    'Preparing an archive of %(count)s item...',
                    'Preparing an archive of %(count)s items...',
                    uuids.length,
                ), { count: uuids.length }, true),
                type: 'info',
                duration: 0,
                dismissible: false,
            });
        }, 1000);
        try {
            const resp = await fetch('/api/v1/files/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify({ uuids: uuids }),
            });
            if (!resp.ok) {
                const body = await resp.json().catch(function() { return null; });
                window.AppAlert.error(
                    window.fileActions.firstErrorMessage(body, gettext('Failed to download selected files'))
                );
                return;
            }
            const blob = await resp.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            a.remove();
            URL.revokeObjectURL(url);
        } catch (e) {
            window.AppAlert.error(gettext('Failed to download selected files'));
        } finally {
            clearTimeout(noticeTimer);
            if (noticeEl) window.AppAlert.dismiss(noticeEl);
        }
    },
};
