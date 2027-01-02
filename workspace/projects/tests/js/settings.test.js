const assert = require('node:assert');
const { test } = require('node:test');
const {
  loadScripts,
  CUSTOM_ELEMENT_STUBS,
} = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

// settings.js reads the shared <tag-chip> palette and the reader of refused
// requests, which base.html loads before it, and the row addresses of board.js,
// which the page loads first.
function ctx() {
  return settingsWith({});
}

const COLUMNS = [
  { uuid: 'a', name: 'Backlog', category: 'backlog' },
  { uuid: 'b', name: 'To do', category: 'active' },
  { uuid: 'c', name: 'In progress', category: 'active' },
  { uuid: 'd', name: 'Done', category: 'done' },
];

test('defaultMoveTarget prefers previous sibling of same category', () => {
  const { defaultMoveTarget } = ctx().projectSettingsHelpers;
  assert.equal(defaultMoveTarget(COLUMNS, 'c'), 'b');
});

test('defaultMoveTarget falls back to next sibling of same category', () => {
  const { defaultMoveTarget } = ctx().projectSettingsHelpers;
  assert.equal(defaultMoveTarget(COLUMNS, 'b'), 'c');
});

test('defaultMoveTarget returns null when category has no sibling', () => {
  const { defaultMoveTarget } = ctx().projectSettingsHelpers;
  assert.equal(defaultMoveTarget(COLUMNS, 'a'), null);
  assert.equal(defaultMoveTarget(COLUMNS, 'unknown'), null);
});

test('normalizeProjectKey trims and uppercases', () => {
  const { normalizeProjectKey } = ctx().projectSettingsHelpers;
  assert.equal(normalizeProjectKey('  core7 '), 'CORE7');
  assert.equal(normalizeProjectKey(null), '');
  assert.equal(normalizeProjectKey(undefined), '');
});

test('saveEdit is a no-op when editing was cancelled', async () => {
  const c = ctx().projectColumns({ apiBase: '/x' });
  c.editing = null;
  c.editName = 'Nope';
  let called = false;
  c.request = async () => { called = true; };
  await c.saveEdit({ uuid: 'a', name: 'To do' });
  assert.equal(called, false);
});

test('projectMembers.changeRole refetches members when the server refuses', async () => {
  const c = ctx().projectMembers({ apiBase: '/x' });
  let refetched = false;
  c.init = async () => { refetched = true; };
  c.request = async () => { throw new Error('Cannot demote the last admin of a project.'); };
  await c.changeRole({ uuid: 'm1', role: 'admin' }, 'member');
  assert.equal(refetched, true);
  assert.equal(c.error, 'Cannot demote the last admin of a project.');
});

function settingsWith(extraGlobals) {
  return loadScripts(
    [
      'workspace/common/static/ui/js/uuid.js',
      'workspace/common/static/ui/js/api_errors.js',
      'workspace/common/static/ui/js/tag_chip.js',
      'workspace/common/static/ui/js/latest_only.js',
      'workspace/common/static/ui/js/attachment_input.js',
      'workspace/projects/ui/static/projects/ui/js/board.js',
      'workspace/projects/ui/static/projects/ui/js/settings.js',
    ],
    {
      ...CUSTOM_ELEMENT_STUBS,
      URL,
      URLSearchParams,
      setTimeout,
      sidebarPreference: sidebarPreferenceStub(),
      getCSRFToken: () => 'test-token',
      // localtime.js, loaded by base.html: the day in the configured zone.
      userTzDayKey: (d) => d.toISOString().slice(0, 10),
      getUserLocale: () => 'en',
      ...extraGlobals,
    }
  );
}

function generalWithFetch(fetchImpl) {
  return settingsWith({ fetch: fetchImpl }).projectSettingsGeneral({
    apiBase: '/api/v1/projects/p1',
  });
}

// The settings partial embeds Project.DONE_RETENTION_PRESETS.
const PRESETS = [1, 7, 14, 30, 90];

function generalWithData(data) {
  const embedded = {
    'project-settings-data': data,
    'retention-presets-data': PRESETS,
  };
  return settingsWith({
    document: {
      ...CUSTOM_ELEMENT_STUBS.document,
      getElementById: (id) => ({ textContent: JSON.stringify(embedded[id]) }),
    },
  }).projectSettingsGeneral({ apiBase: '/api/v1/projects/p1' });
}

test('projectSettingsGeneral.init maps a null retention to the empty preset', () => {
  const c = generalWithData({
    name: 'P', description: '', key: 'P1', done_retention_days: null,
  });
  c.init();
  assert.equal(c.doneRetentionDays, '');
});

test('projectSettingsGeneral.init reads the stored retention as a string', () => {
  const c = generalWithData({
    name: 'P', description: '', key: 'P1', done_retention_days: 14,
  });
  c.init();
  assert.equal(c.doneRetentionDays, '14');
});

test('retentionSliderIndex maps always-visible to the last stop', () => {
  const { retentionSliderIndex } = ctx().projectSettingsHelpers;
  assert.equal(retentionSliderIndex('', PRESETS), 5);
  assert.equal(retentionSliderIndex(null, PRESETS), 5);
});

test('retentionSliderIndex maps a preset to its stop', () => {
  const { retentionSliderIndex } = ctx().projectSettingsHelpers;
  assert.equal(retentionSliderIndex('1', PRESETS), 0);
  assert.equal(retentionSliderIndex('7', PRESETS), 1);
  assert.equal(retentionSliderIndex('90', PRESETS), 4);
});

test('retentionSliderIndex snaps an API-set value to the nearest stop', () => {
  const { retentionSliderIndex } = ctx().projectSettingsHelpers;
  assert.equal(retentionSliderIndex('21', PRESETS), 2);
  assert.equal(retentionSliderIndex('365', PRESETS), 4);
});

