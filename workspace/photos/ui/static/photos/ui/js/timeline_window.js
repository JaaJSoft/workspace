// Keeps the timeline's grid bounded however far it scrolls. The rows far
// above or below the screen leave it for a stub of their height, and a stub
// reads its photos again as it comes back into reach: the listing's endpoint
// answers the span between two cursors (?first=&last=, timeline_span.html).
// Shared by the Photos pages and the page of a public album link, as the
// sentinels are (timeline_sentinel.js, loaded first).
//
// A stub takes whole lines of the grid, so the lines around it stay as they
// were laid out and its photos fill the same height when they come back:
// nothing on screen moves either way.

// Screens kept rendered on each side of the one in view.
const TIMELINE_KEPT_SCREENS = 2;
// How far ahead of the screen a stub starts reading, in screens: less than
// what is kept, or a stub would read what was just let go.
const TIMELINE_REACH_SCREENS = 1;
// The fewest photos a stub stands for: about a page.
const TIMELINE_STUB_PHOTOS = 60;
// How long the grid lets a scroll run before it looks for rows to let go.
const TIMELINE_TRIM_DELAY = 200;
// How long a stub whose read failed waits before it tries again.
const TIMELINE_RETRY_DELAY = 5000;

// What the page still reads off a photo whose tile left the grid, as its
// tile named it: the selection outlives the tiles it was made on.
const TIMELINE_KEPT_FACTS = ['viewable', 'albumScoped', 'removable', 'canEditDetails', 'takenAt'];

// The photos each stub stands for, as uuids in page order, and what is kept
// of each. Off the DOM: a stub is one empty element whatever it stands for.
const timelineStubPhotos = new WeakMap();
const timelineLetGo = new Map();
let timelineStubCount = 0;

// The headers, day groups and stubs of a grid in reading order. The pages
// put on top of a timeline opened on a date sit in #timeline-newer, a
// display: contents box at the head of the grid, so they flow in its rows.
function timelineRows(grid) {
  return Array.from(grid.children).flatMap((child) => (
    child.id === 'timeline-newer' ? Array.from(child.children) : [child]
  ));
}

function timelineIsStub(row) {
  return row.hasAttribute('data-timeline-stub');
}

// A row's tiles: itself for a photo laid out on its own, a day group's.
function timelineTiles(row) {
  return row.hasAttribute('data-cursor') ? [row] : Array.from(row.querySelectorAll('[data-cursor]'));
}

// Every photo the grid has shown so far, in page order: the tiles it holds
// and the ones its stubs stand for.
function timelineUuids(grid) {
  return timelineRows(grid).flatMap((row) => (timelineIsStub(row)
    ? timelineStubPhotos.get(row) || []
    : timelineTiles(row).map((tile) => tile.dataset.uuid)));
}

// What a tile said of a photo before it left the grid (TIMELINE_KEPT_FACTS),
// under the names its dataset had; undefined for a photo still on the grid,
// or never shown.
function timelineLetGoPhoto(uuid) {
  return timelineLetGo.get(uuid);
}

// Photos that left the listing (trashed, hidden, taken out of the album):
// the stubs standing for them stop counting them. A stub keeps its height,
// which the read that fills it corrects.
function timelineForget(grid, uuids) {
  const gone = new Set(uuids.filter((uuid) => timelineLetGo.delete(uuid)));
  if (!gone.size) return;
  grid.querySelectorAll('[data-timeline-stub]').forEach((stub) => {
    const photos = timelineStubPhotos.get(stub) || [];
    const left = photos.filter((uuid) => !gone.has(uuid));
    if (left.length !== photos.length) timelineStubHolds(stub, left);
  });
}

function timelineStubHolds(stub, uuids) {
  timelineStubPhotos.set(stub, uuids);
  // The viewer counts them in its "12 / 340" (file_viewer.js).
  const viewable = uuids.filter((uuid) => (timelineLetGo.get(uuid) || {}).viewable === '1');
  stub.dataset.galleryCount = String(viewable.length);
}

// What scrolls the grid, and the stretch of it on screen as { top, bottom }.
// No scroll root means the page itself scrolls (a public album link).
function timelineView(el) {
  const root = timelineScrollRoot(el);
  if (!root) return { top: 0, bottom: document.documentElement.clientHeight };
  const rect = root.getBoundingClientRect();
  return { top: rect.top, bottom: rect.bottom };
}

