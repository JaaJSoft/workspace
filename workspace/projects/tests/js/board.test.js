const assert = require('node:assert');
const { test } = require('node:test');

const {
  loadScripts,
  CUSTOM_ELEMENT_STUBS,
} = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

// board.js reads the shared <tag-chip> palette, the latest-only request
// tracker and the reader of refused requests, which base.html loads before it.
const ctx = loadScripts(
  [
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/common/static/ui/js/tag_chip.js',
    'workspace/common/static/ui/js/latest_only.js',
    'workspace/common/static/ui/js/attachment_input.js',
    'workspace/projects/ui/static/projects/ui/js/board.js',
  ],
  {
    ...CUSTOM_ELEMENT_STUBS,
    URL,
    URLSearchParams,
    setTimeout,
    sidebarPreference: sidebarPreferenceStub(),
  }
);

function fakeList(uuids) {
  return {
    querySelectorAll: (selector) => {
      assert.equal(selector, '[data-task-uuid]');
      return uuids.map((uuid) => ({ dataset: { taskUuid: uuid } }));
    },
  };
}

test('listOrder reads task uuids in DOM order', () => {
  const result = Array.from(
    ctx.projectBoardHelpers.listOrder(fakeList(['a', 'b', 'c']))
  );
  assert.deepStrictEqual(result, ['a', 'b', 'c']);
});

test('listOrder returns an empty order for an empty column', () => {
  const result = Array.from(ctx.projectBoardHelpers.listOrder(fakeList([])));
  assert.deepStrictEqual(result, []);
});

function panelDeleteBoard(calls) {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = { href: 'http://x.test/projects/p/board?task=u1' };
  ctx.navHistory = {
    push: () => {},
    replace: () => {}, returnTo: () => {},
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.panelTaskUuid = 'u1';
  board.refresh = () => calls.push('refresh');
  return board;
}

test('deletePanelTask aborts without a request when declined', async () => {
  const calls = [];
  ctx.AppDialog = {
    confirm: async () => {
      calls.push('confirm');
      return false;
    },
  };
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return { ok: true };
  };
  const board = panelDeleteBoard(calls);
  await board.deletePanelTask('u1', 'Task one');
  assert.deepStrictEqual(Array.from(calls), ['confirm']);
});

test('deletePanelTask deletes, closes the panel, and refreshes', async () => {
  const calls = [];
  ctx.AppDialog = {
    confirm: async () => {
      calls.push('confirm');
      return true;
    },
  };
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return { ok: true };
  };
  const board = panelDeleteBoard(calls);
  await board.deletePanelTask('u1', 'Task one');
  assert.equal(board.panelTaskUuid, null);
  assert.deepStrictEqual(Array.from(calls), [
    'confirm',
    'DELETE /api/tasks/u1',
    'refresh',
  ]);
});

test('deletePanelTask shows why the delete was refused and keeps the panel', async () => {
  const calls = [];
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  ctx.AppDialog = { confirm: async () => true };
  ctx.fetch = async () => ({
    ok: false,
    status: 403,
    json: async () => ({ detail: 'You do not have permission to perform this action.' }),
  });
  const board = panelDeleteBoard(calls);
  await board.deletePanelTask('u1', 'Task one');
  assert.equal(board.panelTaskUuid, 'u1');
  assert.deepStrictEqual(alerts, ['You do not have permission to perform this action.']);
  assert.deepStrictEqual(Array.from(calls), ['refresh']);
});

test('_closeDrawerOnMobile unchecks drawer when on mobile', () => {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  const checkboxState = { checked: true };
  ctx.document = {
    getElementById: (id) => {
      if (id === 'projects-drawer') return checkboxState;
      return null;
    },
  };
  const board = ctx.projectBoard({ apiBase: '/api', taskApi: '/api/tasks', writable: true });
  board.isMobile = () => true;
  board._closeDrawerOnMobile();
  assert.equal(checkboxState.checked, false);
});

test('_closeDrawerOnMobile does nothing when not on mobile', () => {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  const checkboxState = { checked: true };
  ctx.document = {
    getElementById: (id) => {
      if (id === 'projects-drawer') return checkboxState;
      return null;
    },
  };
  const board = ctx.projectBoard({ apiBase: '/api', taskApi: '/api/tasks', writable: true });
  board.isMobile = () => false;
  board._closeDrawerOnMobile();
  assert.equal(checkboxState.checked, true);
});

test('taskParamUrl adds the task param', () => {
  assert.equal(
    ctx.projectBoardHelpers.taskParamUrl('http://x.test/projects/p/board', 'u1'),
    '/projects/p/board?task=u1'
  );
});

test('taskParamUrl returns null when the param is already correct', () => {
  assert.equal(
    ctx.projectBoardHelpers.taskParamUrl(
      'http://x.test/projects/p/board?task=u1',
      'u1'
    ),
    null
  );
});

test('taskParamUrl removes the task param when uuid is null', () => {
  assert.equal(
    ctx.projectBoardHelpers.taskParamUrl(
      'http://x.test/projects/p/board?task=u1',
      null
    ),
    '/projects/p/board'
  );
  assert.equal(
    ctx.projectBoardHelpers.taskParamUrl('http://x.test/projects/p/board', null),
    null
  );
});

test('taskFiltersFromUrl reads single and repeated filter params', () => {
  const filters = ctx.projectBoardHelpers.taskFiltersFromUrl(
    'http://x.test/projects/p/board?q=bug&assignee=none&assignee=7&task=u1&label=l1'
  );
  assert.equal(filters.q, 'bug');
  assert.deepStrictEqual(Array.from(filters.assignee), ['none', '7']);
  assert.deepStrictEqual(Array.from(filters.label), ['l1']);
  assert.equal(filters.priority, '');
  assert.equal(filters.status, '');
});

test('taskFilterUrl writes the filters and preserves the task param', () => {
  const url = ctx.projectBoardHelpers.taskFilterUrl(
    'http://x.test/projects/p/board?task=u1&priority=low',
    { q: ' bug ', assignee: ['none', '7'], label: [], priority: 'high', status: '' }
  );
  assert.equal(
    url,
    '/projects/p/board?task=u1&priority=high&q=bug&assignee=none&assignee=7'
  );
});

test('taskFilterUrl drops every filter param when the filters are empty', () => {
  assert.equal(
    ctx.projectBoardHelpers.taskFilterUrl(
      'http://x.test/projects/p/board?q=bug&priority=high&assignee=7&task=u1',
      { q: '', assignee: [], label: [], priority: '', status: '' }
    ),
    '/projects/p/board?task=u1'
  );
});

test('filtersActive and clearFilters track filter state', () => {
  const board = panelBoard();
  const fetched = [];
  board.$ajax = (url) => fetched.push(url);
  assert.equal(board.filtersActive(), false);
  board.filters.q = '   ';
  assert.equal(board.filtersActive(), false);
  board.filters.q = 'bug';
  assert.equal(board.filtersActive(), true);
  board.clearFilters();
  assert.equal(board.filtersActive(), false);
  assert.deepStrictEqual(Array.from(fetched), ['/projects/p/board?task=u1']);
  board.filters.assignee = ['none'];
  assert.equal(board.filtersActive(), true);
});

test('assignee filter toggles, chips exclude the none pseudo-user', () => {
  const board = panelBoard();
  const fetched = [];
  board.$ajax = (url) => fetched.push(url);
  board.members = [{ id: '7', username: 'alice' }];
  board.toggleAssigneeFilter('none');
  board.addAssigneeFilter({ id: '7', username: 'alice' });
  board.addAssigneeFilter({ id: '7', username: 'alice' }); // no duplicate
  assert.deepStrictEqual(Array.from(board.filters.assignee), ['none', '7']);
  assert.deepStrictEqual(Array.from(board.assigneeFilterChips()), ['7']);
  assert.equal(board.filterAssigneeName('7'), 'alice');
  assert.deepStrictEqual(Array.from(board.unfilteredMembers()), []);
  assert.equal(
    fetched[fetched.length - 1],
    '/projects/p/board?task=u1&assignee=none&assignee=7'
  );
  board.removeAssigneeFilter('7');
  assert.deepStrictEqual(Array.from(board.filters.assignee), ['none']);
});

test('label filter adds once and removes', () => {
  const board = panelBoard();
  const fetched = [];
  board.$ajax = (url) => fetched.push(url);
  board.addLabelFilter({ uuid: 'l1' });
  board.addLabelFilter({ uuid: 'l1' });
  board.addLabelFilter({ uuid: 'l2' });
  assert.deepStrictEqual(Array.from(board.filters.label), ['l1', 'l2']);
  assert.equal(fetched.length, 2);
  board.removeLabelFilter('l1');
  assert.deepStrictEqual(Array.from(board.filters.label), ['l2']);
  assert.equal(
    fetched[fetched.length - 1],
    '/projects/p/board?task=u1&label=l2'
  );
});

test('activeFilterCount counts panel filters and ignores the search box', () => {
  const board = panelBoard();
  assert.equal(board.activeFilterCount(), 0);
  board.filters.q = 'bug';
  assert.equal(board.activeFilterCount(), 0);
  board.filters.assignee = ['none', '7'];
  board.filters.label = ['l1'];
  board.filters.priority = 'high';
  board.filters.status = 's1';
  assert.equal(board.activeFilterCount(), 5);
});

test('priority and status filter chips resolve their display name and color', () => {
  const board = panelBoard();
  board.statuses = [{ uuid: 's1', name: 'Doing', color: '#123456' }];
  board.priorities = [{ value: 'high', label: 'High' }];
  board.filters.priority = 'high';
  board.filters.status = 's1';
  assert.equal(board.filterPriorityName(), 'High');
  assert.equal(board.statusName(board.filters.status), 'Doing');
  assert.equal(board.statusColor(board.filters.status), '#123456');
  board.filters.status = 'missing';
  assert.equal(board.statusName(board.filters.status), 'Unknown status');
  assert.equal(board.statusColor(board.filters.status), '');
});

test('applyFilters rewrites the URL and refetches the task list only', () => {
  const board = panelBoard();
  const fetched = [];
  const replaced = [];
  ctx.navHistory.replace = (url) => replaced.push(url);
  board.$ajax = (url, opts) => fetched.push([url, opts.target]);
  board.filters.priority = 'high';
  board.applyFilters();
  assert.deepStrictEqual(Array.from(replaced), [
    '/projects/p/board?task=u1&priority=high',
  ]);
  // 'task-collection', not 'project-content': swapping the filter bar
  // along with the list would rebuild the open filters popover.
  assert.deepStrictEqual(Array.from(fetched.map((f) => Array.from(f))), [
    ['/projects/p/board?task=u1&priority=high', 'task-collection'],
  ]);
});

test('onDragStart is cancelled while filters are active', () => {
  const board = panelBoard();
  let prevented = false;
  board.filters.priority = 'high';
  board.onDragStart({ preventDefault: () => (prevented = true) }, 'u1');
  assert.equal(prevented, true);
  assert.equal(board.dragging, null);
});

// Columns 300px apart of 40px-high tasks stacked from y=0, enough DOM for
// the drag code: it reads positions, moves cards and animates them. A card's
// `slide` is a vertical translate still running, which shifts it on screen
// but not in layout. Reduced motion is on unless `motion` is passed.
function fakeColumns(spec, { motion = false } = {}) {
  ctx.getComputedStyle = (el) => ({
    transform: el.slide ? String(el.slide) : 'none',
  });
  ctx.DOMMatrixReadOnly = function (transform) {
    this.m42 = transform === 'none' ? 0 : Number(transform);
  };
  ctx.matchMedia = () => ({ matches: !motion });
  const cards = {};
  const zones = {};
  for (const [column, [status, uuids]] of Object.entries(spec).entries()) {
    const list = {
      column,
      items: [],
      isConnected: true,
      querySelectorAll() {
        return this.items.slice();
      },
      insertBefore(card, ref) {
        const from = card.parent.items;
        from.splice(from.indexOf(card), 1);
        card.parent = this;
        const at = ref ? this.items.indexOf(ref) : this.items.length;
        this.items.splice(at, 0, card);
      },
    };
    for (const uuid of uuids) {
      const card = {
        dataset: { taskUuid: uuid },
        parent: list,
        get parentElement() {
          return this.parent;
        },
        get nextElementSibling() {
          return this.parent.items[this.parent.items.indexOf(this) + 1] || null;
        },
        slide: 0,
        animations: [],
        animated: [],
        getBoundingClientRect() {
          return {
            top: this.parent.items.indexOf(this) * 40 + this.slide,
            left: this.parent.column * 300,
            height: 40,
          };
        },
        getAnimations() {
          return this.animations;
        },
        animate(keyframes, options) {
          this.animated.push({ keyframes, options });
          return { finished: Promise.resolve() };
        },
      };
      list.items.push(card);
      cards[uuid] = card;
    }
    zones[status] = {
      dataset: { statusUuid: status },
      querySelector: () => list,
      contains: (el) => el === list,
    };
  }
  const order = (status) =>
    zones[status].querySelector().items.map((c) => c.dataset.taskUuid);
  return { cards, zones, order };
}

