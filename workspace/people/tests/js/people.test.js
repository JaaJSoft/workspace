const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

// Each fetch call is captured as a deferred so tests control completion
// order - the concurrency-guard races below depend on it.
function deferredFetch() {
  const calls = [];
  const impl = (url, opts) =>
    new Promise((resolve, reject) => calls.push({ url, opts, resolve, reject }));
  return { impl, calls };
}

// Records every write, so a test can assert which entries a gesture adds.
function navStub({ returnsBack = false } = {}) {
  const writes = [];
  return {
    writes,
    push: (url, state) => writes.push(['push', url, state]),
    replace: (url, state) => writes.push(['replace', url, state]),
    returnTo: (url) => {
      writes.push(['returnTo', url]);
      return returnsBack;
    },
    state: () => ({}),
  };
}

function load(fetchImpl, extra = {}) {
  return loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/people/ui/static/people/ui/js/people.js',
  ], {
    document: { getElementById: () => null },
    sidebarPreference: sidebarPreferenceStub(),
    matchMedia: () => ({ matches: false }),
    navHistory: navStub(),
    URLSearchParams,
    FormData,
    fetch: fetchImpl || (() => Promise.reject(new Error('no network in tests'))),
    getCSRFToken: () => 'token',
    AppAlert: { show() {} },
    ...extra,
  });
}

test('listUrl only carries the filters that are set', () => {
  const ctx = load();
  assert.equal(ctx.peopleHelpers.listUrl('/people', {}), '/people');
  assert.equal(
    ctx.peopleHelpers.listUrl('/people', { query: 'bo b', scope: 'mine' }),
    '/people?q=bo+b&scope=mine'
  );
  assert.equal(ctx.peopleHelpers.listUrl('/people', { listUuid: 'abc' }), '/people?list=abc');
});

test('qrUrl asks for svg by default and names the kind otherwise', () => {
  const ctx = load();
  const url = ctx.peopleHelpers.qrUrl;
  assert.equal(url('abc'), '/api/v1/people/abc/qrcode');
  assert.equal(url('abc', 'svg'), '/api/v1/people/abc/qrcode');
  assert.equal(url('abc', 'png'), '/api/v1/people/abc/qrcode?kind=png');
});

test('exportUrl sends a contact or a list to its own file, a book to the export', () => {
  const ctx = load();
  const url = ctx.peopleHelpers.exportUrl;
  assert.equal(url('all'), '/api/v1/people/export');
  assert.equal(url('mine'), '/api/v1/people/export?group=none');
  assert.equal(url('group:3'), '/api/v1/people/export?group=3');
  assert.equal(url('list:abc'), '/api/v1/people/lists/abc/download');
  assert.equal(url('person:a-b'), '/api/v1/people/a-b/download');
});

test('the page word for an address book maps to the group the API names', () => {
  const ctx = load();
  const { scopeOf, groupOf, withScope } = ctx.peopleHelpers;
  assert.equal(groupOf('mine'), null);
  assert.equal(groupOf('group:12'), 12);
  assert.equal(scopeOf({ group: null }), 'mine');
  assert.equal(scopeOf({ group: { id: 12, name: 'Team' } }), 'group:12');
  assert.equal(withScope({ uuid: 'l1', group: { id: 3, name: 'Crew' } }).scope, 'group:3');
});

test('the export dialog opens on the sidebar selection and counts what it covers', () => {
  const ctx = load();
  const app = ctx.peopleApp({ scope: 'group:3' });
  app.mineCount = 4;
  app.groups = [{ id: 3, name: 'Team', person_count: 2 }];
  app.lists = [
    { uuid: 'l1', name: 'Friends', member_count: 1, scope: 'mine' },
    { uuid: 'l2', name: 'Crew', member_count: 2, scope: 'group:3' },
  ];
  let opened = false;
  app.$refs = { exportDialog: { showModal: () => { opened = true; }, close() {} } };
  app.openExport();
  assert.equal(opened, true);
  assert.equal(app.exportForm.target, 'group:3');
  assert.deepEqual({ ...app.exportSummary() }, { contacts: 2, lists: 1 });
  app.exportForm.target = 'all';
  assert.deepEqual({ ...app.exportSummary() }, { contacts: 6, lists: 2 });
  assert.equal(app.exportSummaryText(), '6 contacts and 2 lists will be exported.');
  app.exportForm.target = 'list:l1';
  assert.equal(app.exportSummaryText(), '1 contact and 1 list will be exported.');
  app.listUuid = 'l2';
  app.openExport();
  assert.equal(app.exportForm.target, 'list:l2');
  app.onScopeChanged({ from: null, to: 'mine' });
  assert.equal(app.mineCount, 5);
});

