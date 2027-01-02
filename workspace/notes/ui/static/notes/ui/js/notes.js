// ── Notes Preferences ────────────────────────────────────
window._notesPrefsDefaults = {
    showTags: true,
    compactList: false,
    showFolders: true,
    showJournal: true,
    journalCalendar: false,
    showGroupFolders: true,
    defaultView: 'all',
    sortBy: 'modified',
    confirmBeforeDelete: true,
    hiddenItems: [],
    showHidden: false,
    defaultFolderUuid: null,
    journalFolderUuid: null,
};
// Initial prefs are embedded server-side via |json_script (see notes.html).
// Reading them synchronously means the first Alpine paint already has the
// right sections and view - no reshuffle once a fetch lands.
(function bootNotesPrefs() {
    let initial = {};
    const el = document.getElementById('notes-prefs-data');
    if (el) {
        try { initial = JSON.parse(el.textContent) || {}; } catch (e) { initial = {}; }
    }
    window._notesPrefsCache = { ...window._notesPrefsDefaults, ...initial };
})();

// The page holds two preference panels (popover and dialog): a folder's label is fetched once for both.
const notesFolderLabels = new Map();
function notesFolderLabel(uuid) {
    if (!notesFolderLabels.has(uuid)) {
        const label = fetch('/api/v1/files/' + uuid)
            .then(function(r) { return r.ok ? r.json() : null; })
            .then(function(f) { return f ? (f.path || f.name) : null; })
            .catch(function() { return null; });
        notesFolderLabels.set(uuid, label);
        label.then(function(value) { if (value === null) notesFolderLabels.delete(uuid); });
    }
    return notesFolderLabels.get(uuid);
}

function publishNotesPrefs(prefs) {
    window._notesPrefsCache = { ...prefs };
    window.dispatchEvent(new CustomEvent('notes:preferences-changed', { detail: { ...prefs } }));
}

// Every save sends all the preferences, so one at a time and each built when
// it starts: two of them crossing would put back what the other changed.
// `changes` are published once stored, before the next save is built.
let notesPrefsSaves = Promise.resolve();
function saveNotesPrefs(changes) {
    const saved = notesPrefsSaves.then(async function() {
        await window.saveUserSetting('notes', 'preferences', { ...window._notesPrefsCache, ...changes });
        if (changes) publishNotesPrefs({ ...window._notesPrefsCache, ...changes });
    });
    notesPrefsSaves = saved.catch(function() {});
    return saved;
}

window.notesPreferences = function notesPreferences() {
    let _saveTimer = null;

    return {
        prefs: { ...window._notesPrefsCache },
        defaultFolderName: '',
        journalFolderName: '',

        async init() {
            window.addEventListener('notes:preferences-changed', function(e) {
                this.prefs = { ...e.detail };
                this._loadFolderNames();
            }.bind(this));
            // Load folder names for display
            await this._loadFolderNames();
        },

        update(key, value) {
            this.prefs[key] = value;
            publishNotesPrefs(this.prefs);
            this._saveRemote();
        },

        pickDefaultFolder() {
            return this._pickFolder('defaultFolderUuid', {
                title: gettext('Default notes folder'),
                message: gettext('Choose where new notes are created by default.'),
                icon: 'folder-pen',
            });
        },

        pickJournalFolder() {
            return this._pickFolder('journalFolderUuid', {
                title: gettext('Journal folder'),
                message: gettext('Choose which folder to use for daily journal notes.'),
                icon: 'book-open',
            });
        },

        // Saved before the page is told, as it then reads the new folder
        // through endpoints that look the preference up. A shortcut can lead
        // the picker out of the personal tree, which the server refuses.
        async _pickFolder(key, dialog) {
            const folder = await AppDialog.folderPicker({
                ...dialog,
                okLabel: gettext('Select'),
                okClass: 'btn-module',
                iconClass: 'bg-module/15 text-module',
                personalOnly: true,
            });
            if (!folder || folder.uuid === this.prefs[key]) return;
            try {
                await saveNotesPrefs({ [key]: folder.uuid });
            } catch (error) {
                window.AppAlert.error(
                    await window.apiErrorFrom(error.response, gettext('Could not save the folder')),
                );
            }
        },

        async _loadFolderNames() {
            const [defaultLabel, journalLabel] = await Promise.all([
                this.prefs.defaultFolderUuid ? notesFolderLabel(this.prefs.defaultFolderUuid) : null,
                this.prefs.journalFolderUuid ? notesFolderLabel(this.prefs.journalFolderUuid) : null,
            ]);
            this.defaultFolderName = defaultLabel || gettext('Not set');
            this.journalFolderName = journalLabel || gettext('Not set');
        },

        _saveRemote() {
            clearTimeout(_saveTimer);
            _saveTimer = setTimeout(function() {
                saveNotesPrefs().catch(function() {});
            }, 500);
        },
    };
};

// ── Notes App ────────────────────────────────────────────
// Rows per request. The list is not virtualized, so this also caps how
// much DOM one scroll step adds.
const NOTES_PAGE_SIZE = 100;

