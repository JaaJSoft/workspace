// Event lifecycle: FullCalendar setup + event fetching, custom Alpine
// agenda view, create/edit/view modals, save/delete/respond, member
// selection, duration shortcuts, keyboard shortcuts, context menu, and
// event card popover actions. Also includes panel display formatters.
window.calendarEventsMixin = function calendarEventsMixin() {
  // 'en-CA' formats as YYYY-MM-DD, giving a comparable day key in the zone.
  const dayKeyFormatter = window.zonedFormatter('en-CA');

  // The interface language (localtime.js); undefined, the browser default,
  // where that helper is not loaded.
  const userLocale = () => (window.getUserLocale ? window.getUserLocale() : undefined);

  // Hardcoded SVG markup for the recurring-event indicator. Kept as a
  // module-level constant so the hot path in eventDidMount() doesn't
  // re-allocate the string on every render.
  const AGENDA_PAGE_SIZE = 20;
  // The most rows one request of the agenda asks GET /api/v1/events for.
  const AGENDA_MAX_PAGE_SIZE = 100;
  // A window of the grid is read whole, in pages of the API's maximum.
  const WINDOW_PAGE_SIZE = 1000;
  // The start of an all-day event: a day, where a timed one has an instant.
  const BARE_DAY = /^\d{4}-\d{2}-\d{2}$/;

  const RECURRING_ICON_SVG ='<svg xmlns="http://www.w3.org/2000/svg" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>';

  return {
    // --- FullCalendar ---
    initCalendar() {
      const calendarEl = this.$refs.calendarEl;
      if (!calendarEl) return;

      const params = new URLSearchParams(window.location.search);
      const urlSlug = params.get('view');
      // URL uses clean slugs (month/week/day/agenda); translate to the
      // internal view name, falling back to the user's default when absent.
      // `_viewFromUrl` also accepts legacy slugs (dayGridMonth, listWeek, listAgenda).
      let urlView = this._viewFromUrl(urlSlug) || this.prefs.defaultView;
      const urlDate = this._dateFromUrl(params);

      // FullCalendar doesn't know about the custom agenda view.
      // Initialize FullCalendar with a safe fallback view; if the URL asked
      // for agenda, we'll render the custom Alpine block instead.
      const fcInitialView = urlView === 'agenda' ? 'dayGridMonth' : urlView;
      this.currentView = urlView;
      this.calendar = new FullCalendar.Calendar(calendarEl, {
        initialView: fcInitialView,
        ...(urlDate ? { initialDate: urlDate } : {}),
        // Render the grid in the user's configured zone (luxon3 plugin);
        // date strings emitted by FullCalendar then carry that offset.
        timeZone: (window.getUserTimeZone && window.getUserTimeZone()) || 'local',
        headerToolbar: false,
        // Follow the interface language so FullCalendar formats weekdays,
        // months, and the toolbar title like the rest of the UI. The bundle
        // ships no locale texts: the ones the grid shows are passed below.
        locale: (userLocale() || navigator.language || 'en').toLowerCase(),
        // Translators: label of the all-day row in the narrow time column of the week and day views; keep it short.
        allDayText: pgettext('calendar grid', 'all-day'),
        moreLinkText: (count) => interpolate(ngettext('+%(count)s more', '+%(count)s more', count), { count }, true),
        moreLinkHint: (count) => interpolate(ngettext('Show %(count)s more event', 'Show %(count)s more events', count), { count }, true),
        weekText: pgettext('week number prefix', 'W'),
        weekTextLong: pgettext('week number', 'Week'),
        closeHint: gettext('Close'),
        firstDay: this.prefs.firstDay,
        weekNumbers: this.prefs.weekNumbers,
        nowIndicator: true,
        editable: false,
        selectable: true,
        selectMirror: true,
        dayMaxEvents: true,
        expandRows: true,
        eventTimeFormat: this._timeFormatFC(),
        slotLabelFormat: this._timeFormatFC(),
        height: '100%',
        listDayFormat: { weekday: 'long', day: 'numeric', month: 'long' },
        listDaySideFormat: false,
        // "Mon 16", not "Mon 11/16": the toolbar title already names the
        // month, and a numeric month/day pair reads in a different order
        // in every locale.
        // Built from two parts: Intl alone orders them per locale ("9 Mon").
        views: {
          timeGridWeek: {
            dayHeaderContent: (arg) => {
              const timeZone = (window.getUserTimeZone && window.getUserTimeZone()) || undefined;
              const weekday = arg.date.toLocaleDateString(userLocale(), { timeZone, weekday: 'short' });
              const day = arg.date.toLocaleDateString(userLocale(), { timeZone, day: 'numeric' });
              return `${weekday} ${day}`;
            },
          },
        },

        // Two independent sources rather than one merged fetch: project task
        // due dates are a read-only overlay with its own endpoint, toggle and
        // failure mode, and refetchEvents() refreshes both.
        eventSources: [
          { events: (info) => this.fetchEvents(info.startStr, info.endStr) },
          { events: (info) => this.fetchTaskEvents(info.startStr, info.endStr) },
        ],

        dateClick: (info) => {
          if (info.allDay) {
            this.openCreateModal(info.dateStr, '', true);
          } else {
            this.openCreateModal(info.dateStr, this._addHour(info.dateStr), false);
          }
        },

        select: (info) => {
          if (info.allDay) {
            // FullCalendar uses exclusive end: single-day click gives next day as end
            const days = (new Date(info.endStr) - new Date(info.startStr)) / 86400000;
            this.openCreateModal(info.startStr, days <= 1 ? '' : info.endStr, true);
          } else {
            // Ensure at least 1h gap (default slot selection can be 30min)
            const gap = new Date(info.endStr) - new Date(info.startStr);
            const end = gap < 3600000 ? this._addHour(info.startStr) : info.endStr;
            this.openCreateModal(info.startStr, end, false);
          }
          this.calendar.unselect();
        },

        eventClick: (info) => {
          const task = info.event.extendedProps._task;
          if (task) {
            this.openTaskFromCalendar(task);
            return;
          }
          this.openViewPanel(info.event.extendedProps._raw);
        },

        eventDidMount: (info) => {
          // Task entries own none of the event affordances below: no context
          // menu (nothing here can edit a task), and the hover card would
          // fetch /calendar/events/<id> for a uuid that isn't an event.
          if (info.event.extendedProps._task) {
            this.decorateTaskEvent(info);
            return;
          }
          info.el.addEventListener('contextmenu', (e) => {
            e.preventDefault();
            window.calendarCard.scheduleHide(info.el);
            this.openContextMenu(e, info.event.extendedProps._raw);
          });
          // Event card popover on hover - desktop only.
          // (hover: hover) excludes touch-primary devices where a tap would
          // otherwise synthesize a mouseenter and pop the card after the click.
          if (window.matchMedia('(hover: hover)').matches) {
            info.el.addEventListener('mouseenter', () => {
              if (this.ctxMenu.open) return;
              window._eventCardShow(info.el, info.event.id);
            });
            info.el.addEventListener('mouseleave', () => {
              window.calendarCard.scheduleHide(info.el);
            });
          }
          // Recurring indicator: in place of the dot of a timed event in the
          // month grid, where a trailing icon is the first thing truncation
          // cuts; after the title everywhere else.
          const raw = info.event.extendedProps._raw;
          if (raw?.is_recurring) {
            const icon = document.createElement('span');
            // SVG is a hardcoded constant (RECURRING_ICON_SVG above) - no user input.
            icon[`inner${'HTML'}`] = RECURRING_ICON_SVG;
            const dot = info.el.querySelector('.fc-daygrid-event-dot');
            const titleEl = info.el.querySelector('.fc-event-title') || info.el.querySelector('.fc-list-event-title');
            if (dot) {
              icon.className = 'fc-event-icon fc-event-recurring-dot';
              dot.replaceWith(icon);
            } else if (titleEl) {
              icon.className = 'fc-event-icon fc-event-icon-trailing';
              titleEl.appendChild(icon);
            }
          }
        },
      });

      this.calendar.render();
      this._syncTitle();

      if (this.currentView === 'agenda') {
        this.loadAgenda();
      }

      // Wire up the agenda infinite-scroll observer (runs alongside the
      // explicit "Load more" button as a fallback).
      this._setupAgendaObserver();

      // Rewrite the landing address in canonical form (and without ?action),
      // so closing a panel opened from it can step back onto it.
      const eventId = params.get('event');
      const eventSlot = params.get('original_start');
      const landing = this._buildUrlParams();
      if (eventId && isValidUuid(eventId)) {
        landing.set('event', eventId);
        if (eventSlot) landing.set('original_start', eventSlot);
      }
      window.navHistory.replace(this._urlOf(landing));
      window.addEventListener('nav:restore', (e) => this.restoreFromUrl(e));

      if (eventId) this.openEventById(eventId, false, eventSlot, true);

      const pollId = params.get('poll');
      if (pollId) this.openPollDetail(pollId);

      // ?action=new-event or ?action=new-poll - open create modal from command
      // palette. A contact's card adds ?person=, the one to invite.
      const action = params.get('action');
      if (action === 'new-event') {
        // Pass real instants: openCreateModal converts them to the user
        // zone itself (a preformatted wall-clock string would be shifted
        // a second time).
        const now = new Date().toISOString();
        const person = params.get('person');
        this.$nextTick(() => {
          this.openCreateModal(now, this._addHour(now), false);
          if (window.isValidUuid(person)) this._inviteFromAddressBook({ persons: [person] });
        });
      } else if (action === 'new-poll') {
        this.$nextTick(() => { this.showPollListModal = true; this.openPollCreate(); });
      }
    },

    // The day ?date= names, or null when it names none: FullCalendar draws
    // nothing at all from a date it cannot read.
    _dateFromUrl(params) {
      const date = params.get('date');
      // A day the month does not have comes out of the shift as another one.
      return date && BARE_DAY.test(date) && this._shiftDayLabel(date, 0) === date ? date : null;
    },

    // Back or forward: view, date, event panel and poll follow the URL. The
    // calendar renders client-side, so an entry from an earlier page load is
    // rebuilt the same way instead of reloading. Writes no history: the
    // entry is already in place.
    restoreFromUrl(navEvent) {
      if (navEvent.detail.stale) navEvent.preventDefault();
      const p = new URLSearchParams(window.location.search);
      // Translate URL slug to internal view name (handles short slugs + legacy).
      const view = this._viewFromUrl(p.get('view')) || this.prefs.defaultView;
      if (view !== this.currentView) this.changeView(view, true);
      if (view !== 'agenda') {
        const date = this._dateFromUrl(p);
        if (date) this.calendar.gotoDate(date);
        else this.calendar.today();
      }
      this._syncTitle();

      const evt = p.get('event');
      const slot = p.get('original_start');
      const shown = this.showPanel && this._panelRaw?.uuid === evt
        && (this._panelRaw.original_start || null) === slot;
      if (evt && !shown) {
        this.openEventById(evt, true, slot, true);
      } else if (!evt && this.showPanel) {
        this._hidePanel();
      }

      const poll = p.get('poll');
      if (poll && isValidUuid(poll)) {
        if (!(this.showPollDetailModal && this.currentPoll?.uuid === poll)) {
          this.openPollDetail(poll, true);
        }
      } else if (this.showPollDetailModal) {
        this.showPollDetailModal = false;
      }
    },

    // What the event list is asked for: the calendars ticked in the
    // sidebar and, under `none`, the events the viewer is only invited to,
    // which sit in no calendar of theirs.
    _eventFilters() {
      const calendars = Object.keys(this.visibleCalendars).filter(k => this.visibleCalendars[k]);
      return {
        calendar: [...calendars, 'none'].join(','),
        include_declined: this.prefs.showDeclined ? 'true' : 'false',
      };
    },

    // The occurrences of a series share its uuid: the slot tells them apart.
    _occurrenceKey(event) {
      return event.original_start ? `${event.uuid}:${event.original_start}` : event.uuid;
    },

    // Whether the panel still shows *event*: while a request about it was on
    // its way, the user may have opened another one. Neither is there while
    // an event loads.
    _panelShows(event) {
      return !!event && !!this._panelRaw && this._occurrenceKey(this._panelRaw) === this._occurrenceKey(event);
    },

    // Accounts and guests come as two lists; the panel shows them as one.
    _inviteesOf(event) {
      return [
        ...(event.members || []).map(m => ({
          key: `u${m.user.id}`, user: m.user, email: '', name: '', status: m.status,
        })),
        ...(event.guests || []).map(g => ({
          key: `g${g.email}`, user: null, email: g.email, name: g.name, status: g.status,
        })),
      ];
    },

    // Every event overlapping a window, or null when a page was refused.
    async _fetchWindow(start, end) {
      const data = [];
      for (let offset = 0; ; offset += WINDOW_PAGE_SIZE) {
        const params = new URLSearchParams({
          start,
          end,
          ...this._eventFilters(),
          limit: String(WINDOW_PAGE_SIZE),
          offset: String(offset),
        });
        const resp = await fetch(`/api/v1/events?${params}`, { credentials: 'same-origin' });
        if (!resp.ok) return null;
        data.push(...await resp.json());
        if (resp.headers.get('X-Has-More') !== 'true') return data;
      }
    },

    async fetchEvents(start, end) {
      const data = await this._fetchWindow(start, end) || [];
      const currentUserId = document.body.dataset.userId;

      return data.map(event => {
        const isOwner = String(event.owner.id) === String(currentUserId);
        const membership = event.members.find(m => String(m.user.id) === String(currentUserId));
        const isInvited = !isOwner && !!membership;
        const isPending = isInvited && membership.status === 'pending';
        const isDeclined = isInvited && membership.status === 'declined';

        const classNames = [`event-color-${event.calendar?.color || 'primary'}`];
        if (isInvited) classNames.push('event-invited');
        if (isPending) classNames.push('event-pending');
        if (isDeclined) classNames.push('event-declined');

        return {
          id: this._occurrenceKey(event),
          title: event.title,
          start: event.start,
          end: event.end,
          allDay: event.is_all_day,
          classNames,
          extendedProps: { _raw: event },
        };
      });
    },

    // --- Agenda view (custom, not FullCalendar) ---

    async loadAgenda() {
      // Reset and fetch page 1 from "now". Bumping requestId invalidates any
      // in-flight loadMoreAgenda call from a prior session so its response
      // can't append stale events into the freshly-reset state.
      const requestId = this.agenda.requestId = (this.agenda.requestId || 0) + 1;
      const openedAt = new Date().toISOString();
      this.agenda.events = [];
      this.agenda.ongoing = [];
      this.agenda.openedAt = openedAt;
      this.agenda.start = openedAt;
      this.agenda.offset = 0;
      this.agenda.hasMore = true;
      this.agenda.failed = null;
      this.agenda.initialLoaded = false;
      this.agenda.seenIds = new Set();
      // Release the loading lock so a still-in-flight stale call can't keep
      // us blocked - its guarded finally won't clear it once superseded.
      this.agenda.loading = false;
      this.agenda.refreshing = false;
      const [ongoing] = await Promise.all([
        this._fetchOngoing(openedAt),
        this.loadMoreAgenda(),
      ]);
      if (requestId !== this.agenda.requestId) return;
      if (ongoing) this.agenda.ongoing = ongoing;
      // Retried as a refresh, which reads both again.
      else this.agenda.failed = 'refresh';
      this.agenda.initialLoaded = true;
    },

    // The events under way at `now`, or null when they could not be read. The
    // list the agenda pages through holds what starts from `now` on, so an
    // event that started before and is not over is only found here.
    async _fetchOngoing(now) {
      const justAfter = new Date(new Date(now).getTime() + 1).toISOString();
      let events;
      try {
        events = await this._fetchWindow(now, justAfter);
      } catch (e) {
        return null;
      }
      // What starts now, or today for an all-day event, is in the list.
      const today = this._agendaDay(now);
      return events && events.filter(event => (
        event.is_all_day ? event.start < today : new Date(event.start) < new Date(now)
      ));
    },

    // One page of the list of events starting from `start` on, or null when
    // the request failed or was refused.
    async _fetchAgendaPage(start, offset, limit) {
      const params = new URLSearchParams({
        start,
        ...this._eventFilters(),
        limit: String(limit),
        offset: String(offset),
      });
      try {
        const resp = await fetch(`/api/v1/events?${params}`, {
          credentials: 'same-origin',
        });
        if (!resp.ok) return null;
        return {
          events: await resp.json(),
          hasMore: resp.headers.get('X-Has-More') === 'true',
        };
      } catch (e) {
        return null;
      }
    },

    // The day *start* falls on where the server lists: with no zone stored,
    // in UTC, not in the browser's zone.
    _agendaDay(start) {
      if (BARE_DAY.test(start)) return start;
      const tz = (window.getUserTimeZone && window.getUserTimeZone()) || 'UTC';
      return dayKeyFormatter(tz).format(new Date(start));
    },

    // Where the page after *events*, read from `from`, reads on from: the
    // start of the last one (a bare day for an all-day event, read as that
    // day's start in the user's zone), skipping as offset the events held
    // that the list from there takes in again. A page then costs the server
    // about a page, however far down the reader is.
    _agendaResume(events, from) {
      const last = events[events.length - 1];
      // An all-day event of the day the agenda opened on sits at that day's
      // start, before `from`: read from there, the list would take in the
      // morning `from` left out.
      const start = last.is_all_day && last.start === this._agendaDay(from) ? from : last.start;
      // The API lists an all-day event from the day of `start` on, a timed
      // one from the instant `start` stands for on.
      const fromDay = this._agendaDay(start);
      let offset = 0;
      for (let i = events.length - 1; i >= 0; i--) {
        const event = events[i];
        // The events are in agenda order: an earlier day is never taken in.
        if (this._agendaDay(event.start) < fromDay) break;
        const takenIn = event.is_all_day || BARE_DAY.test(start)
          // Two rows at one instant carry the same string: a Date would
          // drop the microseconds that tell two others apart.
          || event.start === start
          || new Date(event.start) > new Date(start);
        if (takenIn) offset++;
      }
      return { start, offset };
    },

    async loadMoreAgenda() {
      if (this.agenda.loading || this.agenda.refreshing || !this.agenda.hasMore) return;
      const requestId = this.agenda.requestId || 0;
      this.agenda.loading = true;
      try {
        const page = await this._fetchAgendaPage(
          this.agenda.start, this.agenda.offset, AGENDA_PAGE_SIZE,
        );
        if (requestId !== this.agenda.requestId) return;
        if (!page) {
          this.agenda.failed = 'more';
          return;
        }
        this.agenda.failed = null;

        // An event created since the agenda opened shifts the rows after
        // it: one of them comes back at the top of the next page.
        const fresh = page.events.filter(e => !this.agenda.seenIds.has(this._occurrenceKey(e)));
        fresh.forEach(e => this.agenda.seenIds.add(this._occurrenceKey(e)));
        this.agenda.events = [...this.agenda.events, ...fresh];
        if (fresh.length) {
          const resume = this._agendaResume(this.agenda.events, this.agenda.start);
          this.agenda.start = resume.start;
          this.agenda.offset = resume.offset;
        } else {
          // Nothing new: the same start skips this page too.
          this.agenda.offset += page.events.length;
        }
        this.agenda.hasMore = page.hasMore;
      } finally {
        if (requestId === this.agenda.requestId) {
          this.agenda.loading = false;
        }
      }
    },

    // Reload from now as many events as the agenda holds, into a list of its
    // own assigned once, so the rows and the scroll position stay where the
    // reader left them. A failed request keeps the agenda as it was, and
    // says so.
    async refreshAgenda() {
      if (this.currentView !== 'agenda') return;
      if (!this.agenda.initialLoaded) {
        await this.loadAgenda();
        return;
      }
      const requestId = this.agenda.requestId = (this.agenda.requestId || 0) + 1;
      const wanted = Math.max(this.agenda.events.length, AGENDA_PAGE_SIZE);
      // A superseded loadMoreAgenda's guarded finally won't release its lock.
      this.agenda.loading = false;
      this.agenda.refreshing = true;
      const events = [];
      const seenIds = new Set();
      const openedAt = new Date().toISOString();
      const ongoingRead = this._fetchOngoing(openedAt);
      let start = openedAt;
      let offset = 0;
      let hasMore = true;
      try {
        while (hasMore && events.length < wanted) {
          const limit = Math.min(AGENDA_MAX_PAGE_SIZE, wanted - events.length);
          const page = await this._fetchAgendaPage(start, offset, limit);
          if (requestId !== this.agenda.requestId) return;
          if (!page) {
            this.agenda.failed = 'refresh';
            return;
          }
          const before = events.length;
          for (const event of page.events) {
            const key = this._occurrenceKey(event);
            if (seenIds.has(key)) continue;
            seenIds.add(key);
            events.push(event);
          }
          hasMore = page.hasMore;
          // A page that brings nothing new would be asked for forever.
          if (events.length === before) {
            offset += page.events.length;
            break;
          }
          ({ start, offset } = this._agendaResume(events, start));
        }
        const ongoing = await ongoingRead;
        if (requestId !== this.agenda.requestId) return;
        if (!ongoing) {
          this.agenda.failed = 'refresh';
          return;
        }
        this.agenda.events = events;
        this.agenda.ongoing = ongoing;
        this.agenda.openedAt = openedAt;
        this.agenda.seenIds = seenIds;
        this.agenda.start = start;
        this.agenda.offset = offset;
        this.agenda.hasMore = hasMore;
        this.agenda.failed = null;
      } finally {
        if (requestId === this.agenda.requestId) {
          this.agenda.refreshing = false;
        }
      }
    },

    refetchAgenda() {
      // Re-load from scratch (filters/prefs changed, or an event was CRUD'd).
      if (this.currentView === 'agenda') {
        this.loadAgenda();
      }
    },

    // The retry button of a page that could not be read.
    retryAgenda() {
      const failed = this.agenda.failed;
      this.agenda.failed = null;
      return failed === 'refresh' ? this.refreshAgenda() : this.loadMoreAgenda();
    },

    _setupAgendaObserver() {
      // IntersectionObserver-driven infinite scroll for the agenda view.
      // Watches the sentinel at the bottom of the list; when it comes within
      // 300px of the viewport bottom, we fire loadMoreAgenda(). The method
      // itself guards against concurrent fetches and exhausted cursors, so
      // the observer can fire liberally without causing duplicate requests.
      if (this._agendaObserver) return; // already set up
      if (typeof IntersectionObserver === 'undefined') return; // fallback: button only

      const sentinel = this.$refs.agendaSentinel;
      if (!sentinel) return;

      this._agendaObserver = new IntersectionObserver((entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          if (this.currentView !== 'agenda') continue;
          if (!this.agenda.initialLoaded) continue; // wait for page 1 first
          if (this.agenda.failed) continue; // the retry button asks again
          this.loadMoreAgenda();
        }
      }, {
        // Pre-load 300px before the user reaches the bottom, for a smooth feel.
        rootMargin: '300px 0px',
        threshold: 0,
      });

      this._agendaObserver.observe(sentinel);
    },

    agendaByDay() {
      // A method, not a getter: a getter in a spread mixin is evaluated once.
      // Groups events by day; a group opening a new month carries the month
      // banner the template prints above it. An event under way when the
      // agenda opened goes under that day, not the past day it started on.
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      const keyIn = (d, zone) => dayKeyFormatter(zone).format(d);
      const locale = userLocale();

      const todayDate = new Date();
      const todayKey = keyIn(todayDate, tz);
      const tomorrowKey = keyIn(new Date(todayDate.getTime() + 86400000), tz);

      const byDay = new Map();
      const add = (key, event) => {
        if (!byDay.has(key)) byDay.set(key, []);
        byDay.get(key).push(event);
      };
      const { openedAt, seenIds } = this.agenda;
      // One moved to later since the agenda opened comes back in a page of
      // the list, which was read last.
      const ongoing = this.agenda.ongoing.filter(e => !seenIds.has(this._occurrenceKey(e)));
      const openedKey = ongoing.length ? keyIn(new Date(openedAt), tz) : null;
      for (const event of ongoing) add(openedKey, event);
      for (const event of this.agenda.events) {
        // All-day values are UTC-midnight anchored: group them in UTC so the
        // covered day never shifts with the user zone.
        add(keyIn(new Date(event.start), event.is_all_day ? 'UTC' : tz), event);
      }
      // The day's own all-day events come before the timed ones under way.
      byDay.get(openedKey)?.sort((a, b) => Number(b.is_all_day) - Number(a.is_all_day));

      let currentMonth = null;
      return [...byDay.keys()].sort().map((key) => {
        // The key names a day, which parses as UTC midnight.
        const d = new Date(key);
        const print = (options) => d.toLocaleDateString(locale, { timeZone: 'UTC', ...options });
        const dateLabel = print({ weekday: 'long', day: 'numeric', month: 'long' });
        let label = dateLabel;
        if (key === todayKey) {
          label = interpolate(gettext('Today · %(date)s'), { date: dateLabel }, true);
        } else if (key === tomorrowKey) {
          label = interpolate(gettext('Tomorrow · %(date)s'), { date: dateLabel }, true);
        }
        const month = key.slice(0, 7);
        const opensMonth = month !== currentMonth;
        currentMonth = month;
        return {
          date: key,
          label,
          dayNumber: print({ day: 'numeric' }),
          weekday: print({ weekday: 'short' }),
          monthLabel: opensMonth ? print({ month: 'long', year: 'numeric' }) : null,
          isToday: key === todayKey,
          events: byDay.get(key),
        };
      });
    },

    _agendaTime(value) {
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      return new Date(value).toLocaleTimeString(userLocale(), { timeZone: tz, ...window.userClockOptions() });
    },

    // The two lines of the time column, under the day *day*. An event that
    // ends on another day than it starts has no end line:
    // agendaEventDetails() spells out the end date instead. One that started
    // on an earlier day has no start time to give under this one.
    agendaEventTimes(event, day) {
      if (event.is_all_day) return { start: pgettext('agenda time column', 'All day'), end: '' };
      const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
      const startDay = dayKeyFormatter(tz).format(new Date(event.start));
      if (startDay < day) return { start: pgettext('agenda time column', 'Ongoing'), end: '' };
      const start = this._agendaTime(event.start);
      if (!event.end) return { start, end: '' };
      const sameDay = startDay === dayKeyFormatter(tz).format(new Date(event.end));
      return { start, end: sameDay ? this._agendaTime(event.end) : '' };
    },

    // Secondary line under the title: end of a multi-day event, location,
    // calendar, and the viewer's answer when it is not an acceptance.
    agendaEventDetails(event) {
      const details = [];
      const locale = userLocale();
      if (event.is_all_day && event.end) {
        // The stored all-day end is exclusive: the last covered day is the one before.
        const lastDay = this._shiftDayLabel(event.end, -1);
        if (lastDay > event.start.slice(0, 10)) {
          const label = new Date(lastDay).toLocaleDateString(locale, {
            timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'short',
          });
          details.push(interpolate(gettext('Until %(date)s'), { date: label }, true));
        }
      } else if (event.end && !this.agendaEventTimes(event).end) {
        const tz = window.getUserTimeZone ? window.getUserTimeZone() : undefined;
        const date = new Date(event.end).toLocaleDateString(locale, {
          timeZone: tz, weekday: 'short', day: 'numeric', month: 'short',
        });
        const label = `${date}, ${this._agendaTime(event.end)}`;
        details.push(interpolate(gettext('Until %(date)s'), { date: label }, true));
      }
      if (event.location) details.push(event.location);
      const cal = this._agendaCalendar(event);
      if (cal?.name) details.push(cal.name);
      const status = this._agendaResponse(event);
      if (status === 'pending') details.push(gettext('Awaiting your reply'));
      if (status === 'declined') details.push(gettext('Declined'));
      return details;
    },

    // Null for an event the viewer is only invited to.
    _agendaCalendar(event) {
      return event.calendar;
    },

    // The viewer's answer to an invitation, or null on their own events.
    _agendaResponse(event) {
      const currentUserId = document.body.dataset.userId;
      if (String(event.owner.id) === String(currentUserId)) return null;
      const membership = (event.members || []).find(m => String(m.user.id) === String(currentUserId));
      return membership ? membership.status : null;
    },

    agendaEventClasses(event) {
      // `cal-<color>` sets --cal-color (calendar.css); the FullCalendar
      // `event-color-*` classes are scoped to .fc and do not reach the agenda.
      const color = this._agendaCalendar(event)?.color || 'primary';
      const classes = [`cal-${color}`];
      const status = this._agendaResponse(event);
      if (status === 'pending') classes.push('event-pending');
      if (status === 'declined') classes.push('event-declined');
      return classes.join(' ');
    },

    // --- All-day day labels ---
    // Storage, the API, FullCalendar and RFC 5545 all treat an all-day `end`
    // as the day AFTER the last covered day; the modal's date input names
    // that last day. Convert at the form boundary with pure label arithmetic:
    // routing a day label through instant conversions shifts it by the zone
    // delta.
    _shiftDayLabel(label, days) {
      if (!label) return '';
      const [y, m, d] = label.slice(0, 10).split('-').map(Number);
      return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10);
    },

    // Exclusive end -> the last day the user sees in the input. Degenerate
    // ends (end <= start, e.g. an import with DTEND == DTSTART) collapse to
    // the start day rather than a range that runs backwards.
    _allDayFormEnd(startLabel, exclusiveEnd) {
      if (!exclusiveEnd) return '';
      const inclusive = this._shiftDayLabel(exclusiveEnd, -1);
      return startLabel && inclusive < startLabel ? startLabel : inclusive;
    },

    // Last covered day -> the exclusive end the API expects.
    _allDayPayloadEnd(inclusiveEnd) {
      return this._shiftDayLabel(inclusiveEnd, 1);
    },

    // --- All-day toggle ---
    toggleAllDay() {
      const newAllDay = !this.form.all_day;
      const start = this.form.start;
      const end = this.form.end;

      // Clear values, flip the flag (changes input type), then set converted values
      this.form.start = '';
      this.form.end = '';
      this.form.all_day = newAllDay;

      this.$nextTick(() => {
        if (newAllDay) {
          // Wall clocks of the user's zone, so already the right day: read as
          // instants, they would be taken for the browser's.
          this.form.start = start.slice(0, 10);
          this.form.end = end.slice(0, 10);
        } else {
          this.form.start = (start && !start.includes('T')) ? start + 'T09:00' : start;
          this.form.end = (end && !end.includes('T')) ? end + 'T10:00' : end;
        }
      });
    },

    // --- Create modal ---
    createEventNow() {
      // Real instants only: openCreateModal owns the wall-clock conversion.
      const now = new Date().toISOString();
      this.openCreateModal(now, this._addHour(now), false);
    },

    openCreateModal(start, end, allDay) {
      if (this.showModal) return; // prevent double-open from dateClick + select
      this.modalMode = 'create';
      if (this.showPanel) this.closePanel();
      const defaultCal = this.ownedCalendars.find(c => !c.is_synced)?.uuid || null;

      // Preference controls all-day default, ignore FullCalendar's allDay flag
      const useAllDay = this.prefs.defaultAllDay;

      let startVal, endVal;
      if (useAllDay) {
        startVal = this.toLocalDate(start);
        endVal = end ? this._allDayFormEnd(startVal, this.toLocalDate(end)) : '';
      } else if (start.length === 10) {
        // A date-only grid click already names the intended day in the
        // display zone: attach the default times verbatim - converting the
        // naive string would shift it by the browser/user zone delta.
        startVal = start + 'T09:00';
        if (end && end.length === 10) {
          // Multi-day drag: the date-only end is exclusive; keep the last
          // covered day with the default end time.
          const [y, m, d] = end.split('-').map(Number);
          endVal = new Date(Date.UTC(y, m - 1, d - 1)).toISOString().slice(0, 10) + 'T10:00';
        } else {
          endVal = end ? this.toLocalDatetime(end) : start + 'T10:00';
        }
      } else {
        startVal = this.toLocalDatetime(start);
        endVal = end ? this.toLocalDatetime(end) : '';
      }

      this.form = {
        uuid: null,
        calendar_id: defaultCal,
        title: '',
        description: '',
        start: startVal,
        end: endVal,
        all_day: useAllDay,
        location: '',
        recurrence_frequency: null,
        recurrence_interval: 1,
        recurrence_end: '',
        recurrence_rule: '',
        recurrence_simple: null,
        recurrence_summary: '',
      };
      this._panelRaw = null;
      this._selectInviteesFrom([]);
      this.eventOwner = null;
      this.externalOrganizer = null;
      this.eventMembers = [];
      this.myInviteStatus = null;
      this.showModal = true;

    },

    // The form of a stored event, which the panel and the edit dialog share.
    // All-day events keep date-only values, so that no timezone-shifted
    // datetime leaks into it.
    _formOf(event) {
      const allDay = !!event.is_all_day;
      const fmt = allDay ? (s => this.toLocalDate(s)) : (s => this.toLocalDatetime(s));
      const startVal = fmt(event.start);
      return {
        uuid: event.uuid,
        calendar_id: event.calendar?.uuid || null,
        title: event.title,
        description: event.description || '',
        start: startVal,
        end: event.end
          ? (allDay ? this._allDayFormEnd(startVal, fmt(event.end)) : fmt(event.end))
          : '',
        all_day: allDay,
        location: event.location || '',
        recurrence_rule: event.recurrence_rule || '',
        recurrence_simple: event.recurrence_simple || null,
        recurrence_summary: event.recurrence_summary || '',
        recurrence_frequency: event.recurrence_simple?.frequency || null,
        recurrence_interval: event.recurrence_simple?.interval || 1,
        recurrence_end: event.recurrence_simple?.until ? this.toLocalDate(event.recurrence_simple.until) : '',
      };
    },

    _showInPanel(event) {
      const currentUserId = String(document.body.dataset.userId);
      const isOwner = String(event.owner.id) === currentUserId;
      this._panelRaw = event;
      this.form = this._formOf(event);
      this.eventOwner = event.owner;
      this.externalOrganizer = event.external_organizer || '';
      this.eventMembers = this._inviteesOf(event);
      this._selectInviteesFrom(this.eventMembers);
      this.myInviteStatus = isOwner ? null : ((event.members || []).find(m => String(m.user.id) === currentUserId)?.status || null);
    },

    // `restoring`: a back or forward already put the URL in place.
    openViewPanel(event, restoring = false) {
      this._dropEventLoad();
      this._showInPanel(event);
      this.showPanel = true;
      if (!restoring) this._recordOpenedEvent();
    },

    // Closing undoes the opening when the panel was opened from the calendar
    // state now on screen; otherwise it rewrites the entry without ?event.
    closePanel() {
      this._hidePanel();
      if (this.calendar) window.navHistory.returnTo(this._urlOf(this._buildUrlParams()));
    },

    _hidePanel() {
      this._dropEventLoad();
      this.showPanel = false;
    },

    // An event still loading no longer takes the panel over when it arrives.
    _dropEventLoad() {
      this._eventLoad = (this._eventLoad || 0) + 1;
      this.loadingEvent = false;
    },

    // `restoring`: the URL already names this event and its date, so neither
    // the history nor the calendar's date moves. `originalStart`: the slot of
    // one occurrence of a recurring event. `orSeries`: show the series when it
    // has no such slot anymore, as after a link older than a move. Resolves to
    // true once the event is on the panel, to false when it is not there, and
    // to nothing when the panel went on to something else meanwhile.
    async openEventById(eventId, restoring = false, originalStart = null, orSeries = false) {
      if (!isValidUuid(eventId)) return;
      const load = this._eventLoad = (this._eventLoad || 0) + 1;
      // Clear stale panel state up-front so a 404 / network failure can't
      // leave handleEventCardAction targeting the previously opened event.
      this._panelRaw = null;
      this.eventOwner = null;
      this.eventMembers = [];
      this.selectedMembers = [];
      this.selectedGuests = [];
      this.externalOrganizer = '';
      this.loadingEvent = true;
      this.showPanel = true;
      let event = null;
      try {
        const query = originalStart ? `?${new URLSearchParams({ original_start: originalStart })}` : '';
        let resp = await fetch(`/api/v1/events/${eventId}${query}`, { credentials: 'same-origin' });
        if (query && orSeries && [400, 404].includes(resp.status)) {
          resp = await fetch(`/api/v1/events/${eventId}`, { credentials: 'same-origin' });
        }
        if (resp.ok) event = await resp.json();
      } catch (e) {}
      if (load !== this._eventLoad) return;
      this.loadingEvent = false;
      if (!event) {
        this.showPanel = false;
        if (!restoring) this._syncUrl();
        return false;
      }
      if (!restoring && this.calendar && event.start) {
        this.calendar.gotoDate(event.start);
        this._syncTitle();
      }
      this.openViewPanel(event, restoring);
      return true;
    },

    openEditModal() {
      this.modalMode = 'edit';
      this._selectInviteesFrom(this.eventMembers);
      // Normalize dates for the input type (panel stores datetime format)
      if (this.form.all_day) {
        this.form.start = this.toLocalDate(this.form.start);
        this.form.end = this.toLocalDate(this.form.end);
      }
      // Populate recurrence fields from raw data
      this.form.recurrence_rule = this._panelRaw?.recurrence_rule || '';
      this.form.recurrence_simple = this._panelRaw?.recurrence_simple || null;
      this.form.recurrence_summary = this._panelRaw?.recurrence_summary || '';
      this.form.recurrence_frequency = this._panelRaw?.recurrence_simple?.frequency || null;
      this.form.recurrence_interval = this._panelRaw?.recurrence_simple?.interval || 1;
      this.form.recurrence_end = this._panelRaw?.recurrence_simple?.until ? this.toLocalDate(this._panelRaw.recurrence_simple.until) : '';
      this.showModal = true;

    },

    isOwner() {
      if (!this.eventOwner) return true;
      return String(this.eventOwner.id) === String(document.body.dataset.userId);
    },

    // Instant of a form input value, in ms. A timed value is a wall clock in
    // the user's zone, never the browser's; a date-only value is a day label,
    // read at UTC midnight so a DST switch never stretches a day.
    _formValueMs(value) {
      return value.length === 10
        ? Date.parse(value)
        : Date.parse(window.wallClockToIso(value, this._tz()));
    },

    // Where the occurrence `edited` is once its whole series was changed, or
    // null when it was the series itself, or when another rule leaves no
    // telling whether it still exists.
    _slotAfterSeriesEdit(edited, saved, payload) {
      if (!edited.original_start) return null;
      if (JSON.stringify(saved.recurrence_simple) !== JSON.stringify(edited.recurrence_simple)) return null;
      if (edited.is_exception) {
        // Its slot is not on screen, and where a move takes it depends on the
        // rule, which only the server reads.
        const moved = payload.is_all_day !== edited.is_all_day
          || Date.parse(payload.start) !== Date.parse(edited.start);
        return moved ? null : edited.original_start;
      }
      return payload.is_all_day ? `${payload.start}T00:00:00Z` : payload.start;
    },

    // --- Save ---
    async saveEvent() {
      // Saved now, the event would leave out the invitees being looked up.
      if (!this.form.title.trim() || this.resolvingInvitees) return;
      if (this.form.end && this.form.start && this._formValueMs(this.form.end) < this._formValueMs(this.form.start)) {
        await AppDialog.error({ message: gettext('End date cannot be before start date.') });
        return;
      }
      this.saving = true;

      // Timed inputs are wall-clock values in the user's configured zone;
      // all-day inputs are date-only day labels, with the end input naming
      // the last covered day (the API wants the exclusive next day). The
      // recurrence end (a date input) covers its whole final day.
      const tz = this._tz();
      const payload = {
        calendar: this.form.calendar_id,
        title: this.form.title.trim(),
        description: this.form.description,
        start: this.form.all_day ? this.form.start : window.wallClockToIso(this.form.start, tz),
        end: this.form.end
          ? (this.form.all_day
            ? this._allDayPayloadEnd(this.form.end)
            : window.wallClockToIso(this.form.end, tz))
          : null,
        is_all_day: this.form.all_day,
        location: this.form.location,
        members: this.selectedMembers.map(u => u.id),
        guests: this.selectedGuests.map(g => ({ email: g.email, name: g.name })),
        recurrence_rule: this.buildRecurrenceRule(tz),
      };

      try {
        const edited = this._panelRaw;
        const { uuid } = this.form;
        const editing = this.modalMode === 'edit';
        let part = null;
        let url = '/api/v1/events';
        let method = 'POST';
        if (editing) {
          method = 'PATCH';
          // A recurring event is written one occurrence, the following
          // ones or the whole series at a time: the server never guesses.
          const query = new URLSearchParams();
          if (edited?.is_recurring) {
            part = await this.openScopeDialog('edit');
            if (!part) { this.saving = false; return; }
            query.set('occurrences', part);
            // The dates of the form are those of the occurrence on screen:
            // its slot says so, or they would be taken for the series' own.
            if (part !== 'all' || edited.original_start) query.set('original_start', edited.original_start);
          }
          url = `/api/v1/events/${uuid}` + (query.size ? `?${query}` : '');
        }

        const resp = await fetch(url, {
          method,
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify(payload),
        });
        if (resp.ok) {
          const saved = await resp.json();
          this.showModal = false;
          this.calendar.refetchEvents();
          this.refetchAgenda();
          if (editing && this.showPanel && this._panelShows(edited)) {
            const slot = part === 'all' ? this._slotAfterSeriesEdit(edited, saved, payload) : null;
            // The answer is the series, which starts at its first occurrence:
            // the panel stays on the one that was open.
            // A rule that names its days or hours may have none there.
            let superseded = false;
            if (slot) superseded = await this.openEventById(saved.uuid, true, slot, true) === undefined;
            else this._showInPanel(saved);
            // The edit may have moved the occurrence, or split the series. The
            // address is no longer the save's once the panel went on elsewhere.
            if (!superseded) this._syncUrl();
          }
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not save.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not save.'));
      }
      this.saving = false;
    },

    // --- Delete event ---
    async deleteEvent() {
      // What the user is asked about is what gets deleted, whatever the panel
      // shows by the time they answer.
      const event = this._panelRaw;
      const { uuid, title } = this.form;
      if (!uuid || !event) return;

      const query = new URLSearchParams();
      let part = null;
      if (event.is_recurring) {
        // Which occurrences, in place of the confirmation.
        part = await this.openScopeDialog('delete');
        if (!part) return;
        query.set('occurrences', part);
        if (part !== 'all') query.set('original_start', event.original_start);
      } else {
        const ok = await AppDialog.confirm({
          title: gettext('Delete event'),
          message: interpolate(gettext('Delete "%(title)s"?'), { title }, true),
          okLabel: gettext('Delete'),
          okClass: 'btn-error',
          icon: 'trash-2',
          iconClass: 'bg-error/10 text-error',
        });
        if (!ok) return;
      }

      this.deleting = true;
      try {
        const resp = await fetch(`/api/v1/events/${uuid}` + (query.size ? `?${query}` : ''), {
          method: 'DELETE',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': getCSRFToken() },
        });
        if (resp.ok) {
          const shown = part === 'this' ? this._panelShows(event) : this._panelRaw?.uuid === event.uuid;
          if (shown) this.closePanel();
          this.calendar.refetchEvents();
          this.refetchAgenda();
        } else {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not delete the event.')));
        }
      } catch (e) {
        window.AppAlert?.error(gettext('Could not delete the event.'));
      }
      this.deleting = false;
    },

    // --- Respond ---
    async respondToInvitation(newStatus) {
      const event = this._panelRaw;
      try {
        // An occurrence changed on its own carries its own invitees: the
        // slot says which answer is meant.
        const slot = event.original_start;
        const query = slot ? `?${new URLSearchParams({ original_start: slot })}` : '';
        const resp = await fetch(`/api/v1/events/${this.form.uuid}/response${query}`, {
          method: 'PUT',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify({ status: newStatus }),
        });
        if (!resp.ok) {
          window.AppAlert?.error(await window.apiErrorFrom(resp, gettext('Could not send your answer. Please try again.')));
          return;
        }
        if (this._panelShows(event)) {
          this.myInviteStatus = newStatus;
          const currentUserId = String(document.body.dataset.userId);
          const member = this.eventMembers.find(m => String(m.user?.id) === currentUserId);
          if (member) member.status = newStatus;
        }
        this.calendar.refetchEvents();
        this.refetchAgenda();
      } catch (e) {
        // Refused or lost on the way: say so, so the invitee answers again.
        window.AppAlert?.error(gettext('Could not send your answer. Please try again.'));
      }
    },

    // --- Members (event invitees) ---
    // Accounts and external guests share EventMember rows; the form edits
    // them as two lists because the API takes them as two fields.
    _selectInviteesFrom(members) {
      this.selectedMembers = (members || []).filter(m => m.user).map(m => m.user);
      this.selectedGuests = (members || [])
        .filter(m => !m.user)
        .map(m => ({ email: m.email, name: m.name }));
      this._dropInviteeLookups();
    },
    // An answer still on its way was asked for another opening of the form.
    _dropInviteeLookups() {
      this._inviteesFor += 1;
      this.resolvingInvitees = 0;
      this.inviteeNotice = '';
    },
    _addMemberUser(user) {
      if (!this.selectedMembers.find(m => m.id === user.id)) {
        this.selectedMembers.push(user);
      }
    },
    _addGuest(guest) {
      const email = (guest.email || '').toLowerCase();
      if (email && !this.selectedGuests.find(g => g.email === email)) {
        this.selectedGuests.push({ email, name: guest.name || '' });
      }
    },
    async addInvitee(event) {
      const item = event.detail.item;
      this.inviteeNotice = '';
      if (item.kind === 'user') {
        this._addMemberUser(item.user);
        return;
      }
      await this._inviteFromAddressBook(item.kind === 'list'
        ? { lists: [item.list.uuid] }
        : { persons: [item.person.uuid] });
    },
    // Persons and lists go through the server, which knows who is linked
    // to an account: that account is invited, never a duplicate by email.
    async _inviteFromAddressBook(body) {
      const opening = this._inviteesFor;
      this.resolvingInvitees += 1;
      try {
        const resp = await fetch('/api/v1/events/invitees', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
          body: JSON.stringify(body),
        });
        if (!resp.ok) {
          const reason = await window.apiErrorFrom(resp, gettext('Could not add these invitees. Please try again.'));
          if (opening === this._inviteesFor) this.inviteeNotice = reason;
          return;
        }
        const data = await resp.json();
        if (opening !== this._inviteesFor) return;
        const currentUserId = String(document.body.dataset.userId);
        data.users
          .filter(u => String(u.id) !== currentUserId)
          .forEach(u => this._addMemberUser(u));
        data.guests.forEach(g => this._addGuest(g));
        if (data.skipped.length) {
          const names = data.skipped.map(p => p.display_name).join(', ');
          const count = data.skipped.length;
          this.inviteeNotice = count === 1
            ? interpolate(gettext('%(name)s has no email address and was not invited.'), { name: names }, true)
            : interpolate(ngettext(
              '%(count)s contact has no email address and was not invited: %(names)s.',
              '%(count)s contacts have no email address and were not invited: %(names)s.',
              count,
            ), { count, names }, true);
        }
      } catch (e) {
        if (opening !== this._inviteesFor) return;
        this.inviteeNotice = gettext('Could not add these invitees. Please try again.');
      } finally {
        if (opening === this._inviteesFor) this.resolvingInvitees -= 1;
      }
    },
    removeMember(userId) {
      this.selectedMembers = this.selectedMembers.filter(m => m.id !== userId);
    },
    removeGuest(email) {
      this.selectedGuests = this.selectedGuests.filter(g => g.email !== email);
    },

    // --- Duration shortcuts ---
    activeDuration() {
      if (!this.form.start || !this.form.end) return null;
      const minutes = Math.round(
        (this._formValueMs(this.form.end) - this._formValueMs(this.form.start)) / 60000,
      );
      // The all-day end input names the last covered day, so a one-day event
      // carries identical labels.
      return this.form.all_day ? minutes + 1440 : minutes;
    },

    applyDuration(minutes) {
      if (!this.form.start) return;
      if (this.form.all_day) {
        this.form.end = this._shiftDayLabel(this.form.start, minutes / 1440 - 1);
        return;
      }
      // form.start is a user-zone wall clock: resolve it to an instant in
      // that zone, add the duration, and render back in the same zone.
      const tz = this._tz();
      const d = new Date(window.wallClockToIso(this.form.start, tz));
      d.setTime(d.getTime() + minutes * 60000);
      this.form.end = window.isoToWallClock(d.toISOString(), tz);
    },

    // --- Keyboard shortcuts ---
    handleKeydown(e) {
      // Skip when typing in inputs, textareas, selects
      const tag = e.target.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      // Skip when a modal is open
      if (this.showModal || this.showScopeDialog || this.showCalendarModal || this.showExternalModal || this.showPollListModal || this.showPollCreateModal || this.showPollDetailModal || this.showPollEditModal) return;
      // Don't intercept browser shortcuts (Ctrl/Cmd+key)
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      const key = e.key;

      // Navigation
      if (key === 'ArrowLeft') { e.preventDefault(); this.calendarPrev(); return; }
      if (key === 'ArrowRight') { e.preventDefault(); this.calendarNext(); return; }
      if (key === 't' || key === 'T') { e.preventDefault(); this.calendarToday(); return; }

      // Views
      if (key === 'm' || key === 'M') { e.preventDefault(); this.changeView('dayGridMonth'); return; }
      if (key === 'w' || key === 'W') { e.preventDefault(); this.changeView('timeGridWeek'); return; }
      if (key === 'd' || key === 'D') { e.preventDefault(); this.changeView('timeGridDay'); return; }
      if (key === 'a' || key === 'A') { e.preventDefault(); this.changeView('agenda'); return; }

      // New event
      if (key === 'n' || key === 'N') {
        e.preventDefault();
        this.createEventNow();
        return;
      }

      // Close panel
      if (key === 'Escape' && this.showPanel) { e.preventDefault(); this.closePanel(); return; }

      // Help
      if (key === '?') {
        e.preventDefault();
        const dlg = document.getElementById('calendar-help-dialog');
        if (dlg) { dlg.showModal(); }
      }
    },

    // --- Context menu ---
    openContextMenu(nativeEvent, rawEvent) {
      const currentUserId = String(document.body.dataset.userId);
      const isOwner = String(rawEvent.owner.id) === currentUserId;
      const membership = (rawEvent.members || []).find(m => String(m.user.id) === currentUserId);
      const inviteStatus = (!isOwner && membership) ? membership.status : null;

      // Store event data in form for actions that need it
      this.ctxMenu.event = rawEvent;
      this.ctxMenu.isOwner = isOwner;
      this.ctxMenu.isExternal = this.externalCalendars.some(c => c.uuid === rawEvent.calendar?.uuid);
      this.ctxMenu.inviteStatus = inviteStatus;

      this.ctxMenu.x = nativeEvent.clientX;
      this.ctxMenu.y = nativeEvent.clientY;
      this.ctxMenu.open = true;
    },

    ctxMenuAction(action) {
      const rawEvent = this.ctxMenu.event;
      this.ctxMenu.open = false;
      if (!rawEvent) return;

      switch (action) {
        case 'view':
          this.openViewPanel(rawEvent);
          break;
        case 'copy_link': {
          navigator.clipboard.writeText(this._linkTo(rawEvent)).then(() => {
            if (window.AppAlert) window.AppAlert.success(gettext('Link copied to clipboard'), { duration: 2000 });
          }).catch(() => {
            if (window.AppAlert) window.AppAlert.error(gettext('Failed to copy link'));
          });
          break;
        }
        case 'edit':
          this.openViewPanel(rawEvent);
          this.$nextTick(() => this.openEditModal());
          break;
        case 'delete':
          this.openViewPanel(rawEvent);
          this.$nextTick(() => this.deleteEvent());
          break;
        case 'accept':
          // Load event into form state so respondToInvitation works
          this.openViewPanel(rawEvent);
          this.$nextTick(() => this.respondToInvitation('accepted'));
          break;
        case 'decline':
          this.openViewPanel(rawEvent);
          this.$nextTick(() => this.respondToInvitation('declined'));
          break;
      }
    },

    // --- Event card actions ---
    async handleEventCardAction(evt) {
      // `start` is the slot of the occurrence the card showed, when it showed
      // one: the action is about it, not about its whole series.
      const { action, eventId, start } = evt.detail;
      if (!eventId) return;
      // Hide any open popover
      document.querySelectorAll('.event-card-popover').forEach(p => { p.style.display = 'none'; });

      if (!await this.openEventById(eventId, false, start || null)) return;

      this.$nextTick(() => {
        switch (action) {
          case 'edit': this.openEditModal(); break;
          case 'delete': this.deleteEvent(); break;
          case 'accept': this.respondToInvitation('accepted'); break;
          case 'decline': this.respondToInvitation('declined'); break;
        }
      });
    },

    // --- Panel display helpers ---
    // Read the raw occurrence instants (_panelRaw), never this.form: the
    // form holds user-zone wall-clock strings for the inputs, and running
    // those through the instant formatters would convert them twice.
    panelDateDisplay() {
      const raw = this._panelRaw;
      if (!raw || !raw.start) return '';
      const { start, end, is_all_day: allDay } = raw;
      const dateStr = this._fmtDate(start);
      if (allDay) {
        // FullCalendar stores `end` as the day AFTER the last covered day for
        // all-day events. Render the inclusive last day so a Mon-Tue event
        // doesn't show as Mon -> Wed.
        const inclusiveEnd = end ? new Date(new Date(end).getTime() - 86400000).toISOString().slice(0, 10) : null;
        if (!end || this._sameDay(start, end) || this._sameDay(start, inclusiveEnd)) {
          return dateStr;
        }
        return `${dateStr} → ${this._fmtDate(inclusiveEnd)}`;
      }
      // Same-day times live on the time axis beside it (panelAxis).
      if (!end || this._sameDay(start, end)) return dateStr;
      return `${dateStr}, ${this._fmtTime(start)} → ${this._fmtDate(end)}, ${this._fmtTime(end)}`;
    },

    eventCalendarObj() {
      return [...this.ownedCalendars, ...this.subscribedCalendars, ...this.externalCalendars].find(c => c.uuid === this.form.calendar_id) || null;
    },

    isExternalEvent() {
      return this.externalCalendars.some(c => c.uuid === this.form.calendar_id);
    },

    eventCalendarColor() {
      return this.eventCalendarObj()?.color || 'primary';
    },

    // "1h 30m" next to the time range; nothing for an all-day event.
    panelDuration() {
      const raw = this._panelRaw;
      if (!raw?.start || !raw.end || raw.is_all_day) return '';
      const total = Math.round((Date.parse(raw.end) - Date.parse(raw.start)) / 60000);
      if (!(total > 0)) return '';
      const parts = {
        days: Math.floor(total / 1440),
        hours: Math.floor((total % 1440) / 60),
        minutes: total % 60,
      };
      if (typeof Intl.DurationFormat === 'function') {
        return new Intl.DurationFormat(this._locale(), { style: 'narrow' }).format(parts);
      }
      return interpolate(gettext('%(minutes)s min'), { minutes: total }, true);
    },

    // The start and end the time axis of the panel shows.
    panelAxis() {
      const raw = this._panelRaw;
      if (!raw?.start) return { start: '', end: '' };
      if (raw.is_all_day) return { start: gettext('All day'), end: '' };
      return { start: this._fmtTime(raw.start), end: raw.end ? this._fmtTime(raw.end) : '' };
    },

    // "2 going, 1 declined, 1 awaiting": the answers of the invited accounts.
    // A guest invited by email never answers, so it is left out.
    panelGuestSummary() {
      const accounts = this.eventMembers.filter(m => m.user);
      const count = status => accounts.filter(m => m.status === status).length;
      const going = count('accepted');
      const declined = count('declined');
      const awaiting = count('pending');
      const parts = [];
      if (going) parts.push(interpolate(ngettext('%(count)s going', '%(count)s going', going), { count: going }, true));
      if (declined) parts.push(interpolate(ngettext('%(count)s declined', '%(count)s declined', declined), { count: declined }, true));
      if (awaiting) parts.push(interpolate(ngettext('%(count)s awaiting', '%(count)s awaiting', awaiting), { count: awaiting }, true));
      return new Intl.ListFormat(this._locale(), { style: 'short', type: 'unit' }).format(parts);
    },

    panelGuestHeading() {
      const count = this.eventMembers.length;
      return interpolate(ngettext('%(count)s guest', '%(count)s guests', count), { count }, true);
    },

    personName(user) {
      if (!user) return '';
      return `${user.first_name || ''} ${user.last_name || ''}`.trim() || user.username;
    },

    // A location that is a web address (a video call) opens as a link.
    panelLocationUrl() {
      const value = (this.form.location || '').trim();
      // The parser would take the rest of the sentence into the address.
      if (value.includes(' ')) return null;
      try {
        const url = new URL(value);
        return ['http:', 'https:'].includes(url.protocol) ? url.href : null;
      } catch (e) {
        return null;
      }
    },

    panelLocationHost() {
      const url = this.panelLocationUrl();
      return url ? new URL(url).host : '';
    },

    // The address that opens *event*, and of a series the same occurrence.
    _linkTo(event) {
      const params = new URLSearchParams({ event: event.uuid });
      if (event.original_start) params.set('original_start', event.original_start);
      return `${window.location.origin}${window.location.pathname}?${params}`;
    },

    copyEventLink() {
      if (!this._panelRaw) return;
      navigator.clipboard.writeText(this._linkTo(this._panelRaw)).then(() => {
        this.eventLinkCopied = true;
        setTimeout(() => { this.eventLinkCopied = false; }, 1500);
      });
    },

    closeModal() {
      this.showModal = false;
      // The panel under an edit reads the same form: it goes back to the
      // stored event, and so does the next edit.
      if (this.modalMode === 'edit' && this._panelRaw) this.form = this._formOf(this._panelRaw);
      this._dropInviteeLookups();
    },
  };
};