test('the export summary is one translated sentence with translated plurals', () => {
  const catalog = {
    '%(contacts)s and %(lists)s will be exported.': 'À exporter : %(contacts)s et %(lists)s.',
  };
  const plurals = {
    '%(count)s contact': ['%(count)s contact', '%(count)s contacts'],
    '%(count)s list': ['%(count)s liste', '%(count)s listes'],
  };
  const ctx = load(null, {
    gettext: (msgid) => catalog[msgid] || msgid,
    // French puts 0 with 1 in the singular form.
    ngettext: (singular, plural, count) => plurals[singular][count <= 1 ? 0 : 1],
  });
  const app = ctx.peopleApp({});
  app.mineCount = 3;
  app.lists = [];
  app.exportForm.target = 'mine';
  assert.equal(app.exportSummaryText(), 'À exporter : 3 contacts et 0 liste.');
});

test('menu rows open the export dialog on their target instead of downloading', () => {
  const ctx = load();
  const app = ctx.peopleApp({ scope: 'mine' });
  let opened = 0;
  app.$refs = { exportDialog: { showModal: () => { opened += 1; }, close() {} } };
  app.ctxMenu = { open: true, type: 'person', data: { uuid: 'p1', name: 'Jane', scope: 'mine' } };
  app.ctxPersonAction({ id: 'export' });
  assert.equal(opened, 1);
  assert.equal(app.exportForm.target, 'person:p1');
  assert.equal(app.exportPerson.name, 'Jane');
  assert.deepEqual({ ...app.exportSummary() }, { contacts: 1, lists: 0 });
  assert.equal(app.exportHref(), '/api/v1/people/p1/download');
  app.ctxMenu = { open: true, type: 'list', data: { uuid: 'l1', name: 'Friends' } };
  app.ctxListAction('export');
  assert.equal(opened, 2);
  assert.equal(app.exportForm.target, 'list:l1');
  assert.equal(app.exportPerson, null);
  assert.equal(app.exportHref(), '/api/v1/people/lists/l1/download');
  assert.equal(typeof ctx.window.location, 'undefined');
});

test('runImport posts the file, shows the report and refreshes the sidebar', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const app = ctx.peopleApp({ scope: 'group:3' });
  app.groups = [{ id: 3, name: 'Team', person_count: 1 }];
  app.$refs = { importFile: { value: 'x' } };
  app.$ajax = () => Promise.resolve();
  app.resetImportForm();
  assert.equal(app.importForm.scope, 'group:3');
  app.importForm.file = { name: 'a.vcf' };
  const done = app.runImport();
  assert.equal(calls[0].url, '/api/v1/people/import');
  assert.equal(calls[0].opts.method, 'POST');
  calls[0].resolve({
    ok: true,
    json: () => Promise.resolve({ created: 2, updated: 1, lists: 1 }),
  });
  await new Promise((r) => setImmediate(r));
  // reloadLists is the second request.
  assert.equal(calls[1].url, '/api/v1/people/lists');
  calls[1].resolve({ ok: true, json: () => Promise.resolve([]) });
  await done;
  assert.deepEqual({ ...app.importResult }, { created: 2, updated: 1, lists: 1 });
  assert.equal(app.groups[0].person_count, 3);
  assert.equal(app.saving, false);
});

test('runImport surfaces the server error inside the dialog', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const app = ctx.peopleApp({});
  app.$refs = {};
  app.resetImportForm();
  app.importForm.file = { name: 'a.txt' };
  const done = app.runImport();
  calls[0].resolve({
    ok: false,
    json: () => Promise.resolve({ file: ['This is not a vCard file.'] }),
  });
  await done;
  assert.equal(app.importError, 'This is not a vCard file.');
  assert.equal(app.importResult, null);
});

// Collects what the page shows through AppAlert.
function shownAlerts() {
  const shown = [];
  return { shown, AppAlert: { show: ({ message }) => shown.push(message) } };
}

const refused = (status, body) => ({ ok: false, status, json: async () => body });

test('patch shows a refusal nested under an entry of a list', async () => {
  const { shown, AppAlert } = shownAlerts();
  const ctx = load(async () => refused(400, { emails: [{}, { value: ['Enter a valid email address.'] }] }), {
    AppAlert,
  });
  const panel = ctx.personPanel();
  panel.person = { uuid: 'p1', emails: [], display_name: 'A' };

  const updated = await panel.patch({ emails: [{ value: 'a@x.io' }, { value: 'nope' }] });

  assert.equal(updated, null);
  assert.deepStrictEqual(shown, ['Enter a valid email address.']);
});

