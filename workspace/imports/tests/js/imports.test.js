const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

// What the page embeds with |json_script, as the imports view builds it.
const PAGE_DATA = {
  'import-types-data': [
    { type: 'files', name: 'Files', description: 'Folders and files, with their dates.' },
    { type: 'contacts', name: 'Contacts', description: 'Address books, with their contact groups as lists.' },
  ],
  'import-job-statuses-data': [
    { value: 'pending', label: 'pending', active: true },
    { value: 'running', label: 'running', active: true },
    { value: 'completed', label: 'completed', active: false },
    { value: 'failed', label: 'failed', active: false },
    { value: 'cancelled', label: 'cancelled', active: false },
  ],
  'import-conflict-policies-data': [
    { value: 'rename', label: 'Keep both (rename the imported one)', summary: 'keep both' },
  ],
};

function app(fetchStub, extraGlobals = {}) {
  // base.html loads the reader of refused requests on every page.
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/imports/ui/static/imports/ui/js/imports.js',
  ], {
    document: {
      getElementById: (id) => (id in PAGE_DATA ? { textContent: JSON.stringify(PAGE_DATA[id]) } : null),
      addEventListener: () => {},
    },
    getCSRFToken: () => 'x',
    formatFileSize: (b) => `${b} B`,
    fetch: fetchStub || (() => Promise.reject(new Error('no network in tests'))),
    ...extraGlobals,
  });
  const component = ctx.importsApp();
  component.$nextTick = (fn) => fn();
  return { ctx, component };
}

test('progress shows what the server measured: the job fraction, the type counters', () => {
  const { component } = app();
  const job = { status: 'running', progress: 0.5, stats: { files: { done: 5, total: 10, phase: 'copying' }, contacts: null } };
  const p = component.progress(job);
  assert.equal(p.done, 5);
  assert.equal(p.total, 10);
  assert.equal(p.pct, 50);
  assert.equal(p.determinate, true);
  assert.equal(component.phaseLabel(job), 'Copying… 5 / 10');
});

test('a completed job is 100%', () => {
  const { component } = app();
  assert.equal(component.progress({ status: 'completed', progress: 1, stats: { files: null } }).pct, 100);
});

test('summary lists the non-zero counters', () => {
  const { component } = app();
  const job = { status: 'completed', stats: { files: { files: 2, failed: 1, bytes: 2048 } } };
  assert.equal(component.summary(job), '2 imported · 1 failed · 2048 B');
});

test('browse crumbs split the remote path', () => {
  const { component } = app();
  component.browse.path = '/Documents/2024';
  const crumbs = Array.from(component.browseCrumbs()).map((c) => ({ ...c }));
  assert.deepStrictEqual(crumbs, [
    { label: 'Root', path: '/' },
    { label: 'Documents', path: '/Documents' },
    { label: '2024', path: '/Documents/2024' },
  ]);
});

test('errorMessage flattens DRF payloads', () => {
  const { ctx } = app();
  assert.equal(ctx.errorMessage({ detail: 'nope' }, 'x'), 'nope');
  assert.equal(ctx.errorMessage({ base_url: ['Enter a valid URL.'] }, 'x'), 'base_url: Enter a valid URL.');
  assert.equal(ctx.errorMessage({ options: { files: { on_conflict: ['bad'] } } }, 'x'), 'options.files.on_conflict: bad');
  assert.equal(ctx.errorMessage(null, 'fallback'), 'fallback');
});

test('refreshJob inserts an unknown job and updates a known one in place', async () => {
  const calls = [];
  const fetchStub = (url) => {
    calls.push(url);
    const uuid = url.split('/').pop();
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ uuid, status: 'completed' }) });
  };
  const { component } = app(fetchStub);
  component.jobs = [{ uuid: 'a', status: 'running' }, { uuid: 'b', status: 'running' }];
  await component.onJobEvent({ uuid: 'b' });
  assert.deepStrictEqual(component.jobs.map((j) => `${j.uuid}:${j.status}`), ['a:running', 'b:completed']);
  await component.onJobEvent({ uuid: 'c' });
  assert.deepStrictEqual(component.jobs.map((j) => j.uuid), ['c', 'a', 'b']);
  assert.deepStrictEqual(calls, ['/api/v1/imports/jobs/b', '/api/v1/imports/jobs/c']);
});

