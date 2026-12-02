// --- Projects module preferences (per-user, cross-project) ---

// Initial values are embedded server-side via |json_script (see
// project.html), so no fetch is needed on page load.
window.projectsPreferences = function projectsPreferences() {
  let initial = { reminder_hour: 8, notify_level: 'all', auto_watch: true };
  const el = document.getElementById('projects-prefs-data');
  if (el) {
    try { initial = { ...initial, ...JSON.parse(el.textContent) }; } catch (_) { /* keep defaults */ }
  }
  return {
    prefs: initial,
    // Per-key request generation: only the latest request for a key may
    // roll back or broadcast, so a slow failure can't clobber the state
    // of a newer request that already settled.
    _gen: {},
    update(key, value) {
      const previous = this.prefs[key];
      this.prefs[key] = value;
      const gen = (this._gen[key] = (this._gen[key] || 0) + 1);
      const failed = gettext('Failed to save preference');
      window.saveUserSetting('projects', key, value).then(() => {
        if (key === 'notify_level' && gen === this._gen[key]) {
          // The header bell shows this value whenever no per-project
          // override is set; keep it in sync without a page swap.
          window.dispatchEvent(new CustomEvent('projects-notify-level-changed', { detail: { level: value } }));
        }
      }).catch((error) => (
        // A refusal carries the response; a request that got no answer has none.
        error.response ? window.apiErrorFrom(error.response, failed) : failed
      )).then((failure) => {
        if (!failure || gen !== this._gen[key]) return;
        this.prefs[key] = previous;
        if (window.AppAlert) window.AppAlert.error(failure);
      });
    },
  };
};

// --- Per-project notification level (the bell in the project header) ---

window.projectNotificationLevel = function projectNotificationLevel(opts) {
  const LABELS = { all: gettext('All notifications'), in_app: gettext('In-app only'), none: gettext('Nothing') };
  return {
    override: opts.override || '',
    moduleLevel: opts.moduleLevel || 'all',
    effective() { return this.override || this.moduleLevel; },
    label(level) { return LABELS[level] || LABELS.all; },
    set(level) {
      this._send(level, () => fetch(opts.url, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
        body: JSON.stringify({ level: level }),
      }));
    },
    reset() {
      this._send('', () => fetch(opts.url, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
      }));
    },
    // Same latest-request-wins guard as projectsPreferences.update; one
    // counter is enough because every request targets the same control.
    _gen: 0,
    _send(next, request) {
      const previous = this.override;
      this.override = next;
      const gen = ++this._gen;
      const failed = gettext('Failed to save notification level');
      request()
        .then((resp) => (resp.ok ? '' : window.apiErrorFrom(resp, failed)))
        .catch(() => failed)
        .then((failure) => {
          if (!failure || gen !== this._gen) return;
          this.override = previous;
          if (window.AppAlert) window.AppAlert.error(failure);
        });
    },
  };
};