test('createPerson shows what refused the contact, else its own words', async () => {
  const { shown, AppAlert } = shownAlerts();
  const answers = [
    refused(400, { group: ['This item does not exist or is out of your reach.'] }),
    refused(500, null),
  ];
  const ctx = load(async () => answers.shift(), { AppAlert });
  const app = ctx.peopleApp({});
  app.personForm = { name: 'Ada', email: '', scope: 'group:9' };

  await app.createPerson();
  await app.createPerson();

  assert.deepStrictEqual(shown, [
    'This item does not exist or is out of your reach.',
    'Could not create the contact.',
  ]);
  assert.equal(app.saving, false);
});

test('a refused delete or list change says why', async () => {
  const { shown, AppAlert } = shownAlerts();
  const answers = [
    refused(403, { detail: 'You do not have permission to perform this action.' }),
    refused(404, { detail: 'Not found.' }),
    refused(400, {}),
  ];
  const ctx = load(async () => answers.shift(), {
    AppAlert,
    AppDialog: { confirm: async () => true },
  });
  const app = ctx.peopleApp({});
  const panel = ctx.personPanel();
  panel.person = { uuid: 'p1' };
  panel.lists = [{ uuid: 'l1', member: false }];
  panel.listPick = 'l1';
  panel.$refs = { listPickDialog: { close() {} } };

  await app.deletePerson({ uuid: 'p1', name: 'Ada', scope: 'mine' });
  await panel.confirmAddToList();
  await panel.removeFromList('l1');

  assert.deepStrictEqual(shown, [
    'You do not have permission to perform this action.',
    'Not found.',
    'Could not remove from the list.',
  ]);
  assert.equal(panel.lists[0].member, false);
});

test('setScope clears the list filter and setList clears the scope', () => {
  const ctx = load();
  const app = ctx.peopleApp({ scope: 'mine', listUuid: 'abc' });
  app.$ajax = () => Promise.resolve();
  app.setScope('group:1');
  assert.equal(app.scope, 'group:1');
  assert.equal(app.listUuid, '');
  app.setList('xyz');
  assert.equal(app.listUuid, 'xyz');
  assert.equal(app.scope, '');
});

test('personPanel.can reads the action list', () => {
  const ctx = load();
  const panel = ctx.personPanel();
  panel.actions = [{ id: 'edit' }, { id: 'delete' }];
  assert.equal(panel.can('edit'), true);
  assert.equal(panel.can('move'), false);
});

// The regression a previous task fixed by hand: a PATCH reply must not
// clobber a local edit that happened while the request was in flight.
test('patch keeps an in-flight local edit when the reply lands after it', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const panel = ctx.personPanel();
  panel.person = { uuid: 'p1', emails: [{ value: 'a@x.io', type: 'home' }], display_name: 'A' };
  panel.actions = [{ id: 'edit' }];

  const patchPromise = panel.patch({ emails: panel.person.emails });
  // The click that started this PATCH already ran; the row it added must survive.
  panel.person.emails.push({ value: '', type: 'home' });
  calls[0].resolve({ ok: true, json: async () => ({ uuid: 'p1', emails: [{ value: 'a@x.io', type: 'home' }] }) });
  await patchPromise;

  assert.equal(panel.person.emails.length, 2);
});

test('patch adopts the reply when nothing changed locally in the meantime', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const panel = ctx.personPanel();
  panel.person = { uuid: 'p1', emails: [{ value: 'a@x.io', type: 'home' }], display_name: 'A' };
  panel.actions = [{ id: 'edit' }];

  const patchPromise = panel.patch({ emails: panel.person.emails });
  calls[0].resolve({ ok: true, json: async () => ({ uuid: 'p1', emails: [{ value: 'a@x.io', type: 'personal' }] }) });
  await patchPromise;

  assert.deepStrictEqual(panel.person.emails, [{ value: 'a@x.io', type: 'personal' }]);
});