test('retentionDaysFromIndex maps stops back to day strings', () => {
  const { retentionDaysFromIndex } = ctx().projectSettingsHelpers;
  assert.equal(retentionDaysFromIndex('0', PRESETS), '1');
  assert.equal(retentionDaysFromIndex(3, PRESETS), '30');
  assert.equal(retentionDaysFromIndex(5, PRESETS), '');
});

test('projectSettingsGeneral.setRetentionIndex drives the canonical value', () => {
  const c = generalWithFetch(async () => ({ ok: true }));
  c.retentionPresets = PRESETS;
  c.setRetentionIndex(1);
  assert.equal(c.doneRetentionDays, '7');
  c.setRetentionIndex('5');
  assert.equal(c.doneRetentionDays, '');
});

test('projectSettingsGeneral.retentionSliderLabel describes the current stop', () => {
  const c = generalWithFetch(async () => ({ ok: true }));
  c.doneRetentionDays = '1';
  assert.equal(c.retentionSliderLabel(), '1 day');
  c.doneRetentionDays = '30';
  assert.equal(c.retentionSliderLabel(), '30 days');
  c.doneRetentionDays = '';
  assert.equal(c.retentionSliderLabel(), 'Always');
});

test('projectSettingsGeneral.save sends the retention as a number', async () => {
  let captured = null;
  const c = generalWithFetch(async (url, options) => {
    captured = { url, options };
    return { ok: true };
  });
  c.name = 'P';
  c.key = 'P1';
  c.doneRetentionDays = '30';
  await c.save();
  assert.equal(JSON.parse(captured.options.body).done_retention_days, 30);
});

test('projectSettingsGeneral.save sends null for the always-visible preset', async () => {
  let captured = null;
  const c = generalWithFetch(async (url, options) => {
    captured = { url, options };
    return { ok: true };
  });
  c.name = 'P';
  c.key = 'P1';
  c.doneRetentionDays = '';
  await c.save();
  const body = JSON.parse(captured.options.body);
  assert.ok('done_retention_days' in body);
  assert.strictEqual(body.done_retention_days, null);
});

test('projectSettingsGeneral.init reads the estimate unit', () => {
  const c = generalWithData({
    name: 'P', description: '', key: 'P1', done_retention_days: null,
    estimate_unit: 'hours',
  });
  c.init();
  assert.equal(c.estimateUnit, 'hours');
});

test('projectSettingsGeneral.init maps a missing estimate unit to disabled', () => {
  const c = generalWithData({
    name: 'P', description: '', key: 'P1', done_retention_days: null,
  });
  c.init();
  assert.equal(c.estimateUnit, '');
});

test('projectSettingsGeneral.save sends the estimate unit', async () => {
  let captured = null;
  const c = generalWithFetch(async (url, options) => {
    captured = { url, options };
    return { ok: true };
  });
  c.name = 'P';
  c.key = 'P1';
  c.estimateUnit = 'points';
  await c.save();
  assert.equal(JSON.parse(captured.options.body).estimate_unit, 'points');
});

// Alpine treats destroy() as a lifecycle hook and auto-invokes it when the
// element leaves the DOM (e.g. an alpine-ajax view swap). An action named
// destroy() therefore fires on navigation - the delete-project dialog used
// to pop up when leaving the settings page.
test('projectSettingsDanger does not expose a destroy() lifecycle collision', () => {
  const c = ctx().projectSettingsDanger({ apiBase: '/x', projectName: 'P' });
  assert.equal(typeof c.destroy, 'undefined');
  assert.equal(typeof c.deleteProject, 'function');
});

function groupAccess(fetchImpl) {
  return settingsWith({ fetch: fetchImpl }).projectGroupAccess({
    apiBase: '/api/v1/projects/p1',
  });
}

test('projectGroupAccess.addGroup PATCHes the extended id list and appends', async () => {
  let captured = null;
  const c = groupAccess(async (url, options) => {
    // The PATCH; the GET that refills the assignee pickers follows it.
    if (options && options.method === 'PATCH') captured = { url, options };
    return { ok: true };
  });
  c.items = [{ id: 1, name: 'devs' }];
  await c.addGroup({ id: 2, name: 'design' });
  assert.equal(captured.url, '/api/v1/projects/p1');
  assert.equal(captured.options.method, 'PATCH');
  assert.deepEqual(JSON.parse(captured.options.body).groups, [1, 2]);
  assert.deepEqual(c.items.map((g) => g.name), ['devs', 'design']);
  assert.equal(c.saved, true);
});

test('projectGroupAccess.addGroup skips groups that are already attached', async () => {
  let called = false;
  const c = groupAccess(async () => {
    called = true;
    return { ok: true };
  });
  c.items = [{ id: 1, name: 'devs' }];
  await c.addGroup({ id: '1', name: 'devs' });
  assert.equal(called, false);
  assert.equal(c.items.length, 1);
});

test('projectGroupAccess.removeGroup PATCHes the reduced id list', async () => {
  let captured = null;
  const c = groupAccess(async (url, options) => {
    // The PATCH; the GET that refills the assignee pickers follows it.
    if (options && options.method === 'PATCH') captured = { url, options };
    return { ok: true };
  });
  c.items = [
    { id: 1, name: 'devs' },
    { id: 2, name: 'design' },
  ];
  await c.removeGroup({ id: 1, name: 'devs' });
  assert.deepEqual(JSON.parse(captured.options.body).groups, [2]);
  assert.deepEqual(c.items.map((g) => g.name), ['design']);
});

test('projectGroupAccess.save surfaces the server field error and keeps items', async () => {
  const c = groupAccess(async () => ({
    ok: false,
    json: async () => ({ groups: ['Personal projects cannot be attached to groups.'] }),
  }));
  c.items = [{ id: 1, name: 'devs' }];
  await c.addGroup({ id: 2, name: 'design' });
  assert.equal(c.error, 'Personal projects cannot be attached to groups.');
  assert.equal(c.saved, false);
  assert.equal(c.busy, false);
  assert.deepEqual(c.items.map((g) => g.name), ['devs']);
});