function dragEvent(currentTarget, clientY) {
  return {
    currentTarget,
    clientY,
    preventDefault: () => {},
    dataTransfer: { setData: () => {} },
  };
}

test('dropAnchor lands before the first task whose middle is below the pointer', () => {
  const { cards, zones } = fakeColumns({ s1: ['a', 'b', 'c'] });
  const list = zones.s1.querySelector();
  const anchor = (y) => ctx.projectBoardHelpers.dropAnchor(list, y, cards.a);
  assert.equal(anchor(50), cards.b);
  assert.equal(anchor(90), cards.c);
  assert.equal(anchor(110), null);
});

test('dragging over a column moves the card there before the drop', async () => {
  const { cards, zones, order } = fakeColumns({
    s1: ['a', 'b'],
    s2: ['c', 'd'],
  });
  const board = panelBoard();
  const saved = [];
  board.saveOrder = async (status, ids) => saved.push([status, Array.from(ids)]);
  board.onDragStart(dragEvent(cards.a, 0), 'a');
  board.onDragOver(dragEvent(zones.s2, 50));
  assert.deepStrictEqual(order('s2'), ['c', 'a', 'd']);
  assert.deepStrictEqual(order('s1'), ['b']);
  assert.equal(board.dropStatus, 's2');
  await board.onDrop(dragEvent(zones.s2, 50), 's2');
  assert.deepStrictEqual(saved, [['s2', ['c', 'a', 'd']]]);
  assert.equal(board.dropStatus, null);
  assert.equal(board.dragging, null);
});

test('a cancelled drag puts the card back where it started', () => {
  const { cards, zones, order } = fakeColumns({ s1: ['a', 'b'], s2: ['c'] });
  const board = panelBoard();
  board.onDragStart(dragEvent(cards.b, 0), 'b');
  board.onDragOver(dragEvent(zones.s2, 0));
  assert.deepStrictEqual(order('s2'), ['b', 'c']);
  board.onDragEnd();
  assert.deepStrictEqual(order('s1'), ['a', 'b']);
  assert.deepStrictEqual(order('s2'), ['c']);
});

test('dropAnchor reads a sliding task at its layout position', () => {
  const { cards, zones } = fakeColumns({ s1: ['a', 'b', 'c'] });
  const list = zones.s1.querySelector();
  // b is laid out at 40-80 but still drawn 30px lower: its middle is 60.
  cards.b.slide = 30;
  assert.equal(ctx.projectBoardHelpers.dropAnchor(list, 70, cards.a), cards.c);
});

test('a move slides the cards it shifts and cancels their previous slide', () => {
  const { cards, zones } = fakeColumns(
    { s1: ['a', 'b'], s2: ['c', 'd'] },
    { motion: true }
  );
  const board = panelBoard();
  const previousSlide = { id: 'task-drag', cancel: () => (previousSlide.cancelled = true) };
  const hover = { id: 'other', cancel: () => (hover.cancelled = true) };
  cards.d.animations = [previousSlide, hover];
  board.onDragStart(dragEvent(cards.a, 0), 'a');
  board.onDragOver(dragEvent(zones.s2, 50));
  assert.equal(previousSlide.cancelled, true);
  assert.equal(hover.cancelled, undefined);
  // a crossed one column right and one card down, from where it was drawn.
  assert.equal(cards.a.animated[0].keyframes[0].transform, 'translate(-300px, -40px)');
  // d moved down a slot, b up one; c kept its place.
  assert.equal(cards.d.animated[0].keyframes[0].transform, 'translate(0px, -40px)');
  assert.equal(cards.b.animated[0].keyframes[0].transform, 'translate(0px, 40px)');
  assert.equal(cards.c.animated.length, 0);
});

test('the board refresh waits for the dropped card to land', async () => {
  const calls = [];
  const board = panelBoard();
  board.refresh = () => calls.push('refresh');
  ctx.fetch = async () => ({ ok: true });
  let land;
  const landed = new Promise((resolve) => (land = resolve));
  const saving = board.saveOrder('s1', ['a'], landed);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepStrictEqual(calls, []);
  land();
  await saving;
  assert.deepStrictEqual(Array.from(calls), ['refresh']);
});

async function dropRefused(fetch, moves) {
  const { cards, zones, order } = fakeColumns({ s1: ['a', 'b'], s2: ['c'], s3: [] });
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  ctx.fetch = fetch;
  const board = panelBoard();
  let refreshes = 0;
  board.refresh = () => refreshes++;
  await Promise.all(
    moves.map(([card, status]) => {
      board.onDragStart(dragEvent(cards[card], 0), card);
      return board.onDrop(dragEvent(zones[status], 0), status);
    })
  );
  assert.deepStrictEqual(order('s1'), ['a', 'b']);
  assert.deepStrictEqual(order('s2'), ['c']);
  assert.deepStrictEqual(order('s3'), []);
  assert.equal(refreshes, 1);
  return Array.from(alerts);
}

test('a refused move says why and puts the card back', async () => {
  const refuse = async () => ({
    ok: false,
    status: 403,
    json: async () => ({ detail: 'This project is archived.' }),
  });
  assert.deepStrictEqual(await dropRefused(refuse, [['a', 's2']]), [
    'This project is archived.',
  ]);
});

test('a move made offline says so and puts the card back', async () => {
  const offline = async () => { throw new TypeError('Failed to fetch'); };
  assert.deepStrictEqual(await dropRefused(offline, [['a', 's2']]), [
    'Could not save the new order.',
  ]);
});

test('two moves of a card lost together bring it back to its first slot', async () => {
  const offline = async () => { throw new TypeError('Failed to fetch'); };
  await dropRefused(offline, [['a', 's2'], ['a', 's3']]);
});

// [whether the server takes each move of the card, s1 to s2 then s2 to s3,
//  the order it answers in, the column the card ends in]
const OVERLAPPING_MOVES = [
  [[false, true], [0, 1], 's3'],
  [[false, true], [1, 0], 's3'],
  [[true, false], [0, 1], 's2'],
  [[true, false], [1, 0], 's2'],
  [[false, false], [1, 0], 's1'],
];

for (const [taken, answers, column] of OVERLAPPING_MOVES) {
  test(`moves taken: ${taken}, answered in order ${answers}: the card ends in ${column}`, async () => {
    const { cards, zones, order } = fakeColumns({ s1: ['a'], s2: [], s3: [] });
    const pending = [];
    ctx.AppAlert = { error: () => {} };
    ctx.fetch = () =>
      new Promise((resolve) => {
        const ok = taken[pending.length];
        pending.push(() => resolve({ ok, status: ok ? 200 : 403, json: async () => ({}) }));
      });
    const board = panelBoard();
    let refreshes = 0;
    board.refresh = () => refreshes++;
    const saves = ['s2', 's3'].map((status) => {
      board.onDragStart(dragEvent(cards.a, 0), 'a');
      return board.onDrop(dragEvent(zones[status], 0), status);
    });
    for (const index of answers) {
      pending[index]();
      await saves[index];
    }
    assert.deepStrictEqual(order(column), ['a']);
    assert.equal(refreshes, 1);
  });
}

test('syncStatuses reads an island once, and the next one', () => {
  const board = panelBoard();
  const island = (name) => ({ textContent: JSON.stringify([{ uuid: 's1', name }]) });
  const names = () => Array.from(board.statuses, (s) => s.name);
  const getElementById = ctx.document.getElementById;
  try {
    let current = island('To do');
    ctx.document.getElementById = () => current;
    board.syncStatuses();
    assert.deepStrictEqual(names(), ['To do']);
    board.statuses = [{ uuid: 's1', name: 'Next' }];
    board.syncStatuses();
    assert.deepStrictEqual(names(), ['Next']);
    current = island('Later');
    board.syncStatuses();
    assert.deepStrictEqual(names(), ['Later']);
  } finally {
    ctx.document.getElementById = getElementById;
  }
});

test('dropping a card back on its own slot saves nothing', async () => {
  const { cards, zones } = fakeColumns({ s1: ['a', 'b'] });
  const board = panelBoard();
  let saves = 0;
  board.saveOrder = async () => saves++;
  board.onDragStart(dragEvent(cards.a, 0), 'a');
  await board.onDrop(dragEvent(zones.s1, 10), 's1');
  assert.equal(saves, 0);
});

test('toggleSelect adds then removes a uuid', () => {
  const board = panelBoard();
  board.toggleSelect('u1');
  board.toggleSelect('u2');
  assert.deepStrictEqual(Array.from(board.selected), ['u1', 'u2']);
  assert.equal(board.isSelected('u1'), true);
  board.toggleSelect('u1');
  assert.deepStrictEqual(Array.from(board.selected), ['u2']);
  board.clearSelection();
  assert.deepStrictEqual(Array.from(board.selected), []);
});

function backlogDom(uuids) {
  return {
    getElementById: () => null,
    querySelectorAll: (selector) => {
      assert.equal(selector, '#task-collection [data-task-uuid]');
      return uuids.map((uuid) => ({ dataset: { taskUuid: uuid } }));
    },
  };
}

test('toggleSelectAll selects every rendered row', () => {
  ctx.document = backlogDom(['u1', 'u3']);
  const board = panelBoard();
  board.toggleSelectAll();
  assert.deepStrictEqual(Array.from(board.selected), ['u1', 'u3']);
  assert.equal(board.allVisibleSelected(), true);
  board.toggleSelectAll();
  assert.deepStrictEqual(Array.from(board.selected), []);
});

test('toggleSelectAll keeps selections made under another filter', () => {
  // u2 was selected before a server-side filter removed its row from the
  // DOM; select-all/deselect-all here must not touch it.
  ctx.document = backlogDom(['u1', 'u3']);
  const board = panelBoard();
  board.selected = ['u2'];
  board.toggleSelectAll();
  assert.deepStrictEqual(Array.from(board.selected), ['u2', 'u1', 'u3']);
  board.toggleSelectAll();
  assert.deepStrictEqual(Array.from(board.selected), ['u2']);
});

test('toggleSelectAll leaves the selection alone when nothing is rendered', () => {
  ctx.document = backlogDom([]);
  const board = panelBoard();
  board.selected = ['u1'];
  board.toggleSelectAll();
  assert.deepStrictEqual(Array.from(board.selected), ['u1']);
});

test('moveTasks posts to the bulk endpoint and prunes the selection', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return { ok: true };
  };
  const board = panelBoard();
  board.refresh = () => calls.push('refresh');
  board.selected = ['u1', 'u2', 'u3'];
  await board.moveTasks(['u1', 'u3'], 's-active');
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/batch {"action":"move","uuids":["u1","u3"],"data":{"status":"s-active"}}',
    'refresh',
  ]);
  assert.deepStrictEqual(Array.from(board.selected), ['u2']);
});

test('moveTasks keeps the selection and alerts on failure', async () => {
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  ctx.fetch = async () => ({ ok: false });
  const board = panelBoard();
  const refreshes = [];
  board.refresh = () => refreshes.push(1);
  board.selected = ['u1'];
  await board.moveTasks(['u1'], 's-active');
  assert.deepStrictEqual(Array.from(board.selected), ['u1']);
  assert.deepStrictEqual(Array.from(alerts), ['Could not move the tasks.']);
  assert.equal(refreshes.length, 1);
});

test('sendToBoard moves the single task to the first active status', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return { ok: true };
  };
  const board = panelBoard();
  board.refresh = () => {};
  board.statuses = [
    { uuid: 's-backlog', category: 'backlog' },
    { uuid: 's-todo', category: 'active' },
    { uuid: 's-done', category: 'done' },
  ];
  await board.sendToBoard('u1');
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/batch {"action":"move","uuids":["u1"],"data":{"status":"s-todo"}}',
  ]);
});

test('sendSelected defaults to the first active status', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return { ok: true };
  };
  const board = panelBoard();
  board.refresh = () => {};
  board.statuses = [
    { uuid: 's-backlog', category: 'backlog' },
    { uuid: 's-todo', category: 'active' },
  ];
  board.selected = ['u1', 'u2'];
  await board.sendSelected();
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/batch {"action":"move","uuids":["u1","u2"],"data":{"status":"s-todo"}}',
  ]);
  assert.deepStrictEqual(Array.from(board.selected), []);
});

test('sendSelected honours an explicit target status', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return { ok: true };
  };
  const board = panelBoard();
  board.refresh = () => {};
  board.selected = ['u1'];
  await board.sendSelected('s-done');
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/batch {"action":"move","uuids":["u1"],"data":{"status":"s-done"}}',
  ]);
});

test('boardStatuses excludes backlog columns', () => {
  const board = panelBoard();
  board.statuses = [
    { uuid: 's-backlog', category: 'backlog' },
    { uuid: 's-todo', category: 'active' },
    { uuid: 's-done', category: 'done' },
  ];
  assert.deepStrictEqual(
    Array.from(board.boardStatuses()).map((s) => s.uuid),
    ['s-todo', 's-done']
  );
});

test('fieldAction maps each editable field to its action id', () => {
  const cases = {
    title: 'edit',
    description: 'edit',
    priority: 'set_priority',
    estimate: 'edit',
    status: 'move',
    due_date: 'set_due',
    assignees: 'assign',
    labels: 'set_labels',
    epic: 'set_epic',
  };
  for (const [field, action] of Object.entries(cases)) {
    assert.equal(ctx.projectBoardHelpers.fieldAction(field), action);
  }
});

