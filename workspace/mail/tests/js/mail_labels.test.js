'use strict';

// The label dialog. A label carries its account as a small object and
// `is_notifying`; a new label names its account, an edit never does - the
// account of a label does not change.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

const ACCOUNT = 'acc-1';

function makeApp(answer = () => ({ ok: true, status: 200, json: async () => ({}) })) {
  const calls = { requests: [], labelLoads: [] };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/mail/ui/static/mail/ui/js/mail_labels.js',
  ], {
    getCSRFToken: () => 'csrf',
    document: { getElementById: () => null },
    AppDialog: { confirm: async () => true },
    fetch: async (url, opts = {}) => {
      const request = { url, method: opts.method || 'GET' };
      if (opts.body !== undefined) request.body = JSON.parse(opts.body);
      calls.requests.push(request);
      return answer(request);
    },
  });
  const app = ctx.mailLabelsMixin();
  Object.assign(app, {
    labels: {},
    labelModal: {},
    selectedLabel: null,
    $nextTick: (fn) => fn(),
    closeLabelModal() {},
  });
  // Recorded after the first load, which the tests below do not look at.
  const fetchLabels = app.fetchLabels.bind(app);
  app.fetchLabels = async (uuid) => { calls.labelLoads.push(uuid); return fetchLabels(uuid); };
  return { app, calls };
}

const LABEL = {
  uuid: 'label-1',
  account: { uuid: ACCOUNT, email: 'me@example.org', display_name: 'Me' },
  name: 'Invoices',
  description: 'Bills to pay',
  color: 'warning',
  icon: 'receipt',
  is_notifying: true,
};

test('the labels of an account are asked for by its uuid', async () => {
  const { app, calls } = makeApp(() => ({ ok: true, status: 200, json: async () => [LABEL] }));

  await app.fetchLabels(ACCOUNT);

  assert.deepEqual(calls.requests, [{ url: `/api/v1/mail/labels?account=${ACCOUNT}`, method: 'GET' }]);
  assert.equal(app.labels[ACCOUNT][0].uuid, 'label-1');
});

test('editing a label opens on its own account and on whether it notifies', () => {
  const { app } = makeApp();

  app.showLabelModal(null, LABEL);

  assert.equal(app.labelModal.accountId, ACCOUNT);
  assert.equal(app.labelModal.uuid, 'label-1');
  assert.equal(app.labelModal.notifyOnApply, true);
});

test('a new label opens on the account it was asked for, not notifying', () => {
  const { app } = makeApp();

  app.showLabelModal(ACCOUNT);

  assert.equal(app.labelModal.accountId, ACCOUNT);
  assert.equal(app.labelModal.uuid, null);
  assert.equal(app.labelModal.notifyOnApply, false);
});

test('a new label is posted with its account and is_notifying', async () => {
  const { app, calls } = makeApp();
  app.showLabelModal(ACCOUNT);
  Object.assign(app.labelModal, { name: ' Travel ', description: ' Trips ', color: 'info', icon: 'plane', notifyOnApply: true });

  await app.saveLabelModal();

  assert.deepEqual(calls.requests[0], {
    url: '/api/v1/mail/labels',
    method: 'POST',
    body: { account: ACCOUNT, name: 'Travel', description: 'Trips', color: 'info', icon: 'plane', is_notifying: true },
  });
  assert.deepEqual(calls.labelLoads, [ACCOUNT]);
});

test('an edited label is patched without its account', async () => {
  const { app, calls } = makeApp();
  app.showLabelModal(null, LABEL);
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
  app.showLabelModal(null, LABEL);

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
  app.showLabelModal(null, LABEL);

  await app.saveLabelModal();

  assert.equal(app.labelModal.error, '"plaid" is not a valid choice.');
});

test('deleting the label on screen leaves it and reloads those of its account', async () => {
  const { app, calls } = makeApp((request) => (request.method === 'DELETE'
    ? { ok: true, status: 204 }
    : { ok: true, status: 200, json: async () => [] }));
  app.selectedLabel = LABEL;
  app.showLabelModal(null, LABEL);

  await app.deleteLabelConfirm();

  assert.deepEqual(calls.requests[0], { url: '/api/v1/mail/labels/label-1', method: 'DELETE' });
  assert.equal(app.selectedLabel, null);
  assert.deepEqual(calls.labelLoads, [ACCOUNT]);
});