test('wizard types come from the selected connection provider', () => {
  const { component } = app();
  component.providers = [{ slug: 'fake', types: ['files', 'photos'] }];
  component.wizard.connection = { provider: { slug: 'fake', name: 'Fake' } };
  const types = Array.from(component.wizardTypes()).map((t) => ({ ...t }));
  assert.deepStrictEqual(types.map((t) => t.type), ['files', 'photos']);
  assert.equal(types[0].name, 'Files');
  assert.equal(types[1].name, 'photos');
  component.toggleType('photos');
  assert.deepStrictEqual(Array.from(component.wizard.types), ['files', 'photos']);
  component.toggleType('files');
  assert.deepStrictEqual(Array.from(component.wizard.types), ['photos']);
});

test('wizard types put files before contacts regardless of provider order', () => {
  const { component } = app();
  component.providers = [{ slug: 'fake', types: ['contacts', 'files', 'photos'] }];
  component.wizard.connection = { provider: { slug: 'fake', name: 'Fake' } };
  const types = Array.from(component.wizardTypes()).map((t) => t.type);
  assert.deepStrictEqual(types, ['files', 'contacts', 'photos']);
});

test('editing a connection only sends the fields that changed', () => {
  const { ctx } = app();
  const original = { name: 'Old', base_url: 'https://a', username: 'me' };
  assert.deepStrictEqual(
    { ...ctx.connectionChanges(original, { name: 'New', base_url: 'https://a', username: 'me', secret: '' }) },
    { name: 'New' },
  );
  assert.deepStrictEqual(
    { ...ctx.connectionChanges(original, { name: 'Old', base_url: 'https://b', username: 'me', secret: 'pw' }) },
    { base_url: 'https://b', secret: 'pw' },
  );
});

test('a requested stop shows as stopping until the worker ends the job', () => {
  const { component } = app();
  const job = { status: 'running', cancel_requested_at: '2026-08-19T10:00:00Z', stats: { files: { total_files: 10, files: 3, phase: 'copying' } } };
  assert.equal(component.isStopping(job), true);
  assert.match(component.phaseLabel(job), /^Stopping/);
  assert.equal(component.isStopping({ status: 'cancelled', cancel_requested_at: '2026-08-19T10:00:00Z' }), false);
  assert.equal(component.isStopping({ status: 'running', cancel_requested_at: null }), false);
});

test('the bar is indeterminate while the server cannot tell how far the job is', () => {
  const { component } = app();
  const listing = { status: 'running', progress: null, stats: { files: { phase: 'listing', done: 398, total: 400 } } };
  assert.equal(component.progress(listing).determinate, false);
  const copying = { status: 'running', progress: 0.995, stats: { files: { phase: 'copying', done: 398, total: 400 } } };
  assert.equal(component.progress(copying).determinate, true);
  assert.equal(component.progress(copying).pct, 100);
  assert.equal(component.progress({ status: 'pending', progress: null, stats: {} }).determinate, false);
  // A job that has not moved yet is at zero, which is a known point.
  assert.equal(component.progress({ status: 'running', progress: 0, stats: {} }).determinate, true);
});

test('a retry response does not duplicate a card an SSE refetch already inserted', async () => {
  const fetchStub = (url, opts) => {
    if (opts && opts.method === 'POST') {
      return Promise.resolve({ ok: true, status: 202, json: async () => ({ uuid: 'new', status: 'pending', stats: {} }) });
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ uuid: 'new', status: 'completed', stats: {} }) });
  };
  const { ctx, component } = app(fetchStub);
  ctx.AppAlert = { success() {}, error() {} };
  component.jobs = [{ uuid: 'old', status: 'failed' }];
  // The SSE event beat the retry response: the new job is already listed.
  await component.onJobEvent({ uuid: 'new' });
  await component.retryJob({ uuid: 'old' });
  assert.deepStrictEqual(component.jobs.map((j) => j.uuid), ['new', 'old']);
  assert.equal(component.jobs[0].status, 'completed');
});

test('the numbers follow the type the job is working on, the bar the whole job', () => {
  const { component } = app();
  const job = {
    status: 'running',
    progress: 0.75,
    types: ['files', 'contacts'],
    stats: {
      files: { phase: 'done', done: 3, total: 3 },
      contacts: { phase: 'importing', done: 5, total: 10 },
    },
  };
  const p = component.progress(job);
  assert.equal(p.type, 'contacts');
  assert.equal(p.done, 5);
  assert.equal(p.pct, 75);
  assert.equal(component.phaseLabel(job), 'Importing contacts… 5 / 10');
  job.stats.contacts.phase = 'listing';
  assert.equal(component.phaseLabel(job), 'Listing the address books… 10 contacts found');
});