test('projectGroupAccess.addGroup is a no-op while a save is in flight', async () => {
  let called = 0;
  const c = groupAccess(async () => {
    called++;
    return { ok: true };
  });
  c.items = [{ id: 1, name: 'devs' }];
  c.busy = true;
  await c.addGroup({ id: 2, name: 'design' });
  assert.equal(called, 0);
  assert.deepEqual(c.items.map((g) => g.id), [1]);
});

test('projectGroupAccess.removeGroup is a no-op while a save is in flight', async () => {
  let called = 0;
  const c = groupAccess(async () => {
    called++;
    return { ok: true };
  });
  c.items = [{ id: 1, name: 'devs' }];
  c.busy = true;
  await c.removeGroup({ id: 1, name: 'devs' });
  assert.equal(called, 0);
  assert.deepEqual(c.items.map((g) => g.id), [1]);
});

test('projectGroupAccess.selectableGroups excludes attached groups', () => {
  const c = groupAccess(async () => ({ ok: true }));
  c.items = [{ id: 1, name: 'devs' }];
  c.available = [
    { id: 1, name: 'devs' },
    { id: 2, name: 'design' },
  ];
  assert.deepEqual(
    Array.from(c.selectableGroups()).map((g) => g.name),
    ['design']
  );
});

test('projectMembers.memberName prefers the full name over the username', () => {
  const c = ctx().projectMembers({ apiBase: '/x' });
  const named = { user: { username: 'ada', first_name: 'Ada', last_name: 'Lovelace' } };
  const half = { user: { username: 'grace', first_name: 'Grace', last_name: '' } };
  const bare = { user: { username: 'alan', first_name: '', last_name: '' } };
  assert.equal(c.memberName(named), 'Ada Lovelace');
  assert.equal(c.memberName(half), 'Grace');
  assert.equal(c.memberName(bare), 'alan');
});

test('projectMembers addresses a member without its project', async () => {
  const c = settingsWith({
    AppDialog: { confirm: async () => true },
  }).projectMembers({ apiBase: '/api/v1/projects/p1' });
  const member = { uuid: 'm1', user: { id: 7, username: 'alice' }, role: 'member' };
  c.items = [member];
  c.syncBoardMembers = async () => {};
  const calls = [];
  c.request = async (url, options) => {
    calls.push(options.method + ' ' + url);
    return { json: async () => ({ role: 'admin' }) };
  };
  await c.changeRole(member, 'admin');
  await c.removeMember(member);
  assert.deepStrictEqual(Array.from(calls), [
    'PATCH /api/v1/projects/members/m1',
    'DELETE /api/v1/projects/members/m1',
  ]);
  assert.equal(c.items.length, 0);
});

test('projectSettingsDanger archives and unarchives through the project itself', async () => {
  const calls = [];
  const c = settingsWith({
    fetch: async (url, options) => {
      calls.push([options.method, url, JSON.parse(options.body)]);
      return { ok: true };
    },
    location: { reload() {} },
  }).projectSettingsDanger({ apiBase: '/api/v1/projects/p1', projectName: 'P' });
  await c.archive('archive');
  await c.archive('unarchive');
  assert.deepStrictEqual(JSON.parse(JSON.stringify(calls)), [
    ['PATCH', '/api/v1/projects/p1', { is_archived: true }],
    ['PATCH', '/api/v1/projects/p1', { is_archived: false }],
  ]);
});

test('projectColumns.onColumnDrop sends the full order as uuids', async () => {
  const c = ctx().projectColumns({ apiBase: '/api/v1/projects/p1' });
  c.columns = COLUMNS.map((column) => ({ ...column }));
  c.syncBoardStatuses = () => {};
  let sent = null;
  c.request = async (url, options) => {
    sent = [url, JSON.parse(options.body)];
  };
  c.draggingColumn = 'd';
  await c.onColumnDrop({}, 'a');
  assert.deepStrictEqual(sent, [
    '/api/v1/projects/p1/statuses/reorder',
    { uuids: ['d', 'a', 'b', 'c'] },
  ]);
});

test('projectMembers.addMember skips users that are already members', async () => {
  const c = ctx().projectMembers({ apiBase: '/x' });
  c.items = [{ uuid: 'm1', user: { id: 7, username: 'alice' }, role: 'member' }];
  let called = false;
  c.request = async () => { called = true; };
  await c.addMember({ id: '7', username: 'alice' });
  assert.equal(called, false);
});

test('projectLabels.saveEdit is a no-op when editing was cancelled', async () => {
  const c = ctx().projectLabels({ apiBase: '/x' });
  c.editing = null;
  c.editName = 'Nope';
  let called = false;
  c.request = async () => { called = true; };
  await c.saveEdit({ uuid: 'l1', name: 'bug' });
  assert.equal(called, false);
});

test('projectColumns.saveEdit trims the name before saving', async () => {
  const c = ctx().projectColumns({ apiBase: '/x' });
  const column = { uuid: 'a', name: 'To do' };
  c.editing = 'a';
  c.editName = '  Doing  ';
  let body = null;
  c.request = async (url, options) => { body = JSON.parse(options.body); };
  await c.saveEdit(column);
  assert.equal(body.name, 'Doing');
  assert.equal(column.name, 'Doing');
});

test('projectColumns.saveEdit treats a whitespace-padded same name as unchanged', async () => {
  const c = ctx().projectColumns({ apiBase: '/x' });
  const column = { uuid: 'a', name: 'To do' };
  c.editing = 'a';
  c.editName = ' To do ';
  let called = false;
  c.request = async () => { called = true; };
  await c.saveEdit(column);
  assert.equal(called, false);
  assert.equal(c.editing, null);
});

test('projectEpics.saveEdit is a no-op when editing was cancelled', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  c.editing = null;
  c.editName = 'Nope';
  let called = false;
  c.request = async () => { called = true; };
  await c.saveEdit({ uuid: 'e1', name: 'Launch' });
  assert.equal(called, false);
});