// The runs of rows a pass lets go, as [from, to] indexes into `rows`, the
// grid's rows measured: { top, bottom, photos, stub, held }. `zone` is the
// stretch kept rendered, { top, bottom }; a run holds `minimum` photos or
// more.
//
// A run is whole lines: rows sharing a top are one line, and a header alone
// on its line goes with the line under it, since the server renders it with
// the first photo it heads. What stays whatever its place: a stub, a row
// marked `held`, a header whose photos are not under it, and the last line,
// which the next page may go on filling. Runs are cut from the far end, so
// what is left over, short of `minimum`, is next to the screen.
function timelineSpans(rows, zone, minimum) {
  const lines = [];
  let line = null;
  rows.forEach((row, index) => {
    const wraps = index === 0 || row.top > rows[index - 1].top + 0.5;
    if (line && !line.stub && !row.stub && (!wraps || line.photos === 0)) {
      line.to = index;
      line.bottom = Math.max(line.bottom, row.bottom);
      line.photos += row.photos;
      line.held = line.held || !!row.held;
      return;
    }
    line = { from: index, to: index, top: row.top, bottom: row.bottom, photos: row.photos, stub: !!row.stub, held: !!row.held };
    lines.push(line);
  });
  if (line) line.held = true;

  const spans = [];
  const cut = (run, above) => {
    let taken = [];
    let photos = 0;
    for (const each of above ? run : run.slice().reverse()) {
      taken.push(each);
      photos += each.photos;
      if (photos < minimum) continue;
      const ends = above ? [taken[0], each] : [each, taken[0]];
      spans.push([ends[0].from, ends[1].to]);
      taken = [];
      photos = 0;
    }
  };
  for (const above of [true, false]) {
    let run = [];
    for (const each of lines) {
      const outside = above ? each.bottom < zone.top : each.top > zone.bottom;
      if (outside && !each.stub && !each.held && each.photos > 0) {
        run.push(each);
      } else {
        cut(run, above);
        run = [];
      }
    }
    cut(run, above);
  }
  return spans;
}

// The cursor of the photo right before row `index`, which a stub taking the
// rows from there on follows; none when they open the grid.
function timelineCursorBefore(rows, index) {
  for (let i = index - 1; i >= 0; i -= 1) {
    if (timelineIsStub(rows[i])) return rows[i].dataset.last;
    const tiles = timelineTiles(rows[i]);
    if (tiles.length) return tiles[tiles.length - 1].dataset.cursor;
  }
  return '';
}

// Lets `rows` go: one stub of `height` takes their place, asking for the
// photos between their first and their last. `follows` is the cursor the
// server decides their headers against.
function timelineLetGoRows(rows, height, follows) {
  const tiles = rows.flatMap(timelineTiles);
  const stub = document.createElement('div');
  timelineStubCount += 1;
  stub.id = `timeline-stub-${timelineStubCount}`;
  // A line of its own, drawn as a faint block: what a scroll faster than
  // the reads shows until the photos are back.
  stub.className = 'basis-full rounded-lg bg-base-200/50';
  stub.style.height = `${Math.max(0, height)}px`;
  stub.dataset.timelineStub = '';
  stub.dataset.first = tiles[0].dataset.cursor;
  stub.dataset.last = tiles[tiles.length - 1].dataset.cursor;
  if (follows) stub.dataset.follows = follows;
  // Where the viewer finds photos the grid does not hold (file_viewer.js).
  stub.dataset.galleryMore = '';
  stub.setAttribute('x-data', 'timelineStub()');
  stub.setAttribute('x-merge', 'before');
  const uuids = [];
  for (const tile of tiles) {
    const uuid = tile.dataset.uuid;
    if (!uuid) continue;
    uuids.push(uuid);
    timelineLetGo.set(uuid, Object.fromEntries(
      TIMELINE_KEPT_FACTS.filter((fact) => fact in tile.dataset).map((fact) => [fact, tile.dataset[fact]]),
    ));
  }
  timelineStubHolds(stub, uuids);
  rows[0].before(stub);
  // With the blank text the template left around them: a node a row, for
  // as long as the page scrolls, is not a bounded grid.
  while (timelineIsBlank(stub.previousSibling)) stub.previousSibling.remove();
  rows.forEach((row) => {
    while (timelineIsBlank(row.nextSibling)) row.nextSibling.remove();
    row.remove();
  });
  return stub;
}

