'use strict';

// The grid that keeps only the rows around the screen (timeline_window.js):
// which rows a pass lets go, what the stub standing for them remembers, and
// how it reads them back. That nothing moves on a real layout is the e2e
// suite's to prove (test_timeline_window.py).

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

const dataKey = (name) => name.replace(/^data-/, '').replace(/-(\w)/g, (_, c) => c.toUpperCase());

// A node of the tree: an element, or the blank text a template leaves
// between two of them.
class Node {
  constructor(nodeType) {
    this.nodeType = nodeType;
    this.parent = null;
    this.isConnected = true;
  }

  get nextSibling() {
    return this.parent.nodes[this.parent.nodes.indexOf(this) + 1] || null;
  }

  get previousSibling() {
    return this.parent.nodes[this.parent.nodes.indexOf(this) - 1] || null;
  }

  before(...nodes) {
    nodes.forEach((node) => { node.parent = this.parent; });
    this.parent.nodes.splice(this.parent.nodes.indexOf(this), 0, ...nodes);
  }

  remove() {
    this.parent.nodes.splice(this.parent.nodes.indexOf(this), 1);
    this.isConnected = false;
  }
}

class Text extends Node {
  constructor(data) {
    super(3);
    this.data = data;
  }
}

// Just enough of an element for the script: attributes read through
// `dataset`, the few selectors it asks for, and a place in a tree.
class El extends Node {
  constructor({ id = '', data = {}, top = 0, height = 0, children = [] } = {}) {
    super(1);
    this.id = id;
    this.dataset = { ...data };
    this.attributes = {};
    this.style = {};
    this.className = '';
    const classes = new Set();
    this.classList = { add: (name) => classes.add(name), remove: (name) => classes.delete(name), contains: (name) => classes.has(name) };
    this.top = top;
    this.height = height;
    this.nodes = [];
    this.listeners = {};
    children.forEach((child) => this.append(child));
  }

  get children() {
    return this.nodes.filter((node) => node.nodeType === 1);
  }

  append(child) {
    child.parent = this;
    this.nodes.push(child);
  }

  hasAttribute(name) {
    return name in this.attributes || dataKey(name) in this.dataset;
  }

  setAttribute(name, value) {
    this.attributes[name] = value;
  }

  descendants() {
    return this.children.flatMap((child) => [child, ...child.descendants()]);
  }