test('summary names each type unless the job only moved files', () => {
  const { component } = app();
  assert.equal(
    component.summary({
      status: 'completed',
      types: ['files', 'contacts'],
      stats: { files: { files: 2 }, contacts: { created: 3, updated: 1, lists: 2 } },
    }),
    'Files: 2 imported / Contacts: 3 added · 1 updated · 2 lists',
  );
  assert.equal(
    component.summary({ status: 'completed', types: ['contacts'], stats: { files: null, contacts: { updated: 1, unchanged: 4 } } }),
    'Contacts: 1 updated · 4 unchanged',
  );
});

test('failedCount adds up every type, started or not', () => {
  const { component } = app();
  assert.equal(component.failedCount({ stats: { files: { failed: 2 }, contacts: { failed: 1 } } }), 3);
  assert.equal(component.failedCount({ stats: { files: { failed: 2 }, contacts: null } }), 2);
  assert.equal(component.failedCount({ stats: {} }), 0);
});

test('bookSummary and targetLabel read the job and the groups', () => {
  const { component } = app();
  component.groups = [{ id: 4, name: 'Team' }];
  assert.equal(component.bookSummary({ options: { contacts: { books: [{ remote_id: '/a' }] } } }), '1 address book');
  assert.equal(
    component.bookSummary({ options: { contacts: { books: [{ remote_id: '/a' }, { remote_id: '/b' }] } } }),
    '2 address books',
  );
  assert.equal(component.bookSummary({ options: { files: {}, contacts: null } }), '0 address books');
  assert.equal(component.targetLabel('mine'), 'My contacts');
  assert.equal(component.targetLabel('group:4'), 'Team');
});

test('the address books step needs at least one book picked', () => {
  const { component } = app();
  component.wizard.step = 3;
  component.wizard.types = ['contacts'];
  component.wizard.options.contacts.books = [{ remote_id: '/a', name: 'A', selected: false, target: 'mine' }];
  assert.equal(component.canContinue(), false);
  component.wizard.options.contacts.books[0].selected = true;
  assert.equal(component.canContinue(), true);
});

test('loadAddressBooks picks every book into my contacts', async () => {
  const calls = [];
  const fetchStub = (url) => {
    calls.push(url);
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => [{ remote_id: '/contacts', name: 'Contacts', description: '' }],
    });
  };
  const { component } = app(fetchStub);
  component.wizard.connection = { uuid: 'c1' };
  await component.loadAddressBooks();
  assert.deepStrictEqual(calls, ['/api/v1/imports/connections/c1/address-books']);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(component.wizard.options.contacts.books)), [
    { remote_id: '/contacts', name: 'Contacts', description: '', selected: true, target: 'mine' },
  ]);
  // Coming back to the step keeps the choices instead of listing again.
  await component.loadAddressBooks();
  assert.equal(calls.length, 1);
});

test('launchBody sends the picked address books, each with its group, and only the chosen types', () => {
  const { component } = app();
  component.wizard.connection = { uuid: 'c1' };
  component.wizard.types = ['contacts'];
  component.wizard.options.contacts.books = [
    { remote_id: '/contacts', name: 'Contacts', selected: true, target: 'mine' },
    { remote_id: '/old', name: 'Old', selected: false, target: 'mine' },
    { remote_id: '/team', name: 'Team', selected: true, target: 'group:4' },
  ];
  assert.deepStrictEqual(JSON.parse(JSON.stringify(component.launchBody())), {
    connection: 'c1',
    types: ['contacts'],
    options: {
      contacts: { books: [{ remote_id: '/contacts', group: null }, { remote_id: '/team', group: 4 }] },
    },
  });
});

test('a remote folder is listed and entered by its path, whatever id the server gave it', async () => {
  const calls = [];
  const fetchStub = (url) => {
    calls.push(url);
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => [
        { remote_id: '12', path: '/Photos/2024/', name: '2024', is_dir: true },
        { remote_id: '13', path: '/Photos/a.jpg', name: 'a.jpg', is_dir: false },
      ],
    });
  };
  const { component } = app(fetchStub);
  component.wizard.connection = { uuid: 'c1' };
  await component.loadBrowse('/Photos');
  assert.equal(component.browse.path, '/Photos');
  assert.equal(component.browse.entries.length, 2);
  component.browseInto(component.browse.entries[1]);
  await component.browseInto(component.browse.entries[0]);
  await Promise.resolve();
  assert.deepStrictEqual(calls, [
    '/api/v1/imports/connections/c1/entries?path=%2FPhotos',
    '/api/v1/imports/connections/c1/entries?path=%2FPhotos%2F2024',
  ]);
});

