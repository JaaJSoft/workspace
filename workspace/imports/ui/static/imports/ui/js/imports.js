// Imports page: connections, jobs with live progress, and the import wizard.
//
// Talks to /api/v1/imports (JSON). Progress arrives over the global SSE stream
// as "imports.job.progressed" events; each event triggers a refetch of that job so the
// list always reflects the server, and a slow poll covers a missed event.

const IMPORTS_API = '/api/v1/imports';
const JOBS_POLL_MS = 10000;
// The server asks the remote at most every two seconds, whatever this is.
const LOGIN_FLOW_POLL_MS = 3000;
// Polls in a row that got no answer at all before the dialog gives up.
const LOGIN_FLOW_MAX_FAILURES = 10;

function readJson(id, fallback) {
  const el = document.getElementById(id);
  if (!el) return fallback;
  try { return JSON.parse(el.textContent); } catch (e) { return fallback; }
}

// The types of data the server can import, in run order, with what each means
// to the user; providers declare which ones they serve.
const IMPORT_TYPES = readJson('import-types-data', []);
const JOB_STATUSES = readJson('import-job-statuses-data', []);
const CONFLICT_POLICIES = readJson('import-conflict-policies-data', []);

function importType(type) {
  return IMPORT_TYPES.find((t) => t.type === type);
}

function jobStatus(value) {
  return JOB_STATUSES.find((s) => s.value === value);
}

function countLabel(translated, n) {
  return interpolate(translated, { count: n }, true);
}

// The non-zero counters of a type, in reading order.
const TYPE_SUMMARY = {
  files: (s, formatSize) => {
    const parts = [];
    if (s.files) parts.push(countLabel(ngettext('%(count)s imported', '%(count)s imported', s.files), s.files));
    if (s.updated) parts.push(countLabel(ngettext('%(count)s updated', '%(count)s updated', s.updated), s.updated));
    if (s.moved) parts.push(countLabel(ngettext('%(count)s moved', '%(count)s moved', s.moved), s.moved));
    if (s.unchanged) parts.push(countLabel(ngettext('%(count)s unchanged', '%(count)s unchanged', s.unchanged), s.unchanged));
    if (s.skipped) parts.push(countLabel(ngettext('%(count)s skipped', '%(count)s skipped', s.skipped), s.skipped));
    if (s.failed) parts.push(countLabel(ngettext('%(count)s failed', '%(count)s failed', s.failed), s.failed));
    if (s.bytes) parts.push(formatSize(s.bytes));
    return parts;
  },
  contacts: (s) => {
    const parts = [];
    if (s.created) parts.push(countLabel(ngettext('%(count)s added', '%(count)s added', s.created), s.created));
    if (s.updated) parts.push(countLabel(ngettext('%(count)s updated', '%(count)s updated', s.updated), s.updated));
    if (s.unchanged) parts.push(countLabel(ngettext('%(count)s unchanged', '%(count)s unchanged', s.unchanged), s.unchanged));
    if (s.lists) parts.push(countLabel(ngettext('%(count)s list', '%(count)s lists', s.lists), s.lists));
    if (s.failed) parts.push(countLabel(ngettext('%(count)s failed', '%(count)s failed', s.failed), s.failed));
    return parts;
  },
};

// A partial job payload without types is a files job.
function jobTypes(job) {
  return job.types && job.types.length ? job.types : ['files'];
}

// The wizard names a local address book the way the People menus do ('mine',
// 'group:<id>'); the API takes its group, null for one's own.
function groupOf(target) {
  return target === 'mine' ? null : Number(target.slice('group:'.length));
}

// Copy shown next to the connection form, per provider.
const PROVIDER_HINTS = {
  nextcloud: {
    url: gettext('Instance URL, as in your browser (https://cloud.example.org). The WebDAV path is derived from it.'),
    secret: gettext('Use an app password (Settings → Security → Devices & sessions), not your login password.'),
    signin: gettext('A Nextcloud tab opens: sign in there and grant access. Workspace then appears in your devices, where you can revoke it.'),
  },
  webdav: {
    url: gettext('Full WebDAV URL of the folder to import from.'),
    secret: gettext('Password or app token for that account.'),
  },
};