  querySelectorAll(selector) {
    const names = selector.split(',').map((part) => /\[([\w-]+)\]/.exec(part)[1]);
    return this.descendants().filter((el) => names.some((name) => el.hasAttribute(name)));
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  contains(el) {
    return el === this || this.descendants().includes(el);
  }

  closest(selector) {
    for (let el = this; el; el = el.parent) {
      if (selector.startsWith('#') ? `#${el.id}` === selector : el.hasAttribute(/\[([\w-]+)\]/.exec(selector)[1])) return el;
    }
    return null;
  }

  getBoundingClientRect() {
    return { top: this.top, bottom: this.top + this.height };
  }

  addEventListener(type, handler) {
    (this.listeners[type] = this.listeners[type] || []).push(handler);
  }

  removeEventListener(type, handler) {
    this.listeners[type] = (this.listeners[type] || []).filter((each) => each !== handler);
  }

  fire(type, detail) {
    const event = { type, detail, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    (this.listeners[type] || []).slice().forEach((handler) => handler(event));
    return event;
  }
}

const tile = (uuid, { top = 0, height = 100, data = {} } = {}) => new El({
  top, height, data: { uuid, cursor: `c-${uuid}`, viewable: '1', ...data },
});

// A page: the scroll container, `height` tall from 100px down, around a
// grid of `rows`. The script is loaded with the document and timers it reads.
function page(rows, { spanUrl = '/photos/timeline', height = 900 } = {}) {
  const grid = new El({ id: 'timeline-grid', data: { spanUrl }, children: rows });
  const scrolls = [];
  const root = new El({ id: 'photos-content', top: 100, height, children: [grid] });
  root.scrollBy = (options) => scrolls.push(options.top);
  const observers = [];
  const timers = [];
  const doc = {
    activeElement: null,
    createElement: () => new El(),
  };
  const ctx = loadScripts(
    [
      'workspace/photos/ui/static/photos/ui/js/timeline_sentinel.js',
      'workspace/photos/ui/static/photos/ui/js/timeline_window.js',
    ],
    {
      document: doc,
      getComputedStyle: () => ({ rowGap: '4px' }),
      URLSearchParams,
      IntersectionObserver: class {
        constructor(callback, options) {
          Object.assign(this, { callback, options, observed: [], unobserved: [], disconnected: false });
          observers.push(this);
        }

        observe(el) { this.observed.push(el); }

        unobserve(el) { this.unobserved.push(el); }

        disconnect() { this.disconnected = true; }
      },
      setTimeout: (run, delay) => timers.push({ run, delay }),
      clearTimeout: () => {},
      addEventListener() {},
      removeEventListener() {},
    },
  );
  return { ctx, grid, root, doc, scrolls, observers, timers };
}

// The planner's rows, `perLine` to a line of `height`, one photo each.
function measured(count, { perLine = 10, height = 100, gap = 4 } = {}) {
  return Array.from({ length: count }, (_, index) => {
    const top = Math.floor(index / perLine) * (height + gap);
    return { top, bottom: top + height, photos: 1 };
  });
}

const spansOf = (ctx, rows, zone, minimum = 20) => Array.from(ctx.timelineSpans(rows, zone, minimum), (span) => Array.from(span));

// ── Which rows a pass lets go ────────────────────────────

test('whole lines above what is kept leave, cut from the far end', () => {
  const { ctx } = page([]);
  // Ten lines of ten; the screens kept start at the seventh line.
  const rows = measured(100);

  const spans = spansOf(ctx, rows, { top: 6 * 104, bottom: 5000 });

  // Lines one to six are out of reach: two runs of twenty photos each,
  // then a third, all from the top down.
  assert.deepEqual(spans, [[0, 19], [20, 39], [40, 59]]);
});

test('what is left over, short of a stub, is next to the screen', () => {
  const { ctx } = page([]);
  const rows = measured(100);

  const above = spansOf(ctx, rows, { top: 5 * 104, bottom: 5000 }, 30);
  const below = spansOf(ctx, rows, { top: -5000, bottom: 4 * 104 }, 30);

  // Five lines above: the first three go, the two nearest the screen stay.
  assert.deepEqual(above, [[0, 29]]);
  // Five lines below, the last of which never leaves: the three before it
  // go, the one nearest the screen stays.
  assert.deepEqual(below, [[60, 89]]);
});

test('a line partly in reach keeps every row it holds', () => {
  const { ctx } = page([]);
  // A short day beside a tall one: the tall one reaches into what is kept.
  const rows = [
    ...measured(40),
    { top: 416, bottom: 516, photos: 30 },
    { top: 416, bottom: 2000, photos: 30 },
    { top: 2004, bottom: 2104, photos: 1 },
  ];

  const spans = spansOf(ctx, rows, { top: 1000, bottom: 5000 });

  assert.deepEqual(spans, [[0, 19], [20, 39]]);
});

test('a header goes with the line it heads, never alone', () => {
  const { ctx } = page([]);
  const header = (top) => ({ top, bottom: top + 40, photos: 0 });
  const day = (top, photos) => ({ top, bottom: top + 100, photos });
  const rows = [
    header(0), day(44, 12), day(148, 12),
    header(252), day(296, 12), day(400, 12),
    header(504), day(548, 12),
  ];

  // Everything but the last line is out of reach.
  const spans = spansOf(ctx, rows, { top: 5000, bottom: 9000 }, 20);

  // The first run stops before the second header rather than after it, and
  // the second starts on it.
  assert.deepEqual(spans, [[0, 2], [3, 5]]);
});

test('the last line stays: the next page may go on filling it', () => {
  const { ctx } = page([]);
  const rows = measured(60);

  const spans = spansOf(ctx, rows, { top: -9000, bottom: -5000 });

  assert.deepEqual(spans, [[30, 49], [10, 29]]);
});

test('a stub, a held row and a header with nothing under it stay where they are', () => {
  const { ctx } = page([]);
  const rows = measured(80);
  // The third line is a stub already, a tile of the sixth holds the focus,
  // and the eighth line is a header whose photos a stub stands for.
  rows.splice(20, 10, { top: 208, bottom: 308, photos: 0, stub: true });
  rows[41].held = true;
  rows.splice(61, 10, { top: 728, bottom: 768, photos: 0 }, { top: 772, bottom: 832, photos: 0, stub: true });

  const spans = spansOf(ctx, rows, { top: 5000, bottom: 9000 });

  // Twenty photos before the stub, twenty after it; the line held and the
  // ten photos past it are short of a stub.
  assert.deepEqual(spans, [[0, 19], [21, 40]]);
});

test('nothing leaves a grid short of a stub out of reach', () => {
  const { ctx } = page([]);

  assert.deepEqual(spansOf(ctx, measured(100), { top: 104, bottom: 5000 }), []);
  assert.deepEqual(spansOf(ctx, [], { top: 0, bottom: 900 }), []);
});

// ── What a stub remembers ────────────────────────────────

test('a stub takes the place of its rows and asks for the photos between their ends', () => {
  const head = tile('a');
  const day = new El({ data: { day: '2024-07-14' }, children: [tile('b', { data: { removable: '1' } }), tile('c', { data: { viewable: '0' } })] });
  const lone = tile('d');
  const tail = tile('e');
  const { ctx, grid } = page([head, day, lone, tail]);

  const stub = ctx.timelineLetGoRows([day, lone], 250, 'c-a');

  assert.deepEqual(grid.children, [head, stub, tail]);
  assert.equal(stub.id, 'timeline-stub-1');
  assert.equal(stub.style.height, '250px');
  assert.deepEqual({ ...stub.dataset }, {
    timelineStub: '', first: 'c-b', last: 'c-d', follows: 'c-a', galleryMore: '', galleryCount: '2',
  });
  assert.deepEqual(stub.attributes, { 'x-data': 'timelineStub()', 'x-merge': 'before' });
  assert.match(stub.className, /\bbasis-full\b/);
});

test('the photos a stub stands for keep their place and what their tiles said', () => {
  const day = new El({ data: { day: '2024-07-14' }, children: [tile('b', { data: { removable: '1', takenAt: '2024-07-14T10:00:00+00:00' } }), tile('c')] });
  const { ctx, grid } = page([tile('a'), day, tile('d')]);

  ctx.timelineLetGoRows([day], 100, 'c-a');

  assert.deepEqual(Array.from(ctx.timelineUuids(grid)), ['a', 'b', 'c', 'd']);
  assert.deepEqual({ ...ctx.timelineLetGoPhoto('b') }, { viewable: '1', removable: '1', takenAt: '2024-07-14T10:00:00+00:00' });
  assert.equal(ctx.timelineLetGoPhoto('a'), undefined);
});

test('the blank text around the rows leaves with them', () => {
  // As the template writes a page: a line break and an indent around each row.
  const rows = ['a', 'b', 'c', 'd'].map((uuid) => tile(uuid));
  const { ctx, grid } = page(rows.flatMap((row) => [new Text('\n  '), row]).concat(new Text('\n')));

  const stub = ctx.timelineLetGoRows([rows[1], rows[2]], 100, 'c-a');

  assert.deepEqual(grid.nodes.map((node) => (node.nodeType === 3 ? 'text' : node.dataset.uuid || 'stub')), [
    'text', 'a', 'stub', 'd', 'text',
  ]);
  assert.equal(grid.nodes[2], stub);
});

test('rows that open the grid follow nothing', () => {
  const first = tile('a');
  const { ctx } = page([first, tile('b')]);

  const stub = ctx.timelineLetGoRows([first], 100, '');

  assert.equal('follows' in stub.dataset, false);
});

test('a span follows the photo before it, through a header or another stub', () => {
  const rows = [tile('a'), new El({ data: { month: '2024-07' } }), tile('b'), tile('c'), tile('d')];
  const { ctx, grid } = page(rows);

  assert.equal(ctx.timelineCursorBefore(grid.children, 0), '');
  assert.equal(ctx.timelineCursorBefore(grid.children, 2), 'c-a');
  ctx.timelineLetGoRows([rows[2], rows[3]], 100, 'c-a');
  assert.equal(ctx.timelineCursorBefore(grid.children, grid.children.indexOf(rows[4])), 'c-c');
});

test('a listing whose tiles carry no cursor still counts its photos', () => {
  // A ranking (similar photos, a search by description): one page, which
  // the grid never lets go, and whose tiles have no place to be read from.
  const plain = (uuid) => new El({ data: { uuid } });
  const day = new El({ data: { day: '2024-07-14' }, children: [plain('b'), plain('c')] });
  const { ctx, grid } = page([plain('a'), day, plain('d')]);

  assert.deepEqual(Array.from(ctx.timelineUuids(grid)), ['a', 'b', 'c', 'd']);
});

test('the rows of a page put on top count in their place', () => {
  const newer = new El({ id: 'timeline-newer', children: [tile('n1'), tile('n2')] });
  const { ctx, grid } = page([newer, tile('a')]);

  assert.deepEqual(Array.from(ctx.timelineRows(grid), (row) => row.dataset.uuid), ['n1', 'n2', 'a']);
  assert.deepEqual(Array.from(ctx.timelineUuids(grid)), ['n1', 'n2', 'a']);
});

test('photos that left the listing leave the stubs that stood for them', () => {
  const rows = [tile('a'), tile('b'), tile('c'), tile('d')];
  const { ctx, grid } = page(rows);
  const stub = ctx.timelineLetGoRows([rows[1], rows[2]], 100, 'c-a');

  ctx.timelineForget(grid, ['b', 'a']);

  assert.deepEqual(Array.from(ctx.timelineUuids(grid)), ['a', 'c', 'd']);
  assert.equal(stub.dataset.galleryCount, '1');
  assert.equal(ctx.timelineLetGoPhoto('b'), undefined);
  // Its height is left for the read that fills it to correct.
  assert.equal(stub.style.height, '100px');
});

test('a new grid starts with nothing let go and nothing gone', () => {
  const rows = [tile('a'), tile('b')];
  const { ctx, grid } = page(rows);
  ctx.timelineLetGoRows([rows[0]], 100, '');
  ctx.timelineForget(grid, ['b']);
  const next = ctx.timelineWindow();
  next.$el = grid;

  next.init();

  assert.equal(ctx.timelineLetGoPhoto('a'), undefined);
  // A photo taken off one listing is no stranger to the next.
  const span = new El({ children: [tile('b')] });
  ctx.timelineWithoutGone(span);
  assert.equal(span.children.length, 1);
});

test('a span read before photos left the listing comes in without them', () => {
  const { ctx, grid } = page([tile('a')]);
  const day = new El({ data: { day: '2024-07-14' }, children: [tile('b'), tile('c')] });
  const emptied = new El({ data: { day: '2024-07-13' }, children: [tile('d')] });
  const span = new El({ children: [new El({ data: { month: '2024-07' } }), day, emptied, tile('e')] });

  ctx.timelineForget(grid, ['c', 'd', 'e']);
  ctx.timelineWithoutGone(span);

  // The day left without a photo goes with it; a header is the page's to
  // tidy, as after any removal.
  assert.deepEqual(span.descendants().filter((el) => el.dataset.uuid).map((el) => el.dataset.uuid), ['b']);
  assert.deepEqual(span.children.map((el) => el.dataset.month || el.dataset.day), ['2024-07', '2024-07-14']);
});

// ── The grid's pass ──────────────────────────────────────

// A grid of `count` tiles, ten to a line of 100px, 4px apart, scrolled so
// that its first line sits at `top`.
function tiled(count, top) {
  const rows = Array.from({ length: count }, (_, index) => tile(`p${index}`, { top: top + Math.floor(index / 10) * 104 }));
  return { rows, ...page(rows) };
}

function gridOf({ ctx, grid }) {
  const component = ctx.timelineWindow();
  component.$el = grid;
  return component;
}

test('a pass replaces the lines far above the screen by a stub of their height', () => {
  // The screen is 900px from 100px down: two screens are kept above it, so
  // what ends above -1700px is out of reach. Sixty lines scrolled up 3000px.
  const at = tiled(600, -3000);
  const component = gridOf(at);

  component.trim();

  // Lines one to twelve end above -1700px: two stubs of sixty photos.
  const stubs = at.grid.children.filter((row) => row.hasAttribute('data-timeline-stub'));
  assert.equal(stubs.length, 2);
  assert.deepEqual(stubs.map((stub) => [stub.dataset.first, stub.dataset.last, stub.dataset.follows]), [
    ['c-p0', 'c-p59', undefined],
    ['c-p60', 'c-p119', 'c-p59'],
  ]);
  // Six lines and the five gaps between them: the next line keeps its place.
  assert.deepEqual(stubs.map((stub) => stub.style.height), ['620px', '620px']);
  assert.equal(at.grid.children[2], at.rows[120]);
  assert.equal(Array.from(at.ctx.timelineUuids(at.grid)).length, 600);
});

test('a pass lets go below the screen too, but for the last line', () => {
  const at = tiled(600, 100);
  const component = gridOf(at);

  component.trim();

  // Kept down to 2800px: lines 27 and on are out of reach, the last stays.
  const kept = at.grid.children.filter((row) => !row.hasAttribute('data-timeline-stub'));
  assert.equal(kept[kept.length - 1], at.rows[599]);
  assert.equal(kept.length < 400, true);
  assert.equal(at.grid.children[0], at.rows[0]);
});

test('the row holding the focus stays in the grid', () => {
  const at = tiled(600, -3000);
  at.doc.activeElement = at.rows[5];

  gridOf(at).trim();

  assert.equal(at.grid.children.includes(at.rows[5]), true);
  assert.equal(at.grid.children.includes(at.rows[15]), false);
});

test('a scroll and a merge ask for one pass, a while later', () => {
  const at = tiled(600, -3000);
  const component = gridOf(at);
  component.init();

  at.root.fire('scroll');
  at.root.fire('scroll');
  at.grid.fire('ajax:merged');

  const passes = at.timers.filter((timer) => timer.delay === 200);
  assert.equal(passes.length, 1);
  assert.equal(at.grid.children.length, 600);
  passes[0].run();
  assert.equal(at.grid.children.length < 600, true);
});

test('a short screen keeps what a stub in reach would read back', () => {
  // 300px of screen: two of them are less than the 800px a stub reads from,
  // so the grid keeps that reach and a screen more, 1100px either side.
  const rows = Array.from({ length: 600 }, (_, index) => tile(`p${index}`, { top: -3000 + Math.floor(index / 10) * 104 }));
  const at = page(rows, { height: 300 });

  gridOf(at).trim();

  // Kept from -1000px: nineteen lines end above it, three stubs of six.
  // Two screens alone would have let twenty-four go.
  const stubs = at.grid.children.map((row) => row.hasAttribute('data-timeline-stub'));
  assert.deepEqual(stubs.slice(0, 4), [true, true, true, false]);
  assert.equal(at.grid.children[3], rows[180]);
});

// ── A stub reading its photos back ───────────────────────

// The stub of rows two and three of a grid of five tiles, each a line of
// its own, with its component. `$ajax` answers as alpine-ajax does: `during`
// runs while the answer is on its way, then the stub hears ajax:merge with
// the span (the tiles named in `span`, cut at `rest`), `arrive` puts the
// rows in, then ajax:merged.
function stubbed({ spanUrl, arrive = () => {}, rest = '', span = [], during = () => {} } = {}) {
  const rows = ['a', 'b', 'c', 'd', 'e'].map((uuid, index) => tile(uuid, { top: -300 + index * 104 }));
  const at = page(rows, spanUrl ? { spanUrl } : {});
  const stub = at.ctx.timelineLetGoRows([rows[1], rows[2]], 204, 'c-a');
  stub.top = -196;
  stub.height = 204;
  const calls = [];
  const component = at.ctx.timelineStub();
  component.$el = stub;
  component.$ajax = async (url, options) => {
    calls.push([url, Array.from(options.targets)]);
    during({ ...at, stub, rows });
    const content = new El({ data: rest ? { rest } : {}, children: span.map((uuid) => tile(uuid)) });
    stub.fire('ajax:merge', { content });
    arrive({ ...at, stub, rows, span: content });
    stub.fire('ajax:merged');
  };
  return { ...at, rows, stub, component, calls };
}

const settle = () => new Promise((resolve) => { setImmediate(resolve); });

test('a stub watches itself as far ahead of the scroll container as a sentinel', () => {
  const { component, observers, root, stub } = stubbed();

  component.init();

  assert.equal(observers[0].options.root, root);
  assert.equal(observers[0].options.rootMargin, '800px 0px 800px 0px');
  assert.deepEqual(observers[0].observed, [stub]);
  component.destroy();
  assert.equal(observers[0].disconnected, true);
});

test('coming into reach reads the span into the stub, which then goes', async () => {
  const { component, observers, calls, grid, stub, rows, ctx } = stubbed({
    spanUrl: '/photos/timeline?favorites=1',
    arrive: ({ stub: target, rows: all }) => target.before(all[1], all[2]),
  });
  component.init();

  observers[0].callback([{ isIntersecting: true }]);
  observers[0].callback([{ isIntersecting: true }]);
  await settle();

  assert.deepEqual(calls, [[
    '/photos/timeline?favorites=1&first=c-b&last=c-c&follows=c-a',
    ['timeline-stub-1:timeline-span'],
  ]]);
  assert.deepEqual(grid.children, rows);
  assert.equal(stub.isConnected, false);
  assert.equal(ctx.timelineLetGoPhoto('b'), undefined);
});

test('a read that scrolling asked for is dropped once the stub is out of reach', async () => {
  const { component, observers, calls } = stubbed();
  component.init();

  // In reach, then out of it before the read had its turn: the observer's
  // last word is the one that counts.
  observers[0].callback([{ isIntersecting: true }]);
  observers[0].callback([{ isIntersecting: false }]);
  await settle();
  assert.deepEqual(calls, []);

  observers[0].callback([{ isIntersecting: false }, { isIntersecting: true }]);
  await settle();
  assert.equal(calls.length, 1);
});

test('the viewer stepping into a stub reads it wherever it is', async () => {
  const { component, observers, calls } = stubbed();
  component.init();
  observers[0].callback([{ isIntersecting: false }]);

  await component.load();

  assert.equal(calls.length, 1);
});

test('the reads take their turn with the sentinels', async () => {
  const { component, calls, ctx, root } = stubbed();
  let finish;
  const sentinel = ctx.timelineSentinel('/photos/timeline?cursor=c');
  sentinel.$el = { closest: () => root };
  sentinel.$ajax = () => { calls.push('sentinel'); return new Promise((resolve) => { finish = resolve; }); };

  const loads = [sentinel.load(), component.load()];
  await settle();
  assert.deepEqual(calls, ['sentinel']);

  finish();
  await Promise.all(loads);
  assert.equal(calls.length, 2);
});

test('photos coming back at the height held for them move nothing', async () => {
  const { component, scrolls } = stubbed({
    arrive: ({ stub: target, rows: all }) => target.before(all[1], all[2]),
  });

  await component.load();

  assert.deepEqual(scrolls, []);
});

test('the scroll takes up what a stub of the wrong height moved on screen', async () => {
  // The rows come back 60px shorter than the stub was: what follows it,
  // on screen, moves up by as much.
  const { component, scrolls } = stubbed({
    arrive: ({ stub: target, rows: all }) => {
      target.before(all[1], all[2]);
      all[3].top -= 60;
    },
  });

  await component.load();

  assert.deepEqual(scrolls, [-60]);
});

test('what follows a stub below the screen may move as it likes', async () => {
  const { component, scrolls, rows } = stubbed({
    arrive: ({ stub: target, rows: all }) => {
      target.before(all[1], all[2]);
      all[3].top -= 60;
    },
  });
  // The row after the stub starts under the screen's bottom edge.
  rows[3].top = 1200;

  await component.load();

  assert.deepEqual(scrolls, []);
});

test('a span cut short leaves the stub standing for the rest', async () => {
  const { component, stub, grid, rows, ctx } = stubbed({
    rest: 'c-c',
    arrive: ({ stub: target, rows: all }) => {
      target.before(all[1]);
      target.top += 104;
    },
  });

  await component.load();

  assert.deepEqual(grid.children, [rows[0], rows[1], stub, rows[3], rows[4]]);
  assert.deepEqual([stub.dataset.first, stub.dataset.last, stub.dataset.follows], ['c-c', 'c-c', 'c-b']);
  assert.equal(stub.style.height, '100px');
  assert.equal(stub.dataset.galleryCount, '1');
  assert.deepEqual(Array.from(ctx.timelineUuids(grid)), ['a', 'b', 'c', 'd', 'e']);
  assert.equal(ctx.timelineLetGoPhoto('b'), undefined);
});

test('a stub left standing for the rest is watched anew', async () => {
  // Still in reach, the observer has nothing new to say: asked again, it
  // says whether the rest is to be read now.
  const { component, observers, stub, calls } = stubbed({
    rest: 'c-c',
    arrive: ({ stub: target, rows: all }) => target.before(all[1]),
  });
  component.init();

  observers[0].callback([{ isIntersecting: true }]);
  await settle();

  assert.deepEqual(observers[0].unobserved, [stub]);
  assert.deepEqual(observers[0].observed, [stub, stub]);
  observers[0].callback([{ isIntersecting: true }]);
  await settle();
  assert.deepEqual(calls.map(([url]) => url), [
    '/photos/timeline?first=c-b&last=c-c&follows=c-a',
    '/photos/timeline?first=c-c&last=c-c&follows=c-b',
  ]);
});

test('a stub whose photos are all back is not watched again', async () => {
  const { component, observers } = stubbed({
    arrive: ({ stub: target, rows: all }) => target.before(all[1], all[2]),
  });
  component.init();

  await component.load();

  assert.deepEqual(observers[0].unobserved, []);
});

test('a photo taken off the listing while its span was read does not come back', async () => {
  const { component, grid, rows, ctx } = stubbed({
    arrive: ({ stub: target, rows: all, span }) => target.before(...span.children.map((el) => all.find((row) => row.dataset.uuid === el.dataset.uuid))),
    span: ['b', 'c'],
    during: ({ ctx: scripts, grid: listing }) => scripts.timelineForget(listing, ['c']),
  });

  await component.load();

  assert.deepEqual(grid.children, [rows[0], rows[1], rows[3], rows[4]]);
  assert.deepEqual(Array.from(ctx.timelineUuids(grid)), ['a', 'b', 'd', 'e']);
});

test('an answer without the span leaves the stub be', async () => {
  const { component, stub, grid } = stubbed();
  let missing;
  component.$ajax = async () => { missing = stub.fire('ajax:missing'); };

  await component.load();

  assert.equal(missing.defaultPrevented, true);
  assert.equal(grid.children.includes(stub), true);
  assert.deepEqual(stub.listeners['ajax:missing'], []);
});

test('a stub pulses while its photos are on their way', async () => {
  const { component, stub } = stubbed();
  let finish;
  component.$ajax = () => new Promise((resolve) => { finish = resolve; });

  const reading = component.load();
  await settle();
  assert.equal(stub.classList.contains('animate-pulse'), true);

  finish();
  await reading;
  assert.equal(stub.classList.contains('animate-pulse'), false);
});

test('a read that failed is asked again a while later', async () => {
  const { component, observers, timers, stub } = stubbed();
  component.init();
  component.$ajax = () => Promise.reject(new Error('offline'));

  await component.load();
  assert.equal(stub.classList.contains('animate-pulse'), false);

  const retry = timers.find((timer) => timer.delay === 5000);
  assert.ok(retry);
  retry.run();
  // Watched anew, the observer says again whether the stub is in reach.
  assert.deepEqual(observers[0].unobserved, [stub]);
  assert.deepEqual(observers[0].observed, [stub, stub]);
});

test('a read waiting its turn is dropped once its stub is gone', async () => {
  const { component, calls, ctx, root } = stubbed();
  let finish;
  const sentinel = ctx.timelineSentinel('/photos/timeline?cursor=c');
  sentinel.$el = { closest: () => root };
  sentinel.$ajax = () => new Promise((resolve) => { finish = resolve; });

  const loads = [sentinel.load(), component.load()];
  await settle();
  component.destroy();
  finish();
  await Promise.all(loads);

  assert.deepEqual(calls, []);
});