test('fieldAction maps start date to its action', () => {
  assert.equal(ctx.projectBoardHelpers.fieldAction('start_date'), 'set_due');
});

test('emptyTaskForm carries start_date', () => {
  const form = { ...ctx.projectBoardHelpers.emptyTaskForm() };
  assert.equal(form.start_date, '');
});

function panelWithActions(actions, calls) {
  const panel = ctx.taskPanel();
  panel.data = {
    uuid: 'u1',
    title: 'Task one',
    description: 'desc',
    status: 's1',
    priority: 'medium',
    due_date: '',
    assignees: ['7'],
    labels: [],
  };
  panel.actions = actions;
  panel.patchTask = (uuid, patch) => {
    calls.push([uuid, patch]);
  };
  panel.deletePanelTask = (uuid, title) => {
    calls.push(['delete', uuid, title]);
  };
  return panel;
}

test('startEdit is blocked without the matching action', () => {
  const panel = panelWithActions([], []);
  panel.startEdit('title', 'Task one');
  assert.equal(panel.editing, null);
});

test('commitDraft patches only when the value changed', () => {
  const calls = [];
  const panel = panelWithActions(['edit'], calls);
  panel.startEdit('title', panel.data.title);
  panel.draft = 'Renamed';
  panel.commitDraft('title');
  // The patch object is built inside the vm realm; spread it so
  // deepStrictEqual compares structure, not prototypes.
  assert.deepStrictEqual(
    [calls[0][0], { ...calls[0][1] }],
    ['u1', { title: 'Renamed' }]
  );

  panel.startEdit('title', panel.data.title);
  panel.commitDraft('title');
  assert.equal(calls.length, 1);
});

test('commitDraft flattens newlines pasted into the title', () => {
  const calls = [];
  const panel = panelWithActions(['edit'], calls);
  panel.startEdit('title', panel.data.title);
  panel.draft = 'Line one\nLine two\r\n  Line three';
  panel.commitDraft('title');
  assert.deepStrictEqual(
    [calls[0][0], { ...calls[0][1] }],
    ['u1', { title: 'Line one Line two Line three' }]
  );
});

test('commitDraft refuses an empty title', () => {
  const calls = [];
  const panel = panelWithActions(['edit'], calls);
  panel.startEdit('title', panel.data.title);
  panel.draft = '   ';
  panel.commitDraft('title');
  assert.equal(calls.length, 0);
});

test('toggleMulti adds and removes ids', () => {
  const calls = [];
  const panel = panelWithActions(['assign'], calls);
  panel.toggleMulti('assignees', '9', true);
  assert.deepStrictEqual(Array.from(calls[0][1].assignees), ['7', '9']);
  panel.toggleMulti('assignees', '7', false);
  assert.deepStrictEqual(Array.from(calls[1][1].assignees), []);
});

test('toggleMulti is gated on the matching action', () => {
  const calls = [];
  panelWithActions([], calls).toggleMulti('assignees', '9', true);
  assert.equal(calls.length, 0);
});

test('taskPanel assignee helpers expose names and the unassigned list', () => {
  const panel = panelWithActions(['assign'], []);
  panel.members = [
    { id: '7', username: 'alice' },
    { id: '9', username: 'bob' },
  ];
  // Left the project, still assigned: only the task knows the name.
  panel.assigneeNames = { 5: 'carol' };
  assert.equal(panel.assigneeName('9'), 'bob');
  assert.equal(panel.assigneeName('5'), 'carol');
  assert.equal(panel.assigneeName('missing'), 'Unknown user');
  assert.deepStrictEqual(
    Array.from(panel.unassignedUsers()).map((u) => u.id),
    ['9']
  );
});

test('the panel offers whoever the settings just gave access to', () => {
  const panel = panelWithActions(['assign'], []);
  panel.members = [{ id: '7', username: 'alice' }];
  assert.deepStrictEqual(Array.from(panel.unassignedUsers()), []);
  panel.members = [{ id: '9', username: 'bob' }];
  assert.deepStrictEqual(Array.from(panel.unassignedUsers(), (u) => u.id), ['9']);
});

test('the checklist writes each item at its own address', async () => {
  const panel = ctx.taskPanel();
  panel.data = { subtasks_url: '/api/v1/projects/tasks/t1/subtasks' };
  panel.actions = ['edit'];
  panel.headers = () => ({});
  panel.refreshContent = () => {};
  panel.subtasks = [
    { uuid: 's1', title: 'a', is_done: false },
    { uuid: 's2', title: 'b', is_done: true },
  ];
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push([opts.method, url, JSON.parse(opts.body)]);
    return { ok: true, json: async () => ({}) };
  };

  await panel.toggleSubtask(panel.subtasks[0]);
  await panel.saveSubtaskOrder();

  assert.equal(panel.subtasks[0].is_done, true);
  assert.equal(panel.subtasksDone(), 2);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(calls)), [
    ['PATCH', '/api/v1/projects/subtasks/s1', { is_done: true }],
    ['POST', '/api/v1/projects/tasks/t1/subtasks/reorder', { uuids: ['s1', 's2'] }],
  ]);
});

// A task panel whose requests are recorded, each answered by `answers` in turn.
function panelWithRequests(answers) {
  const panel = ctx.taskPanel();
  const calls = [];
  ctx.getCSRFToken = () => 'tok';
  ctx.fetch = async (url, opts = {}) => {
    const body = typeof opts.body === 'string' ? JSON.parse(opts.body) : opts.body;
    calls.push([opts.method || 'GET', url, body]);
    return answers.shift();
  };
  panel.actions = ['link', 'link_file', 'attach'];
  panel.headers = () => ({});
  panel.refresh = () => {};
  panel.data = {
    uuid: 't1',
    project: 'p1',
    links_url: '/api/v1/projects/tasks/t1/links',
    file_links_url: '/api/v1/projects/tasks/t1/file-links',
  };
  return { panel, calls };
}

const answer = (status, body) => ({
  ok: status < 400,
  status,
  json: async () => body,
});

test('addLink names the other task and keeps the link it gets back', async () => {
  const created = { uuid: 'l2', relation: 'blocks', task: { uuid: 't2' } };
  const { panel, calls } = panelWithRequests([answer(201, created)]);
  panel.links = [{ uuid: 'l1', task: { uuid: 't9' } }];
  panel.linkRel = 'blocks';

  await panel.addLink({ uuid: 't2' });

  assert.deepStrictEqual(JSON.parse(JSON.stringify(calls)), [
    ['POST', '/api/v1/projects/tasks/t1/links', { task: 't2', relation: 'blocks' }],
  ]);
  assert.deepStrictEqual(Array.from(panel.links, (l) => l.uuid), ['l1', 'l2']);
});

test('addLink shows what refuses the link, a field error included', async () => {
  const shown = [];
  ctx.AppAlert = { error: (message) => shown.push(message) };
  const { panel } = panelWithRequests([
    answer(409, { detail: 'These tasks are already linked with this type.' }),
    answer(400, { task: ['A task cannot be linked to itself.'] }),
  ]);
  panel.links = [];

  await panel.addLink({ uuid: 't2' });
  await panel.addLink({ uuid: 't1' });

  assert.deepStrictEqual(shown, [
    'These tasks are already linked with this type.',
    'A task cannot be linked to itself.',
  ]);
  assert.equal(panel.links.length, 0);
});

test('a refused checklist change says why and puts the item back', async () => {
  const shown = [];
  ctx.AppAlert = { error: (message) => shown.push(message) };
  const { panel } = panelWithRequests([
    answer(403, { detail: 'This project is archived.' }),
    answer(400, { title: ['Ensure this field has no more than 200 characters.'] }),
    answer(500, null),
  ]);
  panel.actions = ['edit'];
  panel.refreshContent = () => {};
  const item = { uuid: 's1', title: 'Write', is_done: false };
  panel.subtasks = [item];

  await panel.toggleSubtask(item);
  panel.startSubtaskEdit(item);
  panel.subtaskDraft = 'Write it all';
  await panel.commitSubtaskEdit(item);
  await panel.removeSubtask(item);

  assert.deepStrictEqual(shown, [
    'This project is archived.',
    'Ensure this field has no more than 200 characters.',
    'Could not remove the item.',
  ]);
  assert.equal(item.is_done, false);
  assert.equal(item.title, 'Write');
  assert.equal(panel.subtasks.length, 1);
});

test('refused attachments and links say why', async () => {
  const shown = [];
  ctx.AppAlert = { error: (message) => shown.push(message) };
  const { panel } = panelWithRequests([
    answer(400, { file: ['This file is too large.'] }),
    answer(403, { detail: 'You do not have permission to perform this action.' }),
  ]);
  ctx.FormData = function () {
    this.append = () => {};
  };
  panel._attachmentsUrl = '/api/v1/projects/tasks/t1/attachments';
  panel.attachments = [];
  panel.pendingFiles = ['<upload>'];
  panel.links = [{ uuid: 'l1', task: { uuid: 't9' } }];

  await panel.flushAttachments();
  await panel.removeLink('l1');

  assert.deepStrictEqual(shown, [
    'This file is too large.',
    'You do not have permission to perform this action.',
  ]);
  assert.equal(panel.attachments.length, 0);
  assert.equal(panel.links.length, 1);
});

test('removeLink addresses the link without its task', async () => {
  const { panel, calls } = panelWithRequests([answer(204, null)]);
  panel.links = [{ uuid: 'l1' }, { uuid: 'l2' }];

  await panel.removeLink('l1');

  assert.deepStrictEqual(JSON.parse(JSON.stringify(calls)), [
    ['DELETE', '/api/v1/projects/links/l1', null],
  ]);
  assert.deepStrictEqual(Array.from(panel.links, (l) => l.uuid), ['l2']);
});

test('openLinkedTask opens a task of this project here and another on its board', () => {
  const { panel } = panelWithRequests([]);
  const opened = [];
  const visited = [];
  panel.openTask = (uuid) => opened.push(uuid);
  ctx.location = { assign: (url) => visited.push(url) };

  panel.openLinkedTask({ uuid: 't2', project: { uuid: 'p1' }, url: '/projects/p1/board?task=t2' });
  panel.openLinkedTask({ uuid: 't3', project: { uuid: 'p2' }, url: '/projects/p2/board?task=t3' });

  assert.deepStrictEqual(opened, ['t2']);
  assert.deepStrictEqual(visited, ['/projects/p2/board?task=t3']);
});

test('confirmLinkFiles names the files, then reads the list of the task again', async () => {
  const created = [{ uuid: 'fl2', file: { uuid: 'd2', name: 'b.md' } }];
  const listed = [{ uuid: 'fl1', file: { uuid: 'd1', name: 'a.md' } }, ...created];
  const { panel, calls } = panelWithRequests([answer(201, created), answer(200, listed)]);
  panel.$refs = { linkFileDialog: { close() {} } };
  panel.fileLinks = [listed[0]];
  panel.pendingFileLinks = [{ uuid: 'd2' }];
  panel.fileLinkPermission = 'rw';

  await panel.confirmLinkFiles();

  assert.deepStrictEqual(JSON.parse(JSON.stringify(calls)), [
    ['POST', '/api/v1/projects/tasks/t1/file-links', { files: ['d2'], permission: 'rw' }],
    ['GET', '/api/v1/projects/tasks/t1/file-links', null],
  ]);
  assert.deepStrictEqual(Array.from(panel.fileLinks, (l) => l.uuid), ['fl1', 'fl2']);
});

test('a link whose first answer was lost shows up when the request is sent again', async () => {
  // The first request linked the file and its answer never arrived: sent
  // again, it creates nothing, and the server answers no link.
  const linked = [{ uuid: 'fl1', file: { uuid: 'd1', name: 'a.md' } }];
  const { panel } = panelWithRequests([answer(201, []), answer(200, linked)]);
  panel.$refs = { linkFileDialog: { close() {} } };
  panel.fileLinks = [];
  panel.pendingFileLinks = [{ uuid: 'd1' }];

  await panel.confirmLinkFiles();

  assert.deepStrictEqual(Array.from(panel.fileLinks, (l) => l.uuid), ['fl1']);
});

test('confirmLinkFiles keeps the links it was answered when the list cannot be read', async () => {
  const created = [{ uuid: 'fl2', file: { uuid: 'd2', name: 'b.md' } }];
  const { panel } = panelWithRequests([answer(201, created), answer(500, {})]);
  panel.$refs = { linkFileDialog: { close() {} } };
  panel.fileLinks = [{ uuid: 'fl1', file: { uuid: 'd1', name: 'a.md' } }];
  panel.pendingFileLinks = [{ uuid: 'd2' }];

  await panel.confirmLinkFiles();

  assert.deepStrictEqual(Array.from(panel.fileLinks, (l) => l.uuid), ['fl1', 'fl2']);
  assert.equal(panel.fileLinkError, '');
});

