// One-click completion: the request, the toast, and the undo that puts the
// task back in its column and, when completing changed it, its sprint. The
// server answers the task it moved, and nothing for one it found done.
const assert = require('node:assert');
const { test, beforeEach } = require('node:test');

const { loadScripts } = require('../../../common/tests/js/loader');

const TASK = '11111111-1111-4111-8111-111111111111';
const TODO = '22222222-2222-4222-8222-222222222222';
const DONE = '33333333-3333-4333-8333-333333333333';
const SPRINT = '44444444-4444-4444-8444-444444444444';

let requests;
let answers;
let alerts;

const ctx = loadScripts(
  [
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/projects/ui/static/projects/ui/js/task_completion.js',
  ],
  {
    getCSRFToken: () => 'token',
    fetch: async (url, init) => {
      requests.push({ url, method: init.method, body: init.body ? JSON.parse(init.body) : null });
      const answer = answers.shift();
      if (answer instanceof Error) throw answer;
      return {
        ok: answer.status < 400,
        status: answer.status,
        json: async () => answer.body,
        clone() { return this; },
        text: async () => JSON.stringify(answer.body),
        headers: { get: () => 'application/json' },
      };
    },
    AppAlert: {
      success: (message, options = {}) => alerts.push({ type: 'success', message, options }),
      info: (message, options = {}) => alerts.push({ type: 'info', message, options }),
      error: (message) => alerts.push({ type: 'error', message }),
    },
  }
);

function task({ status = DONE, sprint = null } = {}) {
  return {
    uuid: TASK,
    title: 'Ship it',
    status: { uuid: status },
    sprint: sprint && { uuid: sprint },
  };
}

beforeEach(() => {
  requests = [];
  answers = [];
  alerts = [];
});

test('completing posts to the task and refreshes', async () => {
  answers.push({ status: 200, body: task() });
  let refreshed = 0;

  const done = await ctx.taskCompletion.complete(
    TASK,
    { status: TODO, sprint: '' },
    { refresh: () => { refreshed += 1; } }
  );

  assert.strictEqual(done, true);
  assert.deepStrictEqual(
    requests.map((r) => [r.method, r.url]),
    [['POST', `/api/v1/projects/tasks/${TASK}/complete`]]
  );
  assert.strictEqual(refreshed, 1);
  assert.strictEqual(alerts[0].type, 'success');
  assert.strictEqual(alerts[0].message, '"Ship it" is done.');
  assert.deepStrictEqual(Array.from(alerts[0].options.actions, (a) => a.label), ['Undo']);
});

test('undo puts the task back in its column', async () => {
  answers.push({ status: 200, body: task() }, { status: 200, body: task({ status: TODO }) });
  let refreshed = 0;
  await ctx.taskCompletion.complete(
    TASK,
    { status: TODO, sprint: '' },
    { refresh: () => { refreshed += 1; } }
  );

  await alerts[0].options.actions[0].onClick();

  assert.deepStrictEqual(requests[1], {
    url: `/api/v1/projects/tasks/${TASK}`,
    method: 'PATCH',
    body: { status: TODO },
  });
  assert.strictEqual(refreshed, 2);
});

test('undo takes the task out of the sprint completing put it in', async () => {
  answers.push(
    { status: 200, body: task({ sprint: SPRINT }) },
    { status: 200, body: task({ status: TODO }) }
  );
  await ctx.taskCompletion.complete(TASK, { status: TODO, sprint: '' });

  await alerts[0].options.actions[0].onClick();

  assert.deepStrictEqual({ ...requests[1].body }, { status: TODO, sprint: null });
});

test('a task found done says so and offers nothing to undo', async () => {
  answers.push({ status: 204 });
  let refreshed = 0;

  const done = await ctx.taskCompletion.complete(
    TASK,
    { status: TODO, sprint: '' },
    { refresh: () => { refreshed += 1; } }
  );

  assert.strictEqual(done, true);
  assert.deepStrictEqual(
    alerts.map((a) => [a.type, a.message, (a.options.actions || []).length]),
    [['info', 'This task was already done.', 0]]
  );
  assert.strictEqual(refreshed, 1);
});

test('a refusal says why and still refreshes', async () => {
  answers.push({ status: 409, body: { detail: 'This project has no Done column.' } });
  let refreshed = 0;

  const done = await ctx.taskCompletion.complete(
    TASK,
    { status: TODO, sprint: '' },
    { refresh: () => { refreshed += 1; } }
  );

  assert.strictEqual(done, false);
  assert.deepStrictEqual(alerts, [
    { type: 'error', message: 'This project has no Done column.' },
  ]);
  assert.strictEqual(refreshed, 1);
});

test('a dropped connection gets the call site sentence', async () => {
  answers.push(new Error('offline'));

  const done = await ctx.taskCompletion.complete(TASK, { status: TODO, sprint: '' });

  assert.strictEqual(done, false);
  assert.deepStrictEqual(alerts, [
    { type: 'error', message: 'Could not complete the task.' },
  ]);
});

test('a Today row tells the card its rows changed', async () => {
  answers.push({ status: 200, body: task() });
  const dispatched = [];
  ctx.CustomEvent = function CustomEvent(type) { this.type = type; };
  ctx.dispatchEvent = (event) => dispatched.push(event.type);

  await ctx.todayTaskRow().completeTask(TASK, TODO, '');

  assert.deepStrictEqual(dispatched, ['today-rows-changed']);
});
