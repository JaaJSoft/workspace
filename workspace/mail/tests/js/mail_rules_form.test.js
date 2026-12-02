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