test('projectEpics.toggleClosed flips the flag through the API', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  const calls = [];
  c.request = async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    return { json: async () => ({}) };
  };
  c.epics = [];
  c.loaded = true;
  const epic = { uuid: 'e1', name: 'Launch', color: '', is_closed: false, target_date: null };
  c.items = [epic];
  await c.toggleClosed(epic);
  assert.deepStrictEqual(calls[0], ['/api/v1/projects/epics/e1', { is_closed: true }]);
  assert.equal(epic.is_closed, true);
  assert.deepStrictEqual({ ...c.epics[0] }, {
    uuid: 'e1',
    name: 'Launch',
    color: '',
    is_closed: true,
    target_date: null,
  });
});

test('projectEpics.progressPercent divides safely', () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  assert.equal(c.progressPercent({ task_count: 0, done_task_count: 0 }), 0);
  assert.equal(c.progressPercent({ task_count: 8, done_task_count: 2 }), 25);
  assert.equal(c.progressPercent({ task_count: 3, done_task_count: 3 }), 100);
});

test('projectEpics.saveDescEdit skips the API on an unchanged description', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  let called = false;
  c.request = async () => { called = true; };
  const epic = { uuid: 'e1', description: 'Ship v1' };
  c.startDescEdit(epic);
  c.descDraft = ' Ship v1 ';
  await c.saveDescEdit(epic);
  assert.equal(called, false);
  c.startDescEdit(epic);
  c.descDraft = 'Ship v2';
  await c.saveDescEdit(epic);
  assert.equal(called, true);
  assert.equal(epic.description, 'Ship v2');
});

test('projectEpics.saveDescEdit keeps the editor and draft on failure', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  c.request = async () => { throw new Error('boom'); };
  const epic = { uuid: 'e1', description: 'Ship v1' };
  c.startDescEdit(epic);
  c.descDraft = 'Ship v2';
  await c.saveDescEdit(epic);
  assert.equal(c.editingDesc, 'e1');
  assert.equal(c.descDraft, 'Ship v2');
  assert.equal(epic.description, 'Ship v1');
});

test('projectEpics.visibleEpics filters by search and open state', () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  c.items = [
    { uuid: 'e1', name: 'Mobile launch', is_closed: false },
    { uuid: 'e2', name: 'Performance', is_closed: false },
    { uuid: 'e3', name: 'Old mobile era', is_closed: true },
  ];
  assert.equal(c.visibleEpics().length, 3);
  c.openOnly = true;
  assert.deepStrictEqual(
    Array.from(c.visibleEpics()).map((e) => e.uuid),
    ['e1', 'e2']
  );
  c.query = '  MOBILE ';
  assert.deepStrictEqual(
    Array.from(c.visibleEpics()).map((e) => e.uuid),
    ['e1']
  );
  c.openOnly = false;
  assert.deepStrictEqual(
    Array.from(c.visibleEpics()).map((e) => e.uuid),
    ['e1', 'e3']
  );
  c.query = 'nothing';
  assert.equal(c.visibleEpics().length, 0);
});

test('projectSprints.visibleSprints hides closed by default, search spans all', () => {
  const c = ctx().projectSprints({ apiBase: '/x' });
  c.items = [
    { uuid: 's1', name: 'Sprint 1', state: 'closed' },
    { uuid: 's2', name: 'Sprint 2', state: 'active' },
    { uuid: 's3', name: 'Polish pass', state: 'planned' },
  ];
  // hideClosed is on by default.
  assert.deepStrictEqual(
    Array.from(c.visibleSprints()).map((s) => s.uuid),
    ['s2', 's3']
  );
  c.hideClosed = false;
  assert.equal(c.visibleSprints().length, 3);
  // A query searches the whole list, closed included, toggle regardless.
  c.hideClosed = true;
  c.query = '  SPRINT ';
  assert.deepStrictEqual(
    Array.from(c.visibleSprints()).map((s) => s.uuid),
    ['s1', 's2']
  );
});

test('nextSprintName increments the last sprint trailing number', () => {
  const { nextSprintName } = ctx().projectSettingsHelpers;
  assert.equal(
    nextSprintName([{ name: 'Sprint 6' }, { name: 'Sprint 7' }]),
    'Sprint 8'
  );
  assert.equal(nextSprintName([{ name: '2026-S3' }]), '2026-S4');
  // Zero padding is part of the pattern and survives the increment.
  assert.equal(nextSprintName([{ name: 'Sprint 09' }]), 'Sprint 10');
  assert.equal(nextSprintName([{ name: 'S-007' }]), 'S-008');
});

test('nextSprintName skips names already taken', () => {
  const { nextSprintName } = ctx().projectSettingsHelpers;
  // The most recent sprint is "Sprint 3", but 4 and 5 already exist
  // (renames can leave the sequence out of creation order).
  assert.equal(
    nextSprintName([{ name: 'Sprint 4' }, { name: 'Sprint 5' }, { name: 'Sprint 3' }]),
    'Sprint 6'
  );
});

test('nextSprintName falls back to Sprint <count+1> without a trailing number', () => {
  const { nextSprintName } = ctx().projectSettingsHelpers;
  assert.equal(nextSprintName([]), 'Sprint 1');
  assert.equal(
    nextSprintName([{ name: 'Kickoff' }, { name: 'Polish pass' }]),
    'Sprint 3'
  );
  // The fallback also dodges collisions.
  assert.equal(
    nextSprintName([{ name: 'Sprint 2' }, { name: 'Kickoff' }]),
    'Sprint 3'
  );
});

test('suggestSprintDates chains after the active sprint, reusing its length', () => {
  const { suggestSprintDates } = ctx().projectSettingsHelpers;
  const sprints = [
    { name: 'Sprint 1', state: 'closed', start_date: '2026-07-01', end_date: '2026-07-08' },
    { name: 'Sprint 2', state: 'active', start_date: '2026-08-10', end_date: '2026-08-20' },
  ];
  assert.deepStrictEqual({ ...suggestSprintDates(sprints, '2026-08-23') }, {
    start_date: '2026-08-20',
    end_date: '2026-08-30',
  });
});

