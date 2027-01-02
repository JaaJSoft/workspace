// Kanban board and backlog interactions for the projects module.
// Pure list helpers are exported on window.projectBoardHelpers for unit tests.

function listOrder(listEl) {
  return Array.from(listEl.querySelectorAll('[data-task-uuid]')).map(
    (el) => el.dataset.taskUuid
  );
}

// The checklist after `uuid` was dropped on `targetUuid`: it takes the
// target's place, so a drop on the item just below moves it down one. No
// target (the list's empty end) sends it last.
function movedOnto(items, uuid, targetUuid) {
  const from = items.findIndex((s) => s.uuid === uuid);
  if (from === -1 || targetUuid === uuid) return items;
  const target = targetUuid ? items.findIndex((s) => s.uuid === targetUuid) : -1;
  const next = items.slice();
  const moved = next.splice(from, 1)[0];
  next.splice(target === -1 ? next.length : target, 0, moved);
  return next;
}

// A row with a uuid of its own is addressed without its project:
// /api/v1/projects/<collection>/<uuid>. Collections stay under their parent.
function projectRowUrl(collection, uuid) {
  return '/api/v1/projects/' + collection + '/' + uuid;
}
window.projectRowUrl = projectRowUrl;

const TASK_ANIMATION = 'task-drag';

function prefersReducedMotion() {
  return Boolean(
    window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  );
}

// Where a dragged task lands in a list: before the first other task whose
// middle is below the pointer, or at the end (null). Middles come from
// layout, not from the screen: a task still sliding from the previous move
// would otherwise flip the answer back and forth.
function dropAnchor(listEl, clientY, draggedEl) {
  for (const item of listEl.querySelectorAll('[data-task-uuid]')) {
    if (item === draggedEl) continue;
    const rect = item.getBoundingClientRect();
    const slide = new DOMMatrixReadOnly(getComputedStyle(item).transform).m42;
    if (clientY < rect.top - slide + rect.height / 2) return item;
  }
  return null;
}

// Runs `mutate` (a DOM move) and slides every task of `lists` from where it
// was on screen to its new place (FLIP). A slide still running is picked up
// from its current position, so quick successive moves stay fluid.
function animateReorder(lists, mutate) {
  if (prefersReducedMotion()) {
    mutate();
    return;
  }
  const items = lists.flatMap((list) =>
    Array.from(list.querySelectorAll('[data-task-uuid]'))
  );
  const before = new Map(items.map((el) => [el, el.getBoundingClientRect()]));
  for (const el of items) {
    for (const running of el.getAnimations()) {
      if (running.id === TASK_ANIMATION) running.cancel();
    }
  }
  mutate();
  for (const [el, first] of before) {
    const last = el.getBoundingClientRect();
    const dx = first.left - last.left;
    const dy = first.top - last.top;
    if (!dx && !dy) continue;
    el.animate(
      [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }],
      { duration: 180, easing: 'cubic-bezier(0.2, 0, 0, 1)', id: TASK_ANIMATION }
    );
  }
}

// The dropped task pops back to its size as it lands. Resolves once done, so
// the refresh that re-renders the board does not cut it short.
function landAnimation(card) {
  if (prefersReducedMotion()) return Promise.resolve();
  return card
    .animate([{ transform: 'scale(1.04)' }, { transform: 'none' }], {
      duration: 200,
      easing: 'cubic-bezier(0.2, 0, 0, 1)',
      id: TASK_ANIMATION,
    })
    .finished.catch(() => {});
}

// Uuids asked per POST /api/v1/projects/available-actions, under its cap.
const ACTIONS_BATCH_SIZE = 200;

// Tasks the link picker offers, and the most a page of the API holds.
const LINK_SEARCH_RESULTS = 10;
const LINK_SEARCH_MAX = 1000;

// Action ids the whole selection offers with bulk support: the intersection
// over every selected task of the ids answered with bulk=true. A task the
// answer does not cover (unreachable, or lost to a failed slice) empties it.
function bulkActionIntersection(uuids, actionsMap) {
  let ids = null;
  for (const uuid of uuids) {
    const offered = new Set(
      (actionsMap[uuid] || []).filter((a) => a.bulk).map((a) => a.id)
    );
    ids = ids === null ? offered : new Set([...ids].filter((id) => offered.has(id)));
    if (!ids.size) break;
  }
  return ids === null ? [] : Array.from(ids);
}

// The tasks of *uuids* a refused lot names as gone: a lot is all or
// nothing, and its refusal names each task it could not find, deleted or
// out of reach, in a message holding its uuid.
function goneTasks(uuids, body) {
  const named = body && Array.isArray(body.uuids) ? body.uuids.map(String) : [];
  return uuids.filter((uuid) => named.some((message) => message.includes(uuid)));
}

function taskParamUrl(href, uuid) {
  const url = new URL(href);
  if (uuid) {
    if (url.searchParams.get('task') === uuid) return null;
    url.searchParams.set('task', uuid);
  } else {
    if (!url.searchParams.has('task')) return null;
    url.searchParams.delete('task');
  }
  return url.pathname + url.search;
}

function fieldAction(field) {
  const map = {
    title: 'edit',
    description: 'edit',
    priority: 'set_priority',
    estimate: 'edit',
    status: 'move',
    due_date: 'set_due',
    start_date: 'set_due',
    assignees: 'assign',
    labels: 'set_labels',
    epic: 'set_epic',
  };
  return map[field] || 'edit';
}

function emptyTaskFilters() {
  // assignee, label and epic are multi-value (repeated query params, OR'd
  // server-side); assignee also accepts the literal 'none' for unassigned.
  return { q: '', assignee: [], label: [], epic: [], priority: '', status: '' };
}

// Filtering is server-side; the filter state lives in the URL so a filtered
// view is shareable. These two helpers translate between the filters object
// and the query string, leaving non-filter params (the ?task= deep link)
// untouched.
function taskFiltersFromUrl(href) {
  const filters = emptyTaskFilters();
  const params = new URL(href).searchParams;
  Object.keys(filters).forEach((key) => {
    if (Array.isArray(filters[key])) {
      filters[key] = params.getAll(key).filter(Boolean);
    } else {
      const value = params.get(key);
      if (value) filters[key] = value;
    }
  });
  return filters;
}

