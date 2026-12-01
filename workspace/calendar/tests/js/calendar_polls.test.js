'use strict';

// The poll modals: each action owns its busy flag, a poll that failed to load
// says so instead of leaving the detail modal blank, and an answer for a poll
// that is no longer the one on screen is dropped.

const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

const POLL_A = '0190a2b4-0000-7000-8000-00000000000a';
const POLL_B = '0190a2b4-0000-7000-8000-00000000000b';

function poll(uuid, extra = {}) {
  return { uuid, title: 'Poll ' + uuid.slice(-1), status: 'open', slots: [], votes: [], ...extra };
}

// Every fetch waits until the test answers it, in whatever order it likes.
function makeApp() {
  const requests = [];
  const alerts = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/common/static/ui/js/latest_only.js',
    'workspace/calendar/ui/static/calendar/ui/js/calendar_polls.js',
  ], {
    document: { body: { dataset: { userId: '1' } } },
    location: { pathname: '/calendar', search: '' },
    navHistory: { replace: () => {} },
    URLSearchParams,
    getCSRFToken: () => 'token',
    AppAlert: {
      success: (message) => alerts.push(['success', message]),
      error: (message) => alerts.push(['error', message]),
    },
    AppDialog: { confirm: async () => true },
    fetch: (url, opts = {}) => new Promise((resolve, reject) => {
      requests.push({
        url,
        method: opts.method || 'GET',
        body: opts.body ? JSON.parse(opts.body) : null,
        answer: (body, status = 200) => resolve({
          ok: status >= 200 && status < 300,
          status,
          json: async () => body,
        }),
        fail: () => reject(new TypeError('Failed to fetch')),
      });
    }),
  });
  ctx.wallClockToIso = (value) => value;
  const app = {
    ...ctx.calendarPollsMixin(),
    showPollListModal: false,
    showPollDetailModal: false,
    showPollEditModal: false,
    showPollCreateModal: false,
    pollForm: { title: '', description: '', slots: [] },
    pollFormError: null,
    currentPoll: null,
    currentPollLoading: false,
    currentPollError: null,
    pollMyVotes: {},
    pollFinalizeSlotId: null,
    pollVoting: false,
    pollFinalizing: false,
    pollCreating: false,
    pollEditSaving: false,
    calendar: null,
    refetchAgenda: () => {},
    toLocalDatetime: (iso) => iso,
  };
  return { app, requests, alerts };
}

const twoSlotForm = (title) => ({
  title,
  description: '',
  slots: [{ start: '2026-11-10T09:00' }, { start: '2026-11-11T09:00' }],
});

test('a poll that fails to load shows an error in the open modal', async () => {
  const { app, requests } = makeApp();
  const opening = app.openPollDetail(POLL_A);
  requests[0].answer({ detail: 'Not found.' }, 404);
  await opening;
  assert.equal(app.showPollDetailModal, true);
  assert.equal(app.currentPollLoading, false);
  assert.equal(app.currentPoll, null);
  assert.equal(app.currentPollError, 'Failed to load poll.');
});

test('a network failure while loading a poll shows the same error', async () => {
  const { app, requests } = makeApp();
  const opening = app.openPollDetail(POLL_A);
  requests[0].fail();
  await opening;
  assert.equal(app.currentPollLoading, false);
  assert.equal(app.currentPollError, 'Failed to load poll.');
});

test('opening a poll clears the error left by the previous one', async () => {
  const { app, requests } = makeApp();
  const first = app.openPollDetail(POLL_A);
  requests[0].answer({}, 500);
  await first;
  const second = app.openPollDetail(POLL_B);
  assert.equal(app.currentPollError, null);
  requests[1].answer(poll(POLL_B));
  await second;
  assert.equal(app.currentPollError, null);
  assert.equal(app.currentPoll.uuid, POLL_B);
});

test('a late answer for the previously opened poll is dropped', async () => {
  const { app, requests } = makeApp();
  const first = app.openPollDetail(POLL_A);
  const second = app.openPollDetail(POLL_B);
  requests[1].answer(poll(POLL_B));
  await second;
  requests[0].answer(poll(POLL_A));
  await first;
  assert.equal(app.currentPoll.uuid, POLL_B);
  assert.equal(app.currentPollLoading, false);
});

test('a late failure for the previously opened poll leaves no error', async () => {
  const { app, requests } = makeApp();
  const first = app.openPollDetail(POLL_A);
  const second = app.openPollDetail(POLL_B);
  requests[1].answer(poll(POLL_B));
  await second;
  requests[0].answer({}, 500);
  await first;
  assert.equal(app.currentPollError, null);
  assert.equal(app.currentPoll.uuid, POLL_B);
});

test('closing the detail drops the poll still loading', async () => {
  const { app, requests } = makeApp();
  const opening = app.openPollDetail(POLL_A);
  app.closePollDetail();
  requests[0].answer(poll(POLL_A));
  await opening;
  assert.equal(app.currentPoll, null);
});