// Isolates the generation counter from the "before" snapshot check: B's
// reply happens to put `emails` back to the same JSON it held when A's
// request went out, so the before-check alone would wrongly wave A's stale
// reply through. Only the generation mismatch (_patchGen[key] !== claim.gen)
// catches it.
test('a stale reply is dropped when a newer patch of the same key already landed', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const panel = ctx.personPanel();
  panel.person = { uuid: 'p1', emails: [{ value: 'a@x.io', type: 'home' }], display_name: 'A' };
  panel.actions = [{ id: 'edit' }];

  const first = panel.patch({ emails: [{ value: 'a-stale-request', type: 'home' }] }); // gen 1, resolves last
  const second = panel.patch({ emails: [{ value: 'b-new-request', type: 'home' }] }); // gen 2, resolves first

  // B's reply happens to restore the exact JSON `emails` held before A was sent.
  calls[1].resolve({ ok: true, json: async () => ({ uuid: 'p1', emails: [{ value: 'a@x.io', type: 'home' }] }) });
  await second;
  calls[0].resolve({ ok: true, json: async () => ({ uuid: 'p1', emails: [{ value: 'a-stale-reply', type: 'home' }] }) });
  await first;

  assert.deepStrictEqual(panel.person.emails, [{ value: 'a@x.io', type: 'home' }]);
});

test('the sidebar lists only the groups that hold contacts and follows moves', () => {
  const ctx = load();
  const app = ctx.peopleApp({});
  app.groups = [
    { id: 1, name: 'Design', person_count: 2 },
    { id: 2, name: 'Empty', person_count: 0 },
  ];
  assert.deepStrictEqual(Array.from(app.visibleGroups()).map((g) => g.name), ['Design']);
  app.onScopeChanged({ from: 'mine', to: 'group:2' });
  assert.deepStrictEqual(Array.from(app.visibleGroups()).map((g) => g.name), ['Design', 'Empty']);
  app.onScopeChanged({ from: 'group:1', to: 'group:1' });
  app.onScopeChanged({ from: 'group:1', to: null });
  app.onScopeChanged({ from: 'group:1', to: 'mine' });
  assert.deepStrictEqual(Array.from(app.visibleGroups()).map((g) => g.name), ['Empty']);
  // An unknown group is ignored rather than crashing the page.
  app.onScopeChanged({ from: 'group:99', to: 'group:98' });
});

test('the person context menu opens on the row and fills from the actions endpoint', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const app = ctx.peopleApp({});
  app.$nextTick = (fn) => fn();
  app.$el = { querySelector: () => null };
  const event = { preventDefault() {}, clientX: 40, clientY: 50 };
  app.openCtxMenu(event, 'person', { uuid: 'p1', name: 'Bob', scope: 'mine' });
  assert.equal(app.ctxMenu.open, true);
  assert.equal(app.ctxMenu.type, 'person');
  assert.equal(app.ctxMenu.actions, null);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/v1/people/available-actions');
  calls[0].resolve({ ok: true, json: async () => ({ p1: [{ id: 'edit' }, { id: 'delete' }] }) });
  await new Promise((r) => setTimeout(r, 0));
  assert.deepStrictEqual(Array.from(app.ctxMenu.actions).map((a) => a.id), ['edit', 'delete']);
  // The menu never lists `edit`: it is the gate of the inline fields.
  assert.deepStrictEqual(Array.from(app.ctxMenuRows()).map((a) => a.id), ['delete']);
});

test('a menu closed before its actions land ignores the late answer', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const app = ctx.peopleApp({});
  app.$nextTick = (fn) => fn();
  app.$el = { querySelector: () => null };
  const event = { preventDefault() {}, clientX: 0, clientY: 0 };
  app.openCtxMenu(event, 'person', { uuid: 'p1', name: 'Bob', scope: 'mine' });
  app.closeCtxMenu();
  calls[0].resolve({ ok: true, json: async () => ({ p1: [{ id: 'edit' }] }) });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(app.ctxMenu.open, false);
  assert.equal(app.ctxMenu.actions, null);
});

test('a list context menu needs no request and routes rename and delete', () => {
  const ctx = load();
  const app = ctx.peopleApp({});
  app.$nextTick = (fn) => fn();
  app.$el = { querySelector: () => null };
  const calls = [];
  app.renameList = (list) => calls.push(['rename', list.uuid]);
  app.deleteList = (list) => calls.push(['delete', list.uuid]);
  app.openCtxMenu({ preventDefault() {}, clientX: 0, clientY: 0 }, 'list', { uuid: 'l1', name: 'Family' });
  assert.deepStrictEqual(Array.from(app.ctxMenu.actions), []);
  app.ctxListAction('rename');
  assert.equal(app.ctxMenu.open, false);
  app.openCtxMenu({ preventDefault() {}, clientX: 0, clientY: 0 }, 'list', { uuid: 'l1', name: 'Family' });
  app.ctxListAction('delete');
  assert.deepStrictEqual(calls, [['rename', 'l1'], ['delete', 'l1']]);
});

