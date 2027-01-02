// Local timezone formatting for <time data-localtime> elements.
// The zone comes from <html data-timezone> (the user's stored setting);
// without it, formatting falls back to the browser timezone. Month names and
// field order follow the interface language (<html lang>).
// The clock (12h or 24h) comes from <html data-time-format>, 24h without it.
// Registers window.convertLocaltimes(root), window.getUserTimeZone(),
// window.getUserLocale(), window.getUserTimeFormat(), window.userClockOptions(),
// window.userTzDayKey(date) and a MutationObserver
// that formats any <time data-localtime> nodes added to the DOM later.
(function () {
  function getUserTimeZone() {
    return document.documentElement.getAttribute('data-timezone') || undefined;
  }

  // The interface language, narrowed to the browser's regional variant of it
  // when it lists one: a French interface in a fr-CA browser formats dates
  // the Canadian way, an English one in an en-GB browser puts the day first.
  // Without a lang attribute, the browser default.
  function getUserLocale() {
    const lang = (document.documentElement.lang || '').toLowerCase();
    if (!lang) return undefined;
    const browserLanguages = typeof navigator === 'undefined' ? [] : (navigator.languages || []);
    const regional = browserLanguages.find((tag) => tag.toLowerCase().split('-')[0] === lang);
    return regional || lang;
  }

  function getUserTimeFormat() {
    return document.documentElement.getAttribute('data-time-format') === '12h' ? '12h' : '24h';
  }

  // Intl options for a time of day on the user's clock, spread next to
  // timeZone. hourCycle rather than hour12: hour12: false reads midnight as
  // "24:00" in some locales.
  function userClockOptions() {
    return getUserTimeFormat() === '12h'
      ? { hour: 'numeric', minute: '2-digit', hourCycle: 'h12' }
      : { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
  }

  // 'en-CA' formats as YYYY-MM-DD, giving a comparable day key in the zone.
  const _dayKeyFormatter = window.zonedFormatter('en-CA');
  function _dayKey(d, tz) {
    return _dayKeyFormatter(tz).format(d);
  }

  function userTzDayKey(d) {
    return _dayKey(d, getUserTimeZone());
  }

  // The day before a 'YYYY-MM-DD' key. Counted on the calendar: a day lasts
  // 23 or 25 hours when the clocks change, so 24 hours earlier can be the
  // same day, or two days before.
  function _previousDayKey(key) {
    const day = new Date(key);
    day.setUTCDate(day.getUTCDate() - 1);
    return day.toISOString().slice(0, 10);
  }

  // 'Feb 5', and 'Feb 5, 2023' when the year is not the current one in the zone.
  function _shortDate(d, tz, clockOptions) {
    const options = { timeZone: tz, month: 'short', day: 'numeric', ...clockOptions };
    if (_dayKey(d, tz).slice(0, 4) !== _dayKey(new Date(), tz).slice(0, 4)) options.year = 'numeric';
    return d.toLocaleDateString(getUserLocale(), options);
  }

  function _dateLabelLocal(d, tz) {
    const target = _dayKey(d, tz);
    const today = _dayKey(new Date(), tz);
    if (target === today) return gettext('Today');
    if (target === _previousDayKey(today)) return gettext('Yesterday');
    return _shortDate(d, tz);
  }

  function _formatLocaltime(el) {
    const iso = el.getAttribute('datetime');
    if (!iso) return;
    const d = new Date(iso);
    if (isNaN(d)) return;
    const tz = getUserTimeZone();
    const fmt = el.dataset.localtime || 'time';
    switch (fmt) {
      case 'time':
        el.textContent = d.toLocaleTimeString(getUserLocale(), { timeZone: tz, ...userClockOptions() });
        break;
      case 'date':
        el.textContent = _dateLabelLocal(d, tz);
        break;
      case 'datetime':
        el.textContent = _shortDate(d, tz, userClockOptions());
        break;
      case 'relative':
        el.textContent = window.formatTimeAgo(d);
        break;
      case 'smart': {
        const isToday = _dayKey(d, tz) === _dayKey(new Date(), tz);
        el.textContent = isToday
          ? d.toLocaleTimeString(getUserLocale(), { timeZone: tz, ...userClockOptions() })
          : _shortDate(d, tz, userClockOptions());
        break;
      }
      case 'full':
        el.textContent = d.toLocaleDateString(getUserLocale(), { timeZone: tz, year: 'numeric', month: 'short', day: 'numeric' }) + ' · ' + d.toLocaleTimeString(getUserLocale(), { timeZone: tz, ...userClockOptions() });
        break;
    }
  }

  const _tzPartsFormatter = window.zonedFormatter('en-CA', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });
  function _tzParts(d, tz) {
    const parts = {};
    for (const p of _tzPartsFormatter(tz).formatToParts(d)) parts[p.type] = p.value;
    return parts;
  }

  function _tzOffsetMs(tz, date) {
    const p = _tzParts(date, tz);
    return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - date.getTime();
  }

  // 'YYYY-MM-DD[THH:MM[:SS]]' wall-clock in tz -> ISO instant. Without tz,
  // falls back to the browser zone (matching new Date(naive) semantics).
  function wallClockToIso(naive, tz) {
    if (!naive) return null;
    if (!tz) return new Date(naive.length === 10 ? naive + 'T00:00' : naive).toISOString();
    const [datePart, timePart] = naive.split('T');
    const [y, mo, d] = datePart.split('-').map(Number);
    const [h = 0, mi = 0, s = 0] = (timePart || '00:00').split(':').map(Number);
    const guess = Date.UTC(y, mo - 1, d, h, mi, s);
    // Second pass fixes instants near DST transitions where the first
    // offset was read on the wrong side of the switch.
    const first = _tzOffsetMs(tz, new Date(guess));
    const second = _tzOffsetMs(tz, new Date(guess - first));
    let ts = guess - second;
    if (_tzOffsetMs(tz, new Date(ts)) !== second) {
      // No instant has this wall clock: it falls in a spring-forward gap.
      // Read it with the offset from before the switch, the smaller one,
      // which lands it after the gap (02:30 -> 03:30) on either side of UTC.
      ts = guess - Math.min(first, second);
    }
    return new Date(ts).toISOString();
  }

  // ISO instant -> 'YYYY-MM-DDTHH:MM' wall-clock in tz (datetime-local value).
  function isoToWallClock(iso, tz) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d)) return '';
    if (!tz) {
      const pad = (n) => String(n).padStart(2, '0');
      return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
    }
    const p = _tzParts(d, tz);
    return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
  }

  window.getUserTimeZone = getUserTimeZone;
  window.getUserLocale = getUserLocale;
  window.getUserTimeFormat = getUserTimeFormat;
  window.userClockOptions = userClockOptions;
  window.userTzDayKey = userTzDayKey;
  window.wallClockToIso = wallClockToIso;
  window.isoToWallClock = isoToWallClock;

  window.convertLocaltimes = function (root) {
    (root || document).querySelectorAll('time[data-localtime]').forEach(_formatLocaltime);
  };

  // Initial conversion
  window.convertLocaltimes();

  // Observe for dynamically added elements
  new MutationObserver(function (mutations) {
    mutations.forEach(function (m) {
      m.addedNodes.forEach(function (n) {
        if (n.nodeType !== 1) return;
        if (n.matches && n.matches('time[data-localtime]')) _formatLocaltime(n);
        if (n.querySelectorAll) n.querySelectorAll('time[data-localtime]').forEach(_formatLocaltime);
      });
    });
  }).observe(document.body, { childList: true, subtree: true });
})();
