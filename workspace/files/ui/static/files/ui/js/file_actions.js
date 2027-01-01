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

    // What a batch may do to a selection: POST
    // /api/v1/files/batch/available-actions answers how many items it holds
    // and the bulk actions every one of them takes. `selection` names its
    // rows one by one (`uuids`) or by the listing that holds them (`query`).
    // Resolves to { count, actions }, or null when the server refused.
    fetchBatchActions: async function(selection) {
        const named = selection.query ? { query: selection.query } : { uuids: selection.uuids };
        const resp = await window.fileActions._send('/api/v1/files/batch/available-actions', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify(named),
        });
        return resp && resp.ok ? resp.json() : null;
    },

    // ── Favorites, pins and sensitive files ──────────────

    // `rows` is an array of uuids, or { query } for a whole listing, which
    // the server reads itself. Each resolves to the uuids now as asked - an
    // empty array for a listing, changed whole - and rejects when the server
    // refused: with its reason as the message, empty when it gave none, and
    // in `done` the uuids of the slices that went through before.
    setFavorite: function(rows, favorite) {
        return window.fileActions._batch(favorite ? 'favorite' : 'unfavorite', rows);
    },

    setPinned: function(rows, pinned) {
        return window.fileActions._batch(pinned ? 'pin' : 'unpin', rows);
    },

    // Blurs the previews of the files for everyone who can open them, or
    // stops blurring them.
    setSensitive: function(rows, sensitive) {
        return window.fileActions._batch('edit', rows, { is_sensitive: sensitive });
    },

    // POST /api/v1/files/batch changes every row it is sent or none, and
    // takes REQUEST_LIMIT uuids: a larger selection goes in slices. A slice
    // refused after another went through rejects like any refusal, so a
    // caller that only handles success never takes half a selection for all
    // of it; `error.done` says how far it got. A listing is one request,
    // whatever it holds.
    _batch: async function(action, rows, data) {
        const done = [];
        if (!Array.isArray(rows)) {
            const payload = { action: action, query: rows.query };
            if (data) payload.data = data;
            const resp = await window.fileActions._send('/api/v1/files/batch', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify(payload),
            });
            if (!resp || !resp.ok) {
                const error = new Error(await window.apiErrorFrom(resp, ''));
                error.done = done;
                throw error;
            }
            return done;
        }
        const uuids = rows;
        for (let start = 0; start < uuids.length; start += window.fileActions.REQUEST_LIMIT) {
            const slice = uuids.slice(start, start + window.fileActions.REQUEST_LIMIT);
            const payload = { action: action, uuids: slice };
            if (data) payload.data = data;
            const resp = await window.fileActions._send('/api/v1/files/batch', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify(payload),
            });
            if (!resp || !resp.ok) {
                const error = new Error(await window.apiErrorFrom(resp, ''));
                error.done = done;
                throw error;
            }
            done.push(...slice);
        }
        return done;
    },

    // The response, or null for a request that never reached the server:
    // the browser words that failure in English, never a message to show.
    _send: async function(url, options) {
        try {
            return await fetch(url, options);
        } catch (e) {
            return null;
        }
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
     * Closes the dialog on success, unless the name came from elsewhere
     * (`closeDialog: false`): the one open by then is for another folder.
     */
    createFolder: async function(name, parent, { closeDialog = true } = {}) {
        const resp = await window.fileActions._send('/api/v1/files', {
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
        });
        if (!resp || !resp.ok) throw new Error(await window.apiErrorFrom(resp, gettext('Failed to create folder')));
        const dlg = closeDialog && document.getElementById('create-folder-dialog');
        if (dlg) dlg.close();
        return resp.json();
    },

    /**
     * Create a group folder. Resolves with the created object, rejects on error.
     * Closes the dialog on success.
     */
    createGroupFolder: async function(groupId, groupName) {
        const resp = await window.fileActions._send('/api/v1/files', {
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
        });
        if (!resp || !resp.ok) throw new Error(await window.apiErrorFrom(resp, gettext('Failed to create group folder')));
        const dlg = document.getElementById('create-group-folder-dialog');
        if (dlg) dlg.close();
        return resp.json();
    },

    // Closes the dialog on success, unless told not to, as createFolder does.
    renameItem: async function(uuid, newName, { closeDialog = true } = {}) {
        const resp = await window.fileActions._send('/api/v1/files/' + uuid, {
            method: 'PATCH',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCSRFToken(),
            },
            body: JSON.stringify({ name: newName }),
        });
        if (!resp || !resp.ok) throw new Error(await window.apiErrorFrom(resp, gettext('Failed to rename')));
        const dlg = closeDialog && document.getElementById('rename-dialog');
        if (dlg) dlg.close();
        return resp.json();
    },

    // Removes the share of the file that names the user, which they may
    // read and give up without managing the file.
    removeOwnShare: async function(uuid) {
        const failed = gettext('Failed to remove the file from your shares');
        const listed = await window.fileActions._send('/api/v1/files/' + uuid + '/shares?user=me', {
            headers: { Accept: 'application/json' },
        });
        if (!listed || !listed.ok) throw new Error(await window.apiErrorFrom(listed, failed));
        // Someone who also manages the file may delete every share of it:
        // only the one that names them goes.
        const own = (await listed.json())
            .find((share) => share.user && String(share.user.id) === document.body.dataset.userId);
        if (!own) return;
        const resp = await window.fileActions._send('/api/v1/files/shares/' + own.uuid, {
            method: 'DELETE',
            headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (!resp || !resp.ok) throw new Error(await window.apiErrorFrom(resp, failed));
    },

    // Replaces the bytes of a file with `content` (a string or a Blob) and
    // resolves to the response: the file on success, 412 when it changed
    // since `baseHash` was read, 423 while someone else holds its lock.
    // The hash is always sent, quoted: an empty one (a row never hashed) is
    // a precondition too, where no header at all would let the write land
    // unchecked. A save that landed raises `file-content-saved` ({uuid}): the
    // stream does not tell the page that saved (files.file.updated).
    saveContent: async function(uuid, content, contentType, baseHash) {
        const response = await fetch('/api/v1/files/' + uuid + '/content', {
            method: 'PUT',
            headers: {
                'Content-Type': contentType,
                'If-Match': '"' + (baseHash || '') + '"',
                'X-CSRFToken': getCSRFToken(),
            },
            body: content,
        });
        if (response.ok) {
            window.dispatchEvent(new CustomEvent('file-content-saved', { detail: { uuid } }));
        }
        return response;
    },

    // Saves the files as one ZIP archive: `rows` is an array of uuids, or
    // { query, count } for a whole listing. Nothing shows until the whole
    // archive has arrived, which takes a while for a large selection: the
    // notice waits a moment so a small one does not flash it.
    downloadArchive: async function(rows, filename = 'download.zip') {
        const named = Array.isArray(rows) ? { uuids: rows } : { query: rows && rows.query };
        const count = Array.isArray(rows) ? rows.length : (rows && rows.count) || 0;
        if (!count) return;
        let noticeEl = null;
        const noticeTimer = setTimeout(function() {
            noticeEl = window.AppAlert.show({
                message: interpolate(ngettext(
                    'Preparing an archive of %(count)s item...',
                    'Preparing an archive of %(count)s items...',
                    count,
                ), { count: count }, true),
                type: 'info',
                duration: 0,
                dismissible: false,
            });
        }, 1000);
        try {
            const resp = await fetch('/api/v1/files/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify(named),
            });
            if (!resp.ok) {
                window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Failed to download selected files')));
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

    // What each conversion of the optimize action does, as the server words
    // it: read on the first confirmation, and again after a failed read.
    _conversions: null,
    conversions: async function() {
        if (!this._conversions) {
            try {
                const resp = await fetch('/api/v1/files/conversions');
                if (!resp.ok) return [];
                this._conversions = await resp.json();
            } catch (e) {
                return [];
            }
        }
        return this._conversions;
    },

    // Asks before converting `count` files to a smaller format: their bytes
    // and their extension change, and the originals go to the trash. What
    // becomes of each kind of file is the server's words, not a copy here.
    confirmOptimize: async function(count) {
        const conversions = await this.conversions();
        const sentences = [
            interpolate(ngettext(
                'Convert %(count)s file to a more compact format.',
                'Convert %(count)s files to a more compact format.',
                count,
            ), { count: count }, true),
            ...conversions.map((conversion) => conversion.description),
            ngettext(
                'Its name changes to match its new format, and the original goes to the trash, where you can restore it; the space is freed once the trash is emptied.',
                'Their names change to match their new format, and the originals go to the trash, where you can restore them; the space is freed once the trash is emptied.',
                count,
            ),
        ];
        // The bare global: dialogs.js declares it with `const`, off window.
        return AppDialog.confirm({
            title: ngettext('Optimize this file?', 'Optimize these files?', count),
            message: sentences.join(' '),
            okLabel: gettext('Optimize'),
            okClass: 'btn-module',
            icon: 'shrink',
            iconClass: 'bg-module/15 text-module',
        });
    },

    // The toast of a finished optimization: what was converted, and what was
    // left as it was because converting it would not have saved anything.
    optimizeSummary: function(report) {
        const done = (report.counts && report.counts.done) || 0;
        const skipped = (report.counts && report.counts.skipped) || 0;
        const sentences = [];
        if (done || !skipped) {
            sentences.push(interpolate(
                ngettext('Optimized %(count)s file', 'Optimized %(count)s files', done),
                { count: done },
                true,
            ));
        }
        if (skipped) {
            sentences.push(interpolate(
                ngettext(
                    '%(count)s file already as compact as it gets',
                    '%(count)s files already as compact as they get',
                    skipped,
                ),
                { count: skipped },
                true,
            ));
        }
        return sentences.join('. ');
    },
};