test('suggestSprintDates defaults to today and two weeks', () => {
  const { suggestSprintDates } = ctx().projectSettingsHelpers;
  assert.deepStrictEqual({ ...suggestSprintDates([], '2026-08-23') }, {
    start_date: '2026-08-23',
    end_date: '2026-09-06',
  });
  // Month/year rollover goes through real date arithmetic.
  assert.deepStrictEqual({ ...suggestSprintDates([], '2026-12-28') }, {
    start_date: '2026-12-28',
    end_date: '2027-01-11',
  });
});

test('projectSprints.toggleAdd starts the suggestion on the configured timezone day', () => {
  // The browser may sit in another zone than the user's setting.
  const c = settingsWith({ userTzDayKey: () => '2026-03-02' }).projectSprints({ apiBase: '/x' });
  c.items = [];
  c.toggleAdd();
  assert.equal(c.addForm.start_date, '2026-03-02');
});

test('projectSprints.toggleAdd prefills the add form and clears on reopen', () => {
  const c = ctx().projectSprints({ apiBase: '/x' });
  c.items = [
    { uuid: 's1', name: 'Sprint 1', state: 'closed', start_date: null, end_date: null },
    { uuid: 's2', name: 'Sprint 2', state: 'active', start_date: null, end_date: null },
  ];
  c.toggleAdd();
  assert.equal(c.adding, true);
  assert.equal(c.addForm.name, 'Sprint 3');
  assert.match(c.addForm.start_date, /^\d{4}-\d{2}-\d{2}$/);
  assert.match(c.addForm.end_date, /^\d{4}-\d{2}-\d{2}$/);
  // Second press closes without touching the drafted values.
  c.addForm.name = 'My own name';
  c.toggleAdd();
  assert.equal(c.adding, false);
  assert.equal(c.addForm.name, 'My own name');
  // Reopening recomputes the suggestion from scratch.
  c.toggleAdd();
  assert.equal(c.addForm.name, 'Sprint 3');
  assert.equal(c.addForm.goal, '');
});

test('projectSprints.openAdd suggests from the list read on opening the dialog', async () => {
  const running = {
    uuid: 's1', name: 'Sprint 1', state: 'active', start_date: '2026-03-01', end_date: '2026-03-15',
  };
  const answers = [];
  const c = settingsWith({
    userTzDayKey: () => '2026-03-05',
    fetch: () => new Promise((resolve) => answers.push(resolve)),
  }).projectSprints({ apiBase: '/x' });
  c.items = [running];

  // What the board does: it says the dialog opened, then asks for the form.
  c.load();
  const opened = c.openAdd();
  answers[0]({ ok: true, json: async () => [{ ...running, state: 'closed' }] });
  await opened;

  assert.equal(c.adding, true);
  assert.equal(c.addForm.start_date, '2026-03-05');
});

test('projectSprints.openAdd leaves closed a form cancelled before the list came', async () => {
  let answer;
  const c = settingsWith({
    fetch: () => new Promise((resolve) => { answer = resolve; }),
  }).projectSprints({ apiBase: '/x' });
  c.load();
  const opened = c.openAdd();
  c.toggleAdd();
  c.adding = false; // what the form's Cancel does
  answer({ ok: true, json: async () => [] });
  await opened;
  assert.equal(c.adding, false);
});

test('projectSprints.openAdd still opens when the list cannot be read', async () => {
  const c = settingsWith({
    fetch: () => Promise.reject(new Error('offline')),
  }).projectSprints({ apiBase: '/x' });
  c.load();
  await c.openAdd();
  assert.equal(c.adding, true);
  assert.equal(c.addForm.name, 'Sprint 1');
});

function boardModelWith({ confirmResult = true, fetchImpl, current = 'kanban', writable = true } = {}) {
  const calls = { fetch: [], confirm: [], reloaded: 0 };
  const c = settingsWith({
    AppDialog: {
      confirm: (options) => {
        calls.confirm.push(options);
        return Promise.resolve(confirmResult);
      },
    },
    fetch: fetchImpl || ((url, options) => {
      calls.fetch.push({ url, options });
      return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
    }),
    location: { reload: () => { calls.reloaded += 1; } },
  }).projectBoardModel({ apiBase: '/api/v1/projects/p1', current, writable });
  return { c, calls };
}

test('projectBoardModel.convertTo confirms then posts the target type', async () => {
  const { c, calls } = boardModelWith();
  await c.convertTo('scrum');
  assert.equal(calls.confirm.length, 1);
  assert.match(calls.confirm[0].message, /new running sprint/);
  assert.equal(calls.fetch.length, 1);
  assert.equal(calls.fetch[0].url, '/api/v1/projects/p1/convert');
  assert.equal(calls.fetch[0].options.method, 'POST');
  assert.deepStrictEqual(JSON.parse(calls.fetch[0].options.body), { type: 'scrum' });
  assert.equal(calls.reloaded, 1);
});

test('projectBoardModel.convertTo does nothing when the dialog is dismissed', async () => {
  const { c, calls } = boardModelWith({ confirmResult: false });
  await c.convertTo('scrum');
  assert.equal(calls.fetch.length, 0);
  assert.equal(c.busy, false);
});

test('projectBoardModel.convertTo skips the current type and a read-only project', async () => {
  const { c, calls } = boardModelWith();
  await c.convertTo('kanban');
  const readOnly = boardModelWith({ writable: false });
  await readOnly.c.convertTo('scrum');
  assert.equal(calls.confirm.length, 0);
  assert.equal(readOnly.calls.confirm.length, 0);
});

