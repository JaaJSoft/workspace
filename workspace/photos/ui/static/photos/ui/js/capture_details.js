// Correcting when and where photos were taken, for one photo or a whole
// selection: the Edit date & location dialog (capture_details_dialog.html).
// The `edit` action of POST /api/v1/photos/media/batch does the work; each
// tile says whether the viewer may correct it (data-can-edit-details).

const PHOTOS_MEDIA_BATCH_API = '/api/v1/photos/media/batch';

// What a field of the dialog starts from: nothing changes until asked.
const PHOTOS_CAPTURE_KEEP = 'keep';

// Neither map documents a parser for its links, and a coordinate pair is a
// format of nobody's: these read the few places a position is written in.
const PHOTOS_DEGREES = '([-+]?\\d{1,3}(?:\\.\\d+)?)';
const PHOTOS_TYPED_PAIR = new RegExp(`^${PHOTOS_DEGREES}\\s*[,; ]\\s*${PHOTOS_DEGREES}$`);
// What follows is a label or an accuracy: "40.68,-74.04(Liberty)", "43.3,5.4;u=35".
const PHOTOS_LINKED_PAIR = new RegExp(`^${PHOTOS_DEGREES},\\s*${PHOTOS_DEGREES}`);
const PHOTOS_GOOGLE_PIN = new RegExp(`!3d${PHOTOS_DEGREES}!4d${PHOTOS_DEGREES}`);
const PHOTOS_GOOGLE_VIEW = new RegExp(`@${PHOTOS_DEGREES},${PHOTOS_DEGREES}`);

function photosLinkPosition(text) {
  let link;
  try {
    link = new URL(text.includes(':') ? text : `https://${text}`);
  } catch (e) {
    return null;
  }
  const query = link.searchParams;
  // OpenStreetMap: a marker (?mlat=..&mlon=..) wins over the view (#map=z/lat/lon).
  const view = (new URLSearchParams(link.hash.slice(1)).get('map') || '').split('/').slice(1);
  // Google Maps: the dropped pin (!3d..!4d..), then the view (@lat,lon), then ?q=lat,lon.
  for (const [value, pattern] of [
    [`${query.get('mlat')},${query.get('mlon')}`, PHOTOS_LINKED_PAIR],
    [view.join(','), PHOTOS_LINKED_PAIR],
    [link.pathname, PHOTOS_GOOGLE_PIN],
    [link.pathname, PHOTOS_GOOGLE_VIEW],
    [query.get('q') || query.get('query') || query.get('ll') || '', PHOTOS_LINKED_PAIR],
    [link.protocol === 'geo:' ? link.pathname : '', PHOTOS_LINKED_PAIR],
  ]) {
    // The "+" of a positive coordinate reads as a space in a query.
    const match = value.trim().match(pattern);
    if (match) return match;
  }
  return null;
}

// "lat, lon" as typed or copied (the properties panel's own format), a
// geo: URI, or a link to OpenStreetMap or Google Maps. Returns
// { latitude, longitude }, or null when the text holds no valid position.
function photosParseCoordinates(text) {
  const value = String(text || '').trim();
  if (!value) return null;
  // A map's share button copies the name of the place in front of its link.
  const match = value.match(PHOTOS_TYPED_PAIR)
    || [value, ...value.split(' ')].map(photosLinkPosition).find(Boolean);
  if (!match) return null;
  const latitude = Number(match[1]);
  const longitude = Number(match[2]);
  if (Math.abs(latitude) > 90 || Math.abs(longitude) > 180) return null;
  return { latitude, longitude };
}

// The signed number of minutes a shift of `days`, `hours`, `minutes`
// moves by, later when `sign` is 1 and earlier when it is -1.
function photosShiftMinutes(sign, days, hours, minutes) {
  const total = (Number(days) || 0) * 1440 + (Number(hours) || 0) * 60 + (Number(minutes) || 0);
  return sign < 0 ? -total : total;
}

// The request body the dialog's `state` asks for, or null when it asks
// for nothing the server would take.
function photosCaptureBody(uuids, state) {
  const body = { uuids };
  if (state.dateMode === 'shift') {
    const minutes = photosShiftMinutes(state.shiftSign, state.shiftDays, state.shiftHours, state.shiftMinutes);
    if (!minutes) return null;
    body.date_mode = 'shift';
    body.shift_minutes = minutes;
  } else if (state.dateMode === 'set') {
    if (!state.date) return null;
    body.date_mode = 'set';
    body.date = state.date;
    body.time = state.time || null;
  } else if (state.dateMode === 'restore') {
    body.date_mode = 'restore';
  }
  if (state.locationMode === 'set') {
    const position = photosParseCoordinates(state.coordinates);
    if (!position) return null;
    body.location_mode = 'set';
    body.latitude = position.latitude;
    body.longitude = position.longitude;
  } else if (state.locationMode === 'clear' || state.locationMode === 'restore') {
    body.location_mode = state.locationMode;
  }
  if (!body.date_mode && !body.location_mode) return null;
  return body;
}

// The wall clock of `iso` as the date and time inputs read it:
// { date: 'YYYY-MM-DD', time: 'HH:MM' }, empty strings without a date. The
// tile renders it in the viewer's timezone, the one the server reads the
// inputs in, so the string is read as is rather than through the browser's.
function photosWallClock(iso) {
  const match = String(iso || '').match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
  return match ? { date: match[1], time: match[2] } : { date: '', time: '' };
}