test('the error report reads the failed entries and their total', async () => {
  const calls = [];
  const fetchStub = (url) => {
    calls.push(url);
    return Promise.resolve({
      ok: true,
      status: 200,
      headers: { get: (name) => (name === 'X-Total-Count' ? '412' : null) },
      json: async () => [{ uuid: 'i1', remote_id: '/bad', error: 'gone' }],
    });
  };
  const { component } = app(fetchStub);
  component.$refs = { errorsDialog: { showModal() {} } };
  await component.showErrors({ uuid: 'j1' });
  assert.deepStrictEqual(calls, ['/api/v1/imports/jobs/j1/items?status=failed&limit=200&count=true']);
  assert.equal(component.errorsDialog.items.length, 1);
  assert.equal(component.errorsDialog.count, 412);
});

test('a check the remote fails is read on the connection, not in the status', async () => {
  const alerts = [];
  const answers = [
    { uuid: 'c1', name: 'Cloud', last_error: 'bad secret' },
    { uuid: 'c1', name: 'Cloud', last_error: '' },
  ];
  const fetchStub = () => Promise.resolve({ ok: true, status: 200, json: async () => answers.shift() });
  const { component } = app(fetchStub, {
    AppAlert: { success: (m) => alerts.push(['success', m]), error: (m) => alerts.push(['error', m]) },
  });
  component.connections = [{ uuid: 'c1', name: 'Cloud', last_error: '' }];
  await component.testConnection(component.connections[0]);
  assert.equal(component.connections[0].last_error, 'bad secret');
  await component.testConnection(component.connections[0]);
  assert.equal(component.connections[0].last_error, '');
  assert.deepStrictEqual(alerts, [['error', 'bad secret'], ['success', 'Cloud is reachable.']]);
});

test('favorites and tags the remote could not give are reported beside the summary', () => {
  const { component } = app();
  const failed = { status: 'completed', stats: { files: { files: 2, metadata_error: 'The server refused.' } } };
  const clean = { status: 'completed', stats: { files: { files: 2 } } };
  assert.equal(component.metadataError(failed), 'Favorites and tags were not imported: The server refused.');
  assert.equal(component.metadataError(clean), '');
});

test('status and conflict labels come from the page, unknown values as sent', () => {
  const { component } = app();
  assert.equal(component.statusLabel('running'), 'running');
  assert.equal(component.statusLabel('paused'), 'paused');
  assert.equal(component.conflictLabel('rename'), 'keep both');
  assert.equal(component.conflictLabel('merge'), 'merge');
  assert.equal(component.isActive({ status: 'pending' }), true);
  assert.equal(component.isActive({ status: 'failed' }), false);
  assert.equal(component.isActive({ status: 'paused' }), false);
});

const OFFLINE = Symbol('offline');

// A page with a Nextcloud-like provider offering the sign-in flow, a scripted
// API, a fake tab and timers the test fires by hand.
function signInApp(answers) {
  const requests = [];
  const timers = [];
  const tabs = [];
  const alerts = [];
  const fetchStub = (url, options) => {
    const method = (options && options.method) || 'GET';
    requests.push(`${method} ${url}`);
    const answer = answers.shift();
    // OFFLINE: no answer at all; a promise: an answer the test releases later.
    if (answer === OFFLINE) return Promise.reject(new TypeError('Failed to fetch'));
    const respond = ([status, data]) => ({ ok: status < 400, status, json: async () => data });
    return answer instanceof Promise ? answer.then(respond) : Promise.resolve(respond(answer));
  };
  const { component } = app(fetchStub, {
    open: () => {
      const tab = { opener: 'page', location: { href: '' }, closed: false, close() { this.closed = true; } };
      tabs.push(tab);
      return tab;
    },
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
    AppAlert: { success: (message) => alerts.push(message) },
  });
  component.providers = [
    { slug: 'nextcloud', name: 'Nextcloud', auth: 'credentials', has_login_flow: true },
    { slug: 'webdav', name: 'WebDAV', auth: 'credentials', has_login_flow: false },
  ];
  let open = true;
  component.$refs = {
    connectionDialog: { showModal() { open = true; }, close() { open = false; component.onConnectionDialogClosed(); } },
    wizardDialog: { open: false },
  };
  component.openConnectionDialog();
  component.connForm.name = 'Old cloud';
  component.connForm.base_url = 'https://cloud.example.org';
  return { component, requests, timers, tabs, alerts, isOpen: () => open };
}

