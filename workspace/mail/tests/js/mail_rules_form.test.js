'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

// What the page embeds from services/rules/choices.py, trimmed to one field
// of each kind.
const text = { value: 'from', label: 'From', ops: [
  { value: 'contains', label: 'contains', takes_value: true },
  { value: 'equals', label: 'equals', takes_value: true },
  { value: 'starts_with', label: 'starts with', takes_value: true },
  { value: 'ends_with', label: 'ends with', takes_value: true },
  { value: 'matches_regex', label: 'matches regex', takes_value: true },
  { value: 'in_list', label: 'in list', takes_value: true },
] };
const bool = { value: 'is_starred', label: 'Is starred', ops: [
  { value: 'is_true', label: 'is true', takes_value: false },
  { value: 'is_false', label: 'is false', takes_value: false },
] };
const date = { value: 'date', label: 'Date', ops: [
  { value: 'greater_than', label: 'greater than', takes_value: true },
  { value: 'less_than', label: 'less than', takes_value: true },
] };

function makeApp() {
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_rules_form.js',
  ], {
    gettext: (s) => s,
  });
  const app = ctx.mailRulesFormMixin();
  app.rulesConditionFields = [text, bool, date];
  app.rulesForm = { simpleCondition: { field: 'from', op: 'contains', value: 'x' } };
  return app;
}

test('each field offers the operators of its kind, in order', () => {
  const app = makeApp();
  assert.deepEqual(Array.from(app.rulesCompatibleOps('from')), text.ops.map(o => o.value));
  assert.deepEqual(Array.from(app.rulesCompatibleOps('is_starred')), ['is_true', 'is_false']);
  assert.deepEqual(Array.from(app.rulesCompatibleOps('date')), ['greater_than', 'less_than']);
  assert.deepEqual(Array.from(app.rulesCompatibleOps('nope')), []);
});

test('operators are labelled and say whether they take a value', () => {
  const app = makeApp();
  assert.equal(app.rulesOpLabel('starts_with'), 'starts with');
  assert.equal(app.rulesOpLabel('greater_than'), 'greater than');
  assert.equal(app.rulesNeedsValue('contains'), true);
  assert.equal(app.rulesNeedsValue('is_true'), false);
});

test('switching to a boolean field picks its first operator and drops the value', () => {
  const app = makeApp();
  app.rulesForm.simpleCondition.field = 'is_starred';

  app.rulesOnFieldChange();

  assert.equal(app.rulesForm.simpleCondition.op, 'is_true');
  assert.equal(app.rulesForm.simpleCondition.value, '');
});

test('switching between text fields keeps a compatible operator', () => {
  const app = makeApp();
  app.rulesConditionFields = [text, { ...text, value: 'subject', label: 'Subject' }];
  app.rulesForm.simpleCondition = { field: 'subject', op: 'ends_with', value: 'x' };

  app.rulesOnFieldChange();

  assert.equal(app.rulesForm.simpleCondition.op, 'ends_with');
  assert.equal(app.rulesForm.simpleCondition.value, 'x');
});

// ----- Save -----

function makeSavingApp(answer = () => ({ ok: true, status: 201, json: async () => ({}) })) {
  const requests = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_rules_form.js',
  ], {
    getCSRFToken: () => 'csrf',
    fetch: async (url, opts = {}) => {
      requests.push({ url, method: opts.method, body: JSON.parse(opts.body) });
      return answer();
    },
  });
  const app = ctx.mailRulesFormMixin();
  let reloads = 0;
  Object.assign(app, {
    rulesConditionFields: [text, bool, date],
    rulesAccount: { uuid: 'acc-1' },
    rulesEditing: null,
    rulesForm: { mode: 'simple', error: '', saving: false },
    rulesLabels: () => [{ uuid: 'lbl-1', name: 'Urgent' }, { uuid: 'lbl-2', name: 'Later' }],
    $nextTick: (fn) => fn(),
    async _loadRules() { reloads += 1; },
  });
  return { app, requests, reloads: () => reloads };
}