test('a vote finishing does not clear the finalize in flight', async () => {
  const { app, requests } = makeApp();
  app.currentPoll = poll(POLL_A);
  app.pollMyVotes = { s1: 'yes' };
  app.pollFinalizeSlotId = 's1';
  const voting = app.submitPollVotes();
  const finalizing = app.finalizePoll();
  assert.equal(app.pollVoting, true);
  assert.equal(app.pollFinalizing, true);
  requests[0].answer(poll(POLL_A));
  await voting;
  assert.equal(app.pollVoting, false);
  assert.equal(app.pollFinalizing, true);
  requests[1].answer(poll(POLL_A, { status: 'closed' }));
  await finalizing;
  assert.equal(app.pollFinalizing, false);
});

test('a finalize finishing does not clear the vote in flight', async () => {
  const { app, requests } = makeApp();
  app.currentPoll = poll(POLL_A);
  app.pollMyVotes = { s1: 'yes' };
  app.pollFinalizeSlotId = 's1';
  const voting = app.submitPollVotes();
  const finalizing = app.finalizePoll();
  requests[1].answer(poll(POLL_A, { status: 'closed' }));
  await finalizing;
  assert.equal(app.pollVoting, true);
  requests[0].answer(poll(POLL_A));
  await voting;
  assert.equal(app.pollVoting, false);
});

test('a vote answering after another poll was opened leaves that poll alone', async () => {
  const { app, requests } = makeApp();
  app.currentPoll = poll(POLL_A);
  app.pollMyVotes = { s1: 'yes' };
  const voting = app.submitPollVotes();
  const opening = app.openPollDetail(POLL_B);
  requests[1].answer(poll(POLL_B));
  await opening;
  requests[0].answer(poll(POLL_A));
  await voting;
  assert.equal(app.currentPoll.uuid, POLL_B);
});

test('saving an edit does not clear a create still in flight', async () => {
  const { app, requests } = makeApp();
  app.pollForm = twoSlotForm('New');
  const creating = app.submitPoll();
  app.currentPoll = poll(POLL_A);
  app.pollForm = twoSlotForm('Edited');
  const editing = app.savePollEdit();
  assert.equal(app.pollCreating, true);
  assert.equal(app.pollEditSaving, true);
  requests[1].answer(poll(POLL_A, { title: 'Edited' }));
  await editing;
  assert.equal(app.pollEditSaving, false);
  assert.equal(app.pollCreating, true);
  requests[0].answer({}, 400);
  await creating;
  assert.equal(app.pollCreating, false);
});

// One turn of the event loop: the request that follows an answer is sent.
const settled = () => new Promise((resolve) => setImmediate(resolve));

const invitee = (id) => ({ id, username: `user${id}` });

test('an invitee added from a stale tab keeps the one another tab added', async () => {
  const { app, requests } = makeApp();
  // This tab loaded the poll when 17 alone was invited; 23 was added since.
  app.currentPoll = poll(POLL_A, { invitees: [invitee(17)] });

  const adding = app.addPollInvitee({ detail: { user: invitee(42) } });
  await settled();
  assert.equal(requests[0].method, 'GET', 'the list is read again before it is sent');
  requests[0].answer(poll(POLL_A, { invitees: [invitee(17), invitee(23)] }));
  await settled();
  assert.equal(requests[1].method, 'PATCH');
  assert.deepEqual(requests[1].body, { invitees: [17, 23, 42] });
  requests[1].answer(poll(POLL_A, { invitees: [invitee(17), invitee(23), invitee(42)] }));
  await adding;

  assert.deepEqual(app.currentPoll.invitees.map((i) => i.id), [17, 23, 42]);
});

test('removing an invitee takes them off the list as it stands now', async () => {
  const { app, requests } = makeApp();
  app.currentPoll = poll(POLL_A, { invitees: [invitee(17), invitee(23)] });

  const removing = app.removePollInvitee(17);
  await settled();
  requests[0].answer(poll(POLL_A, { invitees: [invitee(17), invitee(23), invitee(42)] }));
  await settled();
  assert.deepEqual(requests[1].body, { invitees: [23, 42] });
  requests[1].answer(poll(POLL_A, { invitees: [invitee(23), invitee(42)] }));
  await removing;

  assert.deepEqual(app.currentPoll.invitees.map((i) => i.id), [23, 42]);
});

test('a list that cannot be read again is not replaced', async () => {
  const { app, requests } = makeApp();
  app.currentPoll = poll(POLL_A, { invitees: [invitee(17)] });

  const adding = app.addPollInvitee({ detail: { user: invitee(42) } });
  await settled();
  requests[0].answer({}, 500);
  await adding;

  assert.equal(requests.length, 1, 'nothing was sent from the stale list');
  assert.deepEqual(app.currentPoll.invitees.map((i) => i.id), [17]);
});