test('confirmLinkFiles shows a refusal on its files in the dialog', async () => {
  const { panel } = panelWithRequests([
    answer(400, { files: ['One or more files not found or not accessible.'] }),
  ]);
  panel.$refs = { linkFileDialog: { close() {} } };
  panel.fileLinks = [];
  panel.pendingFileLinks = [{ uuid: 'gone' }];

  await panel.confirmLinkFiles();

  assert.equal(panel.fileLinkError, 'One or more files not found or not accessible.');
  assert.equal(panel.fileLinkSaving, false);
});

test('unlinkFile addresses the link without its task', async () => {
  const { panel, calls } = panelWithRequests([answer(204, null)]);
  ctx.AppDialog = { confirm: async () => true };
  const link = { uuid: 'fl1', file: { uuid: 'd1', name: 'a.md' } };
  panel.fileLinks = [link];

  await panel.unlinkFile(link);

  assert.deepStrictEqual(calls[0].slice(0, 2), ['DELETE', '/api/v1/projects/file-links/fl1']);
  assert.equal(panel.fileLinks.length, 0);
});

test('openLinkedFile hands the file of the link to the viewer', () => {
  const { panel } = panelWithRequests([]);
  const events = [];
  ctx.CustomEvent = function (type, init) {
    return { type, detail: init.detail };
  };
  ctx.dispatchEvent = (event) => events.push(event);

  panel.openLinkedFile({
    uuid: 'fl1',
    file: { uuid: 'd1', name: 'a.md', type: 'markdown', download_url: '/api/v1/files/d1/download' },
  });

  assert.deepStrictEqual(JSON.parse(JSON.stringify(events[0].detail)), {
    uuid: 'd1',
    name: 'a.md',
    type: 'markdown',
    viewerUrl: '/files/view/d1',
    downloadUrl: '/api/v1/files/d1/download',
    isFile: true,
  });
});

test('attachments are sent as file and files, and the created ones are added', async () => {
  const created = [{ uuid: 'a2', name: 'new.txt' }];
  const { panel, calls } = panelWithRequests([answer(201, created), answer(204, null)]);
  const sent = [];
  ctx.FormData = function () {
    this.append = (key, value) => sent.push([key, value]);
  };
  panel._attachmentsUrl = '/api/v1/projects/tasks/t1/attachments';
  panel.attachments = [{ uuid: 'a1', name: 'old.txt' }];
  panel.pendingFiles = ['<upload>'];
  panel.pendingPickedFiles = [{ uuid: 'd1' }];

  await panel.flushAttachments();
  assert.deepStrictEqual(sent, [
    ['file', '<upload>'],
    ['files', 'd1'],
  ]);
  assert.deepStrictEqual(Array.from(panel.attachments, (a) => a.uuid), ['a1', 'a2']);

  await panel.unlinkAttachment(panel.attachments[0]);
  assert.deepStrictEqual(calls[1].slice(0, 2), ['DELETE', '/api/v1/projects/attachments/a1']);
  assert.deepStrictEqual(Array.from(panel.attachments, (a) => a.uuid), ['a2']);
});

test('a file staged during an upload is sent once that upload answers', async () => {
  const { panel } = panelWithRequests([]);
  const sent = [];
  ctx.FormData = function () {
    const entries = [];
    sent.push(entries);
    this.append = (key, value) => entries.push([key, value]);
  };
  const pending = [];
  ctx.fetch = () => new Promise((resolve) => pending.push(resolve));
  panel._attachmentsUrl = '/attachments';
  const file = (name) => ({ name, size: 1, type: 'text/plain' });

  const first = file('first.txt');
  const second = file('second.txt');
  panel.addFiles([first]);
  panel.addFiles([second]);
  panel.pendingPickedFiles.push({ uuid: 'd1' });
  assert.equal(sent.length, 1);

  pending[0](answer(201, [{ uuid: 'a1' }]));
  await settle();
  assert.deepStrictEqual(sent, [
    [['file', first]],
    [['file', second], ['files', 'd1']],
  ]);

  pending[1](answer(201, [{ uuid: 'a2' }, { uuid: 'a3' }]));
  await settle();
  assert.equal(sent.length, 2);
  assert.equal(panel.hasPendingAttachments(), false);
  assert.deepStrictEqual(Array.from(panel.attachments, (a) => a.uuid), ['a1', 'a2', 'a3']);
});

test('sectionDefaults opens filled sections and collapses empty ones', () => {
  const panel = ctx.taskPanel();
  panel.data = { assignees: [], labels: ['l1'], description: '   ' };
  panel.subtasks = [{ uuid: 's1', title: 'a', is_done: false }];
  panel.links = [];
  panel.fileLinks = [{ uuid: 'f1', file: { uuid: 'd1', name: 'spec.md' } }];
  panel.attachments = [];
  panel._commentCount = 2;
  panel._activityCount = 0;
  assert.deepStrictEqual(
    { ...panel.sectionDefaults() },
    {
      assignees: false,
      labels: true,
      description: false,
      checklist: true,
      links: false,
      fileLinks: true,
      attachments: false,
      comments: true,
      activity: false,
    }
  );
  panel.sectionsOpen = panel.sectionDefaults();
  panel.toggleSection('links');
  assert.equal(panel.sectionsOpen.links, true);
  panel.toggleSection('labels');
  assert.equal(panel.sectionsOpen.labels, false);
});

test('addAssignee and removeAssignee patch through toggleMulti', () => {
  const calls = [];
  const panel = panelWithActions(['assign'], calls);
  panel.addAssignee({ id: '9', username: 'bob' });
  assert.deepStrictEqual(Array.from(calls[0][1].assignees), ['7', '9']);
  panel.removeAssignee('7');
  assert.deepStrictEqual(Array.from(calls[1][1].assignees), []);
});

test('commitField is gated on the matching action', () => {
  const calls = [];
  const panel = panelWithActions(['set_priority'], calls);
  panel.commitField('status', 's2');
  assert.equal(calls.length, 0);
  panel.commitField('priority', 'high');
  assert.equal(calls.length, 1);
});

test('removeTask is gated on the delete action', () => {
  const blocked = [];
  panelWithActions([], blocked).removeTask();
  assert.equal(blocked.length, 0);

  const calls = [];
  panelWithActions(['delete'], calls).removeTask();
  assert.deepStrictEqual(Array.from(calls[0]), ['delete', 'u1', 'Task one']);
});

test('projectBoard form assignee helpers add, dedupe and remove', () => {
  const board = panelBoard();
  board.members = [
    { id: '1', username: 'alice' },
    { id: '2', username: 'bob' },
  ];
  board.form.assignees = ['1'];
  assert.deepStrictEqual(
    Array.from(board.formUnassignedUsers()).map((u) => u.id),
    ['2']
  );
  board.addFormAssignee({ id: '2', username: 'bob' });
  board.addFormAssignee({ id: '2', username: 'bob' });
  assert.deepStrictEqual(Array.from(board.form.assignees), ['1', '2']);
  board.removeFormAssignee('1');
  assert.deepStrictEqual(Array.from(board.form.assignees), ['2']);
  assert.equal(board.formAssigneeName('2'), 'bob');
  assert.equal(board.formAssigneeName('missing'), 'Unknown user');
});

test('openTask pushes the task URL and swaps the panel', async () => {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  const calls = [];
  ctx.location = { href: 'http://x.test/projects/p/board' };
  ctx.navHistory = {
    push: (url) => calls.push('push ' + url),
    replace: (url) => calls.push('replace ' + url),
    returnTo: (url) => calls.push('returnTo ' + url),
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.$ajax = (url, opts) => calls.push('ajax ' + url + ' -> ' + opts.target);
  await board.openTask('u1');
  assert.equal(board.panelTaskUuid, 'u1');
  assert.deepStrictEqual(Array.from(calls), [
    'push /projects/p/board?task=u1',
    'ajax /projects/p/tasks/u1/panel -> task-panel',
  ]);
});

test('closePanel clears state and strips the param', () => {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  const calls = [];
  ctx.location = { href: 'http://x.test/projects/p/board?task=u1' };
  ctx.navHistory = {
    push: (url) => calls.push('push ' + url),
    replace: (url) => calls.push('replace ' + url),
    returnTo: (url) => calls.push('returnTo ' + url),
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.panelTaskUuid = 'u1';
  board.closePanel();
  assert.equal(board.panelTaskUuid, null);
  assert.deepStrictEqual(Array.from(calls), ['returnTo /projects/p/board']);
});

function panelBoard() {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    origin: 'http://x.test',
    href: 'http://x.test/projects/p/board?task=u1',
  };
  ctx.navHistory = { push: () => {}, replace: () => {}, returnTo: () => {} };
  return ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
}

test('a failed panel load alerts and closes the panel', async () => {
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const board = panelBoard();
  board.$ajax = () => Promise.reject(new Error('boom'));
  board.panelTaskUuid = 'u1';
  await board._loadPanel('u1');
  assert.equal(board.panelTaskUuid, null);
  assert.deepStrictEqual(Array.from(alerts), ['Could not load the task.']);
});

test('a stale panel load failure leaves the newer panel alone', async () => {
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const board = panelBoard();
  board.$ajax = (url) =>
    url.includes('u1') ? Promise.reject(new Error('boom')) : Promise.resolve();
  board.panelTaskUuid = 'u1';
  const stale = board._loadPanel('u1');
  board.panelTaskUuid = 'u2';
  await board._loadPanel('u2');
  await stale;
  assert.equal(board.panelTaskUuid, 'u2');
  assert.deepStrictEqual(Array.from(alerts), []);
});

test('patchTask re-renders server truth through refresh', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return { ok: true };
  };
  const board = panelBoard();
  board.refresh = () => calls.push('refresh');
  board.panelTaskUuid = 'u1';
  await board.patchTask('u1', { title: 'Renamed' });
  assert.deepStrictEqual(Array.from(calls), ['PATCH /api/tasks/u1', 'refresh']);
});

test('patchTask surfaces the start_date detail on a 400 and still refreshes', async () => {
  const calls = [];
  const alerts = [];
  ctx.fetch = async () => ({
    ok: false,
    json: async () => ({ start_date: ['Start date must be before the due date.'] }),
  });
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const board = panelBoard();
  board.refresh = () => calls.push('refresh');
  await board.patchTask('u1', { start_date: '2026-10-01' });
  assert.deepStrictEqual(Array.from(alerts), [
    'Start date must be before the due date.',
  ]);
  assert.deepStrictEqual(Array.from(calls), ['refresh']);
});

test('patchTask shows the refusal of whichever field it sent', async () => {
  const alerts = [];
  ctx.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({ epic: ['This item does not exist or is out of your reach.'] }),
  });
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const board = panelBoard();
  board.refresh = () => {};
  await board.patchTask('u1', { epic: 'e9' });
  assert.deepStrictEqual(alerts, ['This item does not exist or is out of your reach.']);
});

test('patchTask keeps the toast generic and never leaks the exception on a network error', async () => {
  const calls = [];
  const alerts = [];
  ctx.fetch = async () => {
    throw new Error('Failed to fetch');
  };
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const board = panelBoard();
  board.refresh = () => calls.push('refresh');
  await board.patchTask('u1', { title: 'Renamed' });
  assert.deepStrictEqual(Array.from(alerts), ['Could not save the task.']);
  assert.deepStrictEqual(Array.from(calls), ['refresh']);
});

test('refresh reloads the open panel alongside the board', () => {
  const calls = [];
  const board = panelBoard();
  board.$ajax = (url, opts) => calls.push('ajax ' + url + ' -> ' + opts.target);
  board._loadPanel = (uuid) => calls.push('load ' + uuid);
  board.currentView = 'board';
  board.panelTaskUuid = 'u1';
  board.refresh();
  assert.deepStrictEqual(Array.from(calls), [
    'ajax /projects/p/board -> project-content',
    'load u1',
  ]);
});

test('refresh leaves the panel alone when none is open', () => {
  const calls = [];
  const board = panelBoard();
  board.$ajax = (url, opts) => calls.push('ajax ' + url + ' -> ' + opts.target);
  board._loadPanel = (uuid) => calls.push('load ' + uuid);
  board.currentView = 'board';
  board.panelTaskUuid = null;
  board.refresh();
  assert.deepStrictEqual(Array.from(calls), [
    'ajax /projects/p/board -> project-content',
  ]);
});

test('refresh targets the settings view when active', () => {
  const calls = [];
  const board = panelBoard();
  board.$ajax = (url, opts) => calls.push('ajax ' + url + ' -> ' + opts.target);
  board._loadPanel = () => {};
  board.currentView = 'settings';
  board.panelTaskUuid = null;
  board.refresh();
  assert.deepStrictEqual(Array.from(calls), [
    'ajax /projects/p/settings -> project-content',
  ]);
});

test('copyLink writes the task deep link and flashes feedback', async () => {
  const written = [];
  ctx.location = {
    href: 'http://x.test/projects/p/board',
    pathname: '/projects/p/board',
    search: '',
    origin: 'http://x.test',
  };
  ctx.navigator = { clipboard: { writeText: async (url) => written.push(url) } };
  ctx.setTimeout = () => {};
  const panel = panelWithActions([], []);
  panel.copyLink('WR-3');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepStrictEqual(written, ['http://x.test/projects/p/board?task=WR-3']);
  assert.equal(panel.linkCopied, true);
});