function timelineIsBlank(node) {
  return !!node && node.nodeType === 3 && !node.data.trim();
}

// The photos a stub read are in, right before it. It goes, unless the span
// was cut: it then stays for what is left, from `rest` on, with what is left
// of its height. `top` is where it was before the photos came in.
function timelineFilled(stub, rest, top) {
  const uuids = timelineStubPhotos.get(stub) || [];
  if (!rest) {
    uuids.forEach((uuid) => timelineLetGo.delete(uuid));
    stub.remove();
    return;
  }
  const grid = stub.closest('[data-span-url]');
  const rows = grid ? timelineRows(grid) : [];
  const shown = new Set(grid ? Array.from(grid.querySelectorAll('[data-uuid]'), (tile) => tile.dataset.uuid) : []);
  uuids.filter((uuid) => shown.has(uuid)).forEach((uuid) => timelineLetGo.delete(uuid));
  timelineStubHolds(stub, uuids.filter((uuid) => !shown.has(uuid)));
  stub.dataset.first = rest;
  const follows = timelineCursorBefore(rows, rows.indexOf(stub));
  if (follows) stub.dataset.follows = follows;
  const filled = stub.getBoundingClientRect().top - top;
  stub.style.height = `${Math.max(0, (parseFloat(stub.style.height) || 0) - filled)}px`;
}

// The grid itself: lets go of the rows a scroll left far behind.
window.timelineWindow = function timelineWindow() {
  // Off the component: a timer and listeners are nothing to render from.
  let timer = null;
  let dragging = false;
  let listeners = [];

  return {
    init() {
      timelineLetGo.clear();
      // Without it no stub would ever read its photos back.
      if (!('IntersectionObserver' in window)) return;
      const grid = this.$el;
      const on = (target, type, handler, options) => {
        target.addEventListener(type, handler, options);
        listeners.push(() => target.removeEventListener(type, handler, options));
      };
      const soon = () => this._soon();
      on(timelineScrollRoot(grid) || window, 'scroll', soon, { passive: true });
      on(grid, 'ajax:merged', soon);
      // A tile being dragged must still be there to drop. Read once the
      // event has run: a drag the page refuses never ends.
      on(grid, 'dragstart', (event) => setTimeout(() => {
        dragging = !event.defaultPrevented;
      }));
      on(grid, 'dragend', () => {
        dragging = false;
      });
    },

    destroy() {
      clearTimeout(timer);
      listeners.forEach((off) => off());
      listeners = [];
    },

    _soon() {
      if (timer !== null) return;
      timer = setTimeout(() => {
        timer = null;
        this.trim();
      }, TIMELINE_TRIM_DELAY);
    },

    // Everything is measured before anything is taken out: a stub is as
    // tall as the lines it replaces, so taking one out moves no other.
    trim() {
      const grid = this.$el;
      if (dragging || !grid.isConnected) return;
      const view = timelineView(grid);
      const kept = (view.bottom - view.top) * TIMELINE_KEPT_SCREENS;
      const rows = timelineRows(grid);
      const focused = document.activeElement;
      const measured = rows.map((row) => {
        const rect = row.getBoundingClientRect();
        const stub = timelineIsStub(row);
        return {
          top: rect.top,
          bottom: rect.bottom,
          stub,
          photos: stub ? 0 : timelineTiles(row).length,
          // Taking the focused tile out would hand the focus to the page.
          held: !stub && row.contains(focused),
        };
      });
      const zone = { top: view.top - kept, bottom: view.bottom + kept };
      const gap = parseFloat(getComputedStyle(grid).rowGap) || 0;
      timelineSpans(measured, zone, TIMELINE_STUB_PHOTOS)
        .map(([from, to]) => [
          rows.slice(from, to + 1),
          measured[to + 1].top - measured[from].top - gap,
          timelineCursorBefore(rows, from),
        ])
        .forEach((span) => timelineLetGoRows(...span));
    },
  };
};