test('projectBoardModel.convertTo surfaces the API error and stays usable', async () => {
  const { c } = boardModelWith({
    fetchImpl: () =>
      Promise.resolve({
        ok: false,
        json: () => Promise.resolve({ detail: 'Personal projects cannot change type.' }),
      }),
  });
  await c.convertTo('scrum');
  assert.equal(c.error, 'Personal projects cannot change type.');
  assert.equal(c.busy, false);
});

test('projectEpics.setTargetDate patches and syncs, clears on empty', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  const calls = [];
  c.request = async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    return { json: async () => ({}) };
  };
  c.epics = [];
  c.loaded = true;
  const epic = { uuid: 'e1', name: 'Launch', target_date: '2026-10-01', is_closed: false };
  c.items = [epic];
  await c.setTargetDate(epic, { value: '2026-10-01' });
  assert.equal(calls.length, 0);
  await c.setTargetDate(epic, { value: '2026-10-15' });
  assert.deepStrictEqual(calls[0], ['/api/v1/projects/epics/e1', { target_date: '2026-10-15' }]);
  assert.equal(epic.target_date, '2026-10-15');
  assert.equal(c.epics[0].target_date, '2026-10-15');
  await c.setTargetDate(epic, { value: '' });
  assert.deepStrictEqual(calls[1], ['/api/v1/projects/epics/e1', { target_date: null }]);
  assert.equal(epic.target_date, null);
});

test('projectEpics.sortEpics puts dated epics first by date then name', () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  c.items = [
    { uuid: 'e1', name: 'Zeta', target_date: null },
    { uuid: 'e2', name: 'Beta', target_date: '2026-11-01' },
    { uuid: 'e3', name: 'Alpha', target_date: '2026-11-01' },
    { uuid: 'e4', name: 'Alpha undated', target_date: null },
    { uuid: 'e5', name: 'Gamma', target_date: '2026-10-01' },
  ];
  c.sortEpics();
  assert.deepStrictEqual(
    c.items.map((e) => e.uuid),
    ['e5', 'e3', 'e2', 'e4', 'e1']
  );
});

test('projectEpics.setTargetDate re-sorts the list', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  c.request = async () => ({ json: async () => ({}) });
  c.epics = [];
  const alpha = { uuid: 'e1', name: 'Alpha', target_date: null, is_closed: false };
  const beta = { uuid: 'e2', name: 'Beta', target_date: '2026-11-01', is_closed: false };
  // Deliberately out of sort order before the change: alpha is undated so
  // it belongs after beta, and dating it earlier than beta should move it
  // back to the front - proving setTargetDate actually re-sorts rather
  // than leaving the array's insertion order alone.
  c.items = [beta, alpha];
  await c.setTargetDate(alpha, { value: '2026-10-01' });
  assert.deepStrictEqual(
    c.items.map((e) => e.uuid),
    ['e1', 'e2']
  );
});

function loadedGeneral(fetchImpl) {
  const data = { name: 'P', description: '', key: 'P1', done_retention_days: null };
  const c = settingsWith({
    fetch: fetchImpl,
    document: {
      ...CUSTOM_ELEMENT_STUBS.document,
      getElementById: () => ({ textContent: JSON.stringify(data) }),
    },
  }).projectSettingsGeneral({ apiBase: '/api/v1/projects/p1' });
  c.init();
  return c;
}

test('projectSettingsGeneral.hasDraft follows the unsaved changes', async () => {
  const c = loadedGeneral(async () => ({ ok: true }));
  assert.equal(c.hasDraft(), false);
  c.name = 'Renamed';
  assert.equal(c.hasDraft(), true);
  await c.save();
  assert.equal(c.hasDraft(), false);
});

test('projectSettingsGeneral.hasDraft survives a failed save', async () => {
  const c = loadedGeneral(async () => ({ ok: false, json: async () => ({}) }));
  c.name = 'Renamed';
  await c.save();
  assert.equal(c.hasDraft(), true);
  assert.equal(c.error, 'Could not save.');
});

test('projectSettingsGeneral.save shows whichever value the server refused', async () => {
  const c = loadedGeneral(async () => ({
    ok: false,
    json: async () => ({ estimate_unit: ['"days" is not a valid choice.'] }),
  }));
  await c.save();
  assert.equal(c.error, '"days" is not a valid choice.');
});

function danger(fetchImpl) {
  return settingsWith({
    fetch: fetchImpl,
    location: { reload() {}, href: '' },
    AppDialog: { confirm: async () => true },
  }).projectSettingsDanger({ apiBase: '/api/v1/projects/p1', projectName: 'P' });
}

test('projectSettingsDanger shows why archiving was refused', async () => {
  const c = danger(async () => ({
    ok: false,
    json: async () => ({ detail: 'You do not have permission to perform this action.' }),
  }));
  await c.archive('archive');
  assert.equal(c.error, 'You do not have permission to perform this action.');
  assert.equal(c.busy, false);
});

test('projectSettingsDanger keeps its own words when the refusal says nothing', async () => {
  const c = danger(async () => ({ ok: false, json: async () => ({}) }));
  await c.archive('unarchive');
  assert.equal(c.error, 'Could not unarchive the project.');
  await c.archive('archive');
  assert.equal(c.error, 'Could not archive the project.');
  await c.deleteProject();
  assert.equal(c.error, 'Could not delete the project.');
});

test('projectSettingsDanger shows why deleting the project was refused', async () => {
  const c = danger(async () => ({
    ok: false,
    json: async () => ({ detail: 'Only an admin can delete the project.' }),
  }));
  await c.deleteProject();
  assert.equal(c.error, 'Only an admin can delete the project.');
  assert.equal(c.busy, false);
});

test('column, label and epic editors report the text being typed', () => {
  const s = ctx();
  for (const make of [s.projectColumns, s.projectLabels, s.projectEpics]) {
    const c = make({ apiBase: '/x' });
    assert.equal(c.hasDraft(), false);
    c.addForm.name = 'Typed then closed';
    assert.equal(c.hasDraft(), false);
    c.adding = true;
    assert.equal(c.hasDraft(), true);
    c.adding = false;
    c.editing = 'a';
    assert.equal(c.hasDraft(), true);
  }
});