function taskFilterUrl(href, filters) {
  const url = new URL(href);
  Object.entries(emptyTaskFilters()).forEach(([key, empty]) => {
    if (Array.isArray(empty)) {
      url.searchParams.delete(key);
      (filters[key] || []).forEach((value) =>
        url.searchParams.append(key, value)
      );
    } else {
      const value = (filters[key] || '').trim();
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
  });
  return url.pathname + url.search;
}

const PROJECT_VIEWS = ['board', 'backlog', 'tasks', 'timeline', 'analytics', 'settings'];

// The view a project URL names; the bare project URL is its overview.
function viewFromPath(path) {
  return PROJECT_VIEWS.find((view) => path.endsWith('/' + view)) || 'overview';
}

// Swap targets that replace #task-collection, see collectionLoading.
const COLLECTION_SWAP_TARGETS = ['task-collection', 'project-content'];

// A component holding text a swap would discard says so with hasDraft().
// Read through Alpine's scope, so an effect calling this tracks every draft.
function regionHasDraft(root) {
  if (!root) return false;
  return [root, ...root.querySelectorAll('[x-data]')].some((el) => {
    const scope = window.Alpine.$data(el);
    return typeof scope.hasDraft === 'function' && scope.hasDraft();
  });
}

// A change made elsewhere waits this long before the page re-renders, so a
// burst of writes (a bulk edit, the assistant's chain of tools) costs one.
const REMOTE_CHANGE_DELAY_MS = 300;

// The project revision a fragment was rendered at (data-project-revision):
// it shows every change announced up to that number.
function shownRevision(el) {
  return Number(el?.dataset.projectRevision) || 0;
}

// The user is typing in a field of root or has one of its menus open, which a
// re-render would throw away. A focused button or link is not work in progress.
function isEditingWithin(root) {
  const active = document.activeElement;
  if (!root || !active || active === root || !root.contains(active)) return false;
  return (
    active.matches('input, textarea, select, [contenteditable="true"]') ||
    !!active.closest('[role="menu"], [role="listbox"], .dropdown')
  );
}

// Captures the scroll offsets of root and of its [data-keep-scroll] boxes;
// the function returned puts them back on whatever replaced them, so a
// re-render does not move the page under the reader.
function keepScroll(root) {
  if (!root) return () => {};
  const offsets = [[null, root.scrollTop, root.scrollLeft]];
  root.querySelectorAll('[data-keep-scroll]').forEach((el) => {
    offsets.push([el.dataset.keepScroll, el.scrollTop, el.scrollLeft]);
  });
  const id = root.id;
  return () => {
    const next = document.getElementById(id);
    if (!next) return;
    for (const [key, top, left] of offsets) {
      const el =
        key === null
          ? next
          : next.querySelector('[data-keep-scroll="' + key + '"]');
      if (!el) continue;
      el.scrollTop = top;
      el.scrollLeft = left;
    }
  };
}

// After the components of a swapped fragment ran their own mount code (the
// timeline scrolls to today in a $nextTick) and before the browser paints.
function afterMount(fn) {
  (window.requestAnimationFrame || setTimeout)(fn);
}

// An epic's target date as the pickers and the settings show it ("Oct 3").
// A calendar day, not an instant: read and written in UTC, it stays that day.
function epicDateLabel(epic) {
  if (!epic.target_date) return '';
  return new Date(epic.target_date).toLocaleDateString(window.getUserLocale(), {
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });
}
window.epicDateLabel = epicDateLabel;

function emptyTaskForm() {
  return {
    title: '',
    description: '',
    status: '',
    priority: 'medium',
    start_date: '',
    due_date: '',
    estimate: '',
    assignees: [],
    labels: [],
    epic: '',
  };
}

// The shared <tag-chip> palette, minus its "no color" entry: a new label
// always gets a color.
const LABEL_COLORS = window.TAG_CHIP_COLORS.map((c) => c.value).filter(Boolean);

function pickLabelColor(labels) {
  const counts = new Map(LABEL_COLORS.map((color) => [color, 0]));
  labels.forEach((label) => {
    if (counts.has(label.color)) {
      counts.set(label.color, counts.get(label.color) + 1);
    }
  });
  let best = LABEL_COLORS[0];
  counts.forEach((count, color) => {
    if (count < counts.get(best)) best = color;
  });
  return best;
}

// Menu-button behavior shared by the priority/status selector partials:
// opening focuses the checked item, arrows rove focus over the
// [role="menuitemradio"] rows, Escape hands focus back to the trigger.
function selectDropdown() {
  return {
    open: false,
    toggle() {
      this.open = !this.open;
      if (this.open) this.$nextTick(() => this.focusCurrent());
    },
    closeAndFocus() {
      this.open = false;
      this.$refs.trigger.focus();
    },
    options() {
      return Array.from(this.$root.querySelectorAll('[role="menuitemradio"]'));
    },
    focusCurrent() {
      const opts = this.options();
      const current = opts.find((o) => o.getAttribute('aria-checked') === 'true');
      (current || opts[0])?.focus();
    },
    move(step) {
      if (!this.open) {
        this.toggle();
        return;
      }
      const opts = this.options();
      if (!opts.length) return;
      const idx = opts.indexOf(document.activeElement);
      const next =
        idx === -1
          ? step > 0
            ? 0
            : opts.length - 1
          : (idx + step + opts.length) % opts.length;
      opts[next].focus();
    },
  };
}

// Combobox over the project's labels. allLabels/selectedUuids are getters so
// the parent's reactive state is read at call time. An empty createUrl hides
// the create row (non-admins); the server enforces admin regardless.
function labelSelector(eventName, allLabels, selectedUuids, createUrl) {
  return {
    query: '',
    results: [],
    showDropdown: false,
    highlight: -1,
    creating: false,
    createError: '',
    eventName: eventName,
    allLabels: allLabels,
    selectedUuids: selectedUuids,
    createUrl: createUrl || '',

    trimmedQuery() {
      return (this.query || '').trim();
    },

    available() {
      const selected = this.selectedUuids();
      return this.allLabels().filter((l) => !selected.includes(l.uuid));
    },

    exactMatch() {
      const needle = this.trimmedQuery().toLowerCase();
      return (
        this.allLabels().find((l) => l.name.toLowerCase() === needle) || null
      );
    },

    showCreate() {
      return (
        Boolean(this.createUrl) &&
        this.trimmedQuery() !== '' &&
        !this.exactMatch()
      );
    },

    searchLocal() {
      const needle = this.trimmedQuery().toLowerCase();
      this.results = this.available().filter((l) =>
        l.name.toLowerCase().includes(needle)
      );
      this.highlight = -1;
      this.createError = '';
      this.showDropdown = true;
    },

    handleKeydown(e) {
      const count = this.results.length + (this.showCreate() ? 1 : 0);
      const open = this.showDropdown && count > 0;
      if (e.key === 'ArrowDown' && open) {
        e.preventDefault();
        this.highlight = (this.highlight + 1) % count;
      } else if (e.key === 'ArrowUp' && open) {
        e.preventDefault();
        this.highlight = this.highlight <= 0 ? count - 1 : this.highlight - 1;
      } else if (e.key === 'Enter' && this.trimmedQuery()) {
        // Always swallow Enter while a label is being typed: the input sits
        // inside the task form and a fall-through would submit it. Selecting
        // or creating only makes sense while the dropdown is actually open.
        e.preventDefault();
        if (!this.showDropdown) return;
        if (this.highlight >= 0 && this.highlight < this.results.length) {
          this.select(this.results[this.highlight]);
        } else if (this.highlight === this.results.length && this.showCreate()) {
          this.createLabel();
        } else {
          const exact = this.exactMatch();
          if (exact && this.available().some((l) => l.uuid === exact.uuid)) {
            this.select(exact);
          } else if (this.showCreate()) {
            this.createLabel();
          }
        }
      }
    },

    select(label) {
      window.dispatchEvent(
        new CustomEvent(this.eventName, { detail: { label: label } })
      );
      this.query = '';
      this.results = [];
      this.showDropdown = false;
      this.highlight = -1;
      this.createError = '';
    },

    async createLabel() {
      const name = this.trimmedQuery();
      if (!name || !this.createUrl || this.creating) return;
      this.creating = true;
      this.createError = '';
      try {
        const resp = await fetch(this.createUrl, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken(),
          },
          body: JSON.stringify({
            name: name,
            color: pickLabelColor(this.allLabels()),
          }),
        });
        if (!resp.ok) {
          this.createError = await window.apiErrorFrom(
            resp,
            gettext('Could not create the label.')
          );
          return;
        }
        const label = await resp.json();
        window.dispatchEvent(
          new CustomEvent('project-label-created', { detail: { label: label } })
        );
        this.select(label);
      } catch (e) {
        this.createError = gettext('Could not create the label.');
      } finally {
        this.creating = false;
      }
    },
  };
}