// A stub: reads its photos as it scrolls into reach, as a sentinel reads
// the next page, and goes once they are in.
window.timelineStub = function timelineStub() {
  // Off the component, like the grid's.
  let reading = null;
  let wanted = false;
  let retry = null;

  return {
    _observer: null,
    _gone: false,

    init() {
      if (!('IntersectionObserver' in window)) return;
      const reach = `${TIMELINE_REACH_SCREENS * 100}%`;
      this._observer = new IntersectionObserver(
        (entries) => {
          if (entries.some((entry) => entry.isIntersecting)) this._load();
        },
        { root: timelineScrollRoot(this.$el), rootMargin: `${reach} 0px ${reach} 0px` },
      );
      this._observer.observe(this.$el);
    },

    destroy() {
      this._gone = true;
      clearTimeout(retry);
      if (this._observer) this._observer.disconnect();
    },

    // Reads the photos wherever the stub is: the viewer is stepping into
    // them. Resolves once they are in, or the read failed.
    load() {
      wanted = true;
      return this._load();
    },

    // One read at a time, in turn with the sentinels' (timelineLoads). A
    // read that scrolling asked for is dropped, when its turn comes, if the
    // stub has scrolled out of reach meanwhile.
    _load() {
      if (reading) return reading;
      const run = () => {
        if (this._gone || !(wanted || this._inReach())) return undefined;
        return this._read();
      };
      const done = timelineLoads.then(run);
      timelineLoads = done.catch(() => {});
      reading = done.catch(() => this._retryLater()).finally(() => {
        reading = null;
      });
      return reading;
    },

    _inReach() {
      const view = timelineView(this.$el);
      const reach = (view.bottom - view.top) * TIMELINE_REACH_SCREENS;
      const rect = this.$el.getBoundingClientRect();
      return rect.bottom >= view.top - reach && rect.top <= view.bottom + reach;
    },

    // The observer only speaks when the stub comes into reach, and it may
    // have stayed there: watching it anew asks the question again.
    _retryLater() {
      clearTimeout(retry);
      retry = setTimeout(() => {
        if (this._gone || !this._observer) return;
        this._observer.unobserve(this.$el);
        this._observer.observe(this.$el);
      }, TIMELINE_RETRY_DELAY);
    },

    // The photos take the stub's place at the height it held for them. When
    // that height is off (the window was resized since, photos came or
    // went), what follows moves by the difference: the scroll takes it up
    // if any of that is on screen or above it, measured as the sentinel
    // above the grid does.
    async _read() {
      const stub = this.$el;
      const grid = stub.closest('[data-span-url]');
      if (!grid) return;
      const params = new URLSearchParams({ first: stub.dataset.first, last: stub.dataset.last });
      if (stub.dataset.follows) params.set('follows', stub.dataset.follows);
      const base = grid.dataset.spanUrl;
      const url = `${base}${base.includes('?') ? '&' : '?'}${params}`;

      let anchor = null;
      let before = 0;
      let top = 0;
      let rest = '';
      const measure = (event) => {
        rest = event.detail.content.dataset.rest || '';
        top = stub.getBoundingClientRect().top;
        const rows = timelineRows(grid);
        anchor = rows[rows.indexOf(stub) + 1] || null;
        if (anchor) before = anchor.getBoundingClientRect().top;
      };
      // Heard on the stub, before the page hears it: by then the stub is gone.
      const filled = () => timelineFilled(stub, rest, top);
      // An answer without the span (the session expired) leaves the stub be.
      const keep = (event) => event.preventDefault();
      stub.addEventListener('ajax:merge', measure, { once: true });
      stub.addEventListener('ajax:merged', filled, { once: true });
      stub.addEventListener('ajax:missing', keep);
      // On screen while the answer is on its way, it shows that it is.
      stub.classList.add('animate-pulse');
      try {
        await this.$ajax(url, { targets: [`${stub.id}:timeline-span`], focus: false });
      } finally {
        stub.classList.remove('animate-pulse');
        stub.removeEventListener('ajax:merge', measure);
        stub.removeEventListener('ajax:merged', filled);
        stub.removeEventListener('ajax:missing', keep);
      }
      if (!anchor || !anchor.isConnected || before >= timelineView(grid).bottom) return;
      const shift = anchor.getBoundingClientRect().top - before;
      const scroller = timelineScrollRoot(grid) || document.scrollingElement;
      if (shift) scroller.scrollBy({ top: shift, behavior: 'instant' });
    },
  };
};