// A slot the API refuses is reported per slot and per field, and a list too
// short for the poll as a whole: the form shows the sentence either way.
for (const [shape, body, shown] of [
  ['one slot', { slots: [{}, { start: ['Datetime has wrong format.'] }] }, 'Datetime has wrong format.'],
  ['the list', { slots: { non_field_errors: ['Too few slots.'] } }, 'Too few slots.'],
  ['another field', { title: ['Ensure this field has no more than 200 characters.'] }, 'Ensure this field has no more than 200 characters.'],
]) {
  test(`a refusal about ${shape} shows as a sentence in the form`, async () => {
    const { app, requests } = makeApp();
    app.pollForm = twoSlotForm('Standup');
    const submitting = app.submitPoll();
    requests[0].answer(body, 400);
    await submitting;
    assert.equal(app.pollFormError, shown);
  });
}

test('a refusal that says nothing shows the sentence of the form', async () => {
  const { app, requests } = makeApp();
  app.pollForm = twoSlotForm('Standup');
  const submitting = app.submitPoll();
  requests[0].answer(null, 500);
  await submitting;
  assert.equal(app.pollFormError, 'Failed to create poll.');
});

test('an edit the API refuses shows its sentence in the form', async () => {
  const { app, requests } = makeApp();
  app.currentPoll = poll(POLL_A);
  app.pollForm = twoSlotForm('Standup');
  const saving = app.savePollEdit();
  requests[0].answer({ slots: [{ end: ['The end must come after the start.'] }] }, 400);
  await saving;
  assert.equal(app.pollFormError, 'The end must come after the start.');
  assert.equal(app.pollEditSaving, false);
});

// A vote, a finalize or a delete the server turns down says why, and leaves
// the poll on screen as it was.
for (const [action, prepare, run, fallback] of [
  ['vote', (app) => { app.pollMyVotes = { s1: 'yes' }; }, (app) => app.submitPollVotes(), 'Could not save your votes.'],
  ['finalize', (app) => { app.pollFinalizeSlotId = 's1'; }, (app) => app.finalizePoll(), 'Could not finalize the poll.'],
  ['delete', () => {}, (app) => app.deletePoll(POLL_A), 'Could not delete the poll.'],
]) {
  test(`a ${action} the server refuses says why`, async () => {
    const { app, requests, alerts } = makeApp();
    app.currentPoll = poll(POLL_A);
    prepare(app);
    const running = run(app);
    await settled();
    requests[0].answer({ detail: 'This poll is closed.' }, 409);
    await running;
    assert.deepEqual(alerts.map((a) => Array.from(a)), [['error', 'This poll is closed.']]);
    assert.equal(app.currentPoll.status, 'open');
  });

  test(`a ${action} that gets no answer says it failed`, async () => {
    const { app, requests, alerts } = makeApp();
    app.currentPoll = poll(POLL_A);
    prepare(app);
    const running = run(app);
    await settled();
    requests[0].fail();
    await running;
    assert.deepEqual(alerts.map((a) => Array.from(a)), [['error', fallback]]);
  });
}

test('an invitee the server refuses is not shown as invited, and the toast says why', async () => {
  const { app, requests, alerts } = makeApp();
  app.currentPoll = poll(POLL_A, { invitees: [invitee(17)] });

  const adding = app.addPollInvitee({ detail: { user: invitee(42) } });
  await settled();
  requests[0].answer(poll(POLL_A, { invitees: [invitee(17)] }));
  await settled();
  requests[1].answer({ invitees: ['This item does not exist or is out of your reach.'] }, 400);
  await adding;

  assert.deepEqual(alerts.map((a) => Array.from(a)), [['error', 'This item does not exist or is out of your reach.']]);
  assert.deepEqual(app.currentPoll.invitees.map((i) => i.id), [17]);
});

test('an invitation that cannot be changed says so, naming who', async () => {
  const { app, requests, alerts } = makeApp();
  app.currentPoll = poll(POLL_A, { invitees: [invitee(17)] });

  const adding = app.addPollInvitee({ detail: { user: invitee(42) } });
  await settled();
  requests[0].fail();
  await adding;

  assert.deepEqual(alerts.map((a) => Array.from(a)), [['error', 'Could not invite user42.']]);
});

test('an invitation the server will not take back says why', async () => {
  const { app, requests, alerts } = makeApp();
  app.currentPoll = poll(POLL_A, { invitees: [invitee(17)] });

  const removing = app.removePollInvitee(17);
  await settled();
  requests[0].answer({ detail: 'You do not have permission to perform this action.' }, 403);
  await removing;

  assert.equal(requests.length, 1);
  assert.deepEqual(alerts.map((a) => Array.from(a)), [['error', 'You do not have permission to perform this action.']]);
});