function projectBoard(config) {
  // The dragged card and the slot it left, to put it back when the drag is
  // cancelled. Kept out of the component: Alpine has nothing to track here.
  let dragOrigin = null;
  // The moves the server did not take, until undone, and for each card the
  // number of the last move it did take: that one settles the earlier ones.
  const unsavedMoves = [];
  const savedMoves = new WeakMap();
  let moveCount = 0;
  // The island the statuses were last read from, see syncStatuses().
  let statusesIsland = null;
  return {
    currentView: config.view || 'board',
    ...window.sidebarPreference.drawerMixin('projects'),
    dragging: null,
    // The dragged card, restyled as the slot it will drop into.
    dropSlot: null,
    // The column the dragged card currently sits in, highlighted.
    dropStatus: null,
    // Save is guarded per opening of the new-task dialog: a create still
    // pending from an earlier opening neither blocks the new one nor gets
    // to close or reset it when it answers.
    creatingTask: false,
    _taskDialogOpenings: window.latestOnly(),
    // Each drop's refresh would render the server's order as of that
    // reorder, over the optimistic DOM of any drop made since.
    statuses: [],
    members: [],
    labels: [],
    epics: [],
    priorities: [],
    form: emptyTaskForm(),
    formError: '',
    panelTaskUuid: config.initialTask || null,
    _panelGeneration: 0,
    // Task saves in flight; each one reloads the panel when it lands.
    _panelSaves: 0,
    // Re-syncs held back by a draft, by region id (see resync()).
    _heldResyncs: {},
    filters: emptyTaskFilters(),
    // Filter changes only swap #task-collection, but view navigations and
    // SSE refreshes still swap the whole content, filter bar included; the
    // panel survives those because this flag is on the root component,
    // which no swap ever re-renders.
    filtersPanelOpen: false,
    // The task collection is being swapped: filters target #task-collection
    // alone, sprint switches, view navigations and SSE refreshes the whole
    // #project-content, and both replace it. Drives the veil in
    // _collection_loading.html.
    collectionLoading: false,
    // Sidebar badges (Backlog, the project switcher's open count). The
    // sidebar is outside every swap target, so each #project-content
    // fragment carries fresh counts and syncSidebarCounts() copies them.
    sidebarCounts: { backlog: 0, open: 0 },
    selected: [],
    // Ids the whole selection offers with bulk support (see
    // bulkActionIntersection), answered by POST
    // /api/v1/projects/available-actions.
    // Null until the answer for the current selection lands, and the
    // toolbar buttons stay disabled meanwhile - the backend registry is
    // the only source of truth for what a selection may do.
    bulkActionIds: null,
    _bulkGeneration: 0,
    _bulkTimer: null,
    // Panel section open/closed choices, kept here because patchTask swaps
    // the whole panel after every field commit; the shell survives the swap.
    // Keyed by task so opening another task starts from its own defaults.
    panelSections: null,
    panelSectionsTask: null,
    // Live updates (the sse:projects.* events): the newest revision announced for
    // the project, and for the open task, against the revision the fragments
    // on screen were rendered at. The tab that made a change refreshes on its
    // own and then shows that revision, so its own echo is skipped.
    _announcedRevision: 0,
    _announcedPanelRevision: 0,
    _remoteChangeTimer: null,
    // Reorders not answered yet: their own refresh follows, and one rendered
    // before they commit would snap the dropped card back for a moment.
    _ordersInFlight: 0,

    init() {
      this.syncStatuses();
      this.members = JSON.parse(
        document.getElementById('members-data').textContent
      );
      this.labels = JSON.parse(
        document.getElementById('labels-data').textContent
      );
      this.epics = JSON.parse(
        document.getElementById('epics-data').textContent
      );
      this.priorities = JSON.parse(
        document.getElementById('priorities-data').textContent
      );
      this.filters = taskFiltersFromUrl(window.location.href);
      this.syncSidebarCounts();
      // A shared link names its task by reference (?task=KEY-42), which only
      // the server resolves: onRestore reads a uuid.
      this.ensureTaskParam();
      this.$watch('selected', () => this.scheduleBulkActions());

      // Catch up on board changes made elsewhere while the stream was down
      // (resumed tab, or a bfcache restore after a mobile back).
      window.addEventListener('sse:reconnect', () => this.resync());
      // Every type the module announces, as the server lists them.
      JSON.parse(
        document.getElementById('project-event-types-data').textContent
      ).forEach((type) =>
        window.addEventListener('sse:' + type, (e) =>
          this.onProjectEvent(type, e.detail)
        )
      );
      // A task reference written in a description or a comment opens in the
      // panel when it names a task of this project; another project's task
      // follows the link to its own board.
      this.$el.addEventListener('click', (e) => this.onTaskReferenceClick(e));
      // A change held back while the user was busy, or the tab hidden,
      // lands once they are done.
      document.addEventListener('focusout', () => this._scheduleRemoteChanges());
      document.addEventListener('visibilitychange', () =>
        this._scheduleRemoteChanges()
      );

      // alpine-ajax marks every swap target aria-busy for the life of its
      // request. Listening on the document, that attribute is what tells a
      // collection swap (drawer links and the sprint switcher fire their
      // own requests) apart from a task panel or popover refresh.
      document.addEventListener('ajax:send', () => {
        if (this._collectionSwapPending()) this.collectionLoading = true;
      });
      // Failures bubble up here for every request, and a task panel
      // failing must not take the veil off a collection still loading. On
      // ajax:missing the event names its target. On ajax:error it does
      // not, but alpine-ajax releases the target's aria-busy right after
      // dispatching, so the attribute answers once this handler yields.
      document.addEventListener('ajax:missing', (e) => {
        if (COLLECTION_SWAP_TARGETS.includes(e.detail?.target?.id)) {
          this.collectionLoading = false;
        }
      });
      document.addEventListener('ajax:error', () => {
        queueMicrotask(() => {
          if (!this._collectionSwapPending()) this.collectionLoading = false;
        });
      });
      // A request that got no answer fires no event at all: alpine-ajax
      // only releases its target, still on the page. A swap that lands
      // releases a target it has already replaced.
      new MutationObserver((records) => {
        const abandoned = records.some(
          ({ target }) =>
            target.isConnected &&
            COLLECTION_SWAP_TARGETS.includes(target.id) &&
            !target.hasAttribute('aria-busy')
        );
        if (abandoned && !this._collectionSwapPending()) this._onSwapAbandoned();
      }).observe(document.body, { subtree: true, attributeFilter: ['aria-busy'] });
      // The fragment that landed is bound: #task-collection announces
      // itself after a filter swap, #project-content after a content swap
      // (an overview or settings fragment has no collection to do it).
      window.addEventListener('project-fragment-bound', () => {
        this.collectionLoading = false;
        this.syncSidebarCounts();
        this.syncStatuses();
        this._recheckSelection();
        // A change announced while this fragment was loading may be newer.
        this._scheduleRemoteChanges();
      });
    },

    onTaskReferenceClick(event) {
      const link = event.target.closest && event.target.closest('a.task-reference');
      if (!link || event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (link.dataset.project !== config.projectUuid) return;
      event.preventDefault();
      this.openTask(link.dataset.task);
    },

    // The resource in a type (projects.<resource>.<verb>) says what the
    // event's uuid is: the project itself, a task, or another row, which
    // then names its project, and its task when it belongs to one.
    onProjectEvent(type, detail) {
      if (!detail) return;
      const resource = type.split('.')[1];
      const project = resource === 'project' ? detail.uuid : detail.project;
      if (project !== config.projectUuid) return;
      const task = resource === 'task' ? detail.uuid : detail.task;
      const revision = Number(detail.revision) || 0;
      this._announcedRevision = Math.max(this._announcedRevision, revision);
      // A change naming no task (a reorder, a renamed status) may still
      // show in the open one. So may a task that is gone, which the open one
      // may have been linked to, and a link, which shows on both the tasks
      // it ties and names only one of them.
      const anyTask = type === 'projects.task.deleted' || resource === 'link';
      if (!task || task === this.panelTaskUuid || anyTask) {
        this._announcedPanelRevision = Math.max(
          this._announcedPanelRevision,
          revision
        );
      }
      this._scheduleRemoteChanges();
    },

    _contentBehind() {
      return (
        this._announcedRevision >
        shownRevision(document.getElementById('project-content'))
      );
    },

    _panelBehind() {
      return (
        !!this.panelTaskUuid &&
        this._announcedPanelRevision >
          shownRevision(document.getElementById('task-panel'))
      );
    },

    _scheduleRemoteChanges() {
      if (this._remoteChangeTimer) return;
      if (!this._contentBehind() && !this._panelBehind()) return;
      this._remoteChangeTimer = setTimeout(() => {
        this._remoteChangeTimer = null;
        this._applyRemoteChanges();
      }, REMOTE_CHANGE_DELAY_MS);
    },

    // A region with a draft is held by _resyncRegion, as on a reconnection,
    // and reloads once the draft is saved, sent or abandoned.
    _applyRemoteChanges() {
      if (document.hidden) return;
      if (this._contentBehind() && !this._contentBusy()) {
        this._resyncRegion('project-content', () => this.refreshContent());
      }
      if (this._panelBehind() && !this._panelBusy()) {
        this._resyncRegion('task-panel', () => {
          if (this.panelTaskUuid && !this._panelSaves) {
            this._loadPanel(this.panelTaskUuid);
          }
        });
      }
    },

    // Busy for a moment: the next focusout, drag end or landed swap checks again.
    _contentBusy() {
      if (this.dragging || this._ordersInFlight) return true;
      if (this._collectionSwapPending()) return true;
      return isEditingWithin(document.getElementById('project-content'));
    },

    _panelBusy() {
      const panel = document.getElementById('task-panel');
      if (!panel || panel.getAttribute('aria-busy') === 'true') return true;
      // A task save in flight reloads the panel itself once it lands.
      if (this._panelSaves) return true;
      return isEditingWithin(panel);
    },

    syncSidebarCounts() {
      const island = document.getElementById('project-sidebar-counts');
      if (island) this.sidebarCounts = JSON.parse(island.textContent);
    },

    // The columns as the content on screen was rendered with. The status
    // lists of the task dialog and of the panel are outside that content.
    syncStatuses() {
      const island = document.getElementById('statuses-data');
      // A filter swap leaves the island in place: read again, it would undo
      // what the panel or the settings have brought since.
      if (!island || island === statusesIsland) return;
      statusesIsland = island;
      this.statuses = JSON.parse(island.textContent);
    },

    // The content on screen stays: so does the view the drawer shows.
    _onSwapAbandoned() {
      this.collectionLoading = false;
      this.currentView = viewFromPath(window.location.pathname);
    },

    _collectionSwapPending() {
      return COLLECTION_SWAP_TARGETS.some(
        (id) => document.getElementById(id)?.getAttribute('aria-busy') === 'true'
      );
    },

    _closeDrawerOnMobile() {
      if (this.isMobile()) {
        const toggle = document.getElementById('projects-drawer');
        if (toggle) toggle.checked = false;
      }
    },

    handleKeydown(e) {
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
      if (e.target.isContentEditable) return;
      if (document.querySelector('dialog[open]')) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === '?') {
        e.preventDefault();
        const dlg = document.getElementById('projects-help-dialog');
        if (dlg) dlg.showModal();
      }
    },

    headers() {
      return {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCSRFToken(),
      };
    },

    onDragStart(event, uuid) {
      // Reordering a filtered subset would push every unlisted task of the
      // column after the visible ones server-side, so dragging is disabled
      // while filters (or the backlog's sprint scope) narrow the list.
      if (!config.writable || this.filtersActive() || this.sprintScoped()) {
        event.preventDefault();
        return;
      }
      this.dragging = uuid;
      const card = event.currentTarget;
      dragOrigin = card?.parentElement
        ? { card, list: card.parentElement, next: card.nextElementSibling }
        : null;
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', uuid);
      // The browser snapshots the drag image once this handler returns: the
      // card turns into its slot only after that, or the image is the slot.
      setTimeout(() => {
        if (this.dragging === uuid) this.dropSlot = uuid;
      });
    },

    onDragEnd() {
      // A drop already placed the card; any other end (Escape, released
      // outside every column) puts it back where it started.
      const origin = dragOrigin;
      this._endDrag();
      if (origin) this._restoreDragged(origin);
      this._scheduleRemoteChanges();
    },

    _restoreDragged({ card, list, next }) {
      if (card.parentElement === list && card.nextElementSibling === next) {
        return;
      }
      // A refresh landed mid-drag: the slot it left no longer exists.
      if (!list.isConnected || (next && next.parentElement !== list)) return;
      animateReorder([...new Set([card.parentElement, list])], () =>
        list.insertBefore(card, next)
      );
    },

    _endDrag() {
      this.dragging = null;
      this.dropSlot = null;
      this.dropStatus = null;
      dragOrigin = null;
    },

    onDragOver(event) {
      if (!this.dragging) return;
      event.dataTransfer.dropEffect = 'move';
      this.dropStatus = event.currentTarget.dataset.statusUuid;
      this._placeDragged(event.currentTarget, event.clientY);
    },

    onDragLeave(event) {
      // dragleave also fires when the pointer crosses into a child of the
      // zone: only a pointer outside the zone's box has left it.
      const zone = event.currentTarget;
      const r = zone.getBoundingClientRect();
      const inside =
        event.clientX >= r.left &&
        event.clientX < r.right &&
        event.clientY >= r.top &&
        event.clientY < r.bottom;
      if (!inside && this.dropStatus === zone.dataset.statusUuid) {
        this.dropStatus = null;
      }
    },

    // Moves the dragged card to where a drop at clientY would put it, so the
    // board shows the result before the button is released.
    _placeDragged(zone, clientY) {
      const card = dragOrigin?.card;
      const list = zone.querySelector('[data-column-list], [data-backlog-list]');
      if (!card || !list) return;
      const anchor = dropAnchor(list, clientY, card);
      if (card.parentElement === list && card.nextElementSibling === anchor) {
        return;
      }
      animateReorder([...new Set([card.parentElement, list])], () =>
        list.insertBefore(card, anchor)
      );
    },

    async onDrop(event, statusUuid) {
      const origin = dragOrigin;
      if (!this.dragging || !origin || !config.writable) {
        this._endDrag();
        return;
      }
      // Optimistic DOM move (pinned.js precedent); the reorder endpoint is
      // idempotent, and any failure refreshes back to server truth.
      this._placeDragged(event.currentTarget, event.clientY);
      this._endDrag();
      const { card } = origin;
      const list = card.parentElement;
      if (!event.currentTarget.contains(list)) {
        this._restoreDragged(origin);
        return;
      }
      if (list === origin.list && card.nextElementSibling === origin.next) {
        return;
      }
      await this.saveOrder(statusUuid, listOrder(list), landAnimation(card), origin);
    },

    async saveOrder(statusUuid, order, landed = null, origin = null) {
      const move = { ...origin, number: ++moveCount };
      this._ordersInFlight += 1;
      let refusal = null;
      try {
        const resp = await fetch(config.apiBase + '/tasks/reorder', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ status: statusUuid, uuids: order }),
        });
        if (!resp.ok) {
          refusal = await window.apiErrorFrom(resp, gettext('Could not save the new order.'));
        }
      } catch (e) {
        refusal = gettext('Could not save the new order.');
      }
      // The refresh replaces the cards: it would cut a landing short.
      if (landed) await landed;
      this._ordersInFlight -= 1;
      if (refusal) {
        if (window.AppAlert) AppAlert.error(refusal);
        if (origin) unsavedMoves.push(move);
      } else if (origin) {
        savedMoves.set(move.card, Math.max(move.number, savedMoves.get(move.card) || 0));
      }
      // Moves answer in any order: what to undo is known once all have.
      if (this._ordersInFlight) return;
      // Last move first, each into the slot it left. The refresh shows the
      // server's order, but offline it never lands.
      unsavedMoves
        .splice(0)
        .filter(({ card, number }) => number > (savedMoves.get(card) || 0))
        .sort((a, b) => b.number - a.number)
        .forEach((unsaved) => this._restoreDragged(unsaved));
      this.refresh();
    },

    refreshContent() {
      let url = config.projectBase;
      if (this.currentView === 'backlog') url += '/backlog';
      else if (this.currentView === 'tasks') url += '/tasks';
      else if (this.currentView === 'settings') url += '/settings';
      else if (this.currentView === 'timeline') url += '/timeline';
      else if (this.currentView === 'analytics') url += '/analytics';
      else if (this.currentView !== 'overview') url += '/board';
      let full = window.location.origin + url;
      const current = new URL(window.location.href).searchParams;
      const keep = new URLSearchParams();
      if (['board', 'backlog', 'analytics'].includes(this.currentView)) {
        // The sprint selection (board switcher, backlog scope, burndown)
        // lives in the URL like the filters; a refresh must keep pointing
        // at it.
        const sprint = current.get('sprint');
        if (sprint) keep.set('sprint', sprint);
      } else if (this.currentView === 'timeline') {
        // Zoom and grouping live in the URL the same way.
        for (const key of ['scale', 'group']) {
          const value = current.get(key);
          if (value) keep.set(key, value);
        }
      }
      if ([...keep].length) full += '?' + keep.toString();
      const restoreScroll = keepScroll(
        document.getElementById('project-content')
      );
      // The active filters ride along so a refresh keeps the filtered view.
      Promise.resolve(
        this.$ajax(taskFilterUrl(full, this.filters), {
          target: 'project-content',
        })
      )
        .then(() => afterMount(restoreScroll))
        // The content on screen stays, see _onSwapAbandoned().
        .catch(() => {});
    },

    refresh() {
      this.refreshContent();
      // Board-level changes (drag moves, send-to-board, field edits) also
      // change the open task's panel content: reload it alongside so its
      // status, activity and metadata stay in sync with the cards.
      if (this.panelTaskUuid) this._loadPanel(this.panelTaskUuid);
    },

    // A swap rebuilds every component of the region it replaces, and a
    // re-sync is not something the user asked for: a region holding typed
    // text is left alone until that text is saved, sent or abandoned.
    resync() {
      this._resyncRegion('project-content', () => this.refreshContent());
      if (!this.panelTaskUuid) return;
      this._resyncRegion('task-panel', () => {
        // A save in flight reloads the panel itself once it lands.
        if (this.panelTaskUuid && !this._panelSaves) {
          this._loadPanel(this.panelTaskUuid);
        }
      });
    },

    _resyncRegion(id, reload) {
      const root = document.getElementById(id);
      const held = this._heldResyncs[id];
      // Still held on the same element: its re-sync covers this one too.
      if (held && held.root === root) return;
      if (held) window.Alpine.release(held.watcher);
      delete this._heldResyncs[id];
      if (!regionHasDraft(root)) {
        reload();
        return;
      }
      // An effect re-runs whenever a hasDraft() it read changes. A region
      // swapped meanwhile is fresh already and never triggers it again.
      const watcher = window.Alpine.effect(() => {
        if (regionHasDraft(root)) return;
        queueMicrotask(() => {
          window.Alpine.release(watcher);
          if (this._heldResyncs[id]?.watcher !== watcher) return;
          delete this._heldResyncs[id];
          if (root.isConnected) reload();
        });
      });
      this._heldResyncs[id] = { root, watcher };
    },

    applyFilters() {
      const next = taskFilterUrl(window.location.href, this.filters);
      window.navHistory.replace(next);
      // Swap the task list only, never the filter bar above it: replacing
      // the bar would rebuild the open filters panel and throw away its
      // in-progress picker state (assignee search text, open dropdowns).
      this.$ajax(next, { target: 'task-collection' });
    },

    syncFiltersFromUrl() {
      // After any content swap the URL is the source of truth: a drawer
      // navigation carries no filter params, so this is what resets the
      // filter bar when the user switches views.
      this.filters = taskFiltersFromUrl(window.location.href);
    },

    sprintScoped() {
      // A sprint-scoped backlog renders a subset of the backlog column; a
      // reorder from it would misplace every hidden task, same trap as the
      // task filters. The board's ?sprint= is fine: columns there show the
      // selected sprint in full.
      return (
        this.currentView === 'backlog' &&
        new URL(window.location.href).searchParams.has('sprint')
      );
    },

    filtersActive() {
      return Boolean(
        this.filters.q.trim() ||
          this.filters.assignee.length ||
          this.filters.label.length ||
          this.filters.epic.length ||
          this.filters.priority ||
          this.filters.status
      );
    },

    clearFilters() {
      this.filters = emptyTaskFilters();
      this.applyFilters();
    },

    isAssigneeFilter(id) {
      return this.filters.assignee.includes(String(id));
    },

    toggleAssigneeFilter(id) {
      id = String(id);
      this.filters.assignee = this.isAssigneeFilter(id)
        ? this.filters.assignee.filter((v) => v !== id)
        : this.filters.assignee.concat(id);
      this.applyFilters();
    },

    addAssigneeFilter(user) {
      if (!this.isAssigneeFilter(user.id)) this.toggleAssigneeFilter(user.id);
    },

    removeAssigneeFilter(id) {
      if (this.isAssigneeFilter(id)) this.toggleAssigneeFilter(id);
    },

    // The 'none' pseudo-assignee is rendered by the Unassigned toggle, so
    // the chips row only carries real users.
    assigneeFilterChips() {
      return this.filters.assignee.filter((id) => id !== 'none');
    },

    unfilteredMembers() {
      return this.members.filter((m) => !this.isAssigneeFilter(m.id));
    },

    filterAssigneeName(id) {
      const user = this.members.find((m) => String(m.id) === String(id));
      return user ? user.username : gettext('Unknown user');
    },

    addLabelFilter(label) {
      if (!this.filters.label.includes(label.uuid)) {
        this.filters.label = this.filters.label.concat(label.uuid);
        this.applyFilters();
      }
    },

    removeLabelFilter(uuid) {
      this.filters.label = this.filters.label.filter((v) => v !== uuid);
      this.applyFilters();
    },

    addEpicFilter(epic) {
      if (!this.filters.epic.includes(epic.uuid)) {
        this.filters.epic = this.filters.epic.concat(epic.uuid);
        this.applyFilters();
      }
    },

    removeEpicFilter(uuid) {
      this.filters.epic = this.filters.epic.filter((v) => v !== uuid);
      this.applyFilters();
    },

    // Badge on the Filters button: counts the panel-managed filters only.
    // The search box sits on the bar itself, so q stays out of the count.
    activeFilterCount() {
      return (
        this.filters.assignee.length +
        this.filters.label.length +
        this.filters.epic.length +
        (this.filters.priority ? 1 : 0) +
        (this.filters.status ? 1 : 0)
      );
    },

    filterPriorityName() {
      const p = this.priorities.find((x) => x.value === this.filters.priority);
      return p ? p.label : this.filters.priority;
    },

    statusById(uuid) {
      return this.statuses.find((s) => s.uuid === uuid) || null;
    },

    statusName(uuid) {
      const status = this.statusById(uuid);
      return status ? status.name : gettext('Unknown status');
    },

    statusColor(uuid) {
      const status = this.statusById(uuid);
      return status && status.color ? status.color : '';
    },

    visibleTaskUuids() {
      // Rendered rows already match the active filters server-side. The
      // backlog and the all-tasks list both render into #task-collection.
      return Array.from(
        document.querySelectorAll('#task-collection [data-task-uuid]')
      ).map((el) => el.dataset.taskUuid);
    },

    isSelected(uuid) {
      return this.selected.includes(uuid);
    },

    toggleSelect(uuid) {
      this.selected = this.isSelected(uuid)
        ? this.selected.filter((u) => u !== uuid)
        : this.selected.concat(uuid);
    },

    clearSelection() {
      this.selected = [];
    },

    allVisibleSelected() {
      const visible = this.visibleTaskUuids();
      return visible.length > 0 && visible.every((u) => this.isSelected(u));
    },

    toggleSelectAll() {
      // Only touch the rows matching the current filters: selections made
      // under another filter must survive a select-all/deselect-all here.
      const visible = this.visibleTaskUuids();
      if (!visible.length) return;
      if (this.allVisibleSelected()) {
        this.selected = this.selected.filter((u) => !visible.includes(u));
      } else {
        this.selected = this.selected.concat(
          visible.filter((u) => !this.isSelected(u))
        );
      }
    },

    boardStatuses() {
      return this.statuses.filter((s) => s.category !== 'backlog');
    },

    scheduleBulkActions() {
      // Checkbox clicks come in bursts (select-all, a quick run down the
      // list); one request per settled selection is enough.
      clearTimeout(this._bulkTimer);
      this.bulkActionIds = null;
      this._bulkTimer = setTimeout(() => this.loadBulkActions(), 150);
    },

    async loadBulkActions() {
      const uuids = this.selected.slice();
      const generation = ++this._bulkGeneration;
      if (!uuids.length) return;
      // The endpoint answers at most 200 UUIDs per call; a larger
      // selection asks in slices, and every slice has to land before the
      // intersection means anything.
      const slices = [];
      for (let i = 0; i < uuids.length; i += ACTIONS_BATCH_SIZE) {
        slices.push(uuids.slice(i, i + ACTIONS_BATCH_SIZE));
      }
      let answered = null;
      try {
        const parts = await Promise.all(
          slices.map(async (slice) => {
            const resp = await fetch('/api/v1/projects/available-actions', {
              method: 'POST',
              headers: this.headers(),
              body: JSON.stringify({ uuids: slice }),
            });
            if (!resp.ok) throw new Error('Actions lookup failed');
            return resp.json();
          })
        );
        answered = Object.assign({}, ...parts);
      } catch (e) {
        // Nothing offered: the toolbar stays disabled rather than
        // offering what the backend may refuse.
      }
      if (generation !== this._bulkGeneration) return;
      // In a project that takes changes, every task the caller reaches
      // offers actions: one answered with none is gone, and would get
      // every lot naming it refused. The watch on `selected` asks again
      // about what is left.
      const gone =
        answered && config.writable
          ? uuids.filter((uuid) => !(answered[uuid] || []).length)
          : [];
      if (gone.length) {
        this.selected = this.selected.filter((u) => !gone.includes(u));
        return;
      }
      this.bulkActionIds = answered ? bulkActionIntersection(uuids, answered) : [];
    },

    // A fragment no longer showing a selected task may follow its deletion
    // elsewhere: the server is asked about the selection again, and
    // loadBulkActions lets go of what is gone. A task selected under
    // another filter stays selected while it exists.
    _recheckSelection() {
      if (!this.selected.length) return;
      const shown = new Set(this.visibleTaskUuids());
      if (this.selected.every((uuid) => shown.has(uuid))) return;
      this.scheduleBulkActions();
    },

    // A lot refused for tasks deleted since they were selected: they leave
    // the selection, so the same action goes through when sent again.
    _dropGoneTasks(uuids, refused) {
      const gone = goneTasks(uuids, refused);
      if (!gone.length) return false;
      this.selected = this.selected.filter((u) => !gone.includes(u));
      if (window.AppAlert) {
        AppAlert.warning(
          interpolate(
            ngettext(
              '%(count)s task no longer exists: nothing was changed.',
              '%(count)s tasks no longer exist: nothing was changed.',
              gone.length
            ),
            { count: gone.length },
            true
          )
        );
      }
      return true;
    },

    bulkCan(actionId) {
      return !!this.bulkActionIds && this.bulkActionIds.includes(actionId);
    },

    async bulkEdit(patch, actionId) {
      // Gated on the fetched action list on top of the button's disabled
      // state: a stale toolbar must not send what the backend will refuse.
      if (!config.writable || !this.selected.length || !this.bulkCan(actionId)) {
        return;
      }
      const uuids = this.selected.slice();
      try {
        const resp = await fetch(config.apiBase + '/tasks/batch', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ action: 'edit', uuids: uuids, data: patch }),
        });
        if (!resp.ok) {
          // A lot is all or nothing: one task starting after the new due
          // date refuses it whole, and the answer names each of them under
          // the field it refuses.
          const refused = await resp.json().catch(() => ({}));
          if (this._dropGoneTasks(uuids, refused)) return;
          const late = refused.data && refused.data.due_date;
          const starting = Array.isArray(late) ? late.length : 0;
          if (!starting) {
            if (window.AppAlert) {
              AppAlert.error(
                window.apiErrorMessage(refused, gettext('Could not update the tasks.'))
              );
            }
            return;
          }
          if (window.AppAlert) {
            AppAlert.warning(
              interpolate(
                ngettext(
                  '%(count)s task starts after that due date: nothing was changed.',
                  '%(count)s tasks start after that due date: nothing was changed.',
                  starting
                ),
                { count: starting },
                true
              )
            );
          }
        }
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not update the tasks.'));
      } finally {
        this.refresh();
      }
    },

    bulkAssign(userId, add) {
      return this.bulkEdit(
        add ? { assign: [userId] } : { unassign: [userId] },
        'assign'
      );
    },

    bulkLabel(labelUuid, add) {
      return this.bulkEdit(
        add ? { add_labels: [labelUuid] } : { remove_labels: [labelUuid] },
        'set_labels'
      );
    },

    bulkPriority(priority) {
      return this.bulkEdit({ priority: priority }, 'set_priority');
    },

    bulkDueDate(date) {
      return this.bulkEdit({ due_date: date || null }, 'set_due');
    },

    async bulkDeleteSelected() {
      if (!config.writable || !this.selected.length || !this.bulkCan('delete')) {
        return;
      }
      const uuids = this.selected.slice();
      const count = uuids.length;
      const deleteLabel =
        count === 1
          ? gettext('Delete task')
          : interpolate(
            ngettext('Delete %(count)s task', 'Delete %(count)s tasks', count),
            { count: count },
            true
          );
      const ok = await AppDialog.confirm({
        title: deleteLabel,
        message:
          count === 1
            ? gettext(
              'The selected task will be permanently deleted, with its comments, subtasks and attachments.'
            )
            : interpolate(
              ngettext(
                'The %(count)s selected task will be permanently deleted, with their comments, subtasks and attachments.',
                'The %(count)s selected tasks will be permanently deleted, with their comments, subtasks and attachments.',
                count
              ),
              { count: count },
              true
            ),
        okLabel: deleteLabel,
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        const resp = await fetch(config.apiBase + '/tasks/batch', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ action: 'delete', uuids: uuids }),
        });
        if (!resp.ok) {
          const refused = await resp.json().catch(() => ({}));
          if (this._dropGoneTasks(uuids, refused)) return;
          if (window.AppAlert) {
            AppAlert.error(
              window.apiErrorMessage(refused, gettext('Could not delete the tasks.'))
            );
          }
          return;
        }
        this.selected = this.selected.filter((u) => !uuids.includes(u));
        if (this.panelTaskUuid && uuids.includes(this.panelTaskUuid)) {
          this.closePanel();
        }
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not delete the tasks.'));
      } finally {
        this.refresh();
      }
    },

    async moveTasks(uuids, statusUuid) {
      if (!config.writable || !uuids.length || !statusUuid) return;
      try {
        const resp = await fetch(config.apiBase + '/tasks/batch', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ action: 'move', uuids: uuids, data: { status: statusUuid } }),
        });
        if (!resp.ok) {
          const refused = await resp.json().catch(() => ({}));
          if (this._dropGoneTasks(uuids, refused)) return;
          if (window.AppAlert) {
            AppAlert.error(
              window.apiErrorMessage(refused, gettext('Could not move the tasks.'))
            );
          }
          return;
        }
        this.selected = this.selected.filter((u) => !uuids.includes(u));
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not move the tasks.'));
      } finally {
        this.refresh();
      }
    },

    // The done control of a row or a card (_complete_toggle.html).
    completeTask(uuid, status, sprint) {
      return window.taskCompletion.complete(
        uuid,
        { status, sprint },
        { refresh: () => this.refresh() }
      );
    },

    sendToBoard(uuid) {
      const firstActive = this.statuses.find((s) => s.category === 'active');
      if (!firstActive) return Promise.resolve();
      return this.moveTasks([uuid], firstActive.uuid);
    },

    sendSelected(statusUuid) {
      let target = statusUuid;
      if (!target) {
        const firstActive = this.statuses.find((s) => s.category === 'active');
        target = firstActive && firstActive.uuid;
      }
      return this.moveTasks(this.selected.slice(), target);
    },

    sendSelectedToSprint(sprintUuid) {
      return this.assignSprint(this.selected.slice(), sprintUuid);
    },

    async assignSprint(uuids, sprintUuid) {
      if (!config.writable || !uuids.length) return;
      try {
        const resp = await fetch(config.apiBase + '/tasks/batch', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({
            action: 'set_sprint',
            uuids: uuids,
            data: { sprint: sprintUuid || null },
          }),
        });
        if (!resp.ok) {
          const refused = await resp.json().catch(() => ({}));
          if (this._dropGoneTasks(uuids, refused)) return;
          if (window.AppAlert) {
            AppAlert.error(
              window.apiErrorMessage(refused, gettext('Could not update the sprint.'))
            );
          }
          return;
        }
        this.selected = this.selected.filter((u) => !uuids.includes(u));
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not update the sprint.'));
      } finally {
        this.refresh();
      }
    },

    // Fresh read on purpose: the island re-renders with every board swap,
    // unlike the page-load data islands init() parses once.
    _boardSprintData() {
      const el = document.getElementById('board-sprint-data');
      return el ? JSON.parse(el.textContent) : null;
    },

    _clearSprintParam() {
      const url = new URL(window.location.href);
      if (!url.searchParams.has('sprint')) return;
      url.searchParams.delete('sprint');
      window.navHistory.replace(url.pathname + url.search);
    },

    openSprints({ add = false } = {}) {
      const dialog = document.getElementById('sprints-dialog');
      if (!dialog) return;
      // The dropdown holding the trigger stays open on focus alone.
      if (document.activeElement) document.activeElement.blur();
      if (!dialog.open) {
        dialog.showModal();
        window.dispatchEvent(new CustomEvent('sprints-opened'));
      }
      if (add) window.dispatchEvent(new CustomEvent('sprint-add'));
    },

    async startSprint(uuid, name) {
      const ok = await AppDialog.confirm({
        title: gettext('Start sprint'),
        message: interpolate(
          gettext('Start "%(name)s"? Its tasks move onto the board.'),
          { name: name },
          true
        ),
        okLabel: pgettext('sprint', 'Start'),
        okClass: 'btn-module',
        icon: 'play',
        iconClass: 'bg-module/15 text-module',
      });
      if (!ok) return;
      try {
        const resp = await fetch(projectRowUrl('sprints', uuid) + '/start', {
          method: 'POST',
          headers: this.headers(),
        });
        if (!resp.ok) {
          throw new Error(
            await window.apiErrorFrom(resp, gettext('Could not start the sprint.'))
          );
        }
      } catch (e) {
        if (window.AppAlert) {
          AppAlert.error(e.message || gettext('Could not start the sprint.'));
        }
      } finally {
        this.refresh();
      }
    },

    async completeSprint(uuid, name) {
      const data = this._boardSprintData();
      const unfinished = data ? data.unfinished_count : 0;
      const planned = data ? data.planned : [];
      let moveTo = null;
      if (unfinished > 0) {
        // 'backlog' sentinel rather than '': AppDialog.select resolves null
        // on cancel, and a '' choice would be indistinguishable from it.
        const choice = await AppDialog.select({
          title: gettext('Complete sprint'),
          message: interpolate(
            ngettext(
              '%(count)s unfinished task will move to:',
              '%(count)s unfinished tasks will move to:',
              unfinished
            ),
            { count: unfinished },
            true
          ),
          options: [{ value: 'backlog', label: gettext('Backlog') }].concat(
            planned.map((s) => ({ value: s.uuid, label: s.name }))
          ),
          value: 'backlog',
          okLabel: pgettext('sprint', 'Complete'),
          okClass: 'btn-module',
          icon: 'flag',
          iconClass: 'bg-module/15 text-module',
        });
        if (!choice) return;
        moveTo = choice === 'backlog' ? null : choice;
      } else {
        const ok = await AppDialog.confirm({
          title: gettext('Complete sprint'),
          message: interpolate(gettext('Complete "%(name)s"?'), { name: name }, true),
          okLabel: pgettext('sprint', 'Complete'),
          okClass: 'btn-module',
          icon: 'flag',
          iconClass: 'bg-module/15 text-module',
        });
        if (!ok) return;
      }
      try {
        const resp = await fetch(projectRowUrl('sprints', uuid) + '/complete', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ move_to: moveTo }),
        });
        if (!resp.ok) {
          throw new Error(
            await window.apiErrorFrom(resp, gettext('Could not complete the sprint.'))
          );
        }
        // The completed sprint is no longer the board's default; drop the
        // explicit selection so the refresh lands on the current state.
        this._clearSprintParam();
      } catch (e) {
        if (window.AppAlert) {
          AppAlert.error(e.message || gettext('Could not complete the sprint.'));
        }
      } finally {
        this.refresh();
      }
    },

    newTask(statusUuid) {
      if (!config.writable) return;
      this._taskDialogOpenings.start();
      this.creatingTask = false;
      this.form = emptyTaskForm();
      this.form.status = statusUuid;
      this.formError = '';
      this.$refs.taskDialog.showModal();
    },

    // Opening adds an entry, so back closes the panel; switching tasks in
    // an open panel only rewrites it.
    async openTask(uuid) {
      const wasOpen = !!this.panelTaskUuid;
      this.panelTaskUuid = uuid;
      const next = taskParamUrl(window.location.href, uuid);
      if (next && wasOpen) window.navHistory.replace(next);
      else if (next) window.navHistory.push(next);
      await this._loadPanel(uuid);
    },

    async _loadPanel(uuid) {
      // On network failure $ajax rejects outright. On a 4xx it resolves and fires
      // ajax:error, then throws a RenderError because the error page has no
      // #task-panel target, which is what lands us in this catch. Pinned to
      // alpine-ajax 0.12.6; a custom 404 template containing that id would
      // silently break this path.
      const generation = ++this._panelGeneration;
      try {
        await this.$ajax(config.projectBase + '/tasks/' + uuid + '/panel', {
          target: 'task-panel',
        });
      } catch (e) {
        // A load the user has already navigated away from must not alert
        // nor close the panel it lost the race to.
        if (generation !== this._panelGeneration) return;
        if (window.AppAlert) AppAlert.error(gettext('Could not load the task.'));
        this.closePanel();
      }
    },

    closePanel() {
      this.panelTaskUuid = null;
      const next = taskParamUrl(window.location.href, null);
      if (next) window.navHistory.returnTo(next);
    },

    // Back or forward: the view, the filters and the panel follow the URL.
    onRestore(event) {
      if (event.detail.stale) {
        event.preventDefault();
        this.$ajax(window.location.href, { target: 'project-content' }).catch(() =>
          window.location.reload(),
        );
      }
      this.filters = taskFiltersFromUrl(window.location.href);
      this.currentView = viewFromPath(window.location.pathname);
      const task = new URL(window.location.href).searchParams.get('task');
      if (!window.isValidUuid(task)) {
        this.panelTaskUuid = null;
      } else if (task !== this.panelTaskUuid) {
        this.panelTaskUuid = task;
        this._loadPanel(task);
      }
    },

    ensureTaskParam() {
      // View-switch navigations push a URL without ?task=; restore it so
      // refresh and shared links keep pointing at the open panel.
      if (!this.panelTaskUuid) return;
      const next = taskParamUrl(window.location.href, this.panelTaskUuid);
      if (next) window.navHistory.replace(next);
    },

    async patchTask(uuid, patch) {
      this._panelSaves++;
      try {
        const resp = await fetch(config.taskApi + '/' + uuid, {
          method: 'PATCH',
          headers: this.headers(),
          body: JSON.stringify(patch),
        });
        if (!resp.ok && window.AppAlert) {
          AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not save the task.')));
        }
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not save the task.'));
      } finally {
        // Success or failure, re-render server truth: refresh swaps the
        // board cards and reloads whatever panel is open now (nothing if
        // the user closed it meanwhile). If the task vanished, _loadPanel
        // closes the panel (task-deleted-while-open case).
        this._panelSaves--;
        this.refresh();
      }
    },

    async deletePanelTask(uuid, title) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete task'),
        message: interpolate(
          gettext('Are you sure you want to delete "%(title)s"?'),
          { title: title },
          true
        ),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        const resp = await fetch(config.taskApi + '/' + uuid, {
          method: 'DELETE',
          headers: this.headers(),
        });
        if (!resp.ok) {
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not delete the task.')));
          }
          return;
        }
        this.closePanel();
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not delete the task.'));
      } finally {
        this.refresh();
      }
    },

    formAssigneeName(id) {
      const user = this.members.find((m) => m.id === id);
      return user ? user.username : gettext('Unknown user');
    },

    formUnassignedUsers() {
      return this.members.filter((m) => !this.form.assignees.includes(m.id));
    },

    addFormAssignee(user) {
      if (!this.form.assignees.includes(user.id)) this.form.assignees.push(user.id);
    },

    removeFormAssignee(id) {
      this.form.assignees = this.form.assignees.filter((v) => v !== id);
    },

    labelById(uuid) {
      return this.labels.find((l) => l.uuid === uuid) || null;
    },

    labelName(uuid) {
      const label = this.labelById(uuid);
      return label ? label.name : gettext('Unknown label');
    },

    labelColor(uuid) {
      const label = this.labelById(uuid);
      return label && label.color ? label.color : '';
    },

    onLabelCreated(label) {
      if (!this.labels.some((l) => l.uuid === label.uuid)) {
        this.labels.push(label);
      }
    },

    addFormLabel(label) {
      if (!this.form.labels.includes(label.uuid)) {
        this.form.labels.push(label.uuid);
      }
    },

    removeFormLabel(uuid) {
      this.form.labels = this.form.labels.filter((v) => v !== uuid);
    },

    epicById(uuid) {
      return this.epics.find((e) => e.uuid === uuid) || null;
    },

    epicName(uuid) {
      const epic = this.epicById(uuid);
      return epic ? epic.name : gettext('Unknown epic');
    },

    epicColor(uuid) {
      const epic = this.epicById(uuid);
      return epic && epic.color ? epic.color : '';
    },

    // Feeds the epic dropdown rows; closed epics still resolve by uuid so
    // a task keeping one renders its name in the trigger and on chips.
    openEpics() {
      return this.epics.filter((e) => !e.is_closed);
    },

    // Inline create from the epic dropdown (admins; the server enforces it).
    // Pushing into the shared list is what makes the new epic show up in
    // every picker and filter without a reload.
    async createEpic(name) {
      name = (name || '').trim();
      if (!name) return null;
      try {
        const resp = await fetch(config.apiBase + '/epics', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({
            name: name,
            color: pickLabelColor(this.epics),
          }),
        });
        if (!resp.ok) {
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not create the epic.')));
          }
          return null;
        }
        const epic = await resp.json();
        this.epics.push({
          uuid: epic.uuid,
          name: epic.name,
          color: epic.color,
          is_closed: false,
        });
        return epic;
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not create the epic.'));
        return null;
      }
    },


    async saveTask() {
      if (this.creatingTask) return;
      const opening = this._taskDialogOpenings.join();
      this.creatingTask = true;
      try {
        const resp = await fetch(config.apiBase + '/tasks', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({
            title: this.form.title,
            description: this.form.description,
            status: this.form.status,
            priority: this.form.priority,
            start_date: this.form.start_date || null,
            due_date: this.form.due_date || null,
            // '' means unestimated; '0' is a real estimate, hence no ||.
            estimate: this.form.estimate === '' ? null : this.form.estimate,
            assignees: this.form.assignees,
            labels: this.form.labels,
            epic: this.form.epic || null,
          }),
        });
        if (!resp.ok) {
          this._taskSaveFailed(
            opening,
            await window.apiErrorFrom(resp, gettext('Could not save the task.'))
          );
          return;
        }
        // The task exists whichever opening asked for it, so the board
        // shows it; only the dialog belongs to the opening.
        if (opening.isCurrent()) this.$refs.taskDialog.close();
        this.refresh();
      } catch (e) {
        this._taskSaveFailed(opening, gettext('Could not save the task.'));
      } finally {
        if (opening.isCurrent()) this.creatingTask = false;
      }
    },

    // The dialog of a superseded opening shows another draft now, so its
    // failure goes to a toast instead of that draft's error line.
    _taskSaveFailed(opening, message) {
      if (opening.isCurrent()) this.formError = message;
      else if (window.AppAlert) AppAlert.error(message);
    },
  };
}