test('a QR image failure says too large only when the server answered 409', async () => {
  const cases = [
    [() => Promise.resolve({ status: 409 }), 'too_large'],
    [() => Promise.resolve({ status: 500 }), 'failed'],
    [() => Promise.resolve({ status: 403 }), 'failed'],
    [() => Promise.reject(new Error('offline')), 'failed'],
  ];
  for (const [fetchImpl, expected] of cases) {
    const requested = [];
    const ctx = load((url) => {
      requested.push(url);
      return fetchImpl();
    });
    const app = ctx.peopleApp({});
    app.$refs = { qrDialog: { showModal() {} } };
    app.openQrCode({ uuid: 'abc', name: 'Alice' });
    assert.equal(app.qrError, '');
    await app.qrLoadFailed();
    assert.equal(app.qrError, expected);
    assert.deepEqual(requested, ['/api/v1/people/abc/qrcode']);
  }
});

test('opening a contact from the list pushes, switching to another replaces', () => {
  const nav = navStub();
  const ctx = load(undefined, { navHistory: nav });
  const app = ctx.peopleApp({ query: 'bo' });
  const panels = [];
  app.$ajax = (url) => {
    panels.push(url);
    return Promise.resolve();
  };
  app.openPerson('p1');
  app.openPerson('p2');
  assert.deepEqual(
    nav.writes.map((w) => [w[0], w[1]]),
    [
      ['push', '/people?q=bo&person=p1'],
      ['replace', '/people?q=bo&person=p2'],
    ]
  );
  assert.deepEqual(panels, ['/people/p1/panel', '/people/p2/panel']);
});

test('closing the panel returns to the list instead of adding an entry', () => {
  const nav = navStub();
  const ctx = load(undefined, { navHistory: nav });
  const app = ctx.peopleApp({ scope: 'mine', initialPerson: 'p1' });
  app.$ajax = () => Promise.resolve();
  app.closePanel();
  assert.deepEqual(nav.writes, [['returnTo', '/people?scope=mine']]);
  assert.equal(app.panelOpen, false);
  assert.equal(app.current, '');
});

test('a deep link loads its contact without writing history', () => {
  const nav = navStub();
  const ctx = load(undefined, { navHistory: nav, location: { search: '?person=p1' } });
  const app = ctx.peopleApp({ initialPerson: 'p1' });
  const panels = [];
  app.$ajax = (url) => {
    panels.push(url);
    return Promise.resolve();
  };
  app.init();
  assert.deepEqual(nav.writes, []);
  assert.deepEqual(panels, ['/people/p1/panel']);
});

test('filters rewrite the entry on screen', () => {
  const nav = navStub();
  const ctx = load(undefined, { navHistory: nav });
  const app = ctx.peopleApp({});
  app.$ajax = () => Promise.resolve();
  app.query = 'al';
  app.refreshList();
  app.setScope('mine');
  assert.deepEqual(
    nav.writes.map((w) => w[0]),
    ['replace', 'replace']
  );
});

// The list on screen, as the swap reads it: how many rows, scrolled how far.
function listOnScreen(rows, scrollTop = 0) {
  const listeners = {};
  return {
    scrollTop,
    querySelectorAll: () => ({ length: rows }),
    addEventListener: (name, listener) => { listeners[name] = listener; },
    merge() { listeners['ajax:merge']?.(); },
  };
}

test('an edit asks for the rows on screen again and stays where it was', async () => {
  let list = listOnScreen(350, 9000);
  const ctx = load(undefined, {
    document: { getElementById: (id) => (id === 'person-list' ? list : null) },
    location: { search: '' },
  });
  const app = ctx.peopleApp({ sort: 'name' });
  const urls = [];
  app.$ajax = async (url) => {
    urls.push(url);
    // Scrolled on while the answer was on its way.
    list.scrollTop += 500;
    list.merge();
    list = listOnScreen(350);
  };
  app.init();

  await app.refreshList();
  assert.equal(urls.at(-1), '/people?sort=name&rows=350');
  assert.equal(list.scrollTop, 9500);

  // Another listing starts over, and is then the one on screen.
  app.query = 'al';
  await app.refreshList();
  assert.equal(urls.at(-1), '/people?q=al&sort=name');
  assert.equal(list.scrollTop, 0);
  await app.swapList();
  assert.equal(urls.at(-1), '/people?q=al&sort=name&rows=350');
});