const PENDING = { uuid: 'f1', status: 'pending', login_url: 'https://cloud.example.org/login/v2/flow/x', error: '', connection: null };

test('a provider with a sign-in flow starts in sign-in mode, others ask for a password', () => {
  const { component } = signInApp([]);
  assert.equal(component.connForm.provider, 'nextcloud');
  assert.equal(component.signingIn(), true);
  assert.equal(component.connectionSubmitLabel(), 'Sign in with Nextcloud');

  component.connForm.provider = 'webdav';
  component.onProviderChange();
  assert.equal(component.signingIn(), false);
  assert.equal(component.connectionSubmitLabel(), 'Connect');

  component.openConnectionDialog({ uuid: 'c1', provider: { slug: 'nextcloud', name: 'Nextcloud' }, name: 'x', base_url: 'https://a', username: 'me' });
  assert.equal(component.offersSignIn(), false);
});

test('signing in opens the tab first, points it at the sign-in page, then waits', async () => {
  const { component, requests, timers, tabs } = signInApp([[202, PENDING]]);

  await component.saveConnection();

  assert.deepStrictEqual(requests, ['POST /api/v1/imports/login-flows']);
  assert.equal(tabs.length, 1);
  assert.equal(tabs[0].opener, null);
  assert.equal(tabs[0].location.href, PENDING.login_url);
  assert.equal(component.loginFlow.uuid, 'f1');
  assert.equal(timers.length, 1);
});

test('a sign-in the server refuses closes the tab and says why', async () => {
  const { component, tabs, timers } = signInApp([[400, { detail: 'cloud.example.org did not answer.' }]]);

  await component.saveConnection();

  assert.equal(tabs[0].closed, true);
  assert.equal(component.connError, 'cloud.example.org did not answer.');
  assert.equal(component.loginFlow, null);
  assert.equal(timers.length, 0);
});

test('the dialog waits while pending and adds the connection once approved', async () => {
  const connection = { uuid: 'c9', name: 'Old cloud', provider: { slug: 'nextcloud', name: 'Nextcloud' } };
  const { component, requests, timers, alerts, isOpen } = signInApp([
    [202, PENDING],
    [200, PENDING],
    [200, { ...PENDING, status: 'completed', connection }],
  ]);
  await component.saveConnection();

  await timers.shift()();
  assert.equal(component.loginFlow.status, 'pending');
  assert.equal(timers.length, 1);

  await timers.shift()();
  assert.deepStrictEqual(Array.from(component.connections, (c) => c.uuid), ['c9']);
  assert.equal(component.loginFlow, null);
  assert.equal(isOpen(), false);
  assert.equal(alerts.length, 1);
  assert.deepStrictEqual(requests, [
    'POST /api/v1/imports/login-flows',
    'GET /api/v1/imports/login-flows/f1',
    'GET /api/v1/imports/login-flows/f1',
  ]);
});

test('a failed sign-in goes back to the form with its reason', async () => {
  const { component, timers } = signInApp([
    [202, PENDING],
    [200, { ...PENDING, status: 'failed', error: 'The sign-in expired. Start it again.' }],
  ]);
  await component.saveConnection();

  await timers.shift()();

  assert.equal(component.loginFlow, null);
  assert.equal(component.connError, 'The sign-in expired. Start it again.');
  assert.equal(timers.length, 0);
});

test('closing the dialog while waiting gives up on the flow', async () => {
  const { component, requests, timers } = signInApp([[202, PENDING], [204, null]]);
  await component.saveConnection();

  component.closeConnectionDialog();

  assert.equal(component.loginFlow, null);
  assert.deepStrictEqual(requests, ['POST /api/v1/imports/login-flows', 'DELETE /api/v1/imports/login-flows/f1']);
  // A poll already scheduled finds no flow and asks nothing.
  await timers.shift()();
  assert.equal(requests.length, 2);
});