function taskPanel() {
  return {
    ...window.attachmentInputMixin({
      pickerMessage: gettext('Select files to attach to the task.'),
    }),
    data: {
      uuid: null,
      title: '',
      description: '',
      status: '',
      priority: 'medium',
      start_date: '',
      due_date: '',
      estimate: '',
      assignees: [],
      labels: [],
      epic: '',
    },
    editing: null,
    draft: '',
    actions: [],
    assigneeNames: {},
    linkCopied: false,
    subtasks: [],
    newSubtask: '',
    savingSubtask: false,
    editingSubtask: null,
    subtaskDraft: '',
    draggingSubtask: null,
    attachments: [],
    _attachmentsUrl: '',
    _attachmentsSaving: false,
    links: [],
    fileLinks: [],
    fileLinkSaving: false,
    pendingFileLinks: [],
    fileLinkPermission: 'ro',
    fileLinkError: '',
    linkRel: 'blocks',
    linkQuery: '',
    linkResults: [],
    linkDropdown: false,
    linkSaving: false,
    _linkSearchGeneration: 0,
    sectionsOpen: {},
    _savedEstimate: '',
    _commentCount: 0,
    _activityCount: 0,

    init() {
      this.data = JSON.parse(
        document.getElementById('task-panel-data').textContent
      );
      this.subtasks = this.data.subtasks || [];
      this.actions = JSON.parse(
        document.getElementById('task-panel-actions').textContent
      );
      this._attachmentsUrl = this.$el.dataset.attachmentsUrl;
      const attachmentsEl = document.getElementById('task-panel-attachments');
      this.attachments = attachmentsEl
        ? JSON.parse(attachmentsEl.textContent)
        : [];
      const linksEl = document.getElementById('task-panel-links');
      this.links = linksEl ? JSON.parse(linksEl.textContent) : [];
      const fileLinksEl = document.getElementById('task-panel-file-links');
      this.fileLinks = fileLinksEl ? JSON.parse(fileLinksEl.textContent) : [];
      // Departed users can still be assigned: the task names its own.
      (this.data.assignee_users || []).forEach((u) => {
        this.assigneeNames[u.id] = u.username;
      });
      // The shared project label list lives on the board shell and is loaded
      // once; refresh it from the panel's server-rendered copy so labels
      // created since page load resolve to names and colors. this.labels is
      // the parent projectBoard's array via Alpine's scope chain; splice
      // keeps the same reactive array.
      const labelsEl = document.getElementById('panel-labels-data');
      if (labelsEl && Array.isArray(this.labels)) {
        const fresh = JSON.parse(labelsEl.textContent);
        this.labels.splice(0, this.labels.length, ...fresh);
      }
      // Same shell-refresh dance for the epics list.
      const epicsEl = document.getElementById('panel-epics-data');
      if (epicsEl && Array.isArray(this.epics)) {
        const freshEpics = JSON.parse(epicsEl.textContent);
        this.epics.splice(0, this.epics.length, ...freshEpics);
      }
      // And for the statuses.
      const statusesEl = document.getElementById('panel-statuses-data');
      if (statusesEl && Array.isArray(this.statuses)) {
        const freshStatuses = JSON.parse(statusesEl.textContent);
        this.statuses.splice(0, this.statuses.length, ...freshStatuses);
      }
      this._savedEstimate = String(this.data.estimate ?? '');
      this._commentCount = Number(this.$el.dataset.commentCount || 0);
      this._activityCount = Number(this.$el.dataset.activityCount || 0);
      // panelSections lives on the board shell (Alpine scope chain), so the
      // choices survive the panel swap patchTask triggers on every commit.
      if (this.panelSectionsTask === this.data.uuid && this.panelSections) {
        this.sectionsOpen = this.panelSections;
      } else {
        this.sectionsOpen = this.sectionDefaults();
        this.panelSections = this.sectionsOpen;
        this.panelSectionsTask = this.data.uuid;
      }
    },

    // Empty sections start collapsed so the panel leads with what the task
    // actually has; comments and activity counts come from the server via
    // data attributes because their lists are not part of panel data.
    sectionDefaults() {
      return {
        assignees: this.data.assignees.length > 0,
        labels: this.data.labels.length > 0,
        description: !!(this.data.description || '').trim(),
        checklist: this.subtasks.length > 0,
        links: this.links.length > 0,
        fileLinks: this.fileLinks.length > 0,
        attachments: this.attachments.length > 0,
        comments: this._commentCount > 0,
        activity: this._activityCount > 0,
      };
    },

    toggleSection(name) {
      this.sectionsOpen[name] = !this.sectionsOpen[name];
    },

    // What a panel reload would throw away (see projectBoard.resync).
    hasDraft() {
      return (
        this.editing !== null ||
        this.editingSubtask !== null ||
        this.newSubtask.trim() !== '' ||
        this.linkQuery.trim() !== '' ||
        this.pendingFileLinks.length > 0 ||
        String(this.data.estimate ?? '') !== this._savedEstimate
      );
    },

    // `members` is the board's list, reached through Alpine's scope chain: a
    // change of who has access, made in the settings, shows here too.
    assigneeName(id) {
      const member = this.members.find((m) => m.id === id);
      return member?.username || this.assigneeNames[id] || gettext('Unknown user');
    },

    unassignedUsers() {
      return this.members.filter((m) => !this.data.assignees.includes(m.id));
    },

    addAssignee(user) {
      this.toggleMulti('assignees', user.id, true);
    },

    removeAssignee(id) {
      this.toggleMulti('assignees', id, false);
    },

    addLabel(label) {
      this.toggleMulti('labels', label.uuid, true);
    },

    removeLabel(uuid) {
      this.toggleMulti('labels', uuid, false);
    },


    can(actionId) {
      return this.actions.includes(actionId);
    },

    startEdit(field, value) {
      if (!this.can(fieldAction(field))) return;
      this.editing = field;
      this.draft = value;
    },

    cancelEdit() {
      this.editing = null;
    },

    commitDraft(field) {
      // Escape sets editing to null before blur fires; the guard makes
      // the trailing blur commit a no-op instead of an accidental save.
      if (this.editing !== field) return;
      this.editing = null;
      let value = this.draft;
      // The title editor is a textarea (it has to wrap like the read
      // view), so pasted newlines are possible; the title itself is
      // single-line.
      if (field === 'title') value = value.replace(/\s*[\r\n]+\s*/g, ' ');
      if (value === this.data[field]) return;
      if (field === 'title' && !value.trim()) return;
      this.commitField(field, value);
    },

    autoGrowTitle(el) {
      el.style.height = 'auto';
      // The textarea is box-content sized, so height is the text block only.
      // scrollHeight is integer-rounded while the line height is fractional
      // (22.5px); snapping to whole lines keeps the box the exact height of
      // the read-mode h2 and avoids a 1px reflow of everything below.
      const style = getComputedStyle(el);
      const lineHeight = parseFloat(style.lineHeight);
      const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
      const lines = Math.max(1, Math.round((el.scrollHeight - padding) / lineHeight));
      el.style.height = lines * lineHeight + 'px';
    },

    commitField(field, value) {
      if (!this.can(fieldAction(field))) return;
      this.patchTask(this.data.uuid, { [field]: value });
    },

    toggleMulti(field, id, checked) {
      const next = this.data[field].filter((v) => v !== id);
      if (checked) next.push(id);
      this.commitField(field, next);
    },

    removeTask() {
      if (!this.can('delete')) return;
      this.deletePanelTask(this.data.uuid, this.data.title);
    },

    // ── Checklist ─────────────────────────────────────────
    // Mutations keep the checklist in local state and only re-render the
    // board content (refreshContent, for the card counters) instead of
    // reloading the whole panel: a panel reload would steal focus from the
    // add input between two quick entries.

    subtasksDone() {
      return this.subtasks.filter((s) => s.is_done).length;
    },

    subtaskUrl(uuid) {
      return projectRowUrl('subtasks', uuid);
    },

    async addSubtask() {
      const title = this.newSubtask.trim();
      if (!title || !this.can('edit') || this.savingSubtask) return;
      this.savingSubtask = true;
      try {
        const resp = await fetch(this.data.subtasks_url, {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ title: title }),
        });
        if (!resp.ok) {
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not add the item.')));
          }
          return;
        }
        this.subtasks.push(await resp.json());
        this.newSubtask = '';
        this.refreshContent();
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not add the item.'));
      } finally {
        this.savingSubtask = false;
      }
    },

    async toggleSubtask(st) {
      if (!this.can('edit')) return;
      st.is_done = !st.is_done;
      try {
        const resp = await fetch(this.subtaskUrl(st.uuid), {
          method: 'PATCH',
          headers: this.headers(),
          body: JSON.stringify({ is_done: st.is_done }),
        });
        if (!resp.ok) {
          st.is_done = !st.is_done;
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not save the item.')));
          }
          return;
        }
        this.refreshContent();
      } catch (e) {
        st.is_done = !st.is_done;
        if (window.AppAlert) AppAlert.error(gettext('Could not save the item.'));
      }
    },

    startSubtaskEdit(st) {
      if (!this.can('edit')) return;
      this.editingSubtask = st.uuid;
      this.subtaskDraft = st.title;
    },

    async commitSubtaskEdit(st) {
      // Escape clears editingSubtask before blur fires; the guard makes
      // the trailing blur commit a no-op (same shape as commitDraft).
      if (this.editingSubtask !== st.uuid) return;
      this.editingSubtask = null;
      const title = this.subtaskDraft.trim();
      if (!title || title === st.title) return;
      const previous = st.title;
      st.title = title;
      try {
        const resp = await fetch(this.subtaskUrl(st.uuid), {
          method: 'PATCH',
          headers: this.headers(),
          body: JSON.stringify({ title: title }),
        });
        if (!resp.ok) {
          st.title = previous;
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not save the item.')));
          }
        }
      } catch (e) {
        st.title = previous;
        if (window.AppAlert) AppAlert.error(gettext('Could not save the item.'));
      }
    },

    async removeSubtask(st) {
      if (!this.can('edit')) return;
      try {
        const resp = await fetch(this.subtaskUrl(st.uuid), {
          method: 'DELETE',
          headers: this.headers(),
        });
        if (!resp.ok) {
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not remove the item.')));
          }
          return;
        }
        this.subtasks = this.subtasks.filter((s) => s.uuid !== st.uuid);
        this.refreshContent();
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not remove the item.'));
      }
    },

    onSubtaskDragStart(event, uuid) {
      if (!this.can('edit')) {
        event.preventDefault();
        return;
      }
      this.draggingSubtask = uuid;
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', uuid);
    },

    onSubtaskDragOver(event) {
      if (!this.draggingSubtask) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
    },

    onSubtaskDrop(event) {
      const uuid = this.draggingSubtask;
      this.draggingSubtask = null;
      if (!uuid) return;
      event.preventDefault();
      const target = event.target.closest('[data-subtask-uuid]');
      const targetUuid = target ? target.dataset.subtaskUuid : null;
      if (targetUuid === uuid) return;
      // Optimistic local reorder (board onDrop precedent); the endpoint is
      // idempotent, and any failure refreshes back to server truth.
      const items = movedOnto(this.subtasks, uuid, targetUuid);
      if (items === this.subtasks) return;
      this.subtasks = items;
      this.saveSubtaskOrder();
    },

    async saveSubtaskOrder() {
      try {
        const resp = await fetch(this.data.subtasks_url + '/reorder', {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ uuids: this.subtasks.map((s) => s.uuid) }),
        });
        if (!resp.ok) {
          if (window.AppAlert) {
            AppAlert.error(
              await window.apiErrorFrom(resp, gettext('Could not reorder the checklist.'))
            );
          }
          this.refresh();
        }
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not reorder the checklist.'));
        this.refresh();
      }
    },

    // ── Attachments ──────────────────────────────────────────
    // Immediate mode: staged files (local uploads and picked workspace
    // files alike) are flushed to the server as soon as they land.
    attachmentsAdded() {
      this.flushAttachments();
    },

    async flushAttachments() {
      if (!this.can('attach')) {
        this.clearAttachments();
        return;
      }
      if (this._attachmentsSaving || !this.hasPendingAttachments()) return;
      this._attachmentsSaving = true;
      const formData = new FormData();
      const sent = this.stagedAttachments();
      this.appendAttachmentsTo(formData, 'file', 'files');
      try {
        const resp = await fetch(this._attachmentsUrl, {
          method: 'POST',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
          body: formData,
        });
        if (!resp.ok) {
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not attach the files.')));
          }
          return;
        }
        this.attachments = this.attachments.concat(await resp.json());
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not attach the files.'));
      } finally {
        this.dropAttachments(sent);
        this._attachmentsSaving = false;
        // Anything staged while the request was in flight.
        if (this.hasPendingAttachments()) this.flushAttachments();
      }
    },

    async unlinkAttachment(att) {
      if (!this.can('attach')) return;
      try {
        const resp = await fetch(projectRowUrl('attachments', att.uuid), {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (!resp.ok && resp.status !== 404) {
          if (window.AppAlert) {
            AppAlert.error(
              await window.apiErrorFrom(resp, gettext('Could not remove the attachment.'))
            );
          }
          return;
        }
        this.attachments = this.attachments.filter((a) => a.uuid !== att.uuid);
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not remove the attachment.'));
      }
    },

    openAttachment(att) {
      window.dispatchEvent(
        new CustomEvent('open-task-attachment-viewer', {
          detail: {
            uuid: att.uuid,
            name: att.name,
            type: att.mime_type,
            downloadUrl: att.download_url,
          },
        })
      );
    },

    // ── Linked files ─────────────────────────────────────────
    // Workspace files shared with the project and pinned on the task, no
    // copy. Two steps: the workspace picker, then the share permission.
    async linkWorkspaceFiles() {
      if (!this.can('link_file') || this.fileLinkSaving) return;
      const files = await AppDialog.filePicker({
        title: gettext('Link from Workspace'),
        message: gettext('Select files to link to the task. Nothing is copied.'),
        okLabel: gettext('Continue'),
        okClass: 'btn-info',
        icon: 'file-symlink',
        iconClass: 'bg-info/10 text-info',
        multiple: true,
      });
      if (!files || files.length === 0) return;
      this.pendingFileLinks = files;
      this.fileLinkPermission = 'ro';
      this.fileLinkError = '';
      this.$refs.linkFileDialog.showModal();
    },

    cancelLinkFiles() {
      this.pendingFileLinks = [];
      this.fileLinkError = '';
    },

    async confirmLinkFiles() {
      if (!this.pendingFileLinks.length || this.fileLinkSaving) return;
      this.fileLinkSaving = true;
      this.fileLinkError = '';
      try {
        const resp = await fetch(this.data.file_links_url, {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({
            files: this.pendingFileLinks.map((f) => f.uuid),
            permission: this.fileLinkPermission,
          }),
        });
        if (!resp.ok) {
          this.fileLinkError = await window.apiErrorFrom(
            resp,
            gettext('Could not link the files.')
          );
          return;
        }
        // Read again rather than appended: the answer holds the links this
        // request created, and a file linked by a request whose answer was
        // lost, or from another tab, is in none.
        const created = await resp.json();
        this.fileLinks = (await this.fetchFileLinks()) || this.fileLinks.concat(created);
        this.$refs.linkFileDialog.close();
      } catch (e) {
        this.fileLinkError = gettext('Could not link the files.');
      } finally {
        this.fileLinkSaving = false;
      }
    },

    // The task's linked files as the server holds them, null when they
    // cannot be read.
    async fetchFileLinks() {
      try {
        const resp = await fetch(this.data.file_links_url, { credentials: 'same-origin' });
        return resp.ok ? await resp.json() : null;
      } catch (e) {
        return null;
      }
    },

    async unlinkFile(link) {
      if (!this.can('link_file')) return;
      const confirmed = await AppDialog.confirm({
        title: gettext('Unlink file'),
        message: interpolate(
          gettext(
            'Remove "%(name)s" from this task? If no other task links it, the project stops seeing it.'
          ),
          { name: link.file.name },
          true
        ),
        okLabel: gettext('Unlink'),
        okClass: 'btn-error',
        icon: 'unlink',
        iconClass: 'bg-error/10 text-error',
      });
      if (!confirmed) return;
      try {
        const resp = await fetch(projectRowUrl('file-links', link.uuid), {
          method: 'DELETE',
          headers: { 'X-CSRFToken': getCSRFToken() },
          credentials: 'same-origin',
        });
        if (!resp.ok && resp.status !== 404) {
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not unlink the file.')));
          }
          return;
        }
        this.fileLinks = this.fileLinks.filter((l) => l.uuid !== link.uuid);
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not unlink the file.'));
      }
    },

    // Opens through the files viewer (/files/view/...), which re-checks the
    // file permission itself, in the same modal the attachments use.
    openLinkedFile(link) {
      window.dispatchEvent(
        new CustomEvent('open-task-attachment-viewer', {
          detail: {
            uuid: link.file.uuid,
            name: link.file.name,
            type: link.file.type,
            viewerUrl: '/files/view/' + link.file.uuid,
            downloadUrl: link.file.download_url,
            isFile: true,
          },
        })
      );
    },

    async searchLinkTasks() {
      const query = this.linkQuery.trim();
      // Race protection (_loadGeneration precedent): a slow response must
      // not overwrite the results of a newer query. Claimed before the
      // empty-query return so clearing the input also invalidates an
      // in-flight search - its late response must not reopen the dropdown.
      const generation = ++this._linkSearchGeneration;
      if (!query) {
        this.linkDropdown = false;
        this.linkResults = [];
        return;
      }
      try {
        // A task links to another one: neither itself nor one it already
        // holds. Those are dropped here, so the page asks for as many more.
        const taken = new Set(this.links.map((l) => l.task.uuid));
        taken.add(this.data.uuid);
        const limit = Math.min(LINK_SEARCH_MAX, LINK_SEARCH_RESULTS + taken.size);
        const resp = await fetch(
          this.data.link_search_url + '?limit=' + limit + '&q=' + encodeURIComponent(query)
        );
        if (!resp.ok) throw new Error('Search failed');
        const results = await resp.json();
        if (generation !== this._linkSearchGeneration) return;
        this.linkResults = results
          .filter((r) => !taken.has(r.uuid))
          .slice(0, LINK_SEARCH_RESULTS);
        this.linkDropdown = true;
      } catch (e) {
        if (generation !== this._linkSearchGeneration) return;
        this.linkDropdown = false;
      }
    },

    async addLink(result) {
      if (!this.can('link') || this.linkSaving) return;
      this.linkSaving = true;
      try {
        const resp = await fetch(this.data.links_url, {
          method: 'POST',
          headers: this.headers(),
          body: JSON.stringify({ task: result.uuid, relation: this.linkRel }),
        });
        if (!resp.ok) {
          // Rule violations (cycle, duplicate) come back as a curated
          // message worth surfacing verbatim.
          throw new Error(
            await window.apiErrorFrom(resp, gettext('Could not link the tasks.'))
          );
        }
        this.links = this.links.concat([await resp.json()]);
        this.linkQuery = '';
        this.linkResults = [];
        this.linkDropdown = false;
        // Blocked badges on the board may have changed.
        this.refresh();
      } catch (e) {
        if (window.AppAlert) {
          AppAlert.error(e.message || gettext('Could not link the tasks.'));
        }
      } finally {
        this.linkSaving = false;
      }
    },

    async removeLink(uuid) {
      if (!this.can('link')) return;
      try {
        const resp = await fetch(projectRowUrl('links', uuid), {
          method: 'DELETE',
          headers: this.headers(),
        });
        if (!resp.ok) {
          if (window.AppAlert) {
            AppAlert.error(await window.apiErrorFrom(resp, gettext('Could not remove the link.')));
          }
          return;
        }
        this.links = this.links.filter((l) => l.uuid !== uuid);
      } catch (e) {
        if (window.AppAlert) AppAlert.error(gettext('Could not remove the link.'));
      } finally {
        this.refresh();
      }
    },

    openLinkedTask(task) {
      if (task.project.uuid === this.data.project) {
        this.openTask(task.uuid);
      } else {
        // Cross-project: the other board owns the panel context.
        window.location.assign(task.url);
      }
    },

    copyLink(reference) {
      // taskParamUrl returns null when the URL already points at this task.
      const path =
        taskParamUrl(window.location.href, reference) ||
        window.location.pathname + window.location.search;
      const url = window.location.origin + path;
      navigator.clipboard.writeText(url).then(() => {
        this.linkCopied = true;
        setTimeout(() => {
          this.linkCopied = false;
        }, 1500);
      });
    },
  };
}