window.notesApp = function notesApp(config) {
    config = config || {};
    const prefs = window._notesPrefsCache;
    const initialView = config.view || prefs.defaultView || 'all';
    const titleMap = {
        all: gettext('My Notes'),
        favorites: gettext('Favorites'),
        recent: pgettext('recent notes', 'Recent'),
        journal: gettext('Journal'),
        graph: gettext('Graph'),
    };

    return {
        // Sidebar
        ...window.sidebarPreference.drawerMixin('notes'),
        activeView: initialView,
        activeId: config.id || null,
        viewTitle: titleMap[initialView] || titleMap.all,
        graphScope: 'mine',
        graphKind: 'all',
        graphSearch: '',
        graphTags: [],
        showGraphTagDropdown: false,
        graphTagSearch: '',
        graphLoading: false,
        graphError: '',

        // Folder arrays (flat lists, lazy-loaded children)
        sidebarFolders: [],
        sidebarGroupFolders: [],
        _loadedChildren: {},    // uuid -> true if children have been fetched
        loadingChildren: [],   // uuids currently loading (reactive array)

        // Preferences (reactive copy)
        notePrefs: { ...window._notesPrefsCache },

        // Context menu
        ctxMenu: { open: false, x: 0, y: 0, type: null, data: null, actions: null, canMove: false },

        // Note list
        notes: [],
        loadingNotes: false,
        loadingMoreNotes: false,
        hasMoreNotes: false,
        // Why the last page asked for did not load, '' when it did.
        notesError: '',
        // Bumped by every fresh load; an in-flight page whose generation no
        // longer matches belongs to a view the user has already left.
        _notesGeneration: 0,
        _journalRun: 0,
        togglingFavorite: false,

        // Month calendar of the journal view
        ...window.notesJournalCalendarMixin({ weekStart: config.weekStart }),

        // Filters
        filters: {
            search: '',
            favorites: false,
            tags: [],
        },
        _searchTimer: null,
        showTagDropdown: false,

        // Tags (from shared mixin)
        ...window.tagsMixin(),

        // Editor (viewerLoading / viewerError / loadViewerPanel come from
        // the shared panel mixin; the viewer HTML merges into #viewer-panel)
        ...window.viewerPanelMixin(),
        selectedNote: null,

        // Available actions on the currently selected note - driven by
        // POST /api/v1/files/available-actions. Empty list = fail-safe (buttons disabled).
        selectedNoteActionIds: [],
        _actionsFetchGen: 0,
        // Bumped by each back or forward; a restore still loading once a
        // later one started must not apply what it fetched.
        _restoreGen: 0,

        async init() {
            // Load folder data from embedded JSON
            this._loadFolderData();

            window.addEventListener('tags-changed', this._onTagsChanged.bind(this));

            // Catch up on notes changed elsewhere while the stream was down
            // (resumed tab, or a bfcache restore after a mobile back).
            window.addEventListener('sse:reconnect', () => {
                this.resync();
                this._reloadLockedNote();
            });
            window.addEventListener('sse:files.lock.released', (e) => {
                if (this.selectedNote && e.detail && e.detail.file === this.selectedNote.uuid) {
                    this._reloadLockedNote();
                }
            });

            // Listen for file action dialog events (use named functions to prevent duplicates)
            const self = this;
            if (!window._notesFileActionsRegistered) {
                window._notesFileActionsRegistered = true;
                window.addEventListener('create-folder', function(e) {
                    window.fileActions.createFolder(e.detail.name, null)
                        .then(function() { self.refreshSidebar(); })
                        .catch(function(err) { window.AppAlert.error(err.message); });
                });
                window.addEventListener('rename-item', function(e) {
                    window.fileActions.renameItem(e.detail.uuid, e.detail.name)
                        .then(function() {
                            self.refreshSidebar();
                            // Also update the note in the list if it was renamed
                            const note = self.notes.find(function(n) { return n.uuid === e.detail.uuid; });
                            if (note) note.name = e.detail.name;
                            if (self.selectedNote && self.selectedNote.uuid === e.detail.uuid) {
                                self.selectedNote.name = e.detail.name;
                            }
                            if (self._showsFolder(e.detail.uuid)) self.viewTitle = e.detail.name;
                            if (self.activeView === 'journal') self.calLoadMonth();
                        })
                        .catch(function(err) { window.AppAlert.error(err.message); });
                });
                window.addEventListener('create-group-folder', function(e) {
                    window.fileActions.createGroupFolder(e.detail.groupId, e.detail.groupName)
                        .then(function() {
                            window.dispatchEvent(new CustomEvent('group-folders-changed'));
                            self.refreshSidebar();
                        })
                        .catch(function(err) { window.AppAlert.error(err.message); });
                });
            }

            window.addEventListener('notes:preferences-changed', (e) => this._onPreferencesChanged(e.detail));

            // The calendar is on screen, and its buttons with it, well before
            // the journal opens below.
            if (initialView === 'journal') this.calReset();

            // Load tags for the editor dropdown
            await this.loadTags();

            // Restore expanded folders from URL
            await this._restoreExpandedFolders();

            // Load initial notes based on SSR state
            if (initialView === 'journal') {
                await this.openJournal({ keepMonth: true });
            } else {
                await this.setView(initialView, config.id, null, true);
            }

            this.$nextTick(function() { this._setupNotesObserver(); }.bind(this));

            // A deep link is the entry the page landed on, not one to stack.
            if (config.file && !(this.selectedNote && this.selectedNote.uuid === config.file)) {
                const note = this.notes.find(function(n) { return n.uuid === config.file; });
                if (note) {
                    await this.selectNote(note, { history: 'replace' });
                } else {
                    await this.selectNoteById(config.file, { history: 'replace' });
                }
            }
            // Canonical address, so closing a note matches the entry it was opened from.
            this.updateUrl();

            window.addEventListener('nav:restore', this.onRestore.bind(this));

            // Keyboard shortcuts
            window.addEventListener('keydown', this._handleShortcut.bind(this));
        },

        // Reloads what a preference decides, and only that: most of them
        // change nothing in the list on screen.
        _onPreferencesChanged(prefs) {
            const old = this.notePrefs;
            this.notePrefs = { ...prefs };
            const changed = (key) => old[key] !== this.notePrefs[key];
            const journalMoved = changed('journalFolderUuid');

            if (journalMoved) {
                this.calForgetAll();
                // The sidebar leaves the journal folder out of its tree.
                this.refreshSidebar();
            }
            if (this.activeView === 'journal') {
                if (journalMoved) this.openJournal();
                return;
            }
            const readsFolders = this.activeView === 'all' || this.activeView === 'graph';
            const foldersMoved = journalMoved || changed('defaultFolderUuid');
            if (this.activeView && (changed('sortBy') || (readsFolders && foldersMoved))) {
                if (this.activeView === 'graph') this._disposeGraph();
                this.setView(this.activeView, this.activeId, this.viewTitle, true);
            }
        },

        _handleShortcut(e) {
            if (e.ctrlKey || e.metaKey || e.altKey) return;
            // Ignore when typing in inputs, textareas, contenteditables
            const ae = document.activeElement;
            const tag = ae ? ae.tagName : '';
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' ||
                (ae && ae.isContentEditable)) {
                // Allow Escape to blur the active editable element
                if (e.key === 'Escape' && ae && typeof ae.blur === 'function') {
                    ae.blur();
                }
                return;
            }
            // Skip if any modal dialog is open (other than letting Esc close it natively)
            const openDialog = document.querySelector('dialog[open]');
            if (openDialog && e.key !== '?') return;

            // Handle "go to" two-key combos first (g then x)
            if (this._gPending) {
                const key = e.key.toLowerCase();
                this._gPending = false;
                if (key === 'a') { e.preventDefault(); this.setView('all'); return; }
                if (key === 'f') { e.preventDefault(); this.setView('favorites'); return; }
                if (key === 'r') { e.preventDefault(); this.setView('recent'); return; }
                if (key === 'j') { e.preventDefault(); this.openJournal(); return; }
                // unknown follow-up key falls through to single-key handling
            }

            switch (e.key) {
                case '?':
                    e.preventDefault();
                    const dlg = document.getElementById('notes-help-dialog');
                    if (dlg) dlg.showModal();
                    break;
                case 'n':
                case 'N':
                    e.preventDefault();
                    this.createNote();
                    break;
                case 'j':
                case 'J':
                    e.preventDefault();
                    this._selectAdjacentNote(1);
                    break;
                case 'k':
                case 'K':
                    e.preventDefault();
                    this._selectAdjacentNote(-1);
                    break;
                case 's':
                case 'S':
                    if (this.selectedNote) {
                        e.preventDefault();
                        this.toggleFavorite(this.selectedNote);
                    }
                    break;
                case '#':
                    if (this.selectedNote) {
                        e.preventDefault();
                        this.deleteNote();
                    }
                    break;
                case 'r':
                case 'R':
                    if (this.selectedNote) {
                        e.preventDefault();
                        const input = this.$refs.noteTitle;
                        if (input) { input.focus(); input.select(); }
                    }
                    break;
                case 'Escape':
                    if (this.selectedNote) {
                        e.preventDefault();
                        this.closeNote();
                    }
                    break;
                case 'g':
                case 'G':
                    e.preventDefault();
                    this._gPending = true;
                    setTimeout(function() { this._gPending = false; }.bind(this), 1000);
                    break;
            }
        },

        _selectAdjacentNote(delta) {
            // The list is not on screen there, nor would the note be.
            if (this.activeView === 'graph') return;
            if (!this.notes || this.notes.length === 0) return;
            let idx = -1;
            if (this.selectedNote) {
                for (let i = 0; i < this.notes.length; i++) {
                    if (this.notes[i].uuid === this.selectedNote.uuid) { idx = i; break; }
                }
            }
            let next = idx + delta;
            if (idx === -1) next = delta > 0 ? 0 : this.notes.length - 1;
            if (next < 0 || next >= this.notes.length) return;
            this.selectNote(this.notes[next]);
        },

        // ── Folder data management (nested tree) ─────────────

        _loadFolderData() {
            const el = document.getElementById('notes-folders-data');
            if (el) {
                try { this.sidebarFolders = JSON.parse(el.textContent); }
                catch (e) { this.sidebarFolders = []; }
            }
            const gel = document.getElementById('notes-group-folders-data');
            if (gel) {
                try { this.sidebarGroupFolders = JSON.parse(gel.textContent); }
                catch (e) { this.sidebarGroupFolders = []; }
            }
            // Root folders are at depth 0
            this.sidebarFolders.forEach(function(f) { f.depth = 0; });
            // Filter out the journal folder from sidebar (it has its own Quick Access entry)
            const journalUuid = this.notePrefs.journalFolderUuid;
            if (journalUuid) {
                this.sidebarFolders = this.sidebarFolders.filter(function(f) { return f.uuid !== journalUuid; });
            }
            this.sidebarGroupFolders.forEach(function(f) { f.depth = 0; });
        },

        _findFolder(uuid, list) {
            if (!list) return null;
            for (let i = 0; i < list.length; i++) {
                if (list[i].uuid === uuid) return list[i];
                const found = this._findFolder(uuid, list[i].children);
                if (found) return found;
            }
            return null;
        },

        // Preorder walk of the loaded tree, pruned at collapsed folders and
        // (unless showHidden) at hidden subtrees. The sidebar renders these
        // rows as one flat list indented by `depth`, so nesting is unbounded.
        visibleFolderRows(list) {
            const rows = [];
            const showHidden = this.notePrefs.showHidden;
            const walk = (nodes) => {
                for (const node of nodes || []) {
                    if (!showHidden && this.isHidden(node.uuid)) continue;
                    rows.push(node);
                    if (this.expandedFolders.indexOf(node.uuid) !== -1 && node.children) {
                        walk(node.children);
                    }
                }
            };
            walk(list);
            return rows;
        },

        // Whether the subfolders are there. After a failure `children` stays
        // unset, so that opening the folder again asks for them again.
        async _loadChildren(folder) {
            if (folder.children) return true;
            this.loadingChildren = this.loadingChildren.concat([folder.uuid]);

            const children = await window.fileActions
                .listAll({ parent: folder.uuid, node_type: 'folder', ordering: 'name' })
                .catch(function() { return null; });
            this.loadingChildren = this.loadingChildren.filter(function(id) { return id !== folder.uuid; });
            if (!children) return false;

            const childDepth = (folder.depth || 0) + 1;
            children.forEach(function(c) { c.depth = childDepth; });
            folder.children = children;
            return true;
        },

        _reportMissingChildren() {
            window.AppAlert.error(gettext('The subfolders could not be loaded.'));
        },

        _inFolderView() {
            return this.activeView === 'folder' || this.activeView === 'group_folder';
        },

        _showsFolder(uuid) {
            return this._inFolderView() && this.activeId === uuid;
        },

        // A folder the sidebar has not loaded: only the server knows its name.
        async _fetchFolderTitle(uuid) {
            if (!isValidUuid(uuid)) return;
            const resp = await fetch('/api/v1/files/' + uuid).catch(() => null);
            const folder = resp && resp.ok ? await resp.json().catch(() => null) : null;
            if (folder && this._showsFolder(uuid)) this.viewTitle = folder.name;
        },

        // ── Sidebar navigation ──────────────────────────────

        _sortParam() {
            const sortMap = { name: 'name', modified: '-updated_at', created: '-created_at' };
            return sortMap[window._notesPrefsCache.sortBy] || '-updated_at';
        },

        async setView(view, id, name, skipUrl, descendants) {
            if (!skipUrl && this.selectedNote && !await this._leaveNote()) return;
            id = id || null;
            const viewChanged = (view !== this.activeView || id !== this.activeId);
            this.activeView = view;
            this.activeId = id;
            this._descendants = !!descendants;
            this._closeDrawerOnMobile();

            if (view === 'graph') {
                this.viewTitle = gettext('Graph');
            } else if (view === 'all') {
                this.viewTitle = gettext('My Notes');
            } else if (view === 'favorites') {
                this.viewTitle = gettext('Favorites');
            } else if (view === 'recent') {
                this.viewTitle = pgettext('recent notes', 'Recent');
            } else if (view === 'tag') {
                if (!name && id) {
                    const tag = this.allTags.find((t) => t.uuid === id);
                    if (tag) name = tag.name;
                }
                this.viewTitle = name || gettext('Tag');
            } else if (view === 'folder' || view === 'group_folder') {
                if (!name && id) {
                    const folder = this._findFolder(id, this.sidebarFolders)
                        || this._findFolder(id, this.sidebarGroupFolders);
                    if (folder) name = folder.name;
                    else this._fetchFolderTitle(id);
                }
                this.viewTitle = name || gettext('Folder');
            } else {
                this.viewTitle = gettext('My Notes');
                this.activeView = 'all';
            }

            if (viewChanged) {
                this._resetFilters();
            }

            if (view === 'graph') {
                this.$nextTick(() => this._openGraph());
            } else {
                this._disposeGraph();
                await this.loadNotes(this._buildNotesUrl());
            }

            if (!skipUrl) this.updateUrl();
        },

        async loadNotes(url, options) {
            const append = !!(options && options.append);
            const generation = append ? this._notesGeneration : ++this._notesGeneration;
            this.notesError = '';
            if (append) {
                this.loadingMoreNotes = true;
            } else {
                this.notes = [];
                this.hasMoreNotes = false;
                this.loadingNotes = true;
            }
            try {
                const page = await this._fetchNotesPage(url);
                if (generation !== this._notesGeneration) return;
                this.hasMoreNotes = page.hasMore;
                this.notes = append ? this._mergeNotes(this.notes, page.notes) : page.notes;
            } catch (error) {
                if (generation === this._notesGeneration) this.notesError = error.message;
            } finally {
                if (generation === this._notesGeneration) {
                    this.loadingNotes = false;
                    this.loadingMoreNotes = false;
                }
            }
        },

        // The list itself is missing, not only its next page: whatever rows
        // it holds were added since, and say nothing of the others.
        notesListFailed() {
            return !!this.notesError && !this.hasMoreNotes;
        },

        // { notes, hasMore }. Rejects with the sentence to show when the page
        // did not load.
        async _fetchNotesPage(url) {
            const resp = await fetch(url).catch(() => null);
            const notes = resp && resp.ok ? await resp.json().catch(() => null) : null;
            if (!notes) {
                throw new Error(await window.apiErrorFrom(resp, gettext('The notes could not be loaded.')));
            }
            // The endpoint answers a bare array, so the header is the only
            // thing that knows whether a further page exists.
            return { notes, hasMore: resp.headers.get('X-Has-More') === 'true' };
        },

        // A note created between two pages shifts the window, so the next
        // page can legitimately repeat a row the list already holds.
        _mergeNotes(current, page) {
            const seen = new Set(current.map(function(n) { return n.uuid; }));
            return current.concat(page.filter(function(n) { return !seen.has(n.uuid); }));
        },

        async loadMoreNotes() {
            if (!this.hasMoreNotes || this.loadingNotes || this.loadingMoreNotes) return;
            // Derived rather than tracked: deleting or inserting a note locally
            // shortens the server's list by the same row, and a stale counter
            // would step over the note that moved into the gap. Erring small
            // only costs an overlap, which _mergeNotes drops.
            await this.loadNotes(this._buildNotesUrl(this.notes.length), { append: true });
        },

        _setupNotesObserver() {
            if (this._notesObserver) return;
            // No IntersectionObserver: the fallback button in the template is
            // the only way to page, and it stays visible for that reason.
            if (typeof IntersectionObserver === 'undefined') return;
            const sentinel = this.$refs.notesSentinel;
            if (!sentinel) return;

            this._notesObserver = new IntersectionObserver(function(entries) {
                for (const entry of entries) {
                    // loadMoreNotes() guards on its own state, so the observer
                    // is free to fire on every scroll tick.
                    if (entry.isIntersecting) this.loadMoreNotes();
                }
            }.bind(this), { root: sentinel.parentElement, rootMargin: '300px 0px', threshold: 0 });

            this._notesObserver.observe(sentinel);
        },

        _openGraph() {
            if (!window.notesGraph || !this.$refs.graphCanvas) return;
            window.notesGraph.open(this.$refs.graphCanvas, {
                journalUuid: this.notePrefs.journalFolderUuid || null,
                notesRoot: this.notePrefs.defaultFolderUuid || null,
                scope: this.graphScope,
                kind: this.graphKind,
                search: this.graphSearch,
                tags: this.graphTags,
                onNodeClick: (uuid) => this.openNoteFromGraph(uuid),
                onLoading: (loading) => {
                    this.graphLoading = loading;
                    if (loading) this.graphError = '';
                },
                onError: (message) => { this.graphError = message; },
            });
        },

        _disposeGraph() {
            if (window.notesGraph && window.notesGraph.destroy) window.notesGraph.destroy();
            this.graphKind = 'all';
            this.graphSearch = '';
            this.graphTags = [];
            this.showGraphTagDropdown = false;
            this.graphTagSearch = '';
            this.graphLoading = false;
            this.graphError = '';
        },

        retryGraph() {
            if (window.notesGraph) window.notesGraph.reload();
        },

        setGraphScope(scope) {
            this.graphScope = scope;
            if (window.notesGraph) window.notesGraph.setScope(scope);
        },

        setGraphKind(kind) {
            this.graphKind = kind;
            if (window.notesGraph) window.notesGraph.setKind(kind);
        },

        resetGraphView() {
            if (window.notesGraph) window.notesGraph.fitView();
        },

        onGraphSearch() {
            if (window.notesGraph) window.notesGraph.setSearch(this.graphSearch);
        },

        toggleGraphTag(tagUuid) {
            const idx = this.graphTags.indexOf(tagUuid);
            if (idx === -1) {
                this.graphTags.push(tagUuid);
            } else {
                this.graphTags.splice(idx, 1);
            }
            if (window.notesGraph) window.notesGraph.setTags(this.graphTags);
        },

        clearGraphTags() {
            this.graphTags = [];
            if (window.notesGraph) window.notesGraph.setTags(this.graphTags);
        },

        // Tags matching the in-dropdown search box (case-insensitive substring).
        // An empty query returns the full list, so the box only narrows.
        filteredGraphTags() {
            const q = this.graphTagSearch.trim().toLowerCase();
            if (!q) return this.allTags;
            return this.allTags.filter(function(t) {
                return t.name.toLowerCase().indexOf(q) !== -1;
            });
        },

        // Comma-joined names of the tags currently filtering the graph, for the
        // dropdown button label (mirrors selectedTagNames() in the note list).
        selectedGraphTagNames() {
            const selected = this.graphTags;
            return this.allTags
                .filter(function(t) { return selected.indexOf(t.uuid) !== -1; })
                .map(function(t) { return t.name; })
                .join(', ');
        },

        openNoteFromGraph(uuid) {
            // The graph is left as it is: a browser that keeps this page for
            // the Back button brings it back from memory, not from a load.
            if (window._noteCardScheduleHide) window._noteCardScheduleHide();
            window.location.href = '/notes?file=' + encodeURIComponent(uuid);
        },

        // ── Journal ─────────────────────────────────────────

        // A restore only reloads the list: the entry names its own note, and
        // creating today's would write the history it is replaying. `keepMonth`
        // is for a calendar already showing one, which the user may have left.
        async openJournal(options) {
            const restoring = !!(options && options.restoring);
            if (!restoring && !await this._leaveNote()) return;
            if (this.activeView !== 'journal') this._resetFilters();
            this._disposeGraph();
            this.activeView = 'journal';
            this.activeId = null;
            this.viewTitle = gettext('Journal');
            this._closeDrawerOnMobile();

            const journalUuid = this.notePrefs.journalFolderUuid;
            if (!journalUuid) return;

            const run = ++this._journalRun;
            // Another view, or a later journal open, took the screen meanwhile.
            const left = () => run !== this._journalRun
                || this.activeView !== 'journal' || this.activeId !== journalUuid;

            this.activeId = journalUuid;
            // Alongside the list, not after it: both are one request.
            if (restoring && this.calMonth) {
                this.calLoadMonth();
            } else if (!(options && options.keepMonth)) {
                this.calReset();
            }
            await this.loadNotes(this._buildNotesUrl(0));
            if (restoring || left()) return;

            // Create today's note if needed ("today" in the user's timezone)
            const today = window.userTzDayKey
                ? window.userTzDayKey(new Date())
                : new Date().toISOString().split('T')[0];
            const todayName = today + '.md';
            let todayNote = this.notes.find(function(n) { return n.name === todayName; });

            if (!todayNote) {
                // Not on the page shown, which filters and stops after one
                // page: only the folder itself can tell that the note is missing.
                let lookup;
                try {
                    lookup = await this._fetchNotesPage('/api/v1/files?type=markdown&parent='
                        + journalUuid + '&name=' + encodeURIComponent(todayName));
                } catch (error) {
                    // The list already says so when it failed too.
                    if (!left() && !this.notesError) window.AppAlert.error(error.message);
                    return;
                }
                if (left()) return;
                todayNote = lookup.notes[0];
            }

            if (!todayNote) {
                todayNote = await this._createMdFile(todayName, journalUuid);
                if (left()) return;
                if (todayNote) {
                    this.notes.unshift(todayNote);
                    // The month asked for before the note existed would leave today unmarked.
                    this.calLoadMonth();
                }
            }

            if (todayNote) {
                await this.selectNote(todayNote, { history: 'replace' });
                if (left()) return;
            }

            this.updateUrl();
        },

        // ── Note selection ──────────────────────────────────

        canDoOnSelected(actionId) {
            return this.selectedNoteActionIds.indexOf(actionId) !== -1;
        },

        // A note dragged from the list onto the open note is embedded there
        // (file_embed.js), which asks for this 'copy'.
        onNoteDragStart(event, note) {
            if (!window.fileRefsDrag) return;
            event.dataTransfer.effectAllowed = 'copy';
            window.fileRefsDrag.write(event.dataTransfer, [{ uuid: note.uuid, name: note.name }]);
        },

        // Build the "Open in Files" URL: land in the note's parent folder
        // (path segment) with the file viewer opened (?open=). Falls back to
        // the files root when the note lives at the top level.
        openInFilesHref(note) {
            if (!note || !note.uuid) return '/files';
            const folder = note.parent ? '/' + note.parent.uuid : '';
            return '/files' + folder + '?open=' + note.uuid;
        },

        async _fetchActionsForSelected(uuid) {
            const gen = ++this._actionsFetchGen;
            try {
                const data = await window.fileActions.fetchActions([uuid]);
                if (gen !== this._actionsFetchGen) return;
                if (!data) return;
                const list = data[uuid] || [];
                this.selectedNoteActionIds = list.map(function(a) { return a.id; });
            } catch (e) {
                if (gen === this._actionsFetchGen) {
                    this.selectedNoteActionIds = [];
                }
            }
        },

        // Opening a note from the list adds an entry, so back closes it;
        // switching notes while one is open only rewrites it. The same on
        // every screen size: on desktop back closes the note too.
        // options.history: 'push' | 'replace' | 'none' (a restore replaying an entry).
        async selectNote(note, options) {
            if (!await this._mayLeaveNote()) return;
            const mode = (options && options.history) || (this.selectedNote ? 'replace' : 'push');
            this.selectedNote = note;
            this.selectedNoteActionIds = [];
            if (mode !== 'none') this.updateUrl({ push: mode === 'push' });
            await this.$nextTick();
            // Fetch available actions in parallel with the viewer - both are
            // independent HTTP calls, no sequential dependency.
            this._fetchActionsForSelected(note.uuid);
            await this.loadViewerPanel('/files/view/' + note.uuid);
        },

        async selectNoteById(uuid, options) {
            if (!isValidUuid(uuid)) return;
            const resp = await fetch('/api/v1/files/' + uuid);
            if (resp.ok) {
                const note = await resp.json();
                await this.selectNote(note, options);
            }
        },

        // Whether the open note may go: its editor saves what it holds, and
        // asks only when that cannot land. Staying puts the note's address
        // back where a back or forward had left it.
        async _mayLeaveNote() {
            if (!this.selectedNote) return true;
            if (this._viewerLeaveAsked) return false;
            if (await this.viewerPanelMayLeave()) return true;
            const shown = new URLSearchParams(window.location.search).get('file');
            if (this.selectedNote && this.selectedNote.uuid !== shown) this.updateUrl({ push: true });
            return false;
        },

        // Lets the open note go, or answers false when the user stays on it.
        async _leaveNote() {
            if (!await this._mayLeaveNote()) return false;
            if (this.selectedNote) this._deselectNote();
            return true;
        },

        // The editor goes with its note: left mounted behind the list, it
        // would keep renewing the note's lock.
        _deselectNote() {
            this.teardownViewerPanel();
            this.selectedNote = null;
        },

        // A note opened under someone's lock only becomes editable by loading
        // again. An editor holding the lock itself is left alone: loading it
        // again releases its lock, which announces a release, and so on.
        _reloadLockedNote() {
            // While the panel loads, its answer may predate the release.
            if (!this.selectedNote || !(this.viewerLoading || this.viewerPanelLocked())) return;
            if (this.viewerPanelHolds().length) return;
            // Before the release reaches the old viewer, which would take the
            // lock for an editor about to go.
            this.teardownViewerPanel();
            this.selectNote(this.selectedNote, { history: 'none' });
        },

        // Back on the list: undoes the opening when the list is the entry it
        // was opened from, rewrites this one otherwise.
        async closeNote() {
            if (await this._leaveNote()) this._backToList();
        },

        // A note moved to the trash: nothing of it is left to save.
        _closeTrashedNote() {
            this._deselectNote();
            this._backToList();
        },

        _backToList() {
            window.navHistory.returnTo(this._urlForState());
        },

        // Back or forward: the view, the expanded folders and the open note
        // follow the URL. Everything on screen is rebuilt from it, so an
        // entry from an earlier page load needs no reload. Writes no history.
        async onRestore(event) {
            if (event.detail.stale) event.preventDefault();
            // The editor is already being asked: whoever waits for its answer
            // goes by the address it then finds.
            if (this._viewerLeaveAsked) return;
            const gen = ++this._restoreGen;
            // A journal open still on its way would select a note and write
            // an address over the entry being restored, the same journal included.
            this._journalRun++;
            const target = new URLSearchParams(window.location.search).get('file');
            if (this.selectedNote && this.selectedNote.uuid !== target && !await this._leaveNote()) return;

            const p = new URLSearchParams(window.location.search);
            // An address without a view shows the default one, as on a reload.
            const view = p.get('view') || window._notesPrefsCache.defaultView || 'all';
            const id = p.get('folder') || p.get('tag') || null;
            const fileId = p.get('file');

            const expanded = this._readExpandedFromUrl();
            if (expanded.join(',') !== this.expandedFolders.join(',')) {
                this.expandedFolders = [];
                await this._restoreExpandedFolders();
                if (gen !== this._restoreGen) return;
            }

            if (view === 'journal') {
                if (this.activeView !== 'journal') await this.openJournal({ restoring: true });
            } else if (view !== this.activeView || (id && id !== this.activeId)) {
                await this.setView(view, id, null, true);
            }
            if (gen !== this._restoreGen) return;

            if (fileId && !(this.selectedNote && this.selectedNote.uuid === fileId)) {
                let note = this.notes.find(function(n) { return n.uuid === fileId; });
                if (!note && isValidUuid(fileId)) {
                    const resp = await fetch('/api/v1/files/' + fileId);
                    note = resp.ok ? await resp.json() : null;
                    if (gen !== this._restoreGen) return;
                }
                if (note) await this.selectNote(note, { history: 'none' });
            }
        },

        // ── Note CRUD ───────────────────────────────────────

        async createNote() {
            let name = await AppDialog.prompt({
                title: gettext('New note'),
                message: gettext('Enter a name for the note'),
                placeholder: gettext('My note'),
                okLabel: gettext('Create'),
                okClass: 'btn-module',
                icon: 'file-plus',
                iconClass: 'bg-module/15 text-module',
            });
            if (!name) return;
            if (!name.endsWith('.md')) name += '.md';

            let parentUuid;
            if (this.activeView === 'folder' || this.activeView === 'group_folder') {
                parentUuid = this.activeId;
            } else if (this.activeView === 'journal') {
                parentUuid = this.notePrefs.journalFolderUuid || this.activeId;
            } else {
                parentUuid = this.notePrefs.defaultFolderUuid || null;
            }
            const note = await this._createMdFile(name, parentUuid);
            if (!note) return;
            // A new note is neither a favorite nor tagged, and the graph has no list.
            if (['favorites', 'tag', 'graph'].includes(this.activeView)) {
                await this.setView('all');
                if (this.activeView !== 'all') return;
            }
            const listed = this.notes.find((n) => n.uuid === note.uuid);
            if (!listed) this.notes.unshift(note);
            // A note named after a day is a mark the month on screen does not have yet.
            if (this.activeView === 'journal') this.calLoadMonth();
            await this.selectNote(listed || note);
        },

        async renameNote(title) {
            const note = this.selectedNote;
            if (!note || !title) return;
            if (!this.canDoOnSelected('rename')) return;
            const newName = title.endsWith('.md') ? title : title + '.md';
            if (newName === note.name) return;

            try {
                await window.fileActions.renameItem(note.uuid, newName, { closeDialog: false });
            } catch (error) {
                window.AppAlert.error(error.message);
                // The field is only rewritten when the note's name changes, and
                // it did not. Another note's title, or one typed since, stays.
                const input = this.$refs.noteTitle;
                const sameNote = this.selectedNote && this.selectedNote.uuid === note.uuid;
                if (sameNote && input && input.value === title) input.value = this.noteName(note);
                return;
            }
            note.name = newName;
            if (this.activeView === 'journal') this.calLoadMonth();
        },

        async deleteNote() {
            if (!this.selectedNote) return;
            if (!this.canDoOnSelected('delete')) return;
            if (window._notesPrefsCache.confirmBeforeDelete) {
                const ok = await AppDialog.confirm({
                    title: gettext('Delete note'),
                    message: interpolate(
                        gettext('Are you sure you want to delete "%(name)s"?'),
                        { name: this.noteName(this.selectedNote) },
                        true,
                    ),
                    okLabel: gettext('Delete'),
                    okClass: 'btn-error',
                    icon: 'trash-2',
                    iconClass: 'bg-error/10 text-error',
                });
                if (!ok) return;
            }

            // Dispose the mounted editor (and release its file lock) before
            // the note it edits goes away; a still-loading viewer must not
            // mount once the note is deleted.
            this.teardownViewerPanel();

            if (await this._fileOperation('trash', this.selectedNote.uuid)) {
                const uuid = this.selectedNote.uuid;
                this.notes = this.notes.filter(function(n) { return n.uuid !== uuid; });
                this.calForget(uuid);
                this._closeTrashedNote();
            }
        },

        async toggleFavorite(note) {
            if (!note || this.togglingFavorite) return;
            // Gate only when toggling from the editor toolbar (selected note).
            // List/context-menu calls already filter on their own fetched action list.
            if (
                this.selectedNote
                && note.uuid === this.selectedNote.uuid
                && !this.canDoOnSelected('toggle_favorite')
            ) {
                return;
            }
            this.togglingFavorite = true;
            const isFav = note.is_favorite;
            const done = await window.fileActions.setFavorite([note.uuid], !isFav).catch(function(error) {
                window.AppAlert.error(error.message || gettext('Failed to update favorites'));
                return [];
            });
            if (done.length) {
                note.is_favorite = !isFav;
                if (this.activeView === 'favorites' && isFav) {
                    const idx = this.notes.findIndex(function(n) { return n.uuid === note.uuid; });
                    this.notes = this.notes.filter(function(n) { return n.uuid !== note.uuid; });
                    if (this.selectedNote && this.selectedNote.uuid === note.uuid) {
                        const next = this.notes[idx] || this.notes[idx - 1] || null;
                        if (next) {
                            this.selectNote(next);
                        } else {
                            this.closeNote();
                        }
                    }
                }
            }
            this.togglingFavorite = false;
        },

        // ── File actions (delegate to shared helpers) ───────

        showCreateFolderDialog: function() {
            window.fileActions.showCreateFolderDialog();
        },

        showRenameDialog: function(uuid, name) {
            window.fileActions.showRenameDialog(uuid, name);
        },


        // ── Context menu ─────────────────────────────────────

        openCtxMenu(e, type, data) {
            e.preventDefault();
            this.ctxMenu = { open: true, x: e.clientX, y: e.clientY, type: type, data: data, actions: null, canMove: false };

            // Fetch dynamic actions for folder and note types
            if (type === 'folder' || type === 'group_folder') {
                this._fetchFolderActions(data.uuid);
            } else if (type === 'note') {
                this._fetchNoteActions(data.uuid);
            }
        },

        async _fetchFolderActions(uuid) {
            // Opening another menu replaces the object: a late answer then
            // lands on the one it was asked for, off screen.
            const menu = this.ctxMenu;
            try {
                const data = await window.fileActions.fetchActions([uuid]);
                const allActions = data ? data[uuid] || [] : [];
                // Filter to relevant folder actions for the notes sidebar
                const relevant = ['rename', 'delete'];
                menu.actions = allActions.filter(function(a) {
                    return relevant.indexOf(a.id) !== -1;
                });
            } catch (e) {
                menu.actions = [];
            }
        },

        async _fetchNoteActions(uuid) {
            // Opening another menu replaces the object: a late answer then
            // lands on the one it was asked for, off screen.
            const menu = this.ctxMenu;
            try {
                const data = await window.fileActions.fetchActions([uuid]);
                const allActions = data ? data[uuid] || [] : [];
                // Show relevant note actions (favorite, rename, delete)
                const relevant = ['toggle_favorite', 'rename', 'delete'];
                menu.actions = allActions.filter(function(a) {
                    return relevant.indexOf(a.id) !== -1;
                });
                // A row of its own in the menu: a note is moved through the
                // folder picker here, not cut and pasted.
                menu.canMove = allActions.some(function(a) { return a.id === 'cut'; });
            } catch (e) {
                menu.actions = [];
            }
        },

        ctxNoteAction(action) {
            const m = this.ctxMenu;
            this.closeCtxMenu();
            if (!m.data) return;

            const self = this;
            const uuid = m.data.uuid;
            const name = m.data.name;

            if (action.id === 'toggle_favorite') {
                const note = this.notes.find(function(n) { return n.uuid === uuid; });
                if (note) this.toggleFavorite(note);
            } else if (action.id === 'rename') {
                // Select the note first, then trigger rename via the editor header
                const note = this.notes.find(function(n) { return n.uuid === uuid; });
                if (note) {
                    this.selectNote(note).then(function() {
                        self.showRenameDialog(uuid, name);
                    });
                }
            } else if (action.id === 'delete') {
                const confirmed = !window._notesPrefsCache.confirmBeforeDelete
                    ? Promise.resolve(true)
                    : AppDialog.confirm({
                        title: gettext('Delete note'),
                        message: interpolate(
                            gettext('Are you sure you want to delete "%(name)s"?'),
                            { name: (name || '').replace(/\.md$/i, '') },
                            true,
                        ),
                        okLabel: gettext('Delete'),
                        okClass: 'btn-error',
                        icon: 'trash-2',
                        iconClass: 'bg-error/10 text-error',
                    });
                return confirmed.then(function(ok) {
                    if (!ok) return;
                    return self._fileOperation('trash', uuid).then(function(trashed) {
                        if (!trashed) return;
                        self.notes = self.notes.filter(function(n) { return n.uuid !== uuid; });
                        self.calForget(uuid);
                        if (self.selectedNote && self.selectedNote.uuid === uuid) {
                            self._closeTrashedNote();
                        }
                    });
                });
            } else if (action.id === 'move' && m.canMove) {
                return this.moveNote(uuid, name);
            }
        },

        async moveSelectedNote() {
            if (!this.selectedNote || !this.canDoOnSelected('cut')) return;
            await this.moveNote(this.selectedNote.uuid, this.selectedNote.name);
        },

        async moveNote(uuid, name) {
            const displayName = (name || '').replace(/\.md$/i, '');
            const folder = await AppDialog.folderPicker({
                title: gettext('Move note'),
                message: interpolate(gettext('Choose a destination for "%(name)s"'), { name: displayName }, true),
                okLabel: gettext('Move here'),
                okClass: 'btn-primary',
                icon: 'folder-input',
                iconClass: 'bg-primary/10 text-primary',
            });
            if (!folder) return;

            const target = folder.uuid || null;
            if (await this._fileOperation('move', uuid, { target: target })) {
                const isOpen = !!this.selectedNote && this.selectedNote.uuid === uuid;
                // The open note is not always the object of its row.
                const row = this.notes.find((n) => n.uuid === uuid);
                for (const note of [row, isOpen && this.selectedNote]) {
                    if (note) note.parent = target ? { uuid: target, name: folder.name } : null;
                }
                const listsOneFolder = this._inFolderView() || this.activeView === 'journal';
                if (listsOneFolder && target !== this.activeId) {
                    this.notes = this.notes.filter((n) => n.uuid !== uuid);
                    if (isOpen) this.closeNote();
                }
                if (target !== this.notePrefs.journalFolderUuid) this.calForget(uuid);
                this.refreshSidebar();
            }
        },

        // Run a batch operation on one note or folder; whether it went through.
        async _fileOperation(kind, uuid, options) {
            try {
                const report = await window.fileOperations.run(kind, [uuid], options);
                window.fileOperations.announce(report);
                return window.operationDoneUuids(report, [uuid]).length > 0;
            } catch (error) {
                window.AppAlert.error(error.message || gettext('Something went wrong'));
                return false;
            }
        },

        closeCtxMenu() {
            this.ctxMenu.open = false;
        },

        ctxFolderAction(action) {
            const m = this.ctxMenu;
            this.closeCtxMenu();
            if (!m.data) return;

            if (action.id === 'rename') {
                this.showRenameDialog(m.data.uuid, m.data.name);
            } else if (action.id === 'delete') {
                const self = this;
                const uuid = m.data.uuid;
                const name = m.data.name;
                return AppDialog.confirm({
                    title: gettext('Delete folder'),
                    message: interpolate(
                        gettext('Move "%(name)s" to trash? Notes inside will also be moved.'),
                        { name: name },
                        true,
                    ),
                    okLabel: gettext('Move to trash'),
                    okClass: 'btn-error',
                    icon: 'trash-2',
                    iconClass: 'bg-error/10 text-error',
                }).then(function(ok) {
                    if (!ok) return;
                    return self._fileOperation('trash', uuid).then(function(trashed) {
                        if (trashed) return self._onFolderTrashed();
                    });
                });
            } else if (action.id === 'create_subfolder') {
                return this._createSubfolder(m.data);
            }
        },

        // Whether the server no longer has it outside the trash. A request
        // that fails says nothing, and leaves it on screen.
        async _isGone(uuid) {
            const resp = await fetch('/api/v1/files/' + uuid).catch(() => null);
            return !!resp && resp.status === 404;
        },

        // What is on screen may sit at any depth of the trashed folder, where
        // the sidebar has not loaded the way down to it: the server is asked.
        async _onFolderTrashed() {
            const note = this.selectedNote;
            const folder = this._inFolderView() ? this.activeId : null;
            const [noteGone, folderGone] = await Promise.all([
                note ? this._isGone(note.uuid) : false,
                folder ? this._isGone(folder) : false,
            ]);
            const closesNote = noteGone && !!this.selectedNote && this.selectedNote.uuid === note.uuid;
            // Nothing of it is left to save, so its editor is not asked.
            if (closesNote) this._deselectNote();
            if (folderGone && this._showsFolder(folder)) {
                this.refreshSidebar();
                await this.setView('all');
                return;
            }
            if (closesNote) this._backToList();
            await this.resync();
        },

        async _createSubfolder(parentFolder) {
            const name = await AppDialog.prompt({
                title: gettext('New subfolder'),
                message: interpolate(gettext('Create a subfolder in "%(name)s"'), { name: parentFolder.name }, true),
                placeholder: gettext('Subfolder name'),
                okLabel: gettext('Create'),
                okClass: 'btn-module',
                icon: 'folder-plus',
                iconClass: 'bg-module/15 text-module',
            });
            if (!name) return;

            let created;
            try {
                created = await window.fileActions.createFolder(name, parentFolder.uuid, { closeDialog: false });
            } catch (error) {
                window.AppAlert.error(error.message);
                return;
            }
            created.depth = (parentFolder.depth || 0) + 1;
            created.has_children = false;

            parentFolder.has_children = true;
            if (parentFolder.children) {
                parentFolder.children.push(created);
            } else if (!await this._loadChildren(parentFolder)) {
                this._reportMissingChildren();
                return;
            }

            // Auto-expand parent if not already
            if (this.expandedFolders.indexOf(parentFolder.uuid) === -1) {
                this.expandedFolders = this.expandedFolders.concat([parentFolder.uuid]);
                this._writeExpandedToUrl();
            }
        },

        ctxAction(action) {
            const m = this.ctxMenu;
            this.closeCtxMenu();
            if (!m.data) return;

            if (action === 'hide') {
                this.toggleHidden(m.data.uuid);
            }
        },

        isHidden(uuid) {
            return (this.notePrefs.hiddenItems || []).indexOf(uuid) !== -1;
        },


        // ── Expanded folders (URL-based) ────────────────────

        expandedFolders: [],

        _readExpandedFromUrl() {
            const p = new URLSearchParams(window.location.search);
            const raw = p.get('expanded');
            return raw ? raw.split(',').filter(Boolean) : [];
        },

        _writeExpandedToUrl() {
            const url = new URL(window.location);
            if (this.expandedFolders.length > 0) {
                url.searchParams.set('expanded', this.expandedFolders.join(','));
            } else {
                url.searchParams.delete('expanded');
            }
            window.navHistory.replace(url.href);
        },

        async _restoreExpandedFolders() {
            const uuids = this._readExpandedFromUrl();
            if (uuids.length === 0) return;
            this.expandedFolders = uuids;
            // Lazy-load children for each expanded folder in order
            const closed = [];
            let failed = false;
            for (let i = 0; i < uuids.length; i++) {
                const folder = this._findFolder(uuids[i], this.sidebarFolders)
                          || this._findFolder(uuids[i], this.sidebarGroupFolders);
                if (folder && await this._loadChildren(folder)) continue;
                closed.push(uuids[i]);
                if (folder) failed = true;
            }
            // One left open without its subfolders would read as empty.
            if (closed.length) {
                this.expandedFolders = this.expandedFolders.filter((id) => !closed.includes(id));
            }
            if (failed) this._reportMissingChildren();
        },

        async toggleFolderExpand(uuid) {
            const idx = this.expandedFolders.indexOf(uuid);
            if (idx === -1) {
                const folder = this._findFolder(uuid, this.sidebarFolders)
                          || this._findFolder(uuid, this.sidebarGroupFolders);
                if (folder && !await this._loadChildren(folder)) {
                    this._reportMissingChildren();
                    return;
                }
                this.expandedFolders = this.expandedFolders.concat([uuid]);
            } else {
                // Collapsing: also remove expanded descendants
                const toRemove = this._getDescendantUuids(uuid);
                toRemove.push(uuid);
                this.expandedFolders = this.expandedFolders.filter(function(id) {
                    return toRemove.indexOf(id) === -1;
                });
            }
            this._writeExpandedToUrl();
        },

        _getDescendantUuids(uuid) {
            const folder = this._findFolder(uuid, this.sidebarFolders)
                      || this._findFolder(uuid, this.sidebarGroupFolders);
            if (!folder || !folder.children) return [];
            const result = [];
            function walk(children) {
                for (let i = 0; i < children.length; i++) {
                    result.push(children[i].uuid);
                    if (children[i].children) walk(children[i].children);
                }
            }
            walk(folder.children);
            return result;
        },

        toggleHidden(uuid) {
            const list = (this.notePrefs.hiddenItems || []).slice();
            const idx = list.indexOf(uuid);
            if (idx === -1) {
                list.push(uuid);
            } else {
                list.splice(idx, 1);
            }
            this._updatePref('hiddenItems', list);
        },

        _updatePref(key, value) {
            this.notePrefs[key] = value;
            publishNotesPrefs({ ...window._notesPrefsCache, [key]: value });
            saveNotesPrefs().catch(function() {});
        },

        // ── URL state ────────────────────────────────────────

        // Filters, views and folder switches rewrite the entry; only opening
        // a note from the list asks for a new one (see selectNote).
        updateUrl(options) {
            const url = this._urlForState();
            if (options && options.push) {
                window.navHistory.push(url);
            } else {
                window.navHistory.replace(url);
            }
        },

        _urlForState() {
            const url = new URL(window.location);
            url.search = '';

            // An address without a view shows the default one, so 'all' is
            // only implicit while it is the default.
            const defaultView = window._notesPrefsCache.defaultView || 'all';
            if (this.activeView !== 'all' || defaultView !== 'all') {
                url.searchParams.set('view', this.activeView);
            }
            if (this.activeView === 'tag' && this.activeId) {
                url.searchParams.set('tag', this.activeId);
            }
            if ((this.activeView === 'folder' || this.activeView === 'group_folder') && this.activeId) {
                url.searchParams.set('folder', this.activeId);
            }
            if (this.selectedNote) {
                url.searchParams.set('file', this.selectedNote.uuid);
            }
            if (this.expandedFolders.length > 0) {
                url.searchParams.set('expanded', this.expandedFolders.join(','));
            }
            return url.pathname + url.search + url.hash;
        },

        // ── Tag navigation (the contract the shared tag partials call) ──

        tagViewHref(tag) {
            return '/notes?view=tag&tag=' + tag.uuid;
        },

        openTagView(tag) {
            this.setView('tag', tag.uuid, tag.name);
        },

        isTagViewActive(tag) {
            return this.activeView === 'tag' && this.activeId === tag.uuid;
        },

        // The sidebar draws tags from `allTags`, which the mixin keeps
        // current; what a change can leave behind is the open view (a
        // deleted tag, a renamed title) and the chips on the listed notes.
        async _onTagsChanged() {
            if (this.activeView === 'tag') {
                const tag = this.allTags.find((t) => t.uuid === this.activeId);
                if (!tag) {
                    await this.setView('all');
                    return;
                }
                this.viewTitle = tag.name;
            }
            if (this.activeView !== 'graph' && this.activeView !== 'journal') {
                await this.loadNotes(this._buildNotesUrl());
            }
        },

        // ── Sidebar refresh ──────────────────────────────────

        async refreshSidebar() {
            // $ajax rejects when the swap can't happen (network error, or an
            // error response missing the target id); a failed refresh keeps
            // the current sidebar, matching the old silent-failure behavior.
            // Lucide icons in the merged subtree are re-rendered by the
            // global observeLucideIcons() observer from base.html.
            try {
                await this.$ajax('/notes', { targets: ['notes-sidebar', 'group-folder-choices'], focus: false });
            } catch (e) {
                return;
            }
            // The swap replaced the embedded folder JSON: re-read it and drop
            // lazily-fetched children so they reload against the new tree.
            this._loadedChildren = {};
            this._loadFolderData();
            // The fresh tree only carries root folders - re-fetch children of
            // the folders the user had expanded (tracked in the URL), or their
            // rows vanish until collapsed and expanded again.
            await this._restoreExpandedFolders();
        },

        // ── Helpers ─────────────────────────────────────────

        _buildNotesUrl(offset) {
            const sort = '&ordering=' + this._sortParam();
            let base = '/api/v1/files?type=markdown';
            // The user's personal notes, at any depth of their tree.
            const personal = '&scope=mine';
            const search = this.filters.search.trim();

            if (this.activeView === 'all') {
                const notesRoot = this.notePrefs.defaultFolderUuid;
                if (notesRoot) {
                    // "My Notes": everything under the Notes folder, recursively,
                    // minus the Journal subtree. Search (added later) stays scoped.
                    base += '&ancestor=' + notesRoot;
                    if (this.notePrefs.journalFolderUuid) {
                        base += '&exclude_ancestor=' + this.notePrefs.journalFolderUuid;
                    }
                } else {
                    // Prefs not ready: fall back to the legacy "all markdown" list.
                    base += personal;
                }
                base += sort;
            } else if (this.activeView === 'favorites') {
                base += '&favorite=true' + sort;
            } else if (this.activeView === 'folder' || this.activeView === 'group_folder') {
                base += (this._descendants ? '&ancestor=' : '&parent=') + this.activeId + sort;
            } else if (this.activeView === 'journal') {
                base += '&parent=' + this.activeId + '&ordering=-name';
            } else if (this.activeView === 'recent' && !search) {
                // The view is its order: the sort preference would list
                // every note from A to Z under "Recent".
                base += personal + '&ordering=-updated_at';
            } else {
                base += personal + sort;
            }

            base += '&limit=' + NOTES_PAGE_SIZE + '&offset=' + (offset || 0);

            // Append filter params
            if (search) {
                base += '&q=' + encodeURIComponent(search);
            }
            if (this.filters.favorites && this.activeView !== 'favorites') {
                base += '&favorite=true';
            }
            let tags = this.filters.tags;
            if (this.activeView === 'tag' && this.activeId) {
                const viewTag = this.activeId;
                tags = [viewTag].concat(tags.filter(function(t) { return t !== viewTag; }));
            }
            if (tags.length > 0) {
                base += '&tag=' + tags.join(',');
            }

            return base;
        },

        _hasActiveFilters() {
            return !!(this.filters.search || this.filters.favorites || this.filters.tags.length);
        },

        _resetFilters() {
            this.filters = { search: '', favorites: false, tags: [] };
            if (this._searchTimer) { clearTimeout(this._searchTimer); this._searchTimer = null; }
            this.showTagDropdown = false;
        },

        applyFilters() {
            this.loadNotes(this._buildNotesUrl());
        },

        // The refresh button: the list, and the marked days the journal shows next to it.
        refreshNotes() {
            this.applyFilters();
            if (this.activeView === 'journal') this.calLoadMonth();
        },

        async resync() {
            this.refreshSidebar();
            // The graph owns its own data and is not driven by loadNotes().
            if (this.activeView === 'graph') return;
            if (this.activeView === 'journal') this.calLoadMonth();
            // Built aside and swapped in whole: going through loadNotes() would
            // empty the list, and the scroller would jump back to the top. Every
            // page the user had scrolled through is reloaded, not just the first,
            // read live so a page appended by scrolling meanwhile counts too.
            // A folder switch bumps the generation and drops this refresh.
            const generation = this._notesGeneration;
            let notes = [];
            let hasMore = true;
            while (hasMore && notes.length < Math.max(this.notes.length, NOTES_PAGE_SIZE)) {
                let page;
                try {
                    page = await this._fetchNotesPage(this._buildNotesUrl(notes.length));
                } catch {
                    // Keep the list as it was rather than show it short or empty.
                    return;
                }
                if (generation !== this._notesGeneration) return;
                const before = notes.length;
                notes = this._mergeNotes(notes, page.notes);
                hasMore = page.hasMore;
                // A server still saying "more" while sending nothing new would
                // spin here forever.
                if (notes.length === before) break;
            }
            this.notes = notes;
            this.hasMoreNotes = hasMore;
            this.notesError = '';
        },

        toggleFilter(name) {
            this.filters[name] = !this.filters[name];
            this.applyFilters();
        },

        toggleTagFilter(tagUuid) {
            const idx = this.filters.tags.indexOf(tagUuid);
            if (idx === -1) {
                this.filters.tags.push(tagUuid);
            } else {
                this.filters.tags.splice(idx, 1);
            }
            this.applyFilters();
        },

        onSearchInput() {
            if (this._searchTimer) clearTimeout(this._searchTimer);
            this._searchTimer = setTimeout(function() { this.applyFilters(); }.bind(this), 400);
        },

        clearFilters() {
            this._resetFilters();
            this.applyFilters();
        },

        highlightSearch(text) {
            return highlightMatch(text, this.filters.search.trim());
        },

        selectedTagNames() {
            const selected = this.filters.tags;
            if (!selected.length) return '';
            const names = this.allTags
                .filter(function(t) { return selected.indexOf(t.uuid) !== -1; })
                .map(function(t) { return t.name; });
            if (names.length <= 2) return names.join(', ');
            return names.slice(0, 2).join(', ') + ' +' + (names.length - 2);
        },

        // The note created, or null once the page said why there is none.
        async _createMdFile(name, parentUuid) {
            // No bytes: a file created without any is an empty one.
            const body = { name: name, node_type: 'file', mime_type: 'text/markdown' };
            if (parentUuid) body.parent = parentUuid;

            const resp = await fetch('/api/v1/files', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify(body),
            }).catch(() => null);

            if (!resp || !resp.ok) {
                window.AppAlert.error(await window.apiErrorFrom(resp, gettext('Failed to create the note')));
                return null;
            }
            const note = await resp.json();
            note.tags = [];
            return note;
        },

        noteName(note) {
            return note.name.replace(/\.md$/i, '');
        },

        // "100+ results" when more pages remain: the list only knows a floor.
        resultCountLabel() {
            const count = this.notes.length;
            return interpolate(
                ngettext('%(count)s result', '%(count)s results', count),
                { count: count + (this.hasMoreNotes ? '+' : '') },
                true,
            );
        },

        tagChipTitle(tag) {
            return interpolate(gettext('Show notes tagged %(name)s'), { name: tag.name }, true);
        },

        formatDate(dateStr) {
            if (!dateStr) return '';
            const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
            const d = new Date(dateStr);
            const locale = window.getUserLocale ? window.getUserLocale() : undefined;
            return d.toLocaleDateString(locale, { timeZone: tz, month: 'short', day: 'numeric', ...window.userClockOptions() });
        },

        _closeDrawerOnMobile() {
            if (this.isMobile()) {
                const toggle = document.getElementById('notes-drawer');
                if (toggle) toggle.checked = false;
            }
        },

        destroy() {
            this.teardownViewerPanel();
            if (this._notesObserver) {
                this._notesObserver.disconnect();
                this._notesObserver = null;
            }
        },
    };
};