// `iso`'s wall clock moved by `minutes`, formatted for the preview.
function photosShiftedWallClock(iso, minutes) {
  const { date, time } = photosWallClock(iso);
  if (!date) return '';
  const at = new Date(`${date}T${time}:00Z`);
  at.setUTCMinutes(at.getUTCMinutes() + minutes);
  const locale = window.getUserLocale ? window.getUserLocale() : undefined;
  return at.toLocaleString(locale, {
    year: 'numeric', month: 'short', day: 'numeric', ...window.userClockOptions(), timeZone: 'UTC',
  });
}

function photosCaptureState() {
  return {
    uuids: [],
    // The first dated photo of the selection, as an ISO string: what the
    // shift preview and the set fields start from.
    sample: '',
    dateMode: PHOTOS_CAPTURE_KEEP,
    shiftSign: 1,
    shiftDays: 0,
    shiftHours: 0,
    shiftMinutes: 0,
    date: '',
    time: '',
    locationMode: PHOTOS_CAPTURE_KEEP,
    coordinates: '',
    saving: false,
  };
}

window.photosCaptureDetailsMixin = function photosCaptureDetailsMixin() {
  return {
    captureDialog: photosCaptureState(),

    // Whether the viewer may correct every photo of `uuids`, as the page
    // was rendered for them.
    canEditCaptureDetails(uuids) {
      return uuids.length > 0
        && uuids.every((uuid) => this._photoData(uuid).canEditDetails === '1');
    },

    selectionEditsDetails() {
      return !this.selectionBusy && this.canEditCaptureDetails(this.selection);
    },

    openCaptureDialog(uuids) {
      this.closeSelectionMenu();
      if (!this.canEditCaptureDetails(uuids)) return;
      const sample = uuids
        .map((uuid) => this._photoData(uuid).takenAt)
        .find((iso) => iso) || '';
      const parts = photosWallClock(sample);
      this.captureDialog = {
        ...photosCaptureState(),
        uuids: uuids.slice(),
        sample,
        date: parts.date,
        // One photo starts from its own time; a batch keeps each one's.
        time: uuids.length === 1 ? parts.time : '',
      };
      document.getElementById('capture-details-dialog')?.showModal();
    },

    closeCaptureDialog() {
      document.getElementById('capture-details-dialog')?.close();
    },

    captureCountLabel() {
      return photosCountLabel(this.captureDialog.uuids.length);
    },

    captureCoordinates() {
      return photosParseCoordinates(this.captureDialog.coordinates);
    },

    captureMapUrl() {
      const position = this.captureCoordinates();
      if (!position) return '';
      const { latitude, longitude } = position;
      return `https://www.openstreetmap.org/?mlat=${latitude}&mlon=${longitude}#map=16/${latitude}/${longitude}`;
    },

    // "14 Jul 2024, 10:00 → 14 Jul 2024, 12:00" for the first dated photo,
    // empty when the selection has none or the shift is nothing.
    captureShiftPreview() {
      const d = this.captureDialog;
      const minutes = photosShiftMinutes(d.shiftSign, d.shiftDays, d.shiftHours, d.shiftMinutes);
      if (!d.sample || !minutes) return '';
      return `${photosShiftedWallClock(d.sample, 0)} → ${photosShiftedWallClock(d.sample, minutes)}`;
    },

    captureCanSave() {
      return !this.captureDialog.saving
        && photosCaptureBody(this.captureDialog.uuids, this.captureDialog) !== null;
    },

    async saveCaptureDetails() {
      const d = this.captureDialog;
      const body = photosCaptureBody(d.uuids, d);
      if (!body || d.saving) return;
      d.saving = true;
      let result;
      try {
        const { uuids, ...data } = body;
        result = await photosBatch(PHOTOS_MEDIA_BATCH_API, 'edit', uuids, data);
      } catch (err) {
        if (err.remaining) {
          // The first thousands went through: a second try on the whole
          // selection would shift them twice.
          d.uuids = err.remaining;
          window.AppAlert.error(interpolate(ngettext(
            'Only some photos were updated: %(count)s is left, try again',
            'Only some photos were updated: %(count)s are left, try again',
            err.remaining.length,
          ), { count: err.remaining.length }, true));
          this._refresh(['photos-nav', 'photos-content']);
          return;
        }
        window.AppAlert.error(err.reason || gettext('Failed to update the photos'));
        return;
      } finally {
        d.saving = false;
      }
      this.closeCaptureDialog();
      window.AppAlert.success(photosCaptureReport(body, result, d.uuids.length), { duration: 3000 });
      if (this.selection.length) this.clearSelection();
      if (this.propertiesUuid && d.uuids.includes(this.propertiesUuid)) this.reloadPropertiesPanel();
      // A date moves photos to other days and months, or out of Undated.
      this._refresh(['photos-nav', 'photos-content']);
    },
  };
};

// What the success toast says once the server answered the photos `result`
// for `body` on `total` photos. A shift leaves an undated photo undated.
function photosCaptureReport(body, result, total) {
  const dated = result.filter((media) => media.taken_at !== null).length;
  if (body.date_mode === 'shift' && dated < total) {
    const skipped = total - dated;
    const moved = interpolate(ngettext(
      'Moved %(count)s photo', 'Moved %(count)s photos', dated,
    ), { count: dated }, true);
    return interpolate(ngettext(
      '%(moved)s, %(count)s without a date left as is',
      '%(moved)s, %(count)s without a date left as is',
      skipped,
    ), { moved, count: skipped }, true);
  }
  if (body.date_mode === 'restore' || body.location_mode === 'restore') {
    return interpolate(ngettext(
      'Reading %(count)s photo again from the file', 'Reading %(count)s photos again from the file', total,
    ), { count: total }, true);
  }
  return interpolate(ngettext('Updated %(count)s photo', 'Updated %(count)s photos', total), { count: total }, true);
}