function sentinel({ ajax, observers = [], alerts = [], connected = true } = {}) {
  const ctx = load(undefined, {
    gettext: (s) => s,
    AppAlert: { show: ({ message }) => alerts.push(message) },
    IntersectionObserver: class {
      constructor(callback, options) {
        Object.assign(this, { callback, options, watching: null });
        observers.push(this);
      }

      observe(el) { this.watching = el; }

      disconnect() { this.watching = null; }
    },
  });
  const component = ctx.personListSentinel('/people?offset=100');
  component.$el = { isConnected: connected, closest: (selector) => ({ selector }) };
  component.$ajax = ajax;
  return component;
}

test('the sentinel appends the next page once as it scrolls near', async () => {
  const observers = [];
  const calls = [];
  let answer;
  const component = sentinel({
    observers,
    ajax: (url, options) => {
      calls.push([url, Array.from(options.targets), options.focus]);
      return new Promise((resolve) => { answer = resolve; });
    },
  });
  component.init();
  const [observer] = observers;
  assert.equal(observer.watching, component.$el);
  // The margin only reaches past the fold of the element that scrolls.
  assert.equal(observer.options.root.selector, '#person-list');

  observer.callback([{ isIntersecting: false }]);
  assert.equal(calls.length, 0);
  observer.callback([{ isIntersecting: true }]);
  observer.callback([{ isIntersecting: true }]);
  assert.deepEqual(calls, [['/people?offset=100', ['person-rows', 'person-more'], false]]);
  assert.equal(component.loading, true);
  answer();
  await new Promise(setImmediate);
  assert.equal(component.loading, false);

  component.destroy();
  assert.equal(observer.watching, null);
});

test('no page is asked for while the list is being refreshed', async () => {
  let calls = 0;
  const component = sentinel({ ajax: async () => { calls += 1; } });
  // Alpine hands the sentinel the properties of the page around it.
  component.refreshes = 1;
  await component.load();
  assert.equal(calls, 0);
  component.refreshes = 0;
  await component.load();
  assert.equal(calls, 1);
});

test('a refresh is over whether it succeeds or fails', async () => {
  const app = load().peopleApp({});
  let settle;
  app.$ajax = () => new Promise((resolve, reject) => { settle = { resolve, reject }; });

  const refreshed = app.swapList();
  assert.equal(app.refreshes, 1);
  settle.resolve();
  await refreshed;
  assert.equal(app.refreshes, 0);

  const failed = app.swapList();
  assert.equal(app.refreshes, 1);
  settle.reject(new Error('offline'));
  await assert.rejects(failed);
  assert.equal(app.refreshes, 0);
});

test('a page that failed to load says so and can be asked for again', async () => {
  let calls = 0;
  const alerts = [];
  const component = sentinel({
    alerts,
    ajax: () => {
      calls += 1;
      return Promise.reject(new Error('500'));
    },
  });
  await component.load();
  assert.equal(component.loading, false);
  assert.deepEqual(alerts, ['Could not load more contacts.']);
  await component.load();
  assert.equal(calls, 2);
});

test('a page that failed for a list no longer shown stays quiet', async () => {
  const alerts = [];
  const component = sentinel({
    alerts,
    connected: false,
    ajax: () => Promise.reject(new Error('500')),
  });
  await component.load();
  assert.deepEqual(alerts, []);
});

test('a page sent from the top takes the place of the rows shown', () => {
  const app = load().peopleApp({});
  const cleared = [];
  const target = { replaceChildren: () => cleared.push(true) };
  const content = (fromTop) => ({ hasAttribute: (name) => fromTop && name === 'data-from-top' });
  app.mergeRows({ target, detail: { content: content(false) } });
  assert.equal(cleared.length, 0);
  app.mergeRows({ target, detail: { content: content(true) } });
  assert.equal(cleared.length, 1);
});

function restoreEvent(stale) {
  const event = { detail: { state: {}, stale }, prevented: false };
  event.preventDefault = () => {
    event.prevented = true;
  };
  return event;
}

const BOB = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';
const EVE = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c';

test('a restore follows the URL and never writes history', () => {
  const nav = navStub();
  const location = { search: `?q=al&person=${EVE}` };
  const ctx = load(undefined, { navHistory: nav, location });
  const app = ctx.peopleApp({ query: 'al', initialPerson: BOB });
  const swaps = [];
  app.$ajax = (url, opts) => {
    swaps.push([url, opts.target]);
    return Promise.resolve();
  };

  const toOther = restoreEvent(false);
  app.onRestore(toOther);
  assert.equal(app.current, EVE);
  assert.equal(app.panelOpen, true);
  assert.deepEqual(swaps, [[`/people/${EVE}/panel`, 'person-panel']]);
  assert.equal(toOther.prevented, false);

  location.search = '?q=al';
  app.onRestore(restoreEvent(false));
  assert.equal(app.panelOpen, false);
  assert.equal(app.current, '');
  assert.equal(swaps.length, 1);

  location.search = '?q=bob';
  app.onRestore(restoreEvent(false));
  assert.equal(app.query, 'bob');
  assert.deepEqual(swaps[1], ['/people?q=bob', 'person-list']);

  assert.deepEqual(nav.writes, []);
});