test('copyLink still copies when the URL already targets the task', async () => {
  const written = [];
  ctx.location = {
    href: 'http://x.test/projects/p/board?task=WR-3',
    pathname: '/projects/p/board',
    search: '?task=WR-3',
    origin: 'http://x.test',
  };
  ctx.navigator = { clipboard: { writeText: async (url) => written.push(url) } };
  ctx.setTimeout = () => {};
  const panel = panelWithActions([], []);
  panel.copyLink('WR-3');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepStrictEqual(written, ['http://x.test/projects/p/board?task=WR-3']);
});

function selectorLabels() {
  return [
    { uuid: 'l1', name: 'Bug', color: '#ef4444' },
    { uuid: 'l2', name: 'Feature', color: '#3b82f6' },
    { uuid: 'l3', name: 'Backend', color: '' },
  ];
}

function labelPicker(overrides) {
  const opts = {
    all: selectorLabels,
    selected: () => [],
    createUrl: '',
    ...overrides,
  };
  return ctx.labelSelector('label-picked', opts.all, opts.selected, opts.createUrl);
}

function keyEvent(key) {
  return {
    key: key,
    prevented: false,
    preventDefault() {
      this.prevented = true;
    },
  };
}

test('labelSelector filters case-insensitively over unselected labels', () => {
  const sel = labelPicker({ selected: () => ['l2'] });
  sel.query = 'b';
  sel.searchLocal();
  assert.deepStrictEqual(
    Array.from(sel.results).map((l) => l.uuid),
    ['l1', 'l3']
  );
  sel.query = 'FEAT';
  sel.searchLocal();
  assert.deepStrictEqual(Array.from(sel.results), []);
});

test('showCreate needs a create URL, a query, and no exact match', () => {
  const noUrl = labelPicker({});
  noUrl.query = 'urgent';
  assert.equal(noUrl.showCreate(), false);

  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = '';
  assert.equal(sel.showCreate(), false);
  sel.query = '  urgent ';
  assert.equal(sel.showCreate(), true);
  sel.query = 'BUG';
  assert.equal(sel.showCreate(), false);
});

test('showCreate stays hidden when the exact match is already selected', () => {
  const sel = labelPicker({ createUrl: '/api/labels', selected: () => ['l1'] });
  sel.query = 'bug';
  assert.equal(sel.showCreate(), false);
});

test('pickLabelColor picks the least-used palette color', () => {
  const pick = ctx.projectBoardHelpers.pickLabelColor;
  // The palette is the shared <tag-chip> one, minus its "no color" entry.
  const palette = ctx.TAG_CHIP_COLORS.map((c) => c.value).filter(Boolean);

  assert.equal(pick([]), palette[0]);
  assert.equal(
    pick([{ color: palette[0] }, { color: '' }, { color: 'not-in-palette' }]),
    palette[1]
  );
  // Every color used once except the last: that one wins.
  assert.equal(
    pick(palette.slice(0, -1).map((color) => ({ color }))),
    palette[palette.length - 1]
  );
  // All used once, one used twice: the tie is broken by palette order.
  assert.equal(
    pick([...palette.map((color) => ({ color })), { color: palette[0] }]),
    palette[1]
  );
});

test('createLabel posts name and auto color then announces and selects', async () => {
  const calls = [];
  const events = [];
  ctx.getCSRFToken = () => 'token';
  ctx.CustomEvent = function (name, opts) {
    return { name: name, detail: opts && opts.detail };
  };
  ctx.dispatchEvent = (e) => events.push(e);
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return {
      ok: true,
      json: async () => ({ uuid: 'l9', name: 'Urgent', color: '#f97316' }),
    };
  };
  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = ' Urgent ';
  await sel.createLabel();
  // Fixture colors: #ef4444 and #3b82f6 used once, so #f97316 is least used.
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/labels {"name":"Urgent","color":"#f97316"}',
  ]);
  assert.deepStrictEqual(
    Array.from(events).map((e) => e.name),
    ['project-label-created', 'label-picked']
  );
  assert.deepStrictEqual(
    { ...events[0].detail.label },
    { uuid: 'l9', name: 'Urgent', color: '#f97316' }
  );
  assert.equal(sel.query, '');
  assert.equal(sel.creating, false);
  assert.strictEqual(sel.createError, '');
});

test('createLabel keeps the query and shows what refused the label', async () => {
  ctx.getCSRFToken = () => 'token';
  ctx.fetch = async () => ({
    ok: false,
    json: async () => ({ name: ['Ensure this field has no more than 50 characters.'] }),
  });
  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = 'Urgent';
  await sel.createLabel();
  assert.equal(sel.createError, 'Ensure this field has no more than 50 characters.');
  assert.equal(sel.query, 'Urgent');
  assert.equal(sel.creating, false);
});

test('createLabel falls back to its own message when nothing says why', async () => {
  ctx.getCSRFToken = () => 'token';
  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = 'Urgent';
  ctx.fetch = async () => ({ ok: false, json: async () => { throw new SyntaxError('html'); } });
  await sel.createLabel();
  assert.equal(sel.createError, 'Could not create the label.');
  ctx.fetch = async () => { throw new TypeError('Failed to fetch'); };
  await sel.createLabel();
  assert.equal(sel.createError, 'Could not create the label.');
});

test('Enter selects the exact match instead of creating', () => {
  const events = [];
  ctx.CustomEvent = function (name, opts) {
    return { name: name, detail: opts && opts.detail };
  };
  ctx.dispatchEvent = (e) => events.push(e);
  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = 'bug';
  sel.searchLocal();
  const e = keyEvent('Enter');
  sel.handleKeydown(e);
  assert.equal(e.prevented, true);
  assert.deepStrictEqual(
    Array.from(events).map((ev) => ev.name),
    ['label-picked']
  );
  assert.equal(events[0].detail.label.uuid, 'l1');
});

test('Enter without a query falls through to the surrounding form', () => {
  const sel = labelPicker({});
  const e = keyEvent('Enter');
  sel.handleKeydown(e);
  assert.equal(e.prevented, false);
});

test('Enter with a query is swallowed but selects nothing once the dropdown is closed', () => {
  const events = [];
  ctx.CustomEvent = function (name, opts) {
    return { name: name, detail: opts && opts.detail };
  };
  ctx.dispatchEvent = (e) => events.push(e);
  ctx.fetch = async () => {
    throw new Error('createLabel must not run while the dropdown is closed');
  };
  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = 'bug';
  sel.searchLocal();
  sel.showDropdown = false;
  const e = keyEvent('Enter');
  sel.handleKeydown(e);
  assert.equal(e.prevented, true);
  assert.deepStrictEqual(Array.from(events), []);
});

test('Enter with no highlight and no exact match creates the label', async () => {
  const calls = [];
  const events = [];
  ctx.getCSRFToken = () => 'token';
  ctx.CustomEvent = function (name, opts) {
    return { name: name, detail: opts && opts.detail };
  };
  ctx.dispatchEvent = (e) => events.push(e);
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return {
      ok: true,
      json: async () => ({ uuid: 'l9', name: 'Urgent', color: '#f97316' }),
    };
  };
  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = 'Urgent';
  sel.searchLocal();
  const e = keyEvent('Enter');
  sel.handleKeydown(e);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(e.prevented, true);
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/labels {"name":"Urgent","color":"#f97316"}',
  ]);
  assert.deepStrictEqual(
    Array.from(events).map((ev) => ev.name),
    ['project-label-created', 'label-picked']
  );
});

test('arrow keys wrap across the results plus the create row', () => {
  const sel = labelPicker({ createUrl: '/api/labels' });
  sel.query = 'b';
  sel.searchLocal();
  // Results: l1 (Bug), l3 (Backend); "b" has no exact match so the create
  // row is item index 2.
  sel.handleKeydown(keyEvent('ArrowDown'));
  assert.equal(sel.highlight, 0);
  sel.handleKeydown(keyEvent('ArrowDown'));
  sel.handleKeydown(keyEvent('ArrowDown'));
  assert.equal(sel.highlight, 2);
  sel.handleKeydown(keyEvent('ArrowDown'));
  assert.equal(sel.highlight, 0);
  sel.handleKeydown(keyEvent('ArrowUp'));
  assert.equal(sel.highlight, 2);
});

test('projectBoard label helpers resolve names, colors and creations', () => {
  const board = panelBoard();
  board.labels = [
    { uuid: 'l1', name: 'Bug', color: '#ef4444' },
    { uuid: 'l2', name: 'Chore', color: '' },
  ];
  assert.equal(board.labelName('l1'), 'Bug');
  assert.equal(board.labelName('missing'), 'Unknown label');
  // <tag-chip> takes the color itself and turns it into the pill styling.
  assert.equal(board.labelColor('l1'), '#ef4444');
  assert.equal(board.labelColor('l2'), '');
  assert.equal(board.labelColor('missing'), '');
  board.onLabelCreated({ uuid: 'l3', name: 'New', color: '' });
  board.onLabelCreated({ uuid: 'l3', name: 'New', color: '' });
  assert.equal(board.labels.length, 3);
});

test('projectBoard form label helpers add, dedupe and remove', () => {
  const board = panelBoard();
  board.form.labels = ['l1'];
  board.addFormLabel({ uuid: 'l2', name: 'Chore', color: '' });
  board.addFormLabel({ uuid: 'l2', name: 'Chore', color: '' });
  assert.deepStrictEqual(Array.from(board.form.labels), ['l1', 'l2']);
  board.removeFormLabel('l1');
  assert.deepStrictEqual(Array.from(board.form.labels), ['l2']);
});

test('panel addLabel and removeLabel patch through toggleMulti', () => {
  const calls = [];
  const panel = panelWithActions(['set_labels'], calls);
  panel.data.labels = ['l1'];
  panel.addLabel({ uuid: 'l2', name: 'Chore', color: '' });
  assert.deepStrictEqual(Array.from(calls[0][1].labels), ['l1', 'l2']);
  panel.removeLabel('l1');
  assert.deepStrictEqual(Array.from(calls[1][1].labels), []);
});

test('panel addLabel is gated on the set_labels action', () => {
  const calls = [];
  panelWithActions([], calls).addLabel({ uuid: 'l2', name: 'Chore', color: '' });
  assert.equal(calls.length, 0);
});

test('refresh targets the all-tasks partial when viewing tasks', () => {
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    origin: 'http://x.test',
    href: 'http://x.test/projects/p/tasks',
  };
  const calls = [];
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.currentView = 'tasks';
  board.$ajax = (url) => calls.push(url);
  board.refresh();
  assert.deepStrictEqual(Array.from(calls), ['/projects/p/tasks']);
});

test('onRestore recognizes the tasks view', () => {
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    pathname: '/projects/p/tasks',
    href: 'http://x.test/projects/p/tasks',
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.onRestore({ detail: { stale: false } });
  assert.equal(board.currentView, 'tasks');
});

test('refresh targets the analytics partial when viewing analytics', () => {
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    origin: 'http://x.test',
    href: 'http://x.test/projects/p/analytics',
  };
  const calls = [];
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.currentView = 'analytics';
  board.$ajax = (url) => calls.push(url);
  board.refresh();
  assert.deepStrictEqual(Array.from(calls), ['/projects/p/analytics']);
});

test('onRestore recognizes the analytics view', () => {
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    pathname: '/projects/p/analytics',
    href: 'http://x.test/projects/p/analytics',
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.onRestore({ detail: { stale: false } });
  assert.equal(board.currentView, 'analytics');
});

test('onRestore recognizes the timeline view', () => {
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    pathname: '/projects/p/timeline',
    href: 'http://x.test/projects/p/timeline',
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.onRestore({ detail: { stale: false } });
  assert.equal(board.currentView, 'timeline');
});

function restoredAt(query) {
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    pathname: '/projects/p/board',
    href: `http://x.test/projects/p/board${query}`,
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  const loads = [];
  board.$ajax = async (url) => { loads.push(url); };
  board.onRestore({ detail: { stale: false } });
  return { board, loads };
}

test('onRestore reopens the task the URL names', () => {
  const task = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';
  const { board, loads } = restoredAt(`?task=${task}`);
  assert.equal(board.panelTaskUuid, task);
  assert.deepEqual(loads, [`/projects/p/tasks/${task}/panel`]);
});

test('onRestore loads no panel for a task that is not a uuid', () => {
  const { board, loads } = restoredAt(`?task=${encodeURIComponent('../../elsewhere?x=')}`);
  assert.equal(board.panelTaskUuid, null);
  assert.deepEqual(loads, []);
});

test('refresh targets the timeline partial with scale and group when viewing timeline', () => {
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = {
    origin: 'http://x.test',
    href: 'http://x.test/projects/p/timeline?scale=quarter&group=epic',
  };
  const calls = [];
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.currentView = 'timeline';
  board.$ajax = (url) => calls.push(url);
  board.refresh();
  assert.deepStrictEqual(
    Array.from(calls),
    ['/projects/p/timeline?scale=quarter&group=epic']
  );
});

function keydownBoard() {
  ctx.sidebarPreference = sidebarPreferenceStub();
  return ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
}

function helpKeyEvent(overrides) {
  return Object.assign(
    { key: '?', target: { tagName: 'DIV' }, preventDefault: () => {} },
    overrides
  );
}

