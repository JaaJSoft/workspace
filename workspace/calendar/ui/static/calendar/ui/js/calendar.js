window.calendarApp = function calendarApp() {
  // The calendars the viewer can see, as GET /api/v1/calendars lists them,
  // read from <script id="calendars-data" type="application/json">.
  let calendarsData = [];
  const calsEl = document.getElementById('calendars-data');
  if (calsEl) {
    try { calendarsData = JSON.parse(calsEl.textContent); } catch (e) {}
  }

  // 'en-CA' formats as YYYY-MM-DD, giving a comparable day key in the zone.
  const dayKeyFormatter = window.zonedFormatter('en-CA');

  return {
    // ── State ────────────────────────────────────────────────
    calendar: null,
    currentView: 'dayGridMonth',
    currentTitle: '',

    // Preferences
    _prefsDefaults: { defaultView: 'dayGridMonth', firstDay: 1, weekNumbers: false, defaultAllDay: false, showDeclined: false, notifyPollVotes: true, showTasks: true },
    prefs: { defaultView: 'dayGridMonth', firstDay: 1, weekNumbers: false, defaultAllDay: false, showDeclined: false, notifyPollVotes: true, showTasks: true },

    // Sidebar
    ...window.sidebarPreference.drawerMixin('calendar'),
    // An external calendar is one of the viewer's, listed apart: its feed
    // fills it, so nobody writes an event into it.
    ownedCalendars: calendarsData.filter(c => c.is_owned && !c.is_external),
    subscribedCalendars: calendarsData.filter(c => !c.is_owned),
    visibleCalendars: {},  // { uuid: true } for reactive tracking

    // Calendar form state
    calendarColors: ['primary', 'secondary', 'accent', 'info', 'success', 'warning', 'error'],
    showCalendarModal: false,
    calendarModalMode: 'create',
    calendarForm: { uuid: null, name: '', color: 'primary' },
    // Read-only ICS feed of the calendar being edited
    calendarFeed: { loading: false, busy: false, failed: false, url: null },

    // External calendars
    externalCalendars: calendarsData.filter(c => c.is_owned && c.is_external),
    showExternalModal: false,
    externalForm: { name: '', url: '', color: 'primary' },
    savingExternal: false,
    savingCalendar: false,
    syncingExternal: {},  // { [calendar_uuid]: true }

    // Panel & modal state
    showPanel: false,
    showModal: false,
    modalMode: 'create',
    form: {
      uuid: null,
      calendar_id: null,
      title: '',
      description: '',
      start: '',
      end: '',
      all_day: false,
      location: '',
      recurrence_frequency: null,
      recurrence_interval: 1,
      recurrence_end: '',
      recurrence_rule: '',
      recurrence_simple: null,
      recurrence_summary: '',
    },
    _panelRaw: null,
    eventOwner: null,
    externalOrganizer: null,
    eventMembers: [],
    myInviteStatus: null,
    eventLinkCopied: false,
    selectedMembers: [],
    selectedGuests: [],
    inviteeNotice: '',
    // Address book lookups the form is waiting for, and which opening of the
    // form they belong to.
    resolvingInvitees: 0,
    _inviteesFor: 0,
    saving: false,
    deleting: false,
    loadingEvent: false,

    // Scope dialog state
    showScopeDialog: false,
    scopeAction: null,
    scopeResolve: null,

    // Context menu state
    ctxMenu: { open: false, x: 0, y: 0, event: null, isOwner: false, isExternal: false, inviteStatus: null },

    // Poll state
    showPollListModal: false,
    showPollCreateModal: false,
    showPollDetailModal: false,
    showPollEditModal: false,
    pollFilter: 'mine',    // 'mine' | 'shared'
    pollShowClosed: false,
    pollSearch: '',
    polls: [],
    pollsLoading: false,
    pollForm: { title: '', description: '', slots: [{ start: '', end: '', showEnd: false }, { start: '', end: '', showEnd: false }] },
    pollCreating: false,
    pollEditSaving: false,
    pollFormError: null,
    currentPoll: null,
    currentPollLoading: false,
    currentPollError: null,
    pollMyVotes: {},
    pollVoting: false,
    pollFinalizing: false,
    pollFinalizeSlotId: null,

    // Agenda view state (custom list view, not FullCalendar)
    agenda: {
      events: [],
      // When the agenda was read, and the events already under way then.
      openedAt: null,
      ongoing: [],
      // Where the next page reads from: the start of the last event held,
      // and how many of the events held the list from there takes in again.
      start: null,
      offset: 0,
      hasMore: false,
      loading: false,
      // The page that could not be read, 'more' or 'refresh', until retried.
      failed: null,
      // A stream reconnection reloading the list in place (refreshAgenda).
      refreshing: false,
      initialLoaded: false,
      seenIds: new Set(),
    },

    // Desktop hover capability (excludes touch-primary devices)
    _hasHover: window.matchMedia('(hover: hover)').matches,

    // ── Compose calendarApp from domain mixins ──────────────
    // Each mixin returns an object literal with its own methods, and we
    // spread them so they all share `this` at runtime. Order matters when
    // two mixins define the same key - later spreads override earlier ones.
    ...calendarCalendarsMixin(),
    ...calendarEventsMixin(),
    ...calendarTasksMixin(),
    ...calendarRecurrenceMixin(),
    ...calendarPollsMixin(),

    // ── Init: orchestrates first paint and global listeners ─
    init() {
      // Initialize visible calendars (all visible by default)
      const saved = localStorage.getItem('calendarVisible');
      if (saved) {
        try {
          const arr = JSON.parse(saved);
          const obj = {};
          arr.forEach(id => obj[id] = true);
          this.visibleCalendars = obj;
          this._tickNewExternalCalendars();
        } catch (e) {
          this._showAllCalendars();
        }
      } else {
        this._showAllCalendars();
      }

      // Hydrate preferences from server-rendered JSON (embedded via Django's
      // |json_script filter). Avoids an extra GET /api/v1/settings/calendar/preferences
      // which would resolve after FC is already mounted with default firstDay/weekNumbers/view,
      // forcing a second render - and a second /api/v1/events fetch.
      const prefsEl = document.getElementById('calendar-prefs-data');
      if (prefsEl) {
        try {
          const prefsData = JSON.parse(prefsEl.textContent);
          if (prefsData && typeof prefsData === 'object') {
            this.prefs = { ...this._prefsDefaults, ...prefsData };
            // Migrate legacy view names: listWeek (original FC list view) and
            // listAgenda (intermediate rename) -> agenda (current name).
            if (this.prefs.defaultView === 'listWeek' || this.prefs.defaultView === 'listAgenda') {
              this.prefs.defaultView = 'agenda';
              this._savePrefs();
            }
          }
        } catch (e) {}
      }

      window.matchMedia('(max-width: 1023px)').addEventListener('change', () => {
        if (this.calendar) this.$nextTick(() => this.calendar.updateSize());
      });

      // Catch up on events created elsewhere while the stream was down
      // (resumed tab, or a bfcache restore after a mobile back).
      window.addEventListener('sse:reconnect', () => this.resync());

      this.$watch('showPanel', () => {
        setTimeout(() => { if (this.calendar) this.calendar.updateSize(); }, 250);
      });

      this.$nextTick(() => {
        this.initCalendar();
      });
    },

    // ── Preferences ─────────────────────────────────────────
    _savePrefs() {
      window.saveUserSetting('calendar', 'preferences', this.prefs).catch(() => {});
    },

    _timeFormatFC() {
      return window.getUserTimeFormat() === '12h'
        ? { hour: 'numeric', minute: '2-digit', meridiem: 'short' }
        : { hour: '2-digit', minute: '2-digit', hour12: false };
    },

    updatePref(key, value) {
      this.prefs = { ...this.prefs, [key]: value };
      this._savePrefs();
      if (this.calendar) {
        if (key === 'defaultView') {
          // Route through changeView so that 'agenda' (custom Alpine view) is
          // handled without calling FullCalendar.changeView('agenda') which
          // would crash since FC doesn't know about the custom view.
          this.changeView(value);
        } else if (key === 'firstDay') {
          this.calendar.setOption('firstDay', value);
        } else if (key === 'weekNumbers') {
          this.calendar.setOption('weekNumbers', value);
        } else if (key === 'showDeclined') {
          this.calendar.refetchEvents();
          this.refetchAgenda();
        } else if (key === 'showTasks') {
          // Only the task source needs refreshing, but FullCalendar refetches
          // per source or not at all; the events source is cheap enough.
          this.calendar.refetchEvents();
        }
      }
    },

    // ── Calendar visibility ─────────────────────────────────
    _showAllCalendars() {
      const obj = {};
      this.ownedCalendars.forEach(c => obj[c.uuid] = true);
      this.subscribedCalendars.forEach(c => obj[c.uuid] = true);
      this.externalCalendars.forEach(c => obj[c.uuid] = true);
      this.visibleCalendars = obj;
    },

    // An external calendar added elsewhere (a phone, the API) starts ticked,
    // as one added here does; one this browser listed before and the user
    // unticked stays unticked. Until that list was kept, any external
    // calendar left out of the ticked ones counted as new.
    _tickNewExternalCalendars() {
      let seen = null;
      try { seen = JSON.parse(localStorage.getItem('calendarExternalSeen')); } catch (e) {}
      const known = new Set(Array.isArray(seen) ? seen : Object.keys(this.visibleCalendars));
      const added = this.externalCalendars.filter(c => !known.has(c.uuid));
      if (!added.length) return;
      const visible = { ...this.visibleCalendars };
      added.forEach(c => { visible[c.uuid] = true; });
      this.visibleCalendars = visible;
      this._saveVisibility();
    },

    _saveVisibility() {
      const ids = Object.keys(this.visibleCalendars).filter(k => this.visibleCalendars[k]);
      localStorage.setItem('calendarVisible', JSON.stringify(ids));
      localStorage.setItem(
        'calendarExternalSeen', JSON.stringify(this.externalCalendars.map(c => c.uuid)),
      );
    },

    toggleCalendarVisibility(uuid) {
      this.visibleCalendars = { ...this.visibleCalendars, [uuid]: !this.visibleCalendars[uuid] };
      this._saveVisibility();
      if (this.calendar) this.calendar.refetchEvents();
      this.refetchAgenda();
    },

    resync() {
      if (this.calendar) this.calendar.refetchEvents();
      this.refreshAgenda();
    },

    // ── View controls ───────────────────────────────────────
    calendarPrev() {
      if (this.currentView === 'agenda') return; // no-op in agenda
      if (this.calendar) { this.calendar.prev(); this._syncTitle(); this._syncUrl(); }
    },
    calendarNext() {
      if (this.currentView === 'agenda') return; // no-op in agenda
      if (this.calendar) { this.calendar.next(); this._syncTitle(); this._syncUrl(); }
    },
    calendarToday() {
      if (this.currentView === 'agenda') {
        this.loadAgenda(); // reset to "from now"
        this._syncTitle();
        this._syncUrl();
        return;
      }
      if (this.calendar) { this.calendar.today(); this._syncTitle(); this._syncUrl(); }
    },
    // `restoring`: a back or forward already put the URL in place.
    changeView(view, restoring = false) {
      if (!this.calendar) return;
      this.ctxMenu.open = false;

      if (view === 'agenda') {
        // Agenda is a custom Alpine view, not a FullCalendar view.
        // What changed while another view was on screen left the list alone.
        if (this.currentView !== 'agenda') this.loadAgenda();
        this.currentView = 'agenda';
        this._syncTitle();
        if (!restoring) this._syncUrl();
        return;
      }

      this.calendar.changeView(view);
      this.currentView = view;
      // Coming from the agenda, the grid was still hidden when FullCalendar
      // drew it, and it measured a box with no width.
      this.$nextTick(() => this.calendar.updateSize());
      this.calendar.setOption('selectable', true);
      this._syncTitle();
      if (!restoring) this._syncUrl();
    },
    _syncTitle() {
      if (this.currentView === 'agenda') {
        this.currentTitle = pgettext('calendar view', 'Agenda');
      } else if (this.calendar) {
        this.currentTitle = this.calendar.view.title;
      }
    },

    // ── URL state ───────────────────────────────────────────
    // Map internal view names (FullCalendar identifiers + our custom 'agenda')
    // to clean, user-facing URL slugs. Keeping the internal state as FC names
    // avoids touching every calendar.changeView(...) / view.type callsite.
    _viewToUrl(viewType) {
      return {
        dayGridMonth: 'month',
        timeGridWeek: 'week',
        timeGridDay:  'day',
        agenda:       'agenda',
      }[viewType] || viewType;
    },

    _viewFromUrl(slug) {
      // Also accepts the legacy FC names for bookmark compat.
      return {
        month:         'dayGridMonth',
        week:          'timeGridWeek',
        day:           'timeGridDay',
        agenda:        'agenda',
        // legacy
        dayGridMonth:  'dayGridMonth',
        timeGridWeek:  'timeGridWeek',
        timeGridDay:   'timeGridDay',
        listWeek:      'agenda',
        listAgenda:    'agenda',
      }[slug] || null;
    },

    _buildUrlParams() {
      // Always emit the current view in the URL, even when it matches
      // prefs.defaultView: omitting it would make the URL lie about the
      // current state (shared links, refresh, debugging).
      const params = new URLSearchParams();
      const viewType = this.currentView;
      params.set('view', this._viewToUrl(viewType));
      // Store the current date as YYYY-MM-DD (skipped for agenda since it's always "from now")
      if (viewType !== 'agenda' && this.calendar) {
        // getDate() is the real instant of the current date's start in the
        // grid zone (luxon plugin) or browser-local midnight without one:
        // formatting that instant in the display zone yields the right day
        // key in both cases (toISOString would shift it).
        const tz = this._tz();
        const dateStr = this._dayKeyIn(this.calendar.getDate(), tz);
        const today = this._dayKeyIn(new Date(), tz);
        if (dateStr !== today) params.set('date', dateStr);
      }
      // The poll modal writes ?poll itself; carry it over.
      const poll = new URLSearchParams(window.location.search).get('poll');
      if (poll) params.set('poll', poll);
      if (this.showPanel && this.form.uuid) {
        params.set('event', this.form.uuid);
        // The occurrences of a series share its uuid.
        const slot = this._panelRaw?.original_start;
        if (slot) params.set('original_start', slot);
      }
      return params;
    },

    // Built the same way for every state: returnTo matches addresses
    // character for character.
    _urlOf(params) {
      const qs = params.toString();
      return window.location.pathname + (qs ? '?' + qs : '');
    },

    // View and date changes rewrite the entry: back never steps through days.
    _syncUrl() {
      if (!this.calendar) return;
      window.navHistory.replace(this._urlOf(this._buildUrlParams()));
    },

    // Opening an event adds an entry, so back closes it; opening another one
    // over it only rewrites that entry.
    _recordOpenedEvent() {
      if (!this.calendar) return;
      const url = this._urlOf(this._buildUrlParams());
      if (new URLSearchParams(window.location.search).has('event')) {
        window.navHistory.replace(url);
      } else {
        window.navHistory.push(url);
      }
    },

    // ── Date/time helpers ───────────────────────────────────
    // Form inputs are wall-clock values in the user's configured timezone,
    // whatever the browser zone is (see wallClockToIso in localtime.js).
    toLocalDatetime(isoStr) {
      if (!isoStr) return '';
      if (isoStr.length === 10) return isoStr;
      return window.isoToWallClock(isoStr, this._tz());
    },

    toLocalDate(isoStr) {
      if (!isoStr) return '';
      if (isoStr.length === 10) return isoStr;
      return window.isoToWallClock(isoStr, this._tz()).slice(0, 10);
    },

    _addHour(isoStr) {
      // Instant arithmetic: setHours() would step the browser's wall clock,
      // which a DST switch in the browser's zone turns into 0 or 2 hours.
      return new Date(Date.parse(isoStr) + 3600000).toISOString();
    },

    // ── Display helpers (panel / agenda formatting) ─────────
    _tz() {
      return window.getUserTimeZone ? window.getUserTimeZone() : undefined;
    },

    _locale() {
      return window.getUserLocale ? window.getUserLocale() : undefined;
    },

    _dayKeyIn(d, tz) {
      return dayKeyFormatter(tz).format(d);
    },

    _dayKey(d) {
      return this._dayKeyIn(d, this._tz());
    },

    // Date-only values ('YYYY-MM-DD', all-day events) parse as UTC midnight:
    // format them in UTC so the calendar day never shifts with the user zone.
    _isDateOnly(value) {
      return typeof value === 'string' && value.length === 10;
    },

    _valueDayKey(value) {
      return this._dayKeyIn(new Date(value), this._isDateOnly(value) ? 'UTC' : this._tz());
    },

    _fmtDate(value) {
      if (!value) return '';
      const tz = this._isDateOnly(value) ? 'UTC' : this._tz();
      const d = new Date(value);
      const today = new Date();
      const isToday = this._dayKeyIn(d, tz) === this._dayKey(today);
      const isTomorrow = this._dayKeyIn(d, tz) === this._dayKey(new Date(today.getTime() + 86400000));
      const opts = { timeZone: tz, weekday: 'long', day: 'numeric', month: 'long' };
      if (this._dayKeyIn(d, tz).slice(0, 4) !== this._dayKey(today).slice(0, 4)) opts.year = 'numeric';
      const datePart = d.toLocaleDateString(this._locale(), opts);
      if (isToday) return interpolate(gettext('Today, %(date)s'), { date: datePart }, true);
      if (isTomorrow) return interpolate(gettext('Tomorrow, %(date)s'), { date: datePart }, true);
      return datePart;
    },

    _fmtTime(isoStr) {
      if (!isoStr) return '';
      const tz = this._tz();
      const d = new Date(isoStr);
      return d.toLocaleTimeString(this._locale(), { timeZone: tz, ...window.userClockOptions() });
    },

    _sameDay(a, b) {
      if (!a || !b) return false;
      return this._valueDayKey(a) === this._valueDayKey(b);
    },
  };
};
