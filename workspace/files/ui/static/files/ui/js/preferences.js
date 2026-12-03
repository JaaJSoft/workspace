// --- File browser preferences ---
window._filePrefsDefaults = { showHiddenFiles: false, confirmBeforeDelete: true, defaultSort: 'default', defaultSortDir: 'asc', breadcrumbCollapse: 4, defaultViewMode: 'list', mosaicTileSize: 3, showPinned: true, showGroups: true, showTags: true, compactList: false, nameCollision: 'ask' };

// The preferences the listing is rendered with on the server: a change
// renders it again (filePreferences.update).
const RENDERED_PREFERENCES = ['breadcrumbCollapse', 'defaultViewMode', 'showHiddenFiles', 'defaultSort', 'defaultSortDir'];

// Drop the sort the listing's toolbar wrote into the address (table.js).
function dropListingOrdering() {
  const url = new URL(window.location.href);
  if (!url.searchParams.has('ordering')) return;
  url.searchParams.delete('ordering');
  window.navHistory.replace(url.pathname + url.search, window.navHistory.state());
}

// Initial prefs are embedded server-side via |json_script (see index.html).
// Reading from the DOM avoids a redundant fetch and the 404 a fresh user
// would otherwise hit on /api/v1/settings/files/preferences.
(function bootFilePrefs() {
  let initial = {};
  const el = document.getElementById('file-prefs-data');
  if (el) {
    try { initial = JSON.parse(el.textContent) || {}; } catch (_) { initial = {}; }
  }
  window._filePrefsCache = { ...window._filePrefsDefaults, ...initial };

  // Every consumer (filePreferences, fileTableControls, sidebarCollapse,
  // viewToggle) reads window._filePrefsCache directly in its factory body,
  // so initial state needs no event. The one broadcast after Alpine mounts
  // covers components wired only to the listener path, which would
  // otherwise sit silently on defaults.
  document.addEventListener('alpine:initialized', () => {
    window.dispatchEvent(new CustomEvent('preferences-changed', {
      detail: window._filePrefsCache,
    }));
  }, { once: true });
})();
window.getFilePrefs = function() {
  return window._filePrefsCache;
};

// The one write path of the preferences: the popover and the toolbar both
// save the whole object, so each must start from what the other changed.
window.updateFilePrefs = function updateFilePrefs(changes) {
  window._filePrefsCache = { ...window._filePrefsCache, ...changes };
  window.dispatchEvent(new CustomEvent('preferences-changed', { detail: window._filePrefsCache }));
};

// Resolves to whether the server took the save.
window.saveFilePrefs = function saveFilePrefs() {
  return window.saveUserSetting('files', 'preferences', window._filePrefsCache).then(() => true, () => false);
};

window.filePreferences = function filePreferences() {
  return {
    prefs: { ...window._filePrefsCache },
    _saveTimer: null,
    // key -> the number of its latest change: a save that fails rolls its
    // key back only while no newer change of it was made.
    _versions: {},

    init() {
      this.prefs = { ...window._filePrefsCache };
      window.addEventListener('preferences-changed', (e) => {
        this.prefs = { ...e.detail };
      });
    },

    update(key, value) {
      const previous = window._filePrefsCache[key];
      const version = (this._versions[key] || 0) + 1;
      this._versions[key] = version;
      this._set(key, value);
      // What the listing renders server-side - breadcrumb collapse, the
      // view mode, hidden files, the Default sort - is saved right away and
      // re-rendered once the save has landed, or the re-render reads the
      // value the user just left. A save that fails rolls the dialog back
      // instead, so it never shows a value the listing does not.
      if (RENDERED_PREFERENCES.includes(key)) {
        clearTimeout(this._saveTimer);
        this._saveNow().then((saved) => {
          if (saved) {
            // A new Default sort applies to the listing on screen, over the
            // sort picked from its toolbar.
            if (key === 'defaultSort' || key === 'defaultSortDir') dropListingOrdering();
            window.folderNav.refreshListing(this.$ajax);
            return;
          }
          if (this._versions[key] === version) this._set(key, previous);
          window.AppAlert?.error(gettext('Could not save the preference'));
        });
        return;
      }
      this._saveRemote();
    },

    _set(key, value) {
      window.updateFilePrefs({ [key]: value });
      this.prefs = { ...window._filePrefsCache };
    },

    _saveRemote() {
      clearTimeout(this._saveTimer);
      this._saveTimer = setTimeout(() => this._saveNow(), 500);
    },

    _saveNow() {
      return window.saveFilePrefs();
    },
  };
};