test('a new rule starts enabled and not final', () => {
  const { app } = makeSavingApp();

  app.rulesOpenForm();

  assert.equal(app.rulesEditing.is_enabled, true);
  assert.equal(app.rulesEditing.is_final, false);
});

test('a new rule is posted with the account whose dialog is open', async () => {
  const { app, requests, reloads } = makeSavingApp();
  app.rulesOpenForm();
  app.rulesEditing.name = 'Newsletters';
  app.rulesEditing.is_final = true;
  app.rulesForm.simpleCondition = { field: 'from', op: 'contains', value: 'news@' };
  app.rulesForm.simpleAction = { type: 'mark_read' };

  await app.rulesSave();

  assert.deepEqual(requests, [{
    url: '/api/v1/mail/rules',
    method: 'POST',
    body: {
      account: 'acc-1',
      name: 'Newsletters',
      is_enabled: true,
      is_final: true,
      conditions: { field: 'from', op: 'contains', value: 'news@' },
      actions: [{ type: 'mark_read' }],
    },
  }]);
  assert.equal(app.rulesEditing, null);
  assert.equal(reloads(), 1);
});

test('an edited rule is patched without its account', async () => {
  const { app, requests } = makeSavingApp(() => ({ ok: true, status: 200, json: async () => ({}) }));
  app.rulesOpenForm({
    uuid: 'rule-1',
    account: { uuid: 'acc-1', email: 'me@example.org', display_name: 'Me' },
    name: 'Starred',
    is_enabled: false,
    is_final: true,
    conditions: { field: 'is_starred', op: 'is_true' },
    actions: [{ type: 'mark_read' }],
  });

  await app.rulesSave();

  assert.deepEqual(requests, [{
    url: '/api/v1/mail/rules/rule-1',
    method: 'PATCH',
    body: {
      name: 'Starred',
      is_enabled: false,
      is_final: true,
      conditions: { field: 'is_starred', op: 'is_true' },
      actions: [{ type: 'mark_read' }],
    },
  }]);
});

test('a refused rule shows the detail and stays open', async () => {
  const { app, reloads } = makeSavingApp(() => ({
    ok: false,
    status: 400,
    json: async () => ({ detail: 'Invalid conditions.' }),
  }));
  app.rulesOpenForm();
  app.rulesEditing.name = 'Broken';

  await app.rulesSave();

  assert.equal(app.rulesForm.error, 'Invalid conditions.');
  assert.notEqual(app.rulesEditing, null);
  assert.equal(app.rulesForm.saving, false);
  assert.equal(reloads(), 0);
});

test('a rule refused for one of its values shows that sentence, not the JSON', async () => {
  const refusal = 'at least one action is required';
  const { app } = makeSavingApp(() => ({
    ok: false,
    status: 400,
    json: async () => ({ actions: [refusal] }),
  }));
  app.rulesOpenForm();
  app.rulesEditing.name = 'Broken';

  await app.rulesSave();

  assert.equal(app.rulesForm.error, refusal);
});

test('a rule refused with nothing to read says it could not be saved', async () => {
  const { app } = makeSavingApp(() => ({
    ok: false,
    status: 502,
    json: async () => { throw new SyntaxError('Unexpected token <'); },
  }));
  app.rulesOpenForm();
  app.rulesEditing.name = 'Broken';

  await app.rulesSave();

  assert.equal(app.rulesForm.error, 'Could not save.');
});

// ----- What the simple form can hold -----

const MARK_READ = [{ type: 'mark_read' }];

function openRule(conditions, actions = MARK_READ) {
  const saving = makeSavingApp();
  saving.app.rulesOpenForm({ uuid: 'rule-1', name: 'r', is_enabled: true, is_final: false, conditions, actions });
  return saving;
}

async function savedAfterRename({ app, requests }) {
  app.rulesEditing.name = 'renamed';
  await app.rulesSave();
  const { conditions, actions } = requests[0].body;
  return { conditions, actions };
}