test('handleKeydown opens the help dialog on "?"', () => {
  const shown = [];
  ctx.document = {
    querySelector: () => null,
    getElementById: (id) => ({ showModal: () => shown.push(id) }),
  };
  keydownBoard().handleKeydown(helpKeyEvent({}));
  assert.deepStrictEqual(shown, ['projects-help-dialog']);
});

test('handleKeydown ignores "?" while typing or with a dialog open', () => {
  const shown = [];
  ctx.document = {
    querySelector: () => null,
    getElementById: (id) => ({ showModal: () => shown.push(id) }),
  };
  const board = keydownBoard();
  board.handleKeydown(helpKeyEvent({ target: { tagName: 'INPUT' } }));
  board.handleKeydown(helpKeyEvent({ target: { tagName: 'DIV', isContentEditable: true } }));
  board.handleKeydown(helpKeyEvent({ ctrlKey: true }));
  ctx.document.querySelector = () => ({ open: true });
  board.handleKeydown(helpKeyEvent({}));
  assert.deepStrictEqual(shown, []);
});

test('searchLinkTasks: clearing the input invalidates an in-flight search', async () => {
  const panel = ctx.taskPanel();
  panel.data = { uuid: 'anchor-uuid', link_search_url: '/api/v1/projects/tasks' };
  panel.links = [];

  let resolveFetch;
  ctx.fetch = () => new Promise((resolve) => { resolveFetch = resolve; });

  panel.linkQuery = 'exp';
  const pending = panel.searchLinkTasks();

  // The user clears the input before the response lands.
  panel.linkQuery = '';
  await panel.searchLinkTasks();
  assert.equal(panel.linkDropdown, false);

  resolveFetch({
    ok: true,
    json: async () => [{ uuid: 'other', reference: 'IT-1', title: 'Stale' }],
  });
  await pending;

  // The stale response must not reopen the dropdown nor restore results.
  assert.equal(panel.linkDropdown, false);
  assert.equal(panel.linkResults.length, 0);
});

test('searchLinkTasks: asks for enough tasks to offer ten after dropping its own', async () => {
  const panel = ctx.taskPanel();
  panel.data = { uuid: 'anchor', link_search_url: '/api/v1/projects/tasks' };
  panel.links = [{ task: { uuid: 'linked-1' } }, { task: { uuid: 'linked-2' } }];
  const urls = [];
  // The anchor and the linked tasks rank first: a page of ten would hold
  // only seven tasks that can be offered.
  const ranked = ['anchor', 'linked-1', 'linked-2'].concat(
    Array.from({ length: 12 }, (_, i) => 'free-' + i)
  );
  ctx.fetch = async (url) => {
    urls.push(url);
    const limit = Number(new URL(url, 'https://ws.example').searchParams.get('limit'));
    return { ok: true, json: async () => ranked.slice(0, limit).map((uuid) => ({ uuid })) };
  };

  panel.linkQuery = 'free';
  await panel.searchLinkTasks();

  assert.equal(urls[0], '/api/v1/projects/tasks?limit=13&q=free');
  assert.deepStrictEqual(
    Array.from(panel.linkResults, (r) => r.uuid),
    Array.from({ length: 10 }, (_, i) => 'free-' + i)
  );
});

test('taskFiltersFromUrl and taskFilterUrl round-trip the epic filter', () => {
  const filters = ctx.projectBoardHelpers.taskFiltersFromUrl(
    'http://x.test/projects/p/board?epic=e1&epic=e2&task=u1'
  );
  assert.deepStrictEqual(Array.from(filters.epic), ['e1', 'e2']);
  assert.equal(
    ctx.projectBoardHelpers.taskFilterUrl(
      'http://x.test/projects/p/board?task=u1',
      { ...filters }
    ),
    '/projects/p/board?task=u1&epic=e1&epic=e2'
  );
});

test('epic filter adds once, removes, and counts as active', () => {
  const board = panelBoard();
  const fetched = [];
  board.$ajax = (url) => fetched.push(url);
  assert.equal(board.filtersActive(), false);
  board.addEpicFilter({ uuid: 'e1' });
  board.addEpicFilter({ uuid: 'e1' });
  assert.deepStrictEqual(Array.from(board.filters.epic), ['e1']);
  assert.equal(fetched.length, 1);
  assert.equal(board.filtersActive(), true);
  assert.equal(board.activeFilterCount(), 1);
  board.removeEpicFilter('e1');
  assert.deepStrictEqual(Array.from(board.filters.epic), []);
  assert.equal(board.filtersActive(), false);
});

test('epic lookups resolve names and colors, openEpics drops closed ones', () => {
  const board = panelBoard();
  board.epics = [
    { uuid: 'e1', name: 'Launch', color: '#3b82f6', is_closed: false },
    { uuid: 'e2', name: 'Done era', color: '', is_closed: true },
  ];
  assert.equal(board.epicName('e1'), 'Launch');
  assert.equal(board.epicColor('e1'), '#3b82f6');
  assert.equal(board.epicName('missing'), 'Unknown epic');
  assert.equal(board.epicColor('e2'), '');
  assert.deepStrictEqual(
    Array.from(board.openEpics()).map((e) => e.uuid),
    ['e1']
  );
});

test('createEpic posts name and auto color then joins the shared list', async () => {
  const board = panelBoard();
  board.epics = [{ uuid: 'e1', name: 'Launch', color: '#ef4444', is_closed: false }];
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return {
      ok: true,
      json: async () => ({ uuid: 'e9', name: 'Polish', color: '#3b82f6' }),
    };
  };
  const epic = await board.createEpic('  Polish ');
  assert.equal(epic.uuid, 'e9');
  // Fixture color #ef4444 is used once, so the least-used palette color wins.
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/epics {"name":"Polish","color":"#f97316"}',
  ]);
  assert.deepStrictEqual({ ...board.epics[1] }, {
    uuid: 'e9',
    name: 'Polish',
    color: '#3b82f6',
    is_closed: false,
  });
});

test('createEpic returns null and leaves the list alone on failure', async () => {
  const board = panelBoard();
  board.epics = [];
  ctx.fetch = async () => ({ ok: false });
  ctx.AppAlert = { error: () => {} };
  assert.equal(await board.createEpic('Nope'), null);
  assert.equal(await board.createEpic('   '), null);
  assert.equal(board.epics.length, 0);
});

test('the epic field commits through the set_epic action gate', () => {
  const calls = [];
  const panel = panelWithActions(['set_epic'], calls);
  panel.commitField('epic', 'e1');
  assert.deepStrictEqual([calls[0][0], { ...calls[0][1] }], ['u1', { epic: 'e1' }]);
  const gated = panelWithActions(['edit'], calls);
  gated.commitField('epic', null);
  assert.equal(calls.length, 1);
});

function sprintBoard(calls, islandData) {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  ctx.location = { href: 'http://x.test/projects/p/board?sprint=s1' };
  ctx.navHistory = {
    push: () => {},
    replace: (url) => calls.push('replace ' + url),
    returnTo: (url) => calls.push('returnTo ' + url),
  };
  ctx.document = {
    getElementById: (id) =>
      id === 'board-sprint-data' && islandData
        ? { textContent: JSON.stringify(islandData) }
        : null,
  };
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.refresh = () => calls.push('refresh');
  return board;
}

test('sendSelectedToSprint posts the selection and clears it', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return { ok: true };
  };
  const board = sprintBoard(calls, null);
  board.selected = ['a', 'b'];
  await board.sendSelectedToSprint('s1');
  assert.equal(board.selected.length, 0);
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/batch {"action":"set_sprint","uuids":["a","b"],"data":{"sprint":"s1"}}',
    'refresh',
  ]);
});

test('sendSelectedToSprint(null) clears the sprint assignment', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return { ok: true };
  };
  const board = sprintBoard(calls, null);
  board.selected = ['a'];
  await board.sendSelectedToSprint(null);
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/batch {"action":"set_sprint","uuids":["a"],"data":{"sprint":null}}',
    'refresh',
  ]);
});

test('startSprint confirms before posting', async () => {
  const calls = [];
  ctx.AppDialog = {
    confirm: async () => {
      calls.push('confirm');
      return true;
    },
  };
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return { ok: true, json: async () => ({}) };
  };
  const board = sprintBoard(calls, null);
  await board.startSprint('s1', 'Sprint 1');
  assert.deepStrictEqual(Array.from(calls), [
    'confirm',
    'POST /api/v1/projects/sprints/s1/start',
    'refresh',
  ]);
});

test('a refused sprint start or completion says why, a field included', async () => {
  const calls = [];
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  ctx.AppDialog = { confirm: async () => true };
  const answers = [
    { ok: false, status: 409, json: async () => ({ detail: 'Another sprint is already running.' }) },
    {
      ok: false,
      status: 400,
      json: async () => ({ move_to: ['This item does not exist or is out of your reach.'] }),
    },
    { ok: false, status: 400, json: async () => ({}) },
  ];
  ctx.fetch = async () => answers.shift();
  const board = sprintBoard(calls, null);
  await board.startSprint('s1', 'Sprint 1');
  await board.completeSprint('s1', 'Sprint 1');
  await board.completeSprint('s1', 'Sprint 1');
  assert.deepStrictEqual(alerts, [
    'Another sprint is already running.',
    'This item does not exist or is out of your reach.',
    'Could not complete the sprint.',
  ]);
});

test('completeSprint offers backlog and planned sprints, backlog maps to null', async () => {
  const calls = [];
  ctx.AppDialog = {
    select: async (opts) => {
      calls.push('select:' + opts.options.map((o) => o.value).join(','));
      return 'backlog';
    },
  };
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url + ' ' + opts.body);
    return { ok: true, json: async () => ({}) };
  };
  const board = sprintBoard(calls, {
    uuid: 's1',
    name: 'Sprint 1',
    state: 'active',
    unfinished_count: 2,
    planned: [{ uuid: 's2', name: 'Sprint 2' }],
  });
  await board.completeSprint('s1', 'Sprint 1');
  assert.deepStrictEqual(Array.from(calls), [
    'select:backlog,s2',
    'POST /api/v1/projects/sprints/s1/complete {"move_to":null}',
    'replace /projects/p/board',
    'refresh',
  ]);
});

test('completeSprint aborts without a request when the dialog is cancelled', async () => {
  const calls = [];
  ctx.AppDialog = {
    select: async () => {
      calls.push('select');
      return null;
    },
  };
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return { ok: true, json: async () => ({}) };
  };
  const board = sprintBoard(calls, {
    uuid: 's1',
    name: 'Sprint 1',
    state: 'active',
    unfinished_count: 1,
    planned: [],
  });
  await board.completeSprint('s1', 'Sprint 1');
  assert.deepStrictEqual(Array.from(calls), ['select']);
});

test('dragging is blocked while the backlog is sprint-scoped', () => {
  const calls = [];
  const board = sprintBoard(calls, null);
  board.currentView = 'backlog';
  ctx.location = { href: 'http://x.test/projects/p/backlog?sprint=s1' };
  const event = {
    preventDefault: () => calls.push('prevented'),
    dataTransfer: { setData: () => {} },
  };
  board.onDragStart(event, 'u1');
  assert.equal(board.dragging, null);
  assert.deepStrictEqual(Array.from(calls), ['prevented']);
  // Dropping the scope re-enables dragging.
  ctx.location = { href: 'http://x.test/projects/p/backlog' };
  board.onDragStart(event, 'u1');
  assert.equal(board.dragging, 'u1');
});

test('refreshContent keeps the sprint scope on backlog refreshes', () => {
  const calls = [];
  const board = sprintBoard(calls, null);
  board.currentView = 'backlog';
  ctx.location = {
    href: 'http://x.test/projects/p/backlog?sprint=none',
    origin: 'http://x.test',
  };
  board.refresh = undefined;
  board.$ajax = (url, opts) => calls.push(url + ' -> ' + opts.target);
  board.refreshContent();
  assert.deepStrictEqual(Array.from(calls), [
    '/projects/p/backlog?sprint=none -> project-content',
  ]);
});

test('refreshContent keeps the sprint picked for the burndown', () => {
  const calls = [];
  const board = sprintBoard(calls, null);
  board.currentView = 'analytics';
  ctx.location = {
    href: 'http://x.test/projects/p/analytics?sprint=s1',
    origin: 'http://x.test',
  };
  board.$ajax = (url, opts) => calls.push(url + ' -> ' + opts.target);
  board.refreshContent();
  assert.deepStrictEqual(Array.from(calls), [
    '/projects/p/analytics?sprint=s1 -> project-content',
  ]);
});

test('bulkActionIntersection keeps only bulk-capable ids every task offers', () => {
  const map = {
    u1: [
      { id: 'edit', bulk: false },
      { id: 'assign', bulk: true },
      { id: 'delete', bulk: true },
    ],
    u2: [
      { id: 'assign', bulk: true },
      { id: 'delete', bulk: true },
      { id: 'set_due', bulk: true },
    ],
  };
  const ids = Array.from(
    ctx.projectBoardHelpers.bulkActionIntersection(['u1', 'u2'], map)
  ).sort();
  assert.deepStrictEqual(ids, ['assign', 'delete']);
});