// The Default sort preference, picked through the listing's sort menu
// (files/ui/partials/sort_menu.html). Nested inside filePreferences(), whose
// update() saves. The preference has no Favorite sort: a listing it opens can
// be the trash, which has none.
window.fileDefaultSortMenu = function fileDefaultSortMenu() {
  let followPreferences = null;
  return {
    ...window.fileSortMenu(),
    sortField: window._filePrefsCache.defaultSort || 'default',
    sortDir: window._filePrefsCache.defaultSortDir || 'asc',

    sortButtonLabel() {
      return this.sortLabel();
    },

    init() {
      // The panel is on the page twice (sidebar popover, mobile dialog): each
      // copy follows what the other saved, and only saves what is new.
      followPreferences = (e) => {
        this.sortField = e.detail.defaultSort || 'default';
        this.sortDir = e.detail.defaultSortDir || 'asc';
      };
      window.addEventListener('preferences-changed', followPreferences);
      this.$watch('sortField', (value) => {
        if (value !== (window._filePrefsCache.defaultSort || 'default')) this.update('defaultSort', value);
      });
      this.$watch('sortDir', (value) => {
        if (value !== (window._filePrefsCache.defaultSortDir || 'asc')) this.update('defaultSortDir', value);
      });
    },

    destroy() {
      window.removeEventListener('preferences-changed', followPreferences);
    },
  };
};

window.sidebarCollapse = function sidebarCollapse() {
  const mobile = window.matchMedia('(max-width: 1023px)');
  return {
    // The state the sidebar shows: the stored preference on desktop, never
    // the rail below `lg`, where the drawer opens over the page in full.
    // Seeded synchronously so Alpine's first bind matches the server's width.
    collapsed: !mobile.matches && window.sidebarPreference.initial(),
    _preferCollapsed: window.sidebarPreference.initial(),
    activeView: null,
    showPinned: window._filePrefsCache.showPinned !== false,
    showGroups: window._filePrefsCache.showGroups !== false,
    showTags: window._filePrefsCache.showTags !== false,

    isMobile() {
      return mobile.matches;
    },

    init() {
      this.syncActiveView();
      window.addEventListener('nav-state-changed', () => this.syncActiveView());
      window.addEventListener('preferences-changed', (e) => {
        this.showPinned = e.detail.showPinned !== false;
        this.showGroups = e.detail.showGroups !== false;
        this.showTags = e.detail.showTags !== false;
      });
      mobile.addEventListener('change', (event) => {
        this.collapsed = !event.matches && this._preferCollapsed;
      });

    },

    toggleCollapse() {
      if (this.isMobile()) {
        return;
      }
      this.collapsed = !this.collapsed;
      this._preferCollapsed = this.collapsed;
      window.sidebarPreference.save('files', this.collapsed);
    },

    syncActiveView() {
      const browser = document.getElementById('folder-browser');
      const sidebarActive = browser ? browser.dataset.sidebarActive : null;
      this.activeView = sidebarActive || 'root';
      // A phone's drawer covers the listing: it goes once the listing changed.
      const toggle = document.getElementById('files-drawer');
      if (toggle && this.isMobile()) toggle.checked = false;
    },

    setActiveView(view) {
      this.activeView = view;
    }
  }
}