test('an epic description being typed is a draft', () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  c.editingDesc = 'e1';
  assert.equal(c.hasDraft(), true);
  c.editingDesc = null;
  c.adding = true;
  c.addForm.description = 'Why this epic';
  assert.equal(c.hasDraft(), true);
});

// A user who reaches the project through a group stays assignable when the
// member list changes: the pickers are refilled from the server's list of
// project users, not rebuilt from the explicit members.
const PROJECT_USERS = [
  { id: '7', username: 'alice' },
  { id: '8', username: 'bob' },
  { id: '9', username: 'grace' },
];

function settingsServing(projectUsers) {
  const requests = [];
  const loaded = settingsWith({
    fetch: async (url, options) => {
      requests.push([(options && options.method) || 'GET', url]);
      if (url === '/x/users') return { ok: true, json: async () => projectUsers };
      if (url === '/x/members') return { ok: true, json: async () => ({ uuid: 'm2', user: 8, username: 'bob', role: 'member' }) };
      return { ok: true, json: async () => ({}) };
    },
    AppDialog: { confirm: async () => true },
  });
  return { loaded, requests };
}

test('adding a member keeps the users a group gives access to', async () => {
  const { loaded } = settingsServing(PROJECT_USERS);
  const c = loaded.projectMembers({ apiBase: '/x' });
  c.items = [{ uuid: 'm1', user: 7, username: 'alice', role: 'admin' }];

  await c.addMember({ id: 8, username: 'bob' });

  assert.deepEqual(Array.from(c.members).map((u) => u.username), ['alice', 'bob', 'grace']);
});

test('removing a member keeps the users a group gives access to', async () => {
  const { loaded } = settingsServing(PROJECT_USERS.slice(0, 1).concat(PROJECT_USERS.slice(2)));
  const c = loaded.projectMembers({ apiBase: '/x' });
  c.items = [
    { uuid: 'm1', user: 7, username: 'alice', role: 'admin' },
    { uuid: 'm2', user: 8, username: 'bob', role: 'member' },
  ];

  await c.removeMember(c.items[1]);

  assert.deepEqual(Array.from(c.members).map((u) => u.username), ['alice', 'grace']);
});

test('attaching a group refills the assignee pickers', async () => {
  const { loaded, requests } = settingsServing(PROJECT_USERS);
  const c = loaded.projectGroupAccess({ apiBase: '/x' });
  c.items = [];

  await c.addGroup({ id: 3, name: 'devs' });
  await new Promise((resolve) => setImmediate(resolve));

  assert.ok(requests.some(([method, url]) => method === 'GET' && url === '/x/users'));
  assert.deepEqual(Array.from(c.members).map((u) => u.username), ['alice', 'bob', 'grace']);
});

test('projectSprints.load asks the server again each time', async () => {
  let served = [{ uuid: 's1', name: 'Sprint 1', state: 'planned' }];
  const loaded = settingsWith({
    fetch: async () => ({ ok: true, json: async () => served }),
  });
  const c = loaded.projectSprints({ apiBase: '/x' });
  await c.init();
  served = [{ uuid: 's1', name: 'Sprint 1', state: 'active' }];

  await c.load();

  assert.equal(c.items[0].state, 'active');
});

// Each section's request() surfaces what the server said, whichever value it
// refused, then a generic text.
function refusing(body) {
  return settingsWith({
    fetch: async () => ({ ok: false, json: async () => body }),
  });
}

async function refusalMessage(loaded, factory) {
  const c = loaded[factory]({ apiBase: '/x' });
  await assert.rejects(c.request('/x/anything', {}), (error) => {
    assert.equal(c.busy, false);
    c.message = error.message;
    return true;
  });
  return c.message;
}

const SECTIONS = [
  'projectColumns',
  'projectLabels',
  'projectEpics',
  'projectSprints',
  'projectMembers',
];

for (const factory of SECTIONS) {
  test(`${factory}.request prefers detail over field errors`, async () => {
    const loaded = refusing({ detail: 'Nope.', name: ['Taken.'] });
    assert.equal(await refusalMessage(loaded, factory), 'Nope.');
  });

  for (const field of ['name', 'target_date', 'end_date', 'color', 'user']) {
    test(`${factory}.request on a ${field} error`, async () => {
      const loaded = refusing({ [field]: [`Bad ${field}.`] });
      assert.equal(await refusalMessage(loaded, factory), `Bad ${field}.`);
    });
  }

  test(`${factory}.request on a body that says nothing`, async () => {
    const loaded = refusing({});
    assert.equal(await refusalMessage(loaded, factory), 'Request failed.');
  });

  test(`${factory}.request on an unreadable body`, async () => {
    const loaded = settingsWith({
      fetch: async () => ({ ok: false, json: async () => { throw new Error('html'); } }),
    });
    assert.equal(await refusalMessage(loaded, factory), 'Request failed.');
  });
}

test('a refused target date gives the input its stored date back', async () => {
  for (const stored of ['2026-10-01', null]) {
    const c = ctx().projectEpics({ apiBase: '/x' });
    c.request = async () => { throw new Error('This project is archived.'); };
    const epic = { uuid: 'e1', name: 'Launch', target_date: stored };
    const input = { value: '2026-10-15' };
    await c.setTargetDate(epic, input);
    assert.equal(input.value, stored || '');
    assert.equal(epic.target_date, stored);
    assert.equal(c.error, 'This project is archived.');
  }
});

test('a refused target date leaves alone a date typed since', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  const input = { value: '2026-10-15' };
  c.request = async () => {
    input.value = '2026-11-20';
    throw new Error('boom');
  };
  await c.setTargetDate({ uuid: 'e1', target_date: null }, input);
  assert.equal(input.value, '2026-11-20');
});