test('a start request that gets no answer closes the tab and says so', async () => {
  const { component, tabs, timers } = signInApp([OFFLINE]);

  await component.saveConnection();

  assert.equal(tabs[0].closed, true);
  assert.equal(component.connError, 'The sign-in could not be started.');
  assert.equal(component.connSaving, false);
  assert.equal(component.loginFlow, null);
  assert.equal(timers.length, 0);
});

test('a start answer arriving after the dialog closed is given up, not installed', async () => {
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const { component, requests, tabs, timers } = signInApp([late, [204, null]]);

  const starting = component.saveConnection();
  component.closeConnectionDialog();
  release([202, PENDING]);
  await starting;

  assert.equal(component.loginFlow, null);
  assert.equal(tabs[0].closed, true);
  assert.equal(tabs[0].location.href, '');
  assert.equal(timers.length, 0);
  assert.deepStrictEqual(requests, ['POST /api/v1/imports/login-flows', 'DELETE /api/v1/imports/login-flows/f1']);
});

test('polls that get no answer are retried, then the dialog gives up', async () => {
  const offline = Array.from({ length: 10 }, () => OFFLINE);
  const { component, requests, timers } = signInApp([[202, PENDING], OFFLINE, [200, PENDING], ...offline, [204, null]]);
  await component.saveConnection();

  // One lost answer, then the server answers again: still waiting.
  await timers.shift()();
  await timers.shift()();
  assert.equal(component.loginFlow.status, 'pending');
  assert.equal(component.connError, '');

  // Ten in a row: the form comes back with the reason.
  for (let i = 0; i < 10; i++) await timers.shift()();
  assert.equal(component.loginFlow, null);
  assert.equal(component.connError, 'The sign-in could not be checked.');
  assert.equal(timers.length, 0);
  assert.equal(requests[requests.length - 1], 'DELETE /api/v1/imports/login-flows/f1');
});

test('a dialog closed while starting can be submitted again once reopened', async () => {
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const { component, requests } = signInApp([late, [204, null], [202, { ...PENDING, uuid: 'f2' }]]);

  const starting = component.saveConnection();
  component.closeConnectionDialog();
  component.openConnectionDialog();
  assert.equal(component.connSaving, false);

  release([202, PENDING]);
  await starting;
  assert.equal(component.connSaving, false);
  assert.equal(component.loginFlow, null);

  component.connForm.name = 'Old cloud';
  component.connForm.base_url = 'https://cloud.example.org';
  await component.saveConnection();
  assert.equal(component.loginFlow.uuid, 'f2');
  assert.deepStrictEqual(requests, [
    'POST /api/v1/imports/login-flows',
    'DELETE /api/v1/imports/login-flows/f1',
    'POST /api/v1/imports/login-flows',
  ]);
});

test('the connection form names each field the server refused', async () => {
  const { component } = signInApp([[400, { base_url: ['Enter a valid URL.'], username: ['This field may not be blank.'] }]]);
  component.connForm.provider = 'webdav';
  component.onProviderChange();

  await component.saveConnection();

  assert.equal(component.connError, 'base_url: Enter a valid URL. · username: This field may not be blank.');
});

test('an import the server refuses says what was wrong, without the field path', async () => {
  // The destination folder was deleted while the wizard was open.
  const refusal = { options: { files: { destination: ['Destination folder not found.'] } } };
  const { component } = app(() => Promise.resolve({ ok: false, status: 400, json: async () => refusal }));
  component.launchBody = () => ({});

  await component.launch();

  assert.equal(component.wizard.error, 'Destination folder not found.');
  assert.equal(component.wizard.launching, false);
});

test('a remote folder the server refuses to list says why', async () => {
  const refusal = { path: ["The path must not contain '.' or '..' segments."] };
  const { component } = app(() => Promise.resolve({ ok: false, status: 400, json: async () => refusal }));
  component.wizard.connection = { uuid: 'c1' };

  await component.loadBrowse('/Photos/../Private');

  assert.equal(component.browse.error, "The path must not contain '.' or '..' segments.");
});

test('a connection that cannot be removed says why', async () => {
  const alerts = [];
  const { component } = app(
    () => Promise.resolve({ ok: false, status: 409, json: async () => ({ detail: 'An import is still running.' }) }),
    {
      AppDialog: { confirm: async () => true },
      AppAlert: { error: (message) => alerts.push(message) },
    },
  );
  const conn = { uuid: 'c1', name: 'Cloud' };
  component.connections = [conn];

  await component.deleteConnection(conn);

  assert.deepStrictEqual(alerts, ['An import is still running.']);
  assert.equal(component.connections.length, 1);
});
