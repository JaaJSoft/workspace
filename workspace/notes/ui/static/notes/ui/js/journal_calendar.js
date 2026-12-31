// ── Journal calendar ─────────────────────────────────────
// A month of the journal, spread into notesApp(). Every date is a day key
// ('YYYY-MM-DD') worked out in UTC, so the grid never depends on the
// browser's zone: "today" is the only date read from the clock, and it is
// the user's configured zone that names it (userTzDayKey).

// Six weeks: every month fits, and the grid keeps one height from a month to the next.
const JOURNAL_CALENDAR_DAYS = 42;

window.journalCalendar = (function journalCalendar() {
    function parse(key) {
        const [y, m, d] = key.split('-').map(Number);
        return new Date(Date.UTC(y, m - 1, d || 1));
    }

    function key(date) {
        return date.toISOString().slice(0, 10);
    }

    function addDays(dayKey, count) {
        const date = parse(dayKey);
        date.setUTCDate(date.getUTCDate() + count);
        return key(date);
    }

    // The same day of another month, held to that month's last day (31 Jan + 1 month = 28 Feb).
    function addMonths(dayKey, count) {
        const date = parse(dayKey);
        const day = date.getUTCDate();
        const target = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + count, 1));
        const last = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate();
        target.setUTCDate(Math.min(day, last));
        return key(target);
    }

    function monthOf(dayKey) {
        return dayKey.slice(0, 7);
    }

    function weekday(dayKey) {
        return parse(dayKey).getUTCDay();
    }

    // The 42 day keys shown for a month ('YYYY-MM'), starting on the week's
    // first day (0 = Sunday, 1 = Monday...).
    function grid(month, weekStart) {
        const first = month + '-01';
        const lead = (weekday(first) - weekStart + 7) % 7;
        const start = addDays(first, -lead);
        const days = [];
        for (let i = 0; i < JOURNAL_CALENDAR_DAYS; i++) days.push(addDays(start, i));
        return days;
    }

    // First and last day of the week holding dayKey.
    function weekBounds(dayKey, weekStart) {
        const offset = (weekday(dayKey) - weekStart + 7) % 7;
        const start = addDays(dayKey, -offset);
        return [start, addDays(start, 6)];
    }

    return { parse, addDays, addMonths, monthOf, weekday, grid, weekBounds };
})();