test('bulkActionIntersection offers nothing when a task is unanswered', () => {
  const map = { u1: [{ id: 'delete', bulk: true }] };
  assert.deepStrictEqual(
    Array.from(ctx.projectBoardHelpers.bulkActionIntersection(['u1', 'u2'], map)),
    []
  );
  assert.deepStrictEqual(
    Array.from(ctx.projectBoardHelpers.bulkActionIntersection([], map)),
    []
  );
});

function bulkBoard(calls, actionIds) {
  const board = panelBoard();
  board.selected = ['u1', 'u2'];
  board.bulkActionIds = actionIds;
  board.refresh = () => calls.push('refresh');
  return board;
}

test('bulkCan is false while the action answer is pending', () => {
  const board = bulkBoard([], null);
  assert.equal(board.bulkCan('assign'), false);
  board.bulkActionIds = ['assign'];
  assert.equal(board.bulkCan('assign'), true);
  assert.equal(board.bulkCan('delete'), false);
});

test('bulkAssign posts an add or a remove set for the whole selection', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push([opts.method + ' ' + url, JSON.parse(opts.body)]);
    return { ok: true, json: async () => [] };
  };
  const board = bulkBoard(calls, ['assign', 'set_labels', 'set_priority', 'set_due']);
  await board.bulkAssign('7', true);
  await board.bulkAssign('7', false);
  await board.bulkLabel('l1', true);
  await board.bulkLabel('l1', false);
  await board.bulkPriority('high');
  await board.bulkDueDate('');
  const requests = calls.filter((c) => Array.isArray(c));
  assert.deepStrictEqual(
    requests.map((c) => c[0]),
    Array(6).fill('POST /api/tasks/batch')
  );
  const edit = (data) => ({ action: 'edit', uuids: ['u1', 'u2'], data });
  const sent = (i) => JSON.parse(JSON.stringify(requests[i][1]));
  assert.deepStrictEqual(sent(0), edit({ assign: ['7'] }));
  assert.deepStrictEqual(sent(1), edit({ unassign: ['7'] }));
  assert.deepStrictEqual(sent(2), edit({ add_labels: ['l1'] }));
  assert.deepStrictEqual(sent(3), edit({ remove_labels: ['l1'] }));
  assert.deepStrictEqual(sent(4), edit({ priority: 'high' }));
  assert.deepStrictEqual(sent(5), edit({ due_date: null }));
  // The selection survives an edit so the next one applies to the same tasks.
  assert.deepStrictEqual(Array.from(board.selected), ['u1', 'u2']);
  assert.equal(calls.filter((c) => c === 'refresh').length, 6);
});

test('bulkEdit is gated on the fetched action list', async () => {
  const calls = [];
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return { ok: true, json: async () => ({}) };
  };
  const board = bulkBoard(calls, ['assign']);
  await board.bulkPriority('high');
  assert.deepStrictEqual(Array.from(calls), []);
});

test('bulkEdit says how many tasks refused a due date, and that nothing changed', async () => {
  const warnings = [];
  const errors = [];
  ctx.AppAlert = { warning: (m) => warnings.push(m), error: (m) => errors.push(m) };
  ctx.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({ data: { due_date: ['u2 starts after this due date.'] } }),
  });
  const board = bulkBoard([], ['set_due']);
  await board.bulkDueDate('2030-01-01');
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /1 task starts after that due date: nothing was changed/);
  assert.equal(errors.length, 0);
});

test('goneTasks reads the tasks a refused lot names, in any language', () => {
  const { goneTasks } = ctx.projectBoardHelpers;
  const refused = { uuids: ['Clé primaire «u2» non valide - l’objet n’existe pas.'] };
  assert.deepStrictEqual(Array.from(goneTasks(['u1', 'u2'], refused)), ['u2']);
  assert.deepStrictEqual(Array.from(goneTasks(['u1'], { detail: 'u1 refused.' })), []);
  assert.deepStrictEqual(Array.from(goneTasks(['u1'], { uuids: 'u1' })), []);
  assert.deepStrictEqual(Array.from(goneTasks(['u1'], null)), []);
});

// What a lot naming a task deleted meanwhile is refused with.
const GONE_U2 = {
  ok: false,
  status: 400,
  json: async () => ({ uuids: ['Item u2 does not exist or is out of your reach.'] }),
};

function alerts() {
  const shown = { warnings: [], errors: [] };
  ctx.AppAlert = {
    warning: (m) => shown.warnings.push(m),
    error: (m) => shown.errors.push(m),
  };
  return shown;
}

test('bulkEdit unselects a task deleted meanwhile, even while dating, and says so', async () => {
  const shown = alerts();
  ctx.fetch = async () => GONE_U2;
  const calls = [];
  const board = bulkBoard(calls, ['set_due']);
  await board.bulkDueDate('2030-01-01');
  assert.deepStrictEqual(Array.from(board.selected), ['u1']);
  assert.deepStrictEqual(shown.warnings, ['1 task no longer exists: nothing was changed.']);
  assert.equal(shown.errors.length, 0);
  assert.deepStrictEqual(calls, ['refresh']);
});

test('bulkEdit reports any other refusal as a failure', async () => {
  const shown = alerts();
  ctx.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({ data: { assign: ['Not a member.'] } }),
  });
  const board = bulkBoard([], ['assign']);
  await board.bulkAssign('7', true);
  assert.equal(shown.warnings.length, 0);
  assert.deepStrictEqual(shown.errors, ['Not a member.']);
  assert.deepStrictEqual(Array.from(board.selected), ['u1', 'u2']);
});

test('a refused lot whose answer says nothing reports its own failure', async () => {
  const shown = alerts();
  ctx.fetch = async () => ({ ok: false, status: 400, json: async () => ({}) });
  const board = bulkBoard([], ['assign']);
  await board.bulkAssign('7', true);
  await board.moveTasks(['u1'], 's-active');
  await board.assignSprint(['u1'], 'sp1');
  assert.deepStrictEqual(shown.errors, [
    'Could not update the tasks.',
    'Could not move the tasks.',
    'Could not update the sprint.',
  ]);
});

test('a move refused for a task deleted meanwhile goes through when sent again', async () => {
  const shown = alerts();
  const sent = [];
  const answers = [GONE_U2, { ok: true, json: async () => [] }];
  ctx.fetch = async (url, opts) => {
    sent.push(JSON.parse(opts.body).uuids);
    return answers.shift();
  };
  const board = bulkBoard([], ['move']);
  board.statuses = [{ uuid: 's-todo', category: 'active' }];
  await board.sendSelected();
  assert.deepStrictEqual(Array.from(board.selected), ['u1']);
  assert.deepStrictEqual(shown.warnings, ['1 task no longer exists: nothing was changed.']);
  assert.equal(shown.errors.length, 0);
  await board.sendSelected();
  assert.deepStrictEqual(sent.map((uuids) => Array.from(uuids)), [['u1', 'u2'], ['u1']]);
  assert.deepStrictEqual(Array.from(board.selected), []);
});

test('a sprint change refused for tasks deleted meanwhile unselects them', async () => {
  const shown = alerts();
  ctx.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({
      uuids: [
        'Item u1 does not exist or is out of your reach.',
        'Item u2 does not exist or is out of your reach.',
      ],
    }),
  });
  const board = bulkBoard([], []);
  board.selected = ['u1', 'u2', 'u3'];
  await board.sendSelectedToSprint('sp1');
  assert.deepStrictEqual(Array.from(board.selected), ['u3']);
  assert.deepStrictEqual(shown.warnings, ['2 tasks no longer exist: nothing was changed.']);
  assert.equal(shown.errors.length, 0);
});

test('a delete refused for a task deleted meanwhile unselects it and keeps the panel', async () => {
  const shown = alerts();
  ctx.AppDialog = { confirm: async () => true };
  ctx.fetch = async () => GONE_U2;
  const board = bulkBoard([], ['delete']);
  board.panelTaskUuid = 'u1';
  await board.bulkDeleteSelected();
  assert.deepStrictEqual(Array.from(board.selected), ['u1']);
  assert.equal(board.panelTaskUuid, 'u1');
  assert.equal(shown.warnings.length, 1);
  assert.equal(shown.errors.length, 0);
});

function actionsAnswer(map) {
  ctx.fetch = async () => ({ ok: true, json: async () => map });
}

test('the action lookup lets go of a selected task answered with no action', async () => {
  // In a project that takes changes, a task the caller reaches always
  // offers actions: none means it was deleted, or is out of reach.
  actionsAnswer({ u1: [{ id: 'move', bulk: true }], u2: [] });
  const board = bulkBoard([], null);
  await board.loadBulkActions();
  assert.deepStrictEqual(Array.from(board.selected), ['u1']);
  // The toolbar waits for the answer about what is left.
  assert.equal(board.bulkActionIds, null);
});

test('the action lookup keeps a selection whose tasks all exist', async () => {
  actionsAnswer({ u1: [{ id: 'move', bulk: true }], u2: [{ id: 'move', bulk: true }] });
  const board = bulkBoard([], null);
  await board.loadBulkActions();
  assert.deepStrictEqual(Array.from(board.selected), ['u1', 'u2']);
  assert.deepStrictEqual(Array.from(board.bulkActionIds), ['move']);
});

test('the action lookup unselects nothing when it fails or the project is archived', async () => {
  ctx.fetch = async () => ({ ok: false });
  const board = bulkBoard([], null);
  await board.loadBulkActions();
  assert.deepStrictEqual(Array.from(board.selected), ['u1', 'u2']);

  actionsAnswer({ u1: [], u2: [] });
  ctx.getCSRFToken = () => 'token';
  const archived = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks', projectBase: '/projects/p', writable: false,
  });
  archived.selected = ['u1', 'u2'];
  await archived.loadBulkActions();
  assert.deepStrictEqual(Array.from(archived.selected), ['u1', 'u2']);
});

test('a refreshed board missing a selected task asks the server about the selection', () => {
  const board = bulkBoard([], ['move']);
  const asked = [];
  board.scheduleBulkActions = () => asked.push(Array.from(board.selected));
  ctx.document = backlogDom(['u1', 'u2']);
  board._recheckSelection();
  assert.deepStrictEqual(asked, []);

  ctx.document = backlogDom(['u1']);
  board._recheckSelection();
  assert.deepStrictEqual(asked, [['u1', 'u2']]);

  board.selected = [];
  board._recheckSelection();
  assert.equal(asked.length, 1);
});

test('bulkDeleteSelected aborts without a request when declined', async () => {
  const calls = [];
  ctx.AppDialog = {
    confirm: async () => {
      calls.push('confirm');
      return false;
    },
  };
  ctx.fetch = async (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return { ok: true };
  };
  const board = bulkBoard(calls, ['delete']);
  await board.bulkDeleteSelected();
  assert.deepStrictEqual(Array.from(calls), ['confirm']);
  assert.deepStrictEqual(Array.from(board.selected), ['u1', 'u2']);
});

test('bulkDeleteSelected deletes, prunes the selection and closes a deleted panel', async () => {
  const calls = [];
  ctx.AppDialog = {
    confirm: async (opts) => {
      calls.push('confirm:' + opts.title);
      return true;
    },
  };
  ctx.fetch = async (url, opts) => {
    calls.push([opts.method + ' ' + url, JSON.parse(opts.body)]);
    return { ok: true, json: async () => ({ success: true, deleted: 2 }) };
  };
  const board = bulkBoard(calls, ['delete']);
  board.panelTaskUuid = 'u2';
  await board.bulkDeleteSelected();
  assert.equal(calls[0], 'confirm:Delete 2 tasks');
  assert.equal(calls[1][0], 'POST /api/tasks/batch');
  assert.deepStrictEqual({ ...calls[1][1] }, { action: 'delete', uuids: ['u1', 'u2'] });
  assert.equal(calls[2], 'refresh');
  assert.deepStrictEqual(Array.from(board.selected), []);
  assert.equal(board.panelTaskUuid, null);
});

// A fetch whose answers the test hands out one at a time, in any order.
function deferredFetch(calls) {
  const pending = [];
  ctx.fetch = (url, opts) => {
    calls.push(opts.method + ' ' + url);
    return new Promise((resolve) => {
      pending.push(() => resolve({ ok: true, json: async () => ({}) }));
    });
  };
  return pending;
}

function savingBoard(calls) {
  ctx.getCSRFToken = () => 'token';
  ctx.sidebarPreference = sidebarPreferenceStub();
  const board = ctx.projectBoard({
    apiBase: '/api', taskApi: '/api/tasks',
    projectBase: '/projects/p',
    writable: true,
  });
  board.refresh = () => calls.push('refresh');
  board.$refs = { taskDialog: { close: () => calls.push('close') } };
  board.form.title = 'New task';
  return board;
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

test('a reorder in flight does not swallow a task create', async () => {
  const calls = [];
  const answer = deferredFetch(calls);
  const board = savingBoard(calls);
  const reorder = board.saveOrder('s1', ['a', 'b']);
  const create = board.saveTask();
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/reorder',
    'POST /api/tasks',
  ]);
  answer.forEach((resolve) => resolve());
  await Promise.all([reorder, create]);
});