test('renaming a rule keeps its conditions and actions, whatever they hold', async () => {
  const from = { field: 'from', op: 'contains', value: 'Bob' };
  const rules = [
    [from, 'simple'],
    [{ ...from, case_sensitive: false }, 'simple', from],
    [{ ...from, case_sensitive: true }, 'advanced'],
    [{ type: 'any', conditions: [from] }, 'advanced'],
    [{ field: 'from', op: 'in_list', value: ['a@x.com', 'b@x.com'] }, 'simple'],
    [{ field: 'from', op: 'in_list', value: ['Doe, Jane'] }, 'advanced'],
    [{ field: 'is_starred', op: 'is_true' }, 'simple'],
  ];
  for (const [conditions, mode, stored = conditions] of rules) {
    const saving = openRule(conditions);
    assert.equal(saving.app.rulesForm.mode, mode, JSON.stringify(conditions));
    assert.deepEqual(await savedAfterRename(saving), { conditions: stored, actions: MARK_READ });
  }
});

test('a rule on a label that is gone does not take the first label', async () => {
  const actions = [{ type: 'add_label', label_id: 'deleted' }];
  const saving = openRule({ field: 'from', op: 'equals', value: 'a' }, actions);

  assert.equal(saving.app.rulesForm.mode, 'advanced');
  assert.deepEqual((await savedAfterRename(saving)).actions, actions);
});

test('the simple form is refused for a rule it cannot show, which is kept', async () => {
  const conditions = { type: 'all', conditions: [
    { field: 'from', op: 'contains', value: 'a' },
    { field: 'is_starred', op: 'is_true' },
  ] };
  const actions = [{ type: 'star' }, { type: 'mark_read' }];
  const saving = openRule(conditions, actions);

  saving.app.rulesSetMode('simple');

  assert.equal(saving.app.rulesForm.mode, 'advanced');
  assert.match(saving.app.rulesForm.error, /Simple mode/);
  assert.deepEqual(await savedAfterRename(saving), { conditions, actions });
});

test('switching to the simple form shows what the JSON says', () => {
  const { app } = openRule({ field: 'from', op: 'contains', value: 'a', case_sensitive: true });
  app.rulesForm.advancedConditionsText = '{"field": "from", "op": "in_list", "value": ["a@x.com", "b@x.com"]}';
  app.rulesForm.advancedActionsText = '[{"type": "add_label", "label_id": "lbl-2"}]';

  app.rulesSetMode('simple');

  assert.equal(app.rulesForm.mode, 'simple');
  assert.equal(app.rulesForm.error, '');
  assert.deepEqual({ ...app.rulesForm.simpleCondition }, { field: 'from', op: 'in_list', value: 'a@x.com, b@x.com' });
  assert.deepEqual({ ...app.rulesForm.simpleAction }, { type: 'add_label', label_id: 'lbl-2' });
});

test('JSON that cannot be read keeps the advanced form open', () => {
  const { app } = openRule({ type: 'any', conditions: [] });
  app.rulesForm.advancedConditionsText = '{"type": ';

  app.rulesSetMode('simple');

  assert.equal(app.rulesForm.mode, 'advanced');
  assert.equal(app.rulesForm.error, 'Invalid JSON');
});

test('the values typed for "in list" are sent as a list', async () => {
  const { app, requests } = makeSavingApp();
  app.rulesOpenForm();
  app.rulesForm.simpleCondition = { field: 'from', op: 'in_list', value: ' a@x.com, b@x.com,, ' };

  await app.rulesSave();

  assert.deepEqual(requests[0].body.conditions, { field: 'from', op: 'in_list', value: ['a@x.com', 'b@x.com'] });
});

test('an action on a label starts with the first label, and keeps the one picked', () => {
  const { app } = makeSavingApp();
  app.rulesOpenForm();
  app.rulesOnActionTypeChange();
  assert.equal(app.rulesForm.simpleAction.label_id, undefined);

  app.rulesForm.simpleAction.type = 'add_label';
  app.rulesOnActionTypeChange();
  assert.equal(app.rulesForm.simpleAction.label_id, 'lbl-1');

  app.rulesForm.simpleAction.label_id = 'lbl-2';
  app.rulesForm.simpleAction.type = 'remove_label';
  app.rulesOnActionTypeChange();
  assert.equal(app.rulesForm.simpleAction.label_id, 'lbl-2');
});