test('a stale restore refreshes the list and the panel in place', () => {
  const nav = navStub();
  const location = { search: `?person=${BOB}` };
  const ctx = load(undefined, { navHistory: nav, location });
  const app = ctx.peopleApp({ initialPerson: BOB });
  const swaps = [];
  app.$ajax = (url) => {
    swaps.push(url);
    return Promise.resolve();
  };
  const event = restoreEvent(true);
  app.onRestore(event);
  assert.equal(event.prevented, true);
  assert.deepEqual(swaps, ['/people', `/people/${BOB}/panel`]);
  assert.deepEqual(nav.writes, []);
});

test('a restore loads no panel for a person that is not a uuid', () => {
  const location = { search: `?person=${encodeURIComponent('../elsewhere?x=')}` };
  const ctx = load(undefined, { location });
  const app = ctx.peopleApp({ initialPerson: BOB });
  const swaps = [];
  app.$ajax = (url) => {
    swaps.push(url);
    return Promise.resolve();
  };
  app.onRestore(restoreEvent(false));
  assert.deepEqual(swaps, []);
  assert.equal(app.panelOpen, false);
});

test('a new order rewrites the address bar without a sort to override it', () => {
  const nav = navStub();
  const ctx = load(undefined, {
    navHistory: nav,
    saveUserSetting: () => Promise.resolve(),
  });
  const app = ctx.peopleApp({ sort: 'recently_added', scope: 'mine' });
  const fragments = [];
  app.$ajax = (url) => fragments.push(url);
  app.setSort('name');
  assert.deepEqual(nav.writes.map((w) => w.slice(0, 2)), [['replace', '/people?scope=mine']]);
  assert.deepEqual(fragments, ['/people?scope=mine&sort=name']);
});

test('quick order changes are saved one after the other', async () => {
  const saves = [];
  const ctx = load(undefined, {
    saveUserSetting: (module, key, value) =>
      new Promise((resolve) => saves.push({ value, resolve })),
  });
  const app = ctx.peopleApp({});
  app.$ajax = () => Promise.resolve();
  app.setSort('recently_added');
  const last = app.setSort('most_contacted');
  await Promise.resolve();
  assert.deepEqual(saves.map((s) => s.value), ['recently_added']);
  saves[0].resolve();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(saves.map((s) => s.value), ['recently_added', 'most_contacted']);
  saves[1].resolve();
  await last;
});

const EMAIL_ACTION = {
  id: 'write_email',
  label: 'Write an email',
  icon: 'mail',
  targets: [
    { url: '/mail?compose=a', label: 'a@x.io', hint: 'Work', kind: 'emails', entry: { value: 'a@x.io' } },
    { url: '/mail?compose=b', label: 'b@x.io', hint: 'Home', kind: 'emails', entry: { value: 'b@x.io' } },
  ],
};

test('an action with several links lists them in the menu instead of running', () => {
  const ctx = load();
  const app = ctx.peopleApp({});
  app.ctxMenu = { open: true, type: 'person', data: { uuid: 'p1' }, actions: [EMAIL_ACTION], picking: null };
  assert.equal(app.ctxMenuTargets().length, 0);
  app.ctxPersonAction(EMAIL_ACTION);
  assert.equal(app.ctxMenu.open, true);
  assert.deepEqual(Array.from(app.ctxMenuTargets()).map((t) => t.label), ['a@x.io', 'b@x.io']);
  app.closeCtxMenu();
  assert.equal(app.ctxMenuTargets().length, 0);
});

test('a card button opens the menu under itself, on the links of its action', () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const app = ctx.peopleApp({});
  const event = { currentTarget: { getBoundingClientRect: () => ({ left: 10, bottom: 40 }) } };
  app.openTargetMenu(event, { uuid: 'p1', name: 'Bob' }, EMAIL_ACTION);
  assert.equal(calls.length, 0);
  assert.deepEqual([app.ctxMenu.open, app.ctxMenu.x, app.ctxMenu.y], [true, 10, 44]);
  assert.equal(app.ctxMenuTargets().length, 2);
});

