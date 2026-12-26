// The People page: sidebar scope and lists, the searchable list, the panel.
// The list and the panel are server-rendered fragments swapped by alpine-ajax.

window.peopleHelpers = {
  // The state a server-rendered fragment embeds, or the fallback when the
  // block is missing (the panel placeholder carries none).
  readJson(id, fallback) {
    const el = document.getElementById(id);
    if (!el) return fallback;
    try {
      return JSON.parse(el.textContent);
    } catch (_) {
      return fallback;
    }
  },

  // A /people URL carrying the filters, the order, and the open contact when
  // there is one. `rows` asks for that many of them instead of a page.
  listUrl(base, { query = '', scope = '', listUuid = '', sort = '', person = '', rows = 0 } = {}) {
    const params = new URLSearchParams();
    if (query) params.set('q', query);
    if (scope) params.set('scope', scope);
    if (listUuid) params.set('list', listUuid);
    if (sort) params.set('sort', sort);
    if (person) params.set('person', person);
    if (rows) params.set('rows', rows);
    const qs = params.toString();
    return qs ? `${base}?${qs}` : base;
  },

  // The API names an address book by its group, null for one's own. The
  // page keeps one word for it in its address and its menus: 'mine' or
  // 'group:<id>'.
  scopeOf(row) {
    return row.group ? `group:${row.group.id}` : 'mine';
  },

  groupOf(scope) {
    if (typeof scope !== 'string' || !scope.startsWith('group:')) return null;
    return Number.parseInt(scope.slice('group:'.length), 10);
  },

  // A contact or a list as the API answers it, with the page's word for
  // its address book next to it.
  withScope(row) {
    return { ...row, scope: window.peopleHelpers.scopeOf(row) };
  },

  // Where an export target is downloaded from: 'all', 'mine', 'group:<id>',
  // 'list:<uuid>' or 'person:<uuid>'.
  exportUrl(target) {
    const [kind, value] = target.includes(':') ? target.split(/:(.*)/s) : [target, ''];
    if (kind === 'person') return `/api/v1/people/${value}/download`;
    if (kind === 'list') return `/api/v1/people/lists/${value}/download`;
    if (target === 'all') return '/api/v1/people/export';
    const group = window.peopleHelpers.groupOf(target);
    return `/api/v1/people/export?group=${group === null ? 'none' : group}`;
  },

  // The QR image for one contact: svg on screen, png for a download that
  // lands in a photo gallery or a print job.
  qrUrl(uuid, kind = 'svg') {
    const base = `/api/v1/people/${uuid}/qrcode`;
    return kind === 'svg' ? base : `${base}?kind=${kind}`;
  },

  // What the server offers on a contact right now, or null when it did not
  // answer.
  async fetchActions(uuid) {
    try {
      const res = await fetch('/api/v1/people/available-actions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
        body: JSON.stringify({ uuids: [uuid] }),
      });
      return res.ok ? (await res.json())[uuid] || [] : null;
    } catch (_) {
      return null;
    }
  },

  // A page of the app or a phone call opens in place, another site in a tab
  // of its own.
  linkFrame(url) {
    const elsewhere = ['https://', 'http://'].some((scheme) => (url || '').startsWith(scheme));
    return elsewhere ? '_blank' : null;
  },
};

// The end of a page of contacts: appends the next page as it scrolls near.
// The next page brings its own sentinel in place of this one, so there is
// never one watching a page already loaded.
window.personListSentinel = function personListSentinel(url) {
  return {
    loading: false,
    _observer: null,

    init() {
      // Without the observer, the button still loads the next page.
      if (!('IntersectionObserver' in window)) return;
      this._observer = new IntersectionObserver(
        (entries) => {
          if (entries.some((entry) => entry.isIntersecting)) this.load();
        },
        { root: this.$el.closest('#person-list'), rootMargin: '0px 0px 800px 0px' },
      );
      this._observer.observe(this.$el);
    },

    destroy() {
      if (this._observer) this._observer.disconnect();
    },

    async load() {
      // A refresh under way asked for the rows shown when it left: a page added
      // since would go with them. It brings a sentinel of its own.
      if (this.loading || this.refreshes) return;
      this.loading = true;
      try {
        await this.$ajax(url, { targets: ['person-rows', 'person-more'], focus: false });
      } catch (_) {
        // An error page and a dropped connection both land here. The button
        // stays, for a retry - unless another list took the place of this one.
        if (this.$el.isConnected) {
          AppAlert.show({ type: 'error', message: gettext('Could not load more contacts.') });
        }
      }
      this.loading = false;
    },
  };
};

