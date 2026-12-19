'use strict';

// The label dialog. A label is the person's, shared by every account: it
// names no account, and carries `is_notifying`.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

function makeApp(answer = () => ({ ok: true, status: 200, json: async () => ({}) })) {
  const calls = { requests: [], labelLoads: [], settings: [] };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_labels.js',
  ], {
    getCSRFToken: () => 'csrf',
    document: { getElementById: () => null },
    AppDialog: { confirm: async () => true },
    saveUserSetting: async (...args) => { calls.settings.push(args); },
    fetch: async (url, opts = {}) => {
      const request = { url, method: opts.method || 'GET' };
      if (opts.body !== undefined) request.body = JSON.parse(opts.body);
      calls.requests.push(request);
      return answer(request);
    },
  });
  const app = ctx.mailLabelsMixin();
  Object.assign(app, {
    labels: [],
    labelsCollapsed: false,
    labelModal: {},
    selectedLabel: null,
    $nextTick: (fn) => fn(),
    closeLabelModal() {},
  });
  // Recorded after the first load, which the tests below do not look at.
  const fetchLabels = app.fetchLabels.bind(app);
  app.fetchLabels = async () => { calls.labelLoads.push('labels'); return fetchLabels(); };
  return { app, calls };
}

const LABEL = {
  uuid: 'label-1',
  name: 'Invoices',
  description: 'Bills to pay',
  color: 'warning',
  icon: 'receipt',
  is_notifying: true,
};

test('the labels are asked for in one request, whatever the accounts', async () => {
  const { app, calls } = makeApp(() => ({ ok: true, status: 200, json: async () => [LABEL] }));

  await app.fetchLabels();

  assert.deepEqual(calls.requests, [{ url: '/api/v1/mail/labels', method: 'GET' }]);
  assert.deepEqual(Array.from(app.labels, (l) => l.uuid), ['label-1']);
});

test('editing a label opens on it and on whether it notifies', () => {
  const { app } = makeApp();

  app.showLabelModal(LABEL);

  assert.equal(app.labelModal.uuid, 'label-1');
  assert.equal(app.labelModal.name, 'Invoices');
  assert.equal(app.labelModal.notifyOnApply, true);
});

test('a new label opens empty, not notifying', () => {
  const { app } = makeApp();

  app.showLabelModal();

  assert.equal(app.labelModal.uuid, null);
  assert.equal(app.labelModal.name, '');
  assert.equal(app.labelModal.notifyOnApply, false);
});

test('a new label is posted without an account, with is_notifying', async () => {
  const { app, calls } = makeApp();
  app.showLabelModal();
  Object.assign(app.labelModal, { name: ' Travel ', description: ' Trips ', color: 'info', icon: 'plane', notifyOnApply: true });

  await app.saveLabelModal();

  assert.deepEqual(calls.requests[0], {
    url: '/api/v1/mail/labels',
    method: 'POST',
    body: { name: 'Travel', description: 'Trips', color: 'info', icon: 'plane', is_notifying: true },
  });
  assert.deepEqual(calls.labelLoads, ['labels']);
});

test('an edited label is patched with the fields of the dialog', async () => {
  const { app, calls } = makeApp();
  app.showLabelModal(LABEL);
  app.labelModal.notifyOnApply = false;

  await app.saveLabelModal();

  assert.deepEqual(calls.requests[0], {
    url: '/api/v1/mail/labels/label-1',
    method: 'PATCH',
    body: { name: 'Invoices', description: 'Bills to pay', color: 'warning', icon: 'receipt', is_notifying: false },
  });
});

test('a refused label shows the sentence of its field', async () => {
  const { app } = makeApp(() => ({
    ok: false,
    status: 400,
    json: async () => ({ name: ['A label with this name already exists.'] }),
  }));
  app.showLabelModal(LABEL);

  await app.saveLabelModal();

  assert.equal(app.labelModal.error, 'A label with this name already exists.');
  assert.equal(app.labelModal.saving, false);
});

test('a label refused for any of its values shows that sentence', async () => {
  const { app } = makeApp(() => ({
    ok: false,
    status: 400,
    json: async () => ({ color: ['"plaid" is not a valid choice.'] }),
  }));
  app.showLabelModal(LABEL);

  await app.saveLabelModal();

  assert.equal(app.labelModal.error, '"plaid" is not a valid choice.');
});

test('deleting the label on screen leaves it and reloads the labels', async () => {
  const { app, calls } = makeApp((request) => (request.method === 'DELETE'
    ? { ok: true, status: 204 }
    : { ok: true, status: 200, json: async () => [] }));
  app.selectedLabel = LABEL;
  app.showLabelModal(LABEL);

  await app.deleteLabelConfirm();

  assert.deepEqual(calls.requests[0], { url: '/api/v1/mail/labels/label-1', method: 'DELETE' });
  assert.equal(app.selectedLabel, null);
  assert.deepEqual(calls.labelLoads, ['labels']);
});

test('folding the labels flips the section and keeps the choice', async () => {
  const { app, calls } = makeApp();
  app.labels = [{ uuid: 'a', unread_count: 2 }, { uuid: 'b', unread_count: 3 }, { uuid: 'c' }];

  app.toggleLabelsCollapsed();

  assert.equal(app.labelsCollapsed, true);
  assert.deepEqual(calls.settings.map((args) => Array.from(args)), [['mail', 'labels_collapsed', true]]);
  assert.equal(app.labelsUnread(), 5);
});