test('an entry links to its own target, and to none while it differs from the saved one', () => {
  const ctx = load();
  const panel = ctx.personPanel();
  const entry = { value: 'b@x.io', type: 'home' };
  panel.person = { uuid: 'p1', emails: [{ value: 'a@x.io', type: 'work' }, entry] };
  panel.actions = [EMAIL_ACTION, { id: 'edit', targets: [] }];
  assert.deepEqual(Array.from(panel.entryLinks('emails', entry)).map((l) => l.url), ['/mail?compose=b']);
  assert.equal(panel.entryLinks('phones', entry).length, 0);
  entry.value = 'new@x.io';
  assert.equal(panel.entryLinks('emails', entry).length, 0);
  assert.deepEqual(Array.from(panel.linkActions()).map((a) => a.id), ['write_email']);
});

test('a card button drops the links of the details that changed, and keeps its place', () => {
  const panel = load().personPanel();
  panel.person = { uuid: 'p1', emails: [{ value: 'a@x.io', type: 'work' }, { value: 'b@x.io', type: 'home' }] };
  const chat = { id: 'send_message', targets: [{ url: '/chat', label: 'Bob', kind: '', entry: null }] };
  panel.actions = [EMAIL_ACTION, chat];
  const shown = () => Array.from(panel.linkActions(), (a) => [a.id, a.several, a.targets.length]);
  assert.deepEqual(shown(), [['write_email', true, 2], ['send_message', false, 1]]);
  panel.person.emails[0].value = 'new@x.io';
  assert.deepEqual(shown(), [['write_email', true, 1], ['send_message', false, 1]]);
  panel.person.emails = [];
  assert.deepEqual(shown(), [['write_email', true, 0], ['send_message', false, 1]]);
});

test('a number links from the entry of its own type', () => {
  const panel = load().personPanel();
  panel.actions = [{
    id: 'call', targets: [{ url: 'tel:01', kind: 'phones', entry: { value: '01', type: 'work' } }],
  }];
  assert.equal(panel.entryLinks('phones', { value: '01', type: 'work' }).length, 1);
  assert.equal(panel.entryLinks('phones', { value: '01', type: 'fax' }).length, 0);
});

test('a picker left open follows the links read after a save, or closes', () => {
  const app = load().peopleApp({});
  const event = { currentTarget: { getBoundingClientRect: () => ({ left: 0, bottom: 0 }) } };
  const open = () => app.openTargetMenu(event, { uuid: 'p1', name: 'Bob' }, EMAIL_ACTION);
  const saved = { ...EMAIL_ACTION, targets: [{ ...EMAIL_ACTION.targets[0], label: 'new@x.io' }] };
  open();
  app.syncCtxMenu('p2', null);
  assert.equal(app.ctxMenuTargets().length, 2);
  app.syncCtxMenu('p1', [saved]);
  assert.deepEqual(Array.from(app.ctxMenuTargets(), (t) => t.label), ['new@x.io']);
  app.syncCtxMenu('p1', [{ id: 'edit', targets: [] }]);
  assert.equal(app.ctxMenu.open, false);
  open();
  app.syncCtxMenu('p1', null);
  assert.equal(app.ctxMenu.open, false);
});

test('saving an entry asks again what the contact offers', async () => {
  const { impl, calls } = deferredFetch();
  const ctx = load(impl);
  const panel = ctx.personPanel();
  panel.person = { uuid: 'p1', phones: [{ value: '06', type: 'cell' }] };
  panel.syncCtxMenu = () => {};
  panel.actions = [{ id: 'edit', targets: [] }];
  panel.saveEntries('phones');
  calls[0].resolve({ ok: true, json: async () => ({ phones: panel.person.phones }) });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(calls[1].url, '/api/v1/people/available-actions');
  calls[1].resolve({ ok: true, json: async () => ({ p1: [{ id: 'edit', targets: [] }, { id: 'call', targets: [] }] }) });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(panel.can('call'), true);
});

test('a refused refresh keeps the actions the card already has', async () => {
  const ctx = load(() => Promise.resolve({ ok: false }));
  const panel = ctx.personPanel();
  panel.syncCtxMenu = () => {};
  panel.actions = [{ id: 'edit', targets: [] }];
  await panel.refreshActions();
  assert.equal(panel.can('edit'), true);
});

test('only another site opens in a tab of its own', () => {
  const { linkFrame } = load().peopleHelpers;
  assert.equal(linkFrame('https://www.openstreetmap.org/search?query=x'), '_blank');
  assert.equal(linkFrame('/mail?compose=x'), null);
  assert.equal(linkFrame('tel:+33'), null);
});