window.peopleApp = function peopleApp(config) {
  return {
    query: config.query || '',
    scope: config.scope || '',
    listUuid: config.listUuid || '',
    sort: config.sort || '',
    current: config.initialPerson || '',
    panelOpen: Boolean(config.initialPerson),
    lists: [],
    groups: [],
    personForm: { name: '', email: '', scope: 'mine' },
    listForm: { uuid: '', name: '', original: '', scope: 'mine' },
    importForm: { file: null, scope: 'mine' },
    exportForm: { target: 'all' },
    // The contact the export dialog was opened on, when it was: the select
    // offers it as a target only then.
    exportPerson: null,
    // The contact the QR dialog is showing, and why its image did not come
    // back: '' while it loads or once it has, 'too_large' or 'failed'.
    qrPerson: null,
    qrError: '',
    mineCount: 0,
    importResult: null,
    importError: '',
    saving: false,
    ...window.sidebarPreference.drawerMixin('people'),
    // `picking` is the action whose links the menu lists, when it has several.
    ctxMenu: { open: false, x: 0, y: 0, type: null, data: null, actions: null, picking: null },
    _menuGeneration: 0,
    // How many swaps of the list are under way.
    refreshes: 0,
    // The address of the listing on screen.
    _listed: '',

    init() {
      this._listed = this.listFragmentUrl();
      this.lists = window.peopleHelpers.readJson('people-lists-data', []);
      this.groups = window.peopleHelpers.readJson('people-groups-data', []);
      this.mineCount = window.peopleHelpers.readJson('people-mine-count-data', 0);
      // A deep link already sits on its own entry: load the panel, add none.
      if (this.current) this._loadPanel(this.current);
      const params = new URLSearchParams(window.location.search);
      if (params.get('action') === 'new-person') this.newPerson();
      if (params.get('action') === 'import') this.openImport();
    },

    // The order rides along so the fragment never waits on the setting being
    // saved; the address bar leaves it out, the saved setting reopens it.
    listFragmentUrl(rows = 0) {
      return window.peopleHelpers.listUrl('/people', {
        query: this.query,
        scope: this.scope,
        listUuid: this.listUuid,
        sort: this.sort,
        rows,
      });
    },

    // What the address bar should read for the current state. The view reads
    // all four back, so a reload or a shared link reopens the same listing.
    pageUrl() {
      return window.peopleHelpers.listUrl('/people', {
        query: this.query,
        scope: this.scope,
        listUuid: this.listUuid,
        person: this.current,
      });
    },

    // The listing already on screen comes back with as many rows, scrolled
    // where it was: an edit far down must not send its contact off the list.
    async swapList() {
      const url = this.listFragmentUrl();
      const list = url === this._listed ? document.getElementById('person-list') : null;
      const rows = list ? list.querySelectorAll('[data-person-uuid]').length : 0;
      let scrollTop = 0;
      // Read as late as the merge, the list can be scrolled until then.
      if (list) list.addEventListener('ajax:merge', () => { scrollTop = list.scrollTop; });
      this.refreshes += 1;
      try {
        await this.$ajax(this.listFragmentUrl(rows), { target: 'person-list' });
      } finally {
        this.refreshes -= 1;
      }
      this._listed = url;
      if (scrollTop) document.getElementById('person-list').scrollTop = scrollTop;
    },

    // The rows above a page can move before it is asked for. The server then
    // sends the list from its top, in place of the rows shown.
    mergeRows({ target, detail }) {
      if (detail.content.hasAttribute('data-from-top')) target.replaceChildren();
    },

    refreshList() {
      window.navHistory.replace(this.pageUrl(), window.navHistory.state());
      return this.swapList();
    },

    setScope(scope) {
      this.scope = scope;
      this.listUuid = '';
      this.refreshList();
    },

    setList(uuid) {
      this.listUuid = uuid;
      this.scope = '';
      this.refreshList();
    },

    // Saves go one after the other, so the last choice is the one stored.
    setSort(sort) {
      this.sort = sort;
      this.refreshList();
      this._sortSave = (this._sortSave || Promise.resolve()).then(() =>
        window.saveUserSetting('people', 'sort', sort).catch(() => {
          AppAlert.show({ type: 'error', message: gettext('Could not save the sort order.') });
        }));
      return this._sortSave;
    },

    // Opening from the list adds an entry, so back closes the panel; switching
    // contacts in an open panel only rewrites it.
    openPerson(uuid) {
      const wasOpen = this.panelOpen && Boolean(this.current);
      this._showPerson(uuid);
      if (wasOpen) window.navHistory.replace(this.pageUrl());
      else window.navHistory.push(this.pageUrl());
      return this._loadPanel(uuid);
    },

    _showPerson(uuid) {
      this.current = uuid;
      this.panelOpen = true;
    },

    _loadPanel(uuid) {
      return this.$ajax(`/people/${uuid}/panel`, { target: 'person-panel' });
    },

    _hidePanel() {
      this.current = '';
      this.panelOpen = false;
    },

    // Steps back onto the list entry the panel was opened from, so closing
    // undoes the opening instead of stacking an entry.
    closePanel() {
      this._hidePanel();
      window.navHistory.returnTo(this.pageUrl());
    },

    // Back or forward: filters and panel follow the URL. Never writes history.
    onRestore(event) {
      const params = new URLSearchParams(window.location.search);
      const query = params.get('q') || '';
      const scope = params.get('scope') || '';
      const listUuid = params.get('list') || '';
      const filtersMoved =
        query !== this.query || scope !== this.scope || listUuid !== this.listUuid;
      this.query = query;
      this.scope = scope;
      this.listUuid = listUuid;
      if (event.detail.stale) event.preventDefault();
      if (event.detail.stale || filtersMoved) this.swapList();
      const uuid = params.get('person');
      if (!window.isValidUuid(uuid)) this._hidePanel();
      else if (event.detail.stale || uuid !== this.current || !this.panelOpen) {
        this._showPerson(uuid);
        this._loadPanel(uuid);
      }
    },

    // ---- context menu ---------------------------------------------------

    // One menu for the rows, the panel button and the sidebar lists. A
    // person's rows are fetched as the menu opens: a stale list is what turns
    // into a request the server refuses. The generation drops a late answer
    // for a menu that was closed or reopened elsewhere in the meantime.
    openCtxMenu(event, type, data) {
      event.preventDefault();
      this._menuGeneration += 1;
      const generation = this._menuGeneration;
      this.ctxMenu = {
        open: true, x: event.clientX, y: event.clientY, type, data, actions: type === 'person' ? null : [], picking: null,
      };
      if (type !== 'person') return;
      window.peopleHelpers.fetchActions(data.uuid).then((actions) => {
        if (generation !== this._menuGeneration) return;
        this.ctxMenu.actions = actions || [];
      });
    },

    // The same menu under a button of the card, holding only the links of
    // one action: which address to write to, which number to call.
    openTargetMenu(event, data, action) {
      const button = event.currentTarget.getBoundingClientRect();
      this._menuGeneration += 1;
      this.ctxMenu = {
        open: true, x: button.left, y: button.bottom + 4, type: 'person', data, actions: [action], picking: action,
      };
    },

    // A menu left open on a contact whose details were just saved lists the
    // new links, or closes when they are not known.
    syncCtxMenu(uuid, actions) {
      const menu = this.ctxMenu;
      if (!menu.open || menu.type !== 'person' || menu.data.uuid !== uuid) return;
      const picking = menu.picking && (actions || []).find((a) => a.id === menu.picking.id);
      if (!actions || (menu.picking && !picking?.targets.length)) {
        this.closeCtxMenu();
        return;
      }
      this._menuGeneration += 1;
      menu.actions = actions;
      menu.picking = picking;
    },

    // `edit` is what unlocks the inline fields, not something to click: a
    // row's click already opens the contact.
    ctxMenuRows() {
      return (this.ctxMenu.actions || []).filter((a) => a.id !== 'edit');
    },

    ctxMenuTargets() {
      return this.ctxMenu.picking ? this.ctxMenu.picking.targets : [];
    },

    closeCtxMenu() {
      this._menuGeneration += 1;
      this.ctxMenu = { open: false, x: 0, y: 0, type: null, data: null, actions: null, picking: null };
    },

    ctxPersonAction(action) {
      if (action.targets && action.targets.length > 1) {
        this.ctxMenu.picking = action;
        return;
      }
      const data = this.ctxMenu.data;
      this.closeCtxMenu();
      if (!data) return;
      if (action.id === 'delete') {
        this.deletePerson(data);
        return;
      }
      if (action.id === 'export') {
        this.openExport(`person:${data.uuid}`, data);
        return;
      }
      if (action.id === 'qrcode') {
        this.openQrCode(data);
        return;
      }
      // The other actions open a dialog the panel owns: open the contact
      // first when it is not the one on screen, then hand the action over.
      const run = () =>
        this.$dispatch('people-panel-run', { uuid: data.uuid, id: action.id });
      if (this.current === data.uuid) run();
      else Promise.resolve(this.openPerson(data.uuid)).then(run);
    },

    ctxListAction(id) {
      const list = this.ctxMenu.data;
      this.closeCtxMenu();
      if (!list) return;
      if (id === 'rename') this.renameList(list);
      if (id === 'export') this.openExport(`list:${list.uuid}`);
      if (id === 'delete') this.deleteList(list);
    },

    async deletePerson(data) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete contact'),
        message: interpolate(gettext('Delete "%(name)s"? This cannot be undone.'), { name: data.name }, true),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      const res = await fetch(`/api/v1/people/${data.uuid}`, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
      });
      if (!res.ok) {
        AppAlert.show({
          type: 'error',
          message: await window.apiErrorFrom(res, gettext('Could not delete the contact.')),
        });
        return;
      }
      this.onScopeChanged({ from: data.scope, to: null });
      // closePanel owns the address; the delete alone leaves it unchanged.
      if (this.current === data.uuid) this.closePanel();
      this.swapList();
    },

    // A group earns its sidebar row with its first contact and loses it with
    // the last one; the dialogs keep offering every group.
    visibleGroups() {
      return this.groups.filter((g) => g.person_count > 0);
    },

    _bumpGroup(scope, delta) {
      if (scope === 'mine') {
        this.mineCount = Math.max(0, this.mineCount + delta);
        return;
      }
      if (typeof scope !== 'string' || !scope.startsWith('group:')) return;
      const id = Number.parseInt(scope.slice('group:'.length), 10);
      const group = this.groups.find((g) => g.id === id);
      if (group) group.person_count = Math.max(0, group.person_count + delta);
    },

    // { from, to } are scopes ('mine' | 'group:<id>'); `to` is null on a delete.
    onScopeChanged({ from, to }) {
      if (from === to) return;
      this._bumpGroup(from, -1);
      this._bumpGroup(to, 1);
    },

    // The sidebar selection is the default book of a new contact or list;
    // "All" and a list filter mean the personal one.
    defaultScope() {
      return this.scope.startsWith('group:') ? this.scope : 'mine';
    },

    resetPersonForm() {
      this.personForm = { name: '', email: '', scope: this.defaultScope() };
    },

    newPerson() {
      this.resetPersonForm();
      this.$refs.personDialog.showModal();
      this.$nextTick(() => this.$refs.personName.focus());
    },

    async createPerson() {
      const name = this.personForm.name.trim();
      if (!name || this.saving) return;
      const body = { display_name: name, group: window.peopleHelpers.groupOf(this.personForm.scope) };
      const email = this.personForm.email.trim();
      if (email) body.emails = [{ value: email, type: 'other' }];
      this.saving = true;
      try {
        const res = await fetch('/api/v1/people', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify(body),
        });
        if (!res.ok) {
          AppAlert.show({
            type: 'error',
            message: await window.apiErrorFrom(res, gettext('Could not create the contact.')),
          });
          return;
        }
        const person = await res.json();
        this.$refs.personDialog.close();
        this.onScopeChanged({ from: null, to: window.peopleHelpers.scopeOf(person) });
        // A fresh contact belongs to no list, so a list filter would hide it.
        this.listUuid = '';
        await this.refreshList();
        this.openPerson(person.uuid);
      } finally {
        this.saving = false;
      }
    },

    resetListForm() {
      this.listForm = { uuid: '', name: '', original: '', scope: this.defaultScope() };
    },

    newList() {
      this.resetListForm();
      this.$refs.listDialog.showModal();
      this.$nextTick(() => this.$refs.listName.focus());
    },

    renameList(list) {
      this.listForm = { uuid: list.uuid, name: list.name, original: list.name, scope: list.scope };
      this.$refs.listDialog.showModal();
      this.$nextTick(() => this.$refs.listName.select());
    },

    async saveList() {
      const name = this.listForm.name.trim();
      if (!name || this.saving) return;
      const renaming = Boolean(this.listForm.uuid);
      if (renaming && name === this.listForm.original) {
        this.$refs.listDialog.close();
        return;
      }
      const body = renaming ? { name } : { name, group: window.peopleHelpers.groupOf(this.listForm.scope) };
      this.saving = true;
      try {
        const res = await fetch(
          renaming ? `/api/v1/people/lists/${this.listForm.uuid}` : '/api/v1/people/lists',
          {
            method: renaming ? 'PATCH' : 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify(body),
          }
        );
        if (!res.ok) {
          AppAlert.show({
            type: 'error',
            message: await window.apiErrorFrom(res, gettext('Could not save the list.')),
          });
          return;
        }
        const saved = window.peopleHelpers.withScope(await res.json());
        if (renaming) {
          const list = this.lists.find((l) => l.uuid === saved.uuid);
          if (list) list.name = saved.name;
        } else {
          this.lists.push(saved);
        }
        this.lists.sort((a, b) => a.name.localeCompare(b.name));
        this.$refs.listDialog.close();
      } finally {
        this.saving = false;
      }
    },

    async deleteList(list) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete list'),
        message: interpolate(gettext('Delete "%(name)s"? Contacts stay in your address book.'), { name: list.name }, true),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      const res = await fetch(`/api/v1/people/lists/${list.uuid}`, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
      });
      if (!res.ok) {
        AppAlert.show({
          type: 'error',
          message: await window.apiErrorFrom(res, gettext('Could not delete the list.')),
        });
        return;
      }
      this.lists = this.lists.filter((entry) => entry.uuid !== list.uuid);
      if (this.listUuid === list.uuid) this.setList('');
    },

    // ---- vCard import / export ------------------------------------------

    resetImportForm() {
      this.importForm = { file: null, scope: this.defaultScope() };
      this.importResult = null;
      this.importError = '';
      if (this.$refs.importFile) this.$refs.importFile.value = '';
    },

    openImport() {
      this.resetImportForm();
      this.$refs.importDialog.showModal();
    },

    async runImport() {
      const { file, scope } = this.importForm;
      if (!file || this.saving) return;
      const body = new FormData();
      body.append('file', file);
      const group = window.peopleHelpers.groupOf(scope);
      if (group !== null) body.append('group', group);
      this.saving = true;
      this.importError = '';
      try {
        const res = await fetch('/api/v1/people/import', {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRFToken() },
          body,
        });
        if (!res.ok) {
          this.importError = await window.apiErrorFrom(res, gettext('Could not import the file.'));
          return;
        }
        this.importResult = await res.json();
        // The sidebar counts what a group holds; an import into it adds
        // the created contacts, an update changes nothing there.
        this._bumpGroup(scope, this.importResult.created);
        await Promise.all([this.reloadLists(), this.refreshList()]);
      } finally {
        this.saving = false;
      }
    },

    // The dialog opens on the target given (a menu row), or on what the
    // sidebar shows: the selected list, the selected address book, or
    // everything.
    openExport(target = null, person = null) {
      this.exportPerson = person;
      if (target) this.exportForm.target = target;
      else if (this.listUuid) this.exportForm.target = `list:${this.listUuid}`;
      else this.exportForm.target = this.scope || 'all';
      this.$refs.exportDialog.showModal();
    },

    // What the chosen target covers, from the counts the page already holds.
    exportSummary() {
      const target = this.exportForm.target;
      if (target.startsWith('person:')) return { contacts: 1, lists: 0 };
      if (target.startsWith('list:')) {
        const list = this.lists.find((l) => l.uuid === target.slice('list:'.length));
        return { contacts: list ? list.member_count : 0, lists: list ? 1 : 0 };
      }
      if (target === 'all') {
        const contacts = this.groups.reduce((sum, g) => sum + g.person_count, this.mineCount);
        return { contacts, lists: this.lists.length };
      }
      const lists = this.lists.filter((l) => l.scope === target).length;
      if (target === 'mine') return { contacts: this.mineCount, lists };
      const group = this.groups.find((g) => `group:${g.id}` === target);
      return { contacts: group ? group.person_count : 0, lists };
    },

    exportSummaryText() {
      const { contacts, lists } = this.exportSummary();
      const contactCount = interpolate(
        ngettext('%(count)s contact', '%(count)s contacts', contacts),
        { count: contacts },
        true
      );
      const listCount = interpolate(
        ngettext('%(count)s list', '%(count)s lists', lists),
        { count: lists },
        true
      );
      return interpolate(
        gettext('%(contacts)s and %(lists)s will be exported.'),
        { contacts: contactCount, lists: listCount },
        true
      );
    },

    exportHref() {
      return window.peopleHelpers.exportUrl(this.exportForm.target);
    },

    // ---- QR code ---------------------------------------------------------

    openQrCode(person) {
      this.qrPerson = person;
      this.qrError = '';
      this.$refs.qrDialog.showModal();
    },

    qrSrc(kind = 'svg') {
      if (!this.qrPerson) return '';
      return window.peopleHelpers.qrUrl(this.qrPerson.uuid, kind);
    },

    // An <img> error says nothing about why. Asking again tells a contact
    // too large for a QR (409, answered by the .vcf export) apart from an
    // expired session or a server fault.
    async qrLoadFailed() {
      const res = await fetch(this.qrSrc()).catch(() => null);
      this.qrError = res && res.status === 409 ? 'too_large' : 'failed';
    },

    // Membership is changed from the panel, which knows nothing of the
    // sidebar's counts: it says so and the shell re-reads them.
    async reloadLists() {
      const res = await fetch('/api/v1/people/lists');
      if (!res.ok) {
        AppAlert.show({
          type: 'error',
          message: await window.apiErrorFrom(res, gettext('Could not refresh the lists.')),
        });
        return;
      }
      this.lists = (await res.json()).map(window.peopleHelpers.withScope);
    },
  };
};