async function api(path, { method = 'GET', body } = {}) {
  const headers = { 'X-CSRFToken': getCSRFToken() };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(IMPORTS_API + path, {
    method,
    headers,
    credentials: 'same-origin',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = null;
  if (res.status !== 204) {
    try { data = await res.json(); } catch (e) { data = null; }
  }
  return { ok: res.ok, status: res.status, data, headers: res.headers };
}

// Best effort: a flow nobody discards still expires on the server.
function discardLoginFlow(uuid) {
  return api(`/login-flows/${uuid}`, { method: 'DELETE' }).catch(() => {});
}

// Every refusal of the connection form, each named by its field, where the
// rest of the page shows the first one (apiErrorMessage).
function errorMessage(data, fallback) {
  if (!data) return fallback;
  if (typeof data.detail === 'string') return data.detail;
  // DRF field errors: {field: [msg]} or nested per type.
  const parts = [];
  const walk = (obj, prefix) => {
    for (const [key, value] of Object.entries(obj)) {
      const label = prefix ? `${prefix}.${key}` : key;
      if (Array.isArray(value)) parts.push(`${label}: ${value.join(' ')}`);
      else if (value && typeof value === 'object') walk(value, label);
      else parts.push(`${label}: ${value}`);
    }
  };
  walk(data, '');
  return parts.join(' · ') || fallback;
}

function emptyConnectionForm(provider) {
  return { provider: provider || '', name: '', base_url: '', username: '', secret: '' };
}

// Only what the user changed goes in the PATCH: the server re-checks the
// credentials against the remote whenever the URL or username is sent, and a
// plain rename should not need the old cloud to be up.
function connectionChanges(original, form) {
  const body = {};
  for (const field of ['name', 'base_url', 'username']) {
    if (!original || form[field] !== original[field]) body[field] = form[field];
  }
  if (form.secret) body.secret = form.secret;
  return body;
}

function emptyWizard() {
  return {
    step: 1,
    connection: null,
    types: ['files'],
    options: {
      files: {
        source_path: '/',
        destination: null,
        destination_name: gettext('Root of my files'),
        on_conflict: 'rename',
        create_root_folder: true,
      },
      contacts: { books: [] },
    },
    error: '',
    launching: false,
  };
}

window.importsApp = function importsApp() {
  return {
    providers: [],
    connections: [],
    jobs: [],
    highlightJob: '',

    connForm: emptyConnectionForm(),
    connEditing: null,
    connOriginal: null,
    connError: '',
    connSaving: false,
    connBusy: {},
    // 'signin' approves Workspace in the remote's own page, 'password' types
    // an app password; only a provider with a sign-in flow offers the first.
    connMode: 'password',
    loginFlow: null,
    _loginFlowTimer: null,
    _loginFlowFailures: 0,
    // Moves on whenever the connection dialog opens or closes, so an answer
    // to an earlier session's request is recognised as stale.
    _connDialogSession: 0,

    wizard: emptyWizard(),
    browse: { path: '/', entries: [], loading: false, error: '' },
    groups: [],
    addressBooks: { loading: false, error: '', loadedFor: '' },

    errorsDialog: { job: null, items: [], count: 0, loading: false, error: '' },

    _pollTimer: null,
    _onJobEvent: null,
    _onReconnect: null,

    init() {
      this.providers = readJson('providers-data', []);
      this.connections = readJson('connections-data', []);
      this.jobs = readJson('jobs-data', []);
      this.highlightJob = readJson('highlight-job-data', '');
      this.groups = readJson('groups-data', []);
      this._onJobEvent = (e) => this.onJobEvent(e.detail);
      this._onReconnect = () => this.refreshJobs();
      window.addEventListener('sse:imports.job.progressed', this._onJobEvent);
      window.addEventListener('sse:reconnect', this._onReconnect);
      this._schedulePoll();
      if (readJson('open-wizard-data', false)) {
        // ?new=1 from a command or a link: without a connection the wizard
        // has nothing to offer, so start with the connection dialog.
        this.$nextTick(() => (this.connections.length ? this.openWizard() : this.openConnectionDialog()));
      }
      if (this.highlightJob) {
        this.$nextTick(() => {
          const el = document.getElementById('job-' + this.highlightJob);
          if (el) el.scrollIntoView({ block: 'center' });
        });
      }
    },

    destroy() {
      if (this._pollTimer) clearTimeout(this._pollTimer);
      this._abandonLoginFlow();
      window.removeEventListener('sse:imports.job.progressed', this._onJobEvent);
      window.removeEventListener('sse:reconnect', this._onReconnect);
    },

    // -- helpers ----------------------------------------------------------

    credentialProviders() {
      return this.providers.filter((p) => p.auth === 'credentials');
    },

    hint(kind) {
      const h = PROVIDER_HINTS[this.connForm.provider];
      return (h && h[kind]) || '';
    },

    selectedProvider() {
      return this.providers.find((p) => p.slug === this.connForm.provider);
    },

    offersSignIn() {
      const provider = this.selectedProvider();
      return !this.connEditing && !!provider && !!provider.has_login_flow;
    },

    signingIn() {
      return this.offersSignIn() && this.connMode === 'signin';
    },

    onProviderChange() {
      this.connMode = this.offersSignIn() ? 'signin' : 'password';
    },

    formatSize(bytes) {
      return typeof formatFileSize === 'function' ? formatFileSize(bytes) : `${bytes} B`;
    },

    formatDate(value) {
      if (!value) return '';
      return new Date(value).toLocaleString(window.getUserLocale(), {
        timeZone: window.getUserTimeZone(), year: 'numeric', month: 'short', day: 'numeric', ...window.userClockOptions(),
      });
    },

    hasActiveJobs() {
      return this.jobs.some((j) => this.isActive(j));
    },

    isActive(job) {
      const known = jobStatus(job.status);
      return !!known && known.active;
    },

    quotaLabel(conn) {
      const c = conn.capabilities || {};
      if (c.quota_used == null) return '';
      const used = this.formatSize(c.quota_used);
      return c.quota_available != null
        ? interpolate(gettext('%(used)s used · %(free)s free'), { used, free: this.formatSize(c.quota_available) }, true)
        : interpolate(gettext('%(size)s used'), { size: used }, true);
    },

    checkedLabel(conn) {
      return interpolate(gettext('Checked %(date)s'), { date: this.formatDate(conn.last_checked_at) }, true);
    },

    statusLabel(status) {
      const known = jobStatus(status);
      return known ? known.label : status;
    },

    conflictLabel(policy) {
      const known = CONFLICT_POLICIES.find((p) => p.value === policy);
      return known ? known.summary : policy || '';
    },

    stopLabel(job) {
      return this.isStopping(job) ? gettext('Stopping') : gettext('Stop');
    },

    errorsLabel(job) {
      return interpolate(gettext('Errors (%(count)s)'), { count: this.failedCount(job) }, true);
    },

    errorsSubtitle() {
      const n = this.errorsDialog.count;
      return countLabel(ngettext(
        '%(count)s failed. Retry the import to try it again.',
        '%(count)s failed. Retry the import to try them again.',
        n,
      ), n);
    },

    connectionDialogTitle() {
      return this.connEditing ? gettext('Edit connection') : gettext('Add a connection');
    },

    passwordLabel() {
      return this.connEditing ? gettext('New password (optional)') : gettext('Password');
    },

    connectionSubmitLabel() {
      if (this.signingIn()) {
        const provider = this.selectedProvider();
        return interpolate(gettext('Sign in with %(provider)s'), { provider: provider.name }, true);
      }
      if (this.connSaving) return gettext('Checking…');
      return this.connEditing ? gettext('Save') : gettext('Connect');
    },

    signInInsteadLabel() {
      const provider = this.selectedProvider();
      return interpolate(gettext('Sign in with %(provider)s instead'), { provider: provider ? provider.name : '' }, true);
    },

    loginFlowWaitingLabel() {
      const provider = this.selectedProvider();
      return interpolate(
        gettext('Waiting for you to grant access in the %(provider)s tab…'),
        { provider: provider ? provider.name : '' },
        true,
      );
    },

    importBookLabel(book) {
      return interpolate(gettext('Import %(name)s'), { name: book.name }, true);
    },

    // The type the job is working on: the first not done yet, else the last.
    currentType(job) {
      const types = jobTypes(job);
      const stats = job.stats || {};
      return types.find((type) => (stats[type] || {}).phase !== 'done') || types[types.length - 1];
    },

    // The bar is the whole job's, as the server measures it (null while it
    // cannot tell); the numbers next to it are the ones of the type at hand.
    progress(job) {
      const type = this.currentType(job);
      const s = (job.stats && job.stats[type]) || {};
      const phase = s.phase || (job.status === 'pending' ? 'pending' : '');
      const determinate = typeof job.progress === 'number';
      const pct = determinate ? Math.round(job.progress * 100) : 0;
      return { type, done: s.done || 0, total: s.total || 0, pct, phase, determinate, stats: s };
    },

    isStopping(job) {
      return this.isActive(job) && !!job.cancel_requested_at;
    },

    phaseLabel(job) {
      const p = this.progress(job);
      if (this.isStopping(job)) return gettext('Stopping… what is already imported stays.');
      if (job.status === 'pending') return gettext('Waiting to start…');
      if (job.status !== 'running') return '';
      if (p.type === 'contacts') {
        return p.phase === 'listing'
          ? countLabel(ngettext('Listing the address books… %(count)s contact found', 'Listing the address books… %(count)s contacts found', p.total), p.total)
          : interpolate(gettext('Importing contacts… %(done)s / %(total)s'), { done: p.done, total: p.total }, true);
      }
      if (p.phase === 'listing') {
        return countLabel(ngettext('Listing the remote folders… %(count)s file found', 'Listing the remote folders… %(count)s files found', p.total), p.total);
      }
      return interpolate(gettext('Copying… %(done)s / %(total)s'), { done: p.done, total: p.total }, true);
    },

    // The files were imported but their favorites and tags could not be
    // read from the remote: a best-effort phase, reported beside the summary.
    metadataError(job) {
      const reason = ((job.stats || {}).files || {}).metadata_error;
      return reason
        ? interpolate(gettext('Favorites and tags were not imported: %(reason)s'), { reason }, true)
        : '';
    },

    summary(job) {
      const stats = job.stats || {};
      const types = jobTypes(job).filter((type) => stats[type]);
      const labelled = types.length > 1 || (types.length === 1 && types[0] !== 'files');
      return types
        .map((type) => {
          const parts = (TYPE_SUMMARY[type] || (() => []))(stats[type], (bytes) => this.formatSize(bytes));
          if (!parts.length) return '';
          const text = parts.join(' · ');
          if (!labelled) return text;
          const name = (importType(type) || { name: type }).name;
          return interpolate(gettext('%(kind)s: %(summary)s'), { kind: name, summary: text }, true);
        })
        .filter(Boolean)
        .join(' / ');
    },

    failedCount(job) {
      return Object.values(job.stats || {}).reduce((sum, s) => sum + ((s && s.failed) || 0), 0);
    },

    bookSummary(job) {
      const books = ((job.options && job.options.contacts && job.options.contacts.books) || []).length;
      return countLabel(ngettext('%(count)s address book', '%(count)s address books', books), books);
    },

    targetLabel(target) {
      if (target === 'mine') return gettext('My contacts');
      const group = this.groups.find((g) => `group:${g.id}` === target);
      return group ? group.name : target;
    },

    statusClass(status) {
      return {
        pending: 'badge-ghost',
        running: 'badge-info',
        completed: 'badge-success',
        failed: 'badge-error',
        cancelled: 'badge-warning',
      }[status] || 'badge-ghost';
    },

    // -- jobs: live updates ------------------------------------------------

    async onJobEvent(detail) {
      if (!detail || !detail.uuid) return;
      await this.refreshJob(detail.uuid);
    },

    async refreshJob(uuid) {
      const { ok, data } = await api(`/jobs/${uuid}`);
      if (ok) this.upsertJob(data);
    },

    // One card per job, whichever arrives first: a create/retry response or
    // the refetch an SSE event triggered while that request was in flight.
    upsertJob(job) {
      const idx = this.jobs.findIndex((j) => j.uuid === job.uuid);
      if (idx === -1) this.jobs.unshift(job);
      else this.jobs.splice(idx, 1, job);
    },

    async refreshJobs() {
      const { ok, data } = await api('/jobs?limit=50');
      if (ok && data) this.jobs = data;
    },

    _schedulePoll() {
      if (this._pollTimer) clearTimeout(this._pollTimer);
      this._pollTimer = setTimeout(async () => {
        if (this.hasActiveJobs()) await this.refreshJobs();
        this._schedulePoll();
      }, JOBS_POLL_MS);
    },

    // -- jobs: actions -----------------------------------------------------

    async cancelJob(job) {
      const ok = await AppDialog.confirm({
        title: gettext('Stop this import?'),
        message: gettext('What has already been imported stays.'),
        okLabel: gettext('Stop'),
        okClass: 'btn-warning',
        icon: 'octagon-x',
        iconClass: 'bg-warning/10 text-warning',
      });
      if (!ok) return;
      const res = await api(`/jobs/${job.uuid}/cancel`, { method: 'POST' });
      if (!res.ok) return AppAlert.error(window.apiErrorMessage(res.data, gettext('Could not stop the import.')));
      await this.refreshJob(job.uuid);
    },

    async retryJob(job) {
      const res = await api(`/jobs/${job.uuid}/retry`, { method: 'POST' });
      if (!res.ok) return AppAlert.error(window.apiErrorMessage(res.data, gettext('Could not retry the import.')));
      this.upsertJob(res.data);
      AppAlert.success(gettext('Import restarted - only what failed or was never reached runs again.'));
      // In eager mode (development) the retry call returns once the import
      // is over, with the job as it was created; refetch its real state.
      await this.refreshJob(res.data.uuid);
    },

    async showErrors(job) {
      this.errorsDialog = { job, items: [], count: 0, loading: true, error: '' };
      this.$refs.errorsDialog.showModal();
      const res = await api(`/jobs/${job.uuid}/items?status=failed&limit=200&count=true`);
      this.errorsDialog.loading = false;
      if (res.ok) {
        this.errorsDialog.items = res.data;
        this.errorsDialog.count = Number(res.headers.get('X-Total-Count')) || res.data.length;
      } else {
        this.errorsDialog.error = window.apiErrorMessage(res.data, gettext('Could not load the report.'));
      }
    },

    // -- connections -------------------------------------------------------

    openConnectionDialog(conn) {
      this.connError = '';
      if (conn) {
        this.connEditing = conn.uuid;
        this.connOriginal = conn;
        this.connForm = { provider: conn.provider.slug, name: conn.name, base_url: conn.base_url, username: conn.username, secret: '' };
      } else {
        this.connEditing = null;
        this.connOriginal = null;
        const first = this.credentialProviders()[0];
        this.connForm = emptyConnectionForm(first ? first.slug : '');
      }
      this._connDialogSession += 1;
      // A request of the previous session may still be out; it is stale now.
      this.connSaving = false;
      this.loginFlow = null;
      this.onProviderChange();
      this.$refs.connectionDialog.showModal();
    },

    closeConnectionDialog() {
      this.$refs.connectionDialog.close();
    },

    // The dialog closes by Cancel, Escape or the backdrop alike.
    onConnectionDialogClosed() {
      this._abandonLoginFlow();
    },

    // Ends the dialog's sign-in, if any: a response still in flight finds the
    // session moved on, and a flow left pending is given up on the server.
    _abandonLoginFlow() {
      this._connDialogSession += 1;
      this._stopLoginFlowPoll();
      const flow = this.loginFlow;
      this.loginFlow = null;
      if (flow && flow.status === 'pending') discardLoginFlow(flow.uuid);
    },

    addConnection(conn) {
      const idx = this.connections.findIndex((c) => c.uuid === conn.uuid);
      if (idx === -1) this.connections.unshift(conn);
      else this.connections.splice(idx, 1, conn);
      if (!this.connEditing && this.wizard.step === 1 && this.$refs.wizardDialog.open) {
        this.wizard.connection = conn;
      }
    },

    async startLoginFlow() {
      this.connError = '';
      this.connSaving = true;
      // Opened now, while the click still counts as one: a tab opened once
      // the request has returned is a popup the browser blocks.
      const tab = window.open('', '_blank');
      if (tab) tab.opener = null;
      const session = this._connDialogSession;
      const { provider, name, base_url } = this.connForm;
      let res = null;
      try {
        res = await api('/login-flows', { method: 'POST', body: { provider, name, base_url } });
      } catch (e) {
        // No answer at all (offline, connection dropped): reported below.
      }
      if (session !== this._connDialogSession) {
        // The dialog was closed, or opened again, while this was in flight.
        if (tab) tab.close();
        if (res && res.ok) discardLoginFlow(res.data.uuid);
        return;
      }
      this.connSaving = false;
      if (!res || !res.ok) {
        if (tab) tab.close();
        this.connError = errorMessage(res && res.data, gettext('The sign-in could not be started.'));
        return;
      }
      this.loginFlow = res.data;
      this._loginFlowFailures = 0;
      if (tab) tab.location.href = res.data.login_url;
      this._scheduleLoginFlowPoll();
    },

    async pollLoginFlow() {
      const flow = this.loginFlow;
      if (!flow) return;
      let res = null;
      try {
        res = await api(`/login-flows/${flow.uuid}`);
      } catch (e) {
        // No answer at all: retried below, the flow lives on the server.
      }
      // The dialog was closed, or another sign-in started, meanwhile.
      if (this.loginFlow !== flow) return;
      if (!res) {
        this._loginFlowFailures += 1;
        if (this._loginFlowFailures < LOGIN_FLOW_MAX_FAILURES) {
          this._scheduleLoginFlowPoll();
          return;
        }
        this.loginFlow = null;
        this.connError = gettext('The sign-in could not be checked.');
        discardLoginFlow(flow.uuid);
        return;
      }
      this._loginFlowFailures = 0;
      if (!res.ok) {
        this.loginFlow = null;
        this.connError = res.status === 404
          ? gettext('The sign-in expired. Start it again.')
          : window.apiErrorMessage(res.data, gettext('The sign-in could not be checked.'));
        return;
      }
      if (res.data.status === 'completed') {
        this.loginFlow = null;
        this.addConnection(res.data.connection);
        this.closeConnectionDialog();
        AppAlert.success(gettext('Connected - you can revoke the access from your devices on the remote.'));
      } else if (res.data.status === 'failed') {
        this.loginFlow = null;
        this.connError = res.data.error;
      } else {
        this.loginFlow = res.data;
        this._scheduleLoginFlowPoll();
      }
    },

    _scheduleLoginFlowPoll() {
      this._stopLoginFlowPoll();
      this._loginFlowTimer = setTimeout(() => this.pollLoginFlow(), LOGIN_FLOW_POLL_MS);
    },

    _stopLoginFlowPoll() {
      if (this._loginFlowTimer) clearTimeout(this._loginFlowTimer);
      this._loginFlowTimer = null;
    },

    async saveConnection() {
      if (this.signingIn()) return this.startLoginFlow();
      this.connError = '';
      this.connSaving = true;
      try {
        let res;
        if (this.connEditing) {
          const body = connectionChanges(this.connOriginal, this.connForm);
          res = await api(`/connections/${this.connEditing}`, { method: 'PATCH', body });
        } else {
          res = await api('/connections', { method: 'POST', body: this.connForm });
        }
        if (!res.ok) {
          this.connError = errorMessage(res.data, gettext('The connection could not be verified.'));
          return;
        }
        this.addConnection(res.data);
        this.closeConnectionDialog();
        AppAlert.success(this.connEditing
          ? gettext('Connection updated.')
          : gettext('Connected - the server answered with your credentials.'));
      } finally {
        this.connSaving = false;
      }
    },

    async testConnection(conn) {
      this.connBusy[conn.uuid] = true;
      try {
        const res = await api(`/connections/${conn.uuid}/test`, { method: 'POST' });
        if (!res.ok) {
          AppAlert.error(window.apiErrorMessage(res.data, gettext('The connection failed.')));
          return;
        }
        // The check ran either way: what the remote answered is on the row.
        this._replaceConnection(res.data);
        if (res.data.last_error) AppAlert.error(res.data.last_error);
        else AppAlert.success(interpolate(gettext('%(name)s is reachable.'), { name: conn.name }, true));
      } finally {
        this.connBusy[conn.uuid] = false;
      }
    },

    async deleteConnection(conn) {
      const ok = await AppDialog.confirm({
        title: interpolate(gettext('Remove %(name)s?'), { name: conn.name }, true),
        message: gettext('The import history of this connection goes with it. What was imported stays.'),
        okLabel: pgettext('import connection', 'Remove'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      const res = await api(`/connections/${conn.uuid}`, { method: 'DELETE' });
      if (!res.ok) return AppAlert.error(window.apiErrorMessage(res.data, gettext('Could not remove the connection.')));
      this.connections = this.connections.filter((c) => c.uuid !== conn.uuid);
      this.jobs = this.jobs.filter((j) => j.connection.uuid !== conn.uuid);
    },

    _replaceConnection(data) {
      const idx = this.connections.findIndex((c) => c.uuid === data.uuid);
      if (idx !== -1) this.connections.splice(idx, 1, data);
    },

    // -- wizard ------------------------------------------------------------

    openWizard(conn) {
      this.wizard = emptyWizard();
      this.wizard.connection = conn || (this.connections.length === 1 ? this.connections[0] : null);
      this.browse = { path: '/', entries: [], loading: false, error: '' };
      this.addressBooks = { loading: false, error: '', loadedFor: '' };
      this.$refs.wizardDialog.showModal();
    },

    closeWizard() {
      this.$refs.wizardDialog.close();
    },

    wizardTypes() {
      const conn = this.wizard.connection;
      if (!conn) return [];
      const provider = this.providers.find((p) => p.slug === conn.provider.slug);
      const types = provider ? provider.types : [];
      // Known types show in the step 3 / run order (IMPORT_TYPES); anything
      // else keeps the order the provider declared it in.
      const known = IMPORT_TYPES.map((t) => t.type);
      const ordered = [
        ...known.filter((type) => types.includes(type)),
        ...types.filter((type) => !known.includes(type)),
      ];
      return ordered.map((type) => ({
        name: type,
        description: '',
        ...importType(type),
        type,
      }));
    },

    toggleType(type) {
      const idx = this.wizard.types.indexOf(type);
      if (idx === -1) this.wizard.types.push(type);
      else this.wizard.types.splice(idx, 1);
    },

    selectedBooks() {
      return this.wizard.options.contacts.books.filter((book) => book.selected);
    },

    canContinue() {
      const w = this.wizard;
      if (w.step === 1) return !!w.connection;
      if (w.step === 2) return w.types.length > 0;
      if (w.step === 3 && w.types.includes('contacts')) return this.selectedBooks().length > 0;
      return true;
    },

    nextStep() {
      if (!this.canContinue()) return;
      this.wizard.error = '';
      this.wizard.step += 1;
      if (this.wizard.step === 3) {
        if (this.wizard.types.includes('files')) this.loadBrowse('/');
        if (this.wizard.types.includes('contacts')) this.loadAddressBooks();
      }
    },

    // Listed once per connection: going back and forth keeps the choices.
    async loadAddressBooks() {
      const conn = this.wizard.connection;
      if (!conn || this.addressBooks.loadedFor === conn.uuid) return;
      this.addressBooks = { loading: true, error: '', loadedFor: '' };
      const res = await api(`/connections/${conn.uuid}/address-books`);
      this.addressBooks.loading = false;
      if (!res.ok) {
        this.addressBooks.error = window.apiErrorMessage(res.data, gettext('Could not list the address books.'));
        return;
      }
      this.addressBooks.loadedFor = conn.uuid;
      this.wizard.options.contacts.books = res.data.map((book) => ({
        remote_id: book.remote_id,
        name: book.name,
        description: book.description,
        selected: true,
        target: 'mine',
      }));
    },

    launchBody() {
      const w = this.wizard;
      const options = {};
      if (w.types.includes('files')) {
        const files = w.options.files;
        options.files = {
          source_path: files.source_path,
          destination: files.destination,
          on_conflict: files.on_conflict,
          create_root_folder: files.create_root_folder,
        };
      }
      if (w.types.includes('contacts')) {
        options.contacts = {
          books: this.selectedBooks().map((book) => ({ remote_id: book.remote_id, group: groupOf(book.target) })),
        };
      }
      return { connection: w.connection.uuid, types: w.types, options };
    },

    prevStep() {
      this.wizard.error = '';
      this.wizard.step = Math.max(1, this.wizard.step - 1);
    },

    async loadBrowse(path) {
      const conn = this.wizard.connection;
      if (!conn) return;
      this.browse.loading = true;
      this.browse.error = '';
      // The form the server reads a path in: /a/b, / for the root.
      const folder = '/' + path.split('/').filter(Boolean).join('/');
      const res = await api(`/connections/${conn.uuid}/entries?path=${encodeURIComponent(folder)}`);
      this.browse.loading = false;
      if (!res.ok) {
        this.browse.error = window.apiErrorMessage(res.data, gettext('Could not list this folder.'));
        return;
      }
      this.browse.path = folder;
      this.browse.entries = res.data;
    },

    browseInto(entry) {
      if (entry.is_dir) this.loadBrowse(entry.path);
    },

    browseUp() {
      const p = this.browse.path.replace(/\/+$/, '');
      const parent = p.substring(0, p.lastIndexOf('/')) || '/';
      this.loadBrowse(parent);
    },

    browseCrumbs() {
      const parts = this.browse.path.split('/').filter(Boolean);
      const crumbs = [{ label: gettext('Root'), path: '/' }];
      let acc = '';
      for (const part of parts) {
        acc += '/' + part;
        crumbs.push({ label: part, path: acc });
      }
      return crumbs;
    },

    useCurrentFolderAsSource() {
      this.wizard.options.files.source_path = this.browse.path;
    },

    async pickDestination() {
      const picked = await AppDialog.folderPicker({
        title: gettext('Import into'),
        message: gettext('The imported folders and files land here.'),
        okLabel: gettext('Choose'),
        icon: 'folder-input',
        iconClass: 'bg-module/15 text-module',
      });
      if (!picked) return;
      this.wizard.options.files.destination = picked.uuid;
      this.wizard.options.files.destination_name = picked.uuid ? picked.name : gettext('Root of my files');
    },

    rootFolderName() {
      const conn = this.wizard.connection;
      // The name the server gives the folder, which stays the same in every language.
      return conn ? `${conn.name} import` : '';
    },

    async launch() {
      const w = this.wizard;
      w.error = '';
      w.launching = true;
      try {
        const res = await api('/jobs', { method: 'POST', body: this.launchBody() });
        if (!res.ok) {
          w.error = window.apiErrorMessage(res.data, gettext('The import could not be started.'));
          return;
        }
        this.upsertJob(res.data);
        this.closeWizard();
        AppAlert.success(gettext('Import started. You can leave this page - you will be notified when it ends.'));
        // In eager mode (development) the create call returns once the import
        // is over; refetch so the card does not show "pending" forever.
        this.refreshJob(res.data.uuid);
      } finally {
        w.launching = false;
      }
    },
  };
};