test('a column change hands its colour to the board', async () => {
  const c = ctx().projectColumns({ apiBase: '/x' });
  const column = { uuid: 'a', name: 'To do', category: 'active', color: '#111111' };
  c.columns = [column];
  c.request = async () => {};
  c.syncBoardStatuses();
  assert.equal(c.statuses[0].color, '#111111');
  await c.setColor(column, '#222222');
  assert.deepStrictEqual({ ...c.statuses[0] }, {
    uuid: 'a', name: 'To do', category: 'active', color: '#222222',
  });
});

// [component, the board's list it feeds, its add, the message of a failed load]
const LOADED_SECTIONS = [
  ['projectLabels', 'labels', 'addLabel', 'Could not load labels.'],
  ['projectEpics', 'epics', 'addEpic', 'Could not load epics.'],
];

for (const [component, list, add, failure] of LOADED_SECTIONS) {
  const old = { uuid: 'x1', name: 'Old', color: '', target_date: null, is_closed: false };
  const created = { ...old, uuid: 'x2', name: 'New' };

  const section = async (gets) => {
    const c = settingsWith({
      fetch: async (url, options) =>
        options
          ? { ok: true, json: async () => created }
          : gets.shift() || { ok: false, status: 500, json: async () => ({}) },
    })[component]({ apiBase: '/x' });
    c[list] = [old];
    await c.init();
    return c;
  };

  test(`${component} says its list could not be loaded, and reads it again on an add`, async () => {
    const c = await section([
      { ok: false, status: 500, json: async () => ({}) },
      { ok: true, json: async () => [old, created] },
    ]);
    assert.equal(c.error, failure);
    assert.equal(c.loaded, false);
    await c[add]();
    assert.equal(c.error, '');
    assert.deepStrictEqual(Array.from(c[list], (row) => row.uuid).sort(), ['x1', 'x2']);
  });

  test(`${component} never replaces the board's list with rows it did not load`, async () => {
    const c = await section([]);
    await c[add]();
    assert.equal(c.error, failure);
    assert.deepStrictEqual(Array.from(c[list], (row) => row.uuid), ['x1']);
  });
}

// [component, what holds the open editor, its opening, its save, the row's field, the draft]
const INLINE_EDITORS = [
  ['projectColumns', 'editing', 'startEdit', 'saveEdit', 'name', 'editName'],
  ['projectLabels', 'editing', 'startEdit', 'saveEdit', 'name', 'editName'],
  ['projectEpics', 'editing', 'startEdit', 'saveEdit', 'name', 'editName'],
  ['projectEpics', 'editingDesc', 'startDescEdit', 'saveDescEdit', 'description', 'descDraft'],
  ['projectSprints', 'editing', 'startEdit', 'saveEdit', 'name', 'editName'],
  ['projectSprints', 'editingGoal', 'startGoalEdit', 'saveGoalEdit', 'goal', 'goalDraft'],
];

for (const [component, editor, start, save, field, draft] of INLINE_EDITORS) {
  test(`${component}.${save} leaves the editor opened meanwhile alone`, async () => {
    const c = ctx()[component]({ apiBase: '/x' });
    let answer;
    c.request = () => new Promise((resolve) => (answer = resolve));
    const first = { uuid: 'a', [field]: 'First' };
    const second = { uuid: 'b', [field]: 'Second' };
    c[start](first);
    c[draft] = 'First, renamed';
    const saving = c[save](first);
    c[start](second);
    c[draft] = 'Second, half-ty';
    answer();
    await saving;
    assert.equal(first[field], 'First, renamed');
    assert.equal(c[editor], 'b');
    assert.equal(c[draft], 'Second, half-ty');
  });
}

test('epics wait for the open editor to close before they are sorted again', async () => {
  const c = ctx().projectEpics({ apiBase: '/x' });
  const alpha = { uuid: 'a', name: 'Alpha' };
  const beta = { uuid: 'b', name: 'Beta' };
  c.items = [alpha, beta];
  c.request = async () => c.startEdit(beta);
  c.startEdit(alpha);
  c.editName = 'Zulu';
  await c.saveEdit(alpha);
  assert.deepStrictEqual(Array.from(c.items, (e) => e.name), ['Zulu', 'Beta']);
  c.closeEdit(beta, 'editing');
  assert.deepStrictEqual(Array.from(c.items, (e) => e.name), ['Beta', 'Zulu']);
});

// [the first editor: its opening, its save, its draft, then the one opened meanwhile]
const EPIC_EDITORS = [
  ['startEdit', 'saveEdit', 'editName', 'startDescEdit', 'editingDesc', 'descDraft'],
  ['startDescEdit', 'saveDescEdit', 'descDraft', 'startEdit', 'editing', 'editName'],
];

for (const [start, save, draft, startOther, otherEditor, otherDraft] of EPIC_EDITORS) {
  test(`projectEpics.${save} leaves the other editor of the same epic open`, async () => {
    const c = ctx().projectEpics({ apiBase: '/x' });
    let answer;
    c.request = () => new Promise((resolve) => (answer = resolve));
    const epic = { uuid: 'a', name: 'Launch', description: 'Soon' };
    c[start](epic);
    c[draft] = 'Changed';
    const saving = c[save](epic);
    c[startOther](epic);
    c[otherDraft] = 'half-ty';
    answer();
    await saving;
    assert.equal(c[otherEditor], 'a');
    assert.equal(c[otherDraft], 'half-ty');
  });
}

test('a refused sprint date gives the input its stored date back', async () => {
  for (const field of ['start_date', 'end_date']) {
    const c = ctx().projectSprints({ apiBase: '/x' });
    c.request = async () => { throw new Error('Request failed.'); };
    const sprint = { uuid: 's1', start_date: '2026-10-01', end_date: '2026-10-14' };
    const stored = sprint[field];
    const input = { value: '2026-12-25' };
    await c.setDate(sprint, field, input);
    assert.equal(input.value, stored);
    assert.equal(sprint[field], stored);
    assert.equal(c.error, 'Request failed.');
  }
});