window.projectBoard = projectBoard;
window.taskPanel = taskPanel;
window.labelSelector = labelSelector;
window.selectDropdown = selectDropdown;
window.projectBoardHelpers = {
  listOrder: listOrder,
  movedOnto: movedOnto,
  dropAnchor: dropAnchor,
  taskParamUrl: taskParamUrl,
  fieldAction: fieldAction,
  emptyTaskForm: emptyTaskForm,
  taskFiltersFromUrl: taskFiltersFromUrl,
  taskFilterUrl: taskFilterUrl,
  pickLabelColor: pickLabelColor,
  bulkActionIntersection: bulkActionIntersection,
  goneTasks: goneTasks,
  regionHasDraft: regionHasDraft,
  keepScroll: keepScroll,
};

// --- Per-task watch state (the eye in the task panel header) ---

function taskWatch(opts) {
  let initial = [];
  const el = document.getElementById('task-watchers-data');
  if (el) {
    try { initial = JSON.parse(el.textContent); } catch (_) { /* keep empty */ }
  }
  const LABELS = {
    '': gettext('Default'),
    watching: pgettext('task watch state', 'Watching'),
    muted: pgettext('task watch state', 'Muted'),
  };
  return {
    state: opts.state || '',
    watchers: initial,
    // Latest-request-wins guard, same as projectNotificationLevel: a slow
    // failure may not clobber the state of a newer request.
    _gen: 0,
    label(state) { return LABELS[state] || LABELS['']; },
    set(state) {
      this._send(state, () => fetch(opts.url, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
        body: JSON.stringify({ state: state }),
      }));
    },
    reset() {
      this._send('', () => fetch(opts.url, {
        method: 'DELETE',
        headers: { 'X-CSRFToken': getCSRFToken() },
      }));
    },
    _syncList() {
      const listed = this.watchers.some((w) => w.id === opts.userId);
      if (this.state === 'watching' && !listed) {
        this.watchers = this.watchers.concat([{ id: opts.userId, username: opts.username }]);
      } else if (this.state !== 'watching' && listed) {
        this.watchers = this.watchers.filter((w) => w.id !== opts.userId);
      }
    },
    _send(next, request) {
      const previousState = this.state;
      const previousList = this.watchers;
      this.state = next;
      this._syncList();
      const gen = ++this._gen;
      const failed = gettext('Failed to save watch state');
      request()
        .then((resp) => (resp.ok ? '' : window.apiErrorFrom(resp, failed)))
        .catch(() => failed)
        .then((failure) => {
          if (!failure || gen !== this._gen) return;
          this.state = previousState;
          this.watchers = previousList;
          if (window.AppAlert) AppAlert.error(failure);
        });
    },
  };
}