test('a reorder finishing does not re-enable Save while a create is in flight', async () => {
  const calls = [];
  const answer = deferredFetch(calls);
  const board = savingBoard(calls);
  const create = board.saveTask();
  const reorder = board.saveOrder('s1', ['a', 'b']);
  answer[1]();
  await reorder;
  const secondCreate = board.saveTask();
  assert.equal(
    calls.filter((call) => call === 'POST /api/tasks').length,
    1
  );
  answer.slice(2).forEach((resolve) => resolve());
  await secondCreate;
  answer[0]();
  await create;
});

test('only the latest of overlapping reorders refreshes the board', async () => {
  const calls = [];
  const answer = deferredFetch(calls);
  const board = savingBoard(calls);
  const first = board.saveOrder('s1', ['a', 'b']);
  const second = board.saveOrder('s1', ['b', 'a']);
  answer[0]();
  await first;
  await settle();
  assert.equal(calls.includes('refresh'), false);
  answer[1]();
  await second;
  assert.deepStrictEqual(Array.from(calls), [
    'POST /api/tasks/reorder',
    'POST /api/tasks/reorder',
    'refresh',
  ]);
});

test('a superseded reorder answering last does not refresh again', async () => {
  const calls = [];
  const answer = deferredFetch(calls);
  const board = savingBoard(calls);
  const first = board.saveOrder('s1', ['a', 'b']);
  const second = board.saveOrder('s1', ['b', 'a']);
  answer[1]();
  await second;
  answer[0]();
  await first;
  assert.equal(calls.filter((call) => call === 'refresh').length, 1);
});

function dialogBoard(calls) {
  const board = savingBoard(calls);
  board.$refs = {
    taskDialog: {
      close: () => calls.push('close'),
      showModal: () => calls.push('open'),
    },
  };
  return board;
}

test('a create pending from an earlier opening does not disable Save on reopen', async () => {
  const calls = [];
  const answer = deferredFetch(calls);
  const board = dialogBoard(calls);
  board.newTask('s1');
  board.form.title = 'First';
  const first = board.saveTask();
  board.newTask('s1');
  assert.equal(board.creatingTask, false);
  board.form.title = 'Second';
  const second = board.saveTask();
  assert.equal(
    calls.filter((call) => call === 'POST /api/tasks').length,
    2
  );
  answer.forEach((resolve) => resolve());
  await Promise.all([first, second]);
});

test('a stale create answering leaves the reopened dialog alone', async () => {
  const calls = [];
  const answer = deferredFetch(calls);
  const board = dialogBoard(calls);
  board.newTask('s1');
  board.form.title = 'First';
  const first = board.saveTask();
  board.newTask('s1');
  board.form.title = 'Second';
  const second = board.saveTask();
  answer[0]();
  await first;
  // The first task exists, so the board shows it, but the dialog stays open
  // and Save stays guarded for the create still in flight.
  assert.deepStrictEqual(Array.from(calls), [
    'open',
    'POST /api/tasks',
    'open',
    'POST /api/tasks',
    'refresh',
  ]);
  assert.equal(board.creatingTask, true);
  assert.equal(board.form.title, 'Second');
  answer[1]();
  await second;
  assert.deepStrictEqual(Array.from(calls).slice(-2), ['close', 'refresh']);
  assert.equal(board.creatingTask, false);
});

test('saveTask shows in the dialog what refused the task, whichever value it is', async () => {
  const calls = [];
  const board = dialogBoard(calls);
  ctx.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({ labels: ['This item does not exist or is out of your reach.'] }),
  });
  board.newTask('s1');
  await board.saveTask();
  assert.equal(board.formError, 'This item does not exist or is out of your reach.');
  ctx.fetch = async () => ({ ok: false, status: 400, json: async () => ({}) });
  await board.saveTask();
  assert.equal(board.formError, 'Could not save the task.');
});

test('a stale create failing toasts instead of flagging the reopened draft', async () => {
  const calls = [];
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  const board = dialogBoard(calls);
  let fail;
  ctx.fetch = () => new Promise((resolve) => {
    fail = () => resolve({ ok: false, json: async () => ({}) });
  });
  board.newTask('s1');
  const first = board.saveTask();
  board.newTask('s1');
  fail();
  await first;
  assert.equal(board.formError, '');
  assert.equal(board.creatingTask, false);
  assert.deepStrictEqual(Array.from(alerts), ['Could not save the task.']);
});

function draftPanel() {
  const panel = ctx.taskPanel();
  panel.data = { uuid: 'u1', estimate: 2 };
  panel._savedEstimate = '2';
  return panel;
}

test('taskPanel.hasDraft is false at rest', () => {
  assert.equal(draftPanel().hasDraft(), false);
});

test('taskPanel.hasDraft holds every field being typed', () => {
  const cases = [
    (p) => { p.editing = 'description'; },
    (p) => { p.editingSubtask = 's1'; },
    (p) => { p.newSubtask = 'Buy milk'; },
    (p) => { p.linkQuery = 'PRJ-4'; },
    (p) => { p.pendingFileLinks = [{ uuid: 'f1' }]; },
    (p) => { p.data.estimate = '3'; },
  ];
  for (const typing of cases) {
    const panel = draftPanel();
    typing(panel);
    assert.equal(panel.hasDraft(), true, typing.toString());
  }
});

test('taskPanel.hasDraft ignores blank text', () => {
  const panel = draftPanel();
  panel.newSubtask = '   ';
  panel.linkQuery = ' ';
  assert.equal(panel.hasDraft(), false);
});

// Two swappable regions and an Alpine whose effects the test re-runs by
// hand, standing for a draft that changed.
function resyncBoard() {
  const drafts = { 'project-content': false, 'task-panel': false };
  const region = (id) => ({ id, isConnected: true, querySelectorAll: () => [] });
  const roots = { 'project-content': region('project-content'), 'task-panel': region('task-panel') };
  const effects = [];
  const released = [];
  const calls = [];
  ctx.queueMicrotask = queueMicrotask;
  ctx.document = { getElementById: (id) => roots[id] };
  ctx.Alpine = {
    $data: (el) => ({ hasDraft: () => drafts[el.id] }),
    effect: (fn) => { effects.push(fn); fn(); return fn; },
    release: (fn) => released.push(fn),
  };
  const board = panelBoard();
  board.panelTaskUuid = 't1';
  board.refreshContent = () => calls.push('content');
  board._loadPanel = (uuid) => calls.push('panel ' + uuid);
  return { board, drafts, roots, region, effects, released, calls };
}

test('resync reloads both regions when neither holds a draft', () => {
  const { board, calls } = resyncBoard();
  board.resync();
  assert.deepStrictEqual(Array.from(calls), ['content', 'panel t1']);
});

test('resync holds a region with a draft back until the draft is gone', async () => {
  const { board, drafts, effects, released, calls } = resyncBoard();
  drafts['task-panel'] = true;
  board.resync();
  board.resync();
  assert.deepStrictEqual(Array.from(calls), ['content', 'content']);
  assert.equal(effects.length, 1);

  drafts['task-panel'] = false;
  effects[0]();
  await null;

  assert.deepStrictEqual(Array.from(calls), ['content', 'content', 'panel t1']);
  assert.deepStrictEqual(Array.from(released), [effects[0]]);
});

test('a held panel is left to the save in flight', async () => {
  const { board, drafts, effects, calls } = resyncBoard();
  drafts['task-panel'] = true;
  board.resync();
  board._panelSaves = 1;
  drafts['task-panel'] = false;
  effects[0]();
  await null;
  assert.deepStrictEqual(Array.from(calls), ['content']);
});

test('a region swapped while held re-syncs on the next reconnection', () => {
  const { board, drafts, roots, region, effects, released, calls } = resyncBoard();
  drafts['task-panel'] = true;
  board.resync();
  roots['task-panel'] = region('task-panel');
  drafts['task-panel'] = false;
  board.resync();
  assert.deepStrictEqual(Array.from(calls), ['content', 'content', 'panel t1']);
  assert.deepStrictEqual(Array.from(released), [effects[0]]);
});

test('regionHasDraft asks every component of the region', () => {
  const inner = { id: 'comments' };
  const root = { id: 'panel', querySelectorAll: () => [inner] };
  ctx.Alpine = { $data: (el) => (el === inner ? { hasDraft: () => true } : {}) };
  assert.equal(ctx.projectBoardHelpers.regionHasDraft(root), true);
  ctx.Alpine = { $data: () => ({}) };
  assert.equal(ctx.projectBoardHelpers.regionHasDraft(root), false);
  assert.equal(ctx.projectBoardHelpers.regionHasDraft(null), false);
});

test('opening the sprint dialog asks its list again', () => {
  const events = [];
  const dialog = { open: false, showModal() { this.open = true; } };
  ctx.document = { getElementById: (id) => (id === 'sprints-dialog' ? dialog : null), activeElement: null };
  ctx.dispatchEvent = (event) => { events.push(event.type); return true; };
  ctx.CustomEvent = class { constructor(type) { this.type = type; } };
  ctx.navHistory = { push: () => {}, replace: () => {}, returnTo: () => {} };
  ctx.location = { href: 'http://x.test/projects/p/board' };
  const board = ctx.projectBoard({ apiBase: '/api', taskApi: '/api/tasks', projectBase: '/projects/p', writable: true });

  board.openSprints({ add: true });
  assert.deepStrictEqual(events, ['sprints-opened', 'sprint-add']);

  // Already open: nothing to reload.
  board.openSprints();
  assert.deepStrictEqual(events, ['sprints-opened', 'sprint-add']);
});

test('a checklist item dropped on another takes its place', () => {
  const { movedOnto } = ctx.projectBoardHelpers;
  const items = ['a', 'b', 'c', 'd'].map((uuid) => ({ uuid }));
  const order = (list) => Array.from(list).map((s) => s.uuid).join('');

  assert.equal(order(movedOnto(items, 'a', 'b')), 'bacd', 'onto the item just below');
  assert.equal(order(movedOnto(items, 'a', 'd')), 'bcda');
  assert.equal(order(movedOnto(items, 'c', 'b')), 'acbd', 'onto the item just above');
  assert.equal(order(movedOnto(items, 'd', 'a')), 'dabc');
  assert.equal(order(movedOnto(items, 'b', null)), 'acdb', 'onto the end of the list');
  assert.equal(movedOnto(items, 'b', 'b'), items);
});

test('a refused watch change says why and puts the state back', async () => {
  const alerts = [];
  ctx.AppAlert = { error: (message) => alerts.push(message) };
  ctx.getCSRFToken = () => 'token';
  ctx.document = { getElementById: () => null };
  const answers = [
    async () => ({
      ok: false,
      status: 404,
      json: async () => ({ detail: 'No Task matches the given query.' }),
    }),
    async () => {
      throw new TypeError('Failed to fetch');
    },
  ];
  ctx.fetch = () => answers.shift()();
  const watch = ctx.taskWatch({ url: '/w', state: '', userId: 7, username: 'ada' });

  watch.set('watching');
  assert.equal(watch.state, 'watching');
  await settle();
  watch.reset();
  await settle();

  assert.equal(watch.state, '');
  assert.equal(watch.watchers.length, 0);
  assert.deepStrictEqual(alerts, [
    'No Task matches the given query.',
    'Failed to save watch state',
  ]);
});

function referenceClick(link, extra = {}) {
  const event = {
    target: { closest: (selector) => (selector === 'a.task-reference' ? link : null) },
    button: 0,
    defaultPrevented: false,
    prevented: false,
    preventDefault() {
      this.prevented = true;
    },
    ...extra,
  };
  return event;
}

function referenceBoard(opened) {
  const board = ctx.projectBoard({ projectUuid: 'p1', apiBase: '/api', taskApi: '/api/tasks' });
  board.openTask = (uuid) => opened.push(uuid);
  return board;
}

test('a task reference of this project opens in the panel', () => {
  const opened = [];
  const event = referenceClick({ dataset: { project: 'p1', task: 't1' } });
  referenceBoard(opened).onTaskReferenceClick(event);
  assert.deepStrictEqual(opened, ['t1']);
  assert.equal(event.prevented, true);
});

test('a task reference of another project follows its link', () => {
  const opened = [];
  const event = referenceClick({ dataset: { project: 'p2', task: 't1' } });
  referenceBoard(opened).onTaskReferenceClick(event);
  assert.deepStrictEqual(opened, []);
  assert.equal(event.prevented, false);
});

test('a modified click on a task reference is left to the browser', () => {
  const opened = [];
  const event = referenceClick({ dataset: { project: 'p1', task: 't1' } }, { ctrlKey: true });
  referenceBoard(opened).onTaskReferenceClick(event);
  assert.deepStrictEqual(opened, []);
  assert.equal(event.prevented, false);
});

test('epicDateLabel reads the day in the language of the user, in any timezone', () => {
  const epic = { target_date: '2026-10-03' };
  ctx.getUserLocale = () => 'fr';
  assert.equal(ctx.epicDateLabel(epic), '3 oct.');
  ctx.getUserLocale = () => 'en';
  assert.equal(ctx.epicDateLabel(epic), 'Oct 3');
  assert.equal(ctx.epicDateLabel({ target_date: null }), '');
});