window.notesJournalCalendarMixin = function notesJournalCalendarMixin(config) {
    const cal = window.journalCalendar;
    const weekStart = Number.isInteger(config && config.weekStart) ? config.weekStart : 1;

    function format(dayKey, options) {
        const locale = window.getUserLocale ? window.getUserLocale() : undefined;
        return cal.parse(dayKey).toLocaleDateString(locale, { timeZone: 'UTC', ...options });
    }

    return {
        calMonth: null,
        // The day that holds the keyboard focus of the grid (roving tabindex).
        calFocus: null,
        // Day key -> uuid of its note, for the days of the grid on screen.
        calEntries: {},
        calLoading: false,
        // An empty day the user picked: it is offered, not created.
        calPending: null,
        _calGen: 0,
        // The month calEntries were loaded for, and the request loading one:
        // a day is only known to be empty once its month has answered.
        _calLoaded: null,
        _calRequest: null,
        _calPickGen: 0,

        calToday() {
            return window.userTzDayKey
                ? window.userTzDayKey(new Date())
                : new Date().toISOString().slice(0, 10);
        },

        // Back to the month of today, as the journal opens on today's note.
        calReset() {
            const today = this.calToday();
            this.calMonth = cal.monthOf(today);
            this.calFocus = today;
            this.calPending = null;
            return this.calLoadMonth();
        },

        calDays() {
            if (!this.calMonth) return [];
            const today = this.calToday();
            const selected = this.calSelectedDay();
            return cal.grid(this.calMonth, weekStart).map((day) => ({
                key: day,
                number: Number(day.slice(8)),
                inMonth: cal.monthOf(day) === this.calMonth,
                isToday: day === today,
                isSelected: day === selected,
                hasNote: Object.prototype.hasOwnProperty.call(this.calEntries, day),
            }));
        },

        calWeeks() {
            const days = this.calDays();
            const weeks = [];
            for (let i = 0; i < days.length; i += 7) weeks.push(days.slice(i, i + 7));
            return weeks;
        },

        calWeekdays() {
            const first = cal.grid(this.calMonth || cal.monthOf(this.calToday()), weekStart).slice(0, 7);
            return first.map((day) => ({
                key: day,
                short: format(day, { weekday: 'narrow' }),
                long: format(day, { weekday: 'long' }),
            }));
        },

        calTitle() {
            return this.calMonth ? format(this.calMonth + '-01', { month: 'long', year: 'numeric' }) : '';
        },

        calDayLabel(day) {
            const date = format(day.key, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
            return day.hasNote
                ? interpolate(gettext('%(date)s, has a note'), { date: date }, true)
                : date;
        },

        calPendingLabel() {
            if (!this.calPending) return '';
            const date = format(this.calPending, { weekday: 'long', day: 'numeric', month: 'long' });
            return interpolate(gettext('No note for %(date)s.'), { date: date }, true);
        },

        // The day offered for creation, else the day of the open note when
        // it is one of the journal's days.
        calSelectedDay() {
            if (this.calPending) return this.calPending;
            const note = this.selectedNote;
            if (note && note.parent && note.parent.uuid === this.notePrefs.journalFolderUuid) {
                const match = /^(\d{4}-\d{2}-\d{2})\.md$/.exec(note.name || '');
                if (match) return match[1];
            }
            return null;
        },

        // Folded away until the user unfolds it, and remembered either way.
        calIsOpen() {
            return !!this.notePrefs.journalCalendar;
        },

        calToggle() {
            const open = !this.calIsOpen();
            this._updatePref('journalCalendar', open);
            if (!open) {
                this.calPending = null;
                // A pick still waiting for its month would offer its day once
                // folded, and a month still on its way would overwrite what
                // changes meanwhile: drop both, unfolding loads the month again.
                // Notes made while folded are not in the marks either, so no
                // day counts as empty again until that month has answered.
                this._calPickGen++;
                this._calGen++;
                this._calLoaded = null;
                this.calLoading = false;
            } else if (this.calMonth) {
                this.calLoadMonth();
            } else {
                this.calReset();
            }
        },

        // One request for the six weeks on screen, whatever the journal
        // holds; none while the calendar is folded.
        calLoadMonth() {
            if (!this.calIsOpen() || !this.calMonth || !this.notePrefs.journalFolderUuid) return;
            this._calRequest = this._calFetchMonth(this.calMonth, ++this._calGen);
            return this._calRequest;
        },

        async _calFetchMonth(month, gen) {
            const days = cal.grid(month, weekStart);
            this.calLoading = true;
            try {
                const resp = await fetch('/api/v1/notes/journal-entries?date_after=' + days[0]
                    + '&date_before=' + days[days.length - 1] + '&limit=' + JOURNAL_CALENDAR_DAYS);
                if (gen !== this._calGen || !resp.ok) return;
                const entries = {};
                for (const entry of await resp.json()) entries[entry.date] = entry.uuid;
                if (gen !== this._calGen) return;
                this.calEntries = entries;
                this._calLoaded = month;
            } catch (e) {
                // Kept as they were: a failed refresh is no reason to unmark the month.
            } finally {
                if (gen === this._calGen) this.calLoading = false;
            }
        },

        // A request started before a local change would answer with the
        // journal as it was: start a fresh one, which drops the older answer.
        _calRefreshIfLoading() {
            if (this.calLoading) this.calLoadMonth();
        },

        calShowMonth(month, focus) {
            this.calPending = null;
            this.calFocus = focus || month + '-01';
            if (month === this.calMonth) return;
            this.calMonth = month;
            this.calLoadMonth();
        },

        calShiftMonth(count) {
            const focus = cal.addMonths(this.calFocus || this.calMonth + '-01', count);
            this.calShowMonth(cal.monthOf(focus), focus);
        },

        calGoToToday() {
            const today = this.calToday();
            this.calShowMonth(cal.monthOf(today), today);
            this.calPick(today);
        },

        // A day with a note opens it; an empty one is only offered: browsing
        // the calendar must not fill the folder with empty notes.
        async calPick(dayKey) {
            const pick = ++this._calPickGen;
            const month = cal.monthOf(dayKey);
            this.calFocus = dayKey;
            if (month !== this.calMonth) this.calShowMonth(month, dayKey);
            if (this._calLoaded !== month) {
                // The marks on screen belong to another month, or are still
                // on their way: an unmarked day may well have a note.
                this.calPending = null;
                if (!this.calLoading) this.calLoadMonth();
                await this._calRequest;
                if (pick !== this._calPickGen || this._calLoaded !== month) return;
            }
            const uuid = this.calEntries[dayKey];
            if (!uuid) {
                this.calPending = dayKey;
                return;
            }
            this.calPending = null;
            if (this.selectedNote && this.selectedNote.uuid === uuid) return;
            const listed = this.notes.find((n) => n.uuid === uuid);
            if (listed) {
                await this.selectNote(listed);
            } else {
                await this.selectNoteById(uuid);
            }
        },

        async calCreatePending() {
            const day = this.calPending;
            const journalUuid = this.notePrefs.journalFolderUuid;
            if (!day || !journalUuid) return;
            const note = await this._createMdFile(day + '.md', journalUuid);
            if (!note) return;
            this.calEntries = { ...this.calEntries, [day]: note.uuid };
            this._calRefreshIfLoading();
            if (this.calPending === day) this.calPending = null;
            if (this.activeView === 'journal') this._insertJournalNote(note);
            await this.selectNote(note);
        },

        // The list is sorted by name, newest day first.
        _insertJournalNote(note) {
            if (this.notes.some((n) => n.uuid === note.uuid)) return;
            const index = this.notes.findIndex((n) => n.name < note.name);
            if (index === -1) {
                if (!this.hasMoreNotes) this.notes.push(note);
            } else {
                this.notes.splice(index, 0, note);
            }
        },

        calForget(uuid) {
            const day = Object.keys(this.calEntries).find((d) => this.calEntries[d] === uuid);
            if (!day) return;
            const entries = { ...this.calEntries };
            delete entries[day];
            this.calEntries = entries;
            this._calRefreshIfLoading();
        },

        // The marks belong to a folder that is no longer the journal's, and so
        // does the answer of a request still on its way.
        calForgetAll() {
            this._calPickGen++;
            this._calGen++;
            this._calLoaded = null;
            this.calLoading = false;
            this.calPending = null;
            this.calEntries = {};
        },

        calKeydown(event) {
            const focus = this.calFocus;
            if (!focus) return;
            let target = null;
            switch (event.key) {
                case 'ArrowLeft': target = cal.addDays(focus, -1); break;
                case 'ArrowRight': target = cal.addDays(focus, 1); break;
                case 'ArrowUp': target = cal.addDays(focus, -7); break;
                case 'ArrowDown': target = cal.addDays(focus, 7); break;
                case 'Home': target = cal.weekBounds(focus, weekStart)[0]; break;
                case 'End': target = cal.weekBounds(focus, weekStart)[1]; break;
                case 'PageUp': target = cal.addMonths(focus, event.shiftKey ? -12 : -1); break;
                case 'PageDown': target = cal.addMonths(focus, event.shiftKey ? 12 : 1); break;
                case 'Escape':
                    if (!this.calPending) return;
                    this.calPending = null;
                    event.preventDefault();
                    event.stopPropagation();
                    return;
                default: return;
            }
            event.preventDefault();
            event.stopPropagation();
            if (cal.monthOf(target) !== this.calMonth) {
                this.calShowMonth(cal.monthOf(target), target);
            } else {
                this.calFocus = target;
            }
            this.$nextTick(() => {
                const grid = this.$refs.journalCalendarGrid;
                const button = grid && grid.querySelector('[data-day="' + target + '"]');
                if (button) button.focus();
            });
        },
    };
};