// The detail panel. alpine-ajax replaces the whole #person-panel section, so
// the component is built afresh on every open and seeds itself from the
// json_script blocks the fragment carries.
window.personPanel = function personPanel() {
  return {
    person: window.peopleHelpers.withScope(window.peopleHelpers.readJson('person-panel-data', {})),
    actions: window.peopleHelpers.readJson('person-panel-actions', []),
    lists: window.peopleHelpers.readJson('person-panel-lists', []),
    groups: window.peopleHelpers.readJson('person-panel-groups', []),
    avatarStamp: Date.now(),
    listPick: '',
    movePick: '',
    uploading: false,
    cropper: null,
    selectedFile: null,
    _patchGen: {},
    _actionsGen: 0,

    can(id) {
      return this.actions.some((a) => a.id === id);
    },

    // Whether a link was made from what this entry holds now. An entry the
    // user is changing matches none until it is saved and the links are read
    // again, so a link never opens an address the card no longer shows.
    _madeFrom(target, kind, entry) {
      return target.kind === kind
        && Object.keys(target.entry).every((key) => target.entry[key] === (entry[key] || ''));
    },

    // The actions that are links: a button each on the card. One whose links
    // are all out of date keeps its place with none left to follow.
    linkActions() {
      return this.actions.filter((a) => a.targets.length > 0).map((action) => ({
        ...action,
        several: action.targets.length > 1,
        targets: action.targets.filter((t) =>
          !t.kind || this.person[t.kind].some((entry) => this._madeFrom(t, t.kind, entry))),
      }));
    },

    // The same links, next to the value they were made from.
    entryLinks(kind, entry) {
      return this.actions.flatMap((action) => {
        const target = action.targets.find((t) => this._madeFrom(t, kind, entry));
        return target ? [{ id: action.id, label: action.label, icon: action.icon, url: target.url }] : [];
      });
    },

    // A saved email or phone changes what can be done with the contact.
    async refreshActions() {
      this._actionsGen += 1;
      const generation = this._actionsGen;
      const actions = await window.peopleHelpers.fetchActions(this.person.uuid);
      if (generation !== this._actionsGen) return;
      if (actions) this.actions = actions;
      this.syncCtxMenu(this.person.uuid, actions);
    },

    // Reached from the page's context menu (people-panel-run) for the
    // actions whose dialogs live in the panel.
    runAction(id) {
      if (id === 'move') return this.move();
      if (id === 'add_to_list') return this.addToList();
      if (id === 'unlink_user') return this.unlinkUser();
      return undefined;
    },

    // A reply publishes a field only if that field has not moved since the
    // request left. Blurring an input starts a PATCH and the click that blurred
    // it runs while the reply is in flight, so `emails` can already hold a row
    // the server never saw; adopting the reply there would delete it. Per key
    // rather than per request, because two fields can be in flight at once.
    _claimPatch(body) {
      const claims = {};
      for (const key of Object.keys(body)) {
        this._patchGen[key] = (this._patchGen[key] || 0) + 1;
        claims[key] = {
          gen: this._patchGen[key],
          before: JSON.stringify(this.person[key]),
        };
      }
      return claims;
    },

    _adopt(updated, claims) {
      for (const [key, claim] of Object.entries(claims)) {
        if (!(key in updated)) continue;
        // A newer request owns the field, or the user changed it meanwhile.
        if (this._patchGen[key] !== claim.gen) continue;
        if (JSON.stringify(this.person[key]) !== claim.before) continue;
        this.person[key] = updated[key];
      }
    },

    async patch(body) {
      const claims = this._claimPatch(body);
      const res = await fetch(`/api/v1/people/${this.person.uuid}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        AppAlert.show({
          type: 'error',
          message: await window.apiErrorFrom(res, gettext('Could not save.')),
        });
        return null;
      }
      const updated = await res.json();
      // Only the fields this request carried, the way a save() names its
      // update_fields. `move` and `linkUser` send fields the reply does not
      // echo back; they reload the panel from the server instead.
      this._adopt(updated, claims);
      return updated;
    },

    saveField(name) {
      if (!this.can('edit')) return;
      const value = this.person[name] === '' && name === 'birthday' ? null : this.person[name];
      this.patch({ [name]: value }).then((updated) => {
        if (updated && name === 'display_name') this.refreshList();
      });
    },

    addEntry(kind) {
      if (kind === 'addresses') {
        this.person.addresses.push({ street: '', city: '', region: '', postal_code: '', country: '', type: 'home' });
      } else {
        this.person[kind].push({ value: '', type: kind === 'phones' ? 'cell' : 'home' });
      }
    },

    removeEntry(kind, index) {
      this.person[kind].splice(index, 1);
      this.saveEntries(kind);
    },

    // A blank row is one the user is still filling in: it is dropped from the
    // payload rather than sent, so pressing Add never fails the whole save.
    saveEntries(kind) {
      if (!this.can('edit')) return;
      const complete = this.person[kind].filter((entry) =>
        kind === 'addresses'
          ? [entry.street, entry.city, entry.region, entry.postal_code, entry.country].some(Boolean)
          : Boolean(entry.value)
      );
      this.patch({ [kind]: complete }).then((updated) => {
        if (!updated) return;
        this.refreshActions();
        if (kind === 'emails') this.refreshList();
      });
    },

    linkUser(user) {
      this.patch({ linked_user: user.id }).then((updated) => {
        if (updated) this.reloadPanel();
      });
    },

    unlinkUser() {
      this.patch({ linked_user: null }).then((updated) => {
        if (updated) this.reloadPanel();
      });
    },

    reloadPanel() {
      this.$ajax(`/people/${this.person.uuid}/panel`, { target: 'person-panel' });
      this.refreshList();
    },

    move() {
      this.movePick = this.person.scope;
      this.$refs.moveDialog.showModal();
    },

    async confirmMove() {
      const choice = this.movePick;
      if (!choice || choice === this.person.scope) return;
      const from = this.person.scope;
      const updated = await this.patch({ group: window.peopleHelpers.groupOf(choice) });
      this.$refs.moveDialog.close();
      if (updated) {
        this.$dispatch('people-scope-changed', { from, to: window.peopleHelpers.scopeOf(updated) });
        this.reloadPanel();
      }
    },

    addToList() {
      const first = this.lists.find((l) => !l.member);
      this.listPick = first ? first.uuid : '';
      this.$refs.listPickDialog.showModal();
    },

    async confirmAddToList() {
      const choice = this.listPick;
      if (!choice) return;
      const res = await fetch(`/api/v1/people/lists/${choice}/members/${this.person.uuid}`, {
        method: 'PUT',
        headers: { 'X-CSRFToken': getCSRFToken() },
      });
      if (!res.ok) {
        AppAlert.show({
          type: 'error',
          message: await window.apiErrorFrom(res, gettext('Could not add to the list.')),
        });
        return;
      }
      const list = this.lists.find((l) => l.uuid === choice);
      if (list) list.member = true;
      this.$refs.listPickDialog.close();
      this.$dispatch('people-lists-changed');
    },

    async removeFromList(uuid) {
      const res = await fetch(`/api/v1/people/lists/${uuid}/members/${this.person.uuid}`, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
      });
      if (!res.ok) {
        AppAlert.show({
          type: 'error',
          message: await window.apiErrorFrom(res, gettext('Could not remove from the list.')),
        });
        return;
      }
      const list = this.lists.find((l) => l.uuid === uuid);
      if (list) list.member = false;
      this.$dispatch('people-lists-changed');
    },

    onFileSelect(event) {
      const file = event.target.files[0];
      if (!file) return;
      this.selectedFile = file;
      const reader = new FileReader();
      reader.onload = async (e) => {
        if (this.cropper) {
          this.cropper.destroy();
          this.cropper = null;
        }
        this.$refs.cropImage.src = e.target.result;
        this.$refs.cropDialog.showModal();
        try {
          const cropper = await window.avatarCropper.create(this.$refs.cropImage);
          // Cancelled, or another file picked, while the picture was decoding.
          if (this.selectedFile !== file) {
            cropper.destroy();
            return;
          }
          this.cropper = cropper;
        } catch {
          if (this.selectedFile !== file) return;
          this.cancelCrop();
          AppAlert.show({ type: 'error', message: gettext('Upload failed.') });
        }
      };
      reader.readAsDataURL(file);
      event.target.value = '';
    },

    cancelCrop() {
      this.$refs.cropDialog.close();
      if (this.cropper) {
        this.cropper.destroy();
        this.cropper = null;
      }
      this.selectedFile = null;
    },

    async confirmCrop() {
      if (!this.cropper || !this.selectedFile) return;
      this.uploading = true;
      const data = window.avatarCropper.crop(this.cropper);
      const formData = new FormData();
      formData.append('file', this.selectedFile);
      formData.append('crop_x', data.x);
      formData.append('crop_y', data.y);
      formData.append('crop_w', data.width);
      formData.append('crop_h', data.height);
      try {
        const res = await fetch(`/api/v1/people/${this.person.uuid}/avatar`, {
          method: 'PUT',
          headers: { 'X-CSRFToken': getCSRFToken() },
          body: formData,
        });
        if (res.ok) {
          this.person.has_avatar = true;
          this.person.avatar_url = `/api/v1/people/${this.person.uuid}/avatar`;
          this.avatarStamp = Date.now();
          this.refreshList();
        } else {
          AppAlert.show({
            type: 'error',
            message: await window.apiErrorFrom(res, gettext('Upload failed.')),
          });
        }
      } finally {
        this.uploading = false;
        this.cancelCrop();
      }
    },

    async deleteAvatar() {
      if (!this.can('edit')) return;
      const res = await fetch(`/api/v1/people/${this.person.uuid}/avatar`, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
      });
      if (!res.ok) {
        AppAlert.show({
          type: 'error',
          message: await window.apiErrorFrom(res, gettext('Could not remove the photo.')),
        });
        return;
      }
      this.person.has_avatar = false;
      this.person.avatar_url = null;
      this.avatarStamp = Date.now();
      this.refreshList();
    },
  };
};
