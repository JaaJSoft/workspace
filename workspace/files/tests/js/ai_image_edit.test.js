const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

const SCRIPTS = [
  'workspace/common/static/ui/js/uuid.js',
  'workspace/common/static/ui/js/api_errors.js',
  'workspace/files/ui/static/files/ui/js/ai_image_edit.js',
];

const answer = (body, { ok = true, status = 200 } = {}) => ({
  ok,
  status,
  json: async () => body,
  blob: async () => body,
});

// The mixin on a page whose server answers through `serve(path, fields)`.
function viewer({ serve, refine = true, confirm = true, fileParent = 'folder', broken = false, picture } = {}) {
  const calls = [];
  const seen = { events: [], toasts: [], settings: [], revoked: [], questions: 0 };
  let urls = 0;
  const reads = [];
  const pictures = new Map();
  const deadline = new AbortController();
  const ctx = loadScripts(SCRIPTS, {
    AbortController,
    AbortSignal: { any: (signals) => AbortSignal.any(signals), timeout: (ms) => { seen.deadline = ms; return deadline.signal; } },
    setTimeout: (done) => queueMicrotask(done),
    clearTimeout: () => {},
    FormData: class {
      constructor() { this.fields = {}; }
      append(name, value) { this.fields[name] = value; }
    },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    dispatchEvent: (event) => seen.events.push(event),
    URL: {
      createObjectURL: () => { urls += 1; return `blob:${urls}`; },
      revokeObjectURL: (url) => seen.revoked.push(url),
    },
    Image: class {
      set src(_url) {
        this.naturalWidth = 1024;
        this.naturalHeight = 768;
        queueMicrotask(() => (broken ? this.onerror() : this.onload()));
      }
    },
    getCSRFToken: () => 'token',
    matchMedia: () => ({ matches: false }),
    AppDialog: { confirm: async () => { seen.questions += 1; return confirm; } },
    AppAlert: { success: (message, options) => seen.toasts.push({ message, ...options }) },
    saveUserSetting: async (...args) => { seen.settings.push(args); },
    // An edit answers a task, completed at once unless `serve` says otherwise;
    // the picture it names is then read at its content URL.
    fetch: async (url, options) => {
      if (!options.body) {
        reads.push(url);
        if (url.startsWith('content:')) return answer(pictures.get(url));
        if (url === 'stalled') return picture(options.signal);
        return serve({ path: 'task', signal: options.signal });
      }
      const call = { path: url.split('/').pop(), fields: { ...options.body.fields }, signal: options.signal };
      calls.push(call);
      const answered = await serve(call);
      if (answered.ok && answered.picture) {
        const content = `content:${pictures.size}`;
        pictures.set(content, answered.picture);
        return answer({ uuid: 't', status: 'completed', content_url: content }, { status: 202 });
      }
      return answered;
    },
  });
  const component = ctx.aiImageEditMixin({
    fileUuid: 'f', fileParent, fileName: 'beach.day.jpg', refine,
  });
  component.zoomLevel = 1;
  component.$nextTick = () => {};
  component.aiOpen = true;
  return { component, calls, reads, pictures, seen, deadline };
}

function drawing(call) {
  if (call.path === 'ai-edit-prompt') {
    return answer({ uuid: 't', status: 'completed', result: `detailed: ${call.fields.prompt}` });
  }
  return { ...answer({}), picture: { picture: call.fields.prompt } };
}

async function generate(component, prompt) {
  component.aiPrompt = prompt;
  await component.aiGenerate();
}

test('the image model is told the prompt the vision model reworded', async () => {
  const { component, calls } = viewer({ serve: drawing });
  await generate(component, 'remove the guy');

  assert.deepStrictEqual(calls.map((c) => [c.path, c.fields.prompt]), [
    ['ai-edit-prompt', 'remove the guy'],
    ['ai-edit', 'detailed: remove the guy'],
  ]);
  const version = component.aiShown();
  assert.equal(version.prompt, 'remove the guy');
  assert.equal(version.sent, 'detailed: remove the guy');
  assert.equal(component.aiPrompt, '');
  assert.equal(component.aiStage, null);
});

test('switched off, the prompt goes out as written', async () => {
  const { component, calls, seen } = viewer({ serve: drawing });
  await component.aiToggleRefine();
  await generate(component, 'brighter');

  assert.deepStrictEqual(Array.from(seen.settings[0]), ['files', 'ai_edit_refine', false]);
  assert.deepStrictEqual(calls.map((c) => [c.path, c.fields.prompt]), [['ai-edit', 'brighter']]);
});

test('a vision model that fails does not stop the edit', async () => {
  const { component, calls } = viewer({
    serve: (call) => (call.path === 'ai-edit-prompt'
      ? answer({ detail: 'no' }, { ok: false, status: 502 })
      : drawing(call)),
  });
  await generate(component, 'brighter');

  assert.equal(calls[1].fields.prompt, 'brighter');
  assert.ok(component.aiNotice);
  assert.equal(component.aiError, null);
  assert.equal(component.aiVersions.length, 1);
});

test('an edit starts from the picture on screen', async () => {
  const { component, calls } = viewer({ serve: drawing, refine: false });
  await generate(component, 'one');
  await generate(component, 'two');
  component.aiShow(null);
  await generate(component, 'three');

  assert.equal('file' in calls[0].fields, false);
  assert.deepStrictEqual({ ...calls[1].fields.file }, { picture: 'one' });
  assert.equal('file' in calls[2].fields, false);
  assert.deepStrictEqual(Array.from(component.aiVersions, (v) => v.from), [null, 1, null]);
});

test('retrying sends the same request from the same picture, without rewording it again', async () => {
  const { component, calls } = viewer({ serve: drawing });
  await generate(component, 'one');
  await generate(component, 'two');
  await component.aiRetry();

  const [last, before] = [calls.at(-1), calls.at(-2)];
  assert.equal(last.path, 'ai-edit');
  assert.deepStrictEqual(last.fields, before.fields);
  assert.equal(component.aiVersions.length, 3);
});

test('a size is only sent when one is chosen', async () => {
  const { component, calls } = viewer({ serve: drawing, refine: false });
  await generate(component, 'one');
  component.aiSize = '1024x1024';
  await generate(component, 'two');

  assert.equal('size' in calls[0].fields, false);
  assert.equal(calls[1].fields.size, '1024x1024');
});

test('a refusal is told in the words of the server and keeps the prompt', async () => {
  const { component } = viewer({
    serve: () => answer({ prompt: ['Refused.'] }, { ok: false, status: 400 }),
    refine: false,
  });
  await generate(component, 'something');

  assert.equal(component.aiError, 'Refused.');
  assert.equal(component.aiPrompt, 'something');
  assert.equal(component.aiVersions.length, 0);
});

test('an answer that is no picture is an error and leaks no URL', async () => {
  const { component, seen } = viewer({ serve: drawing, refine: false, broken: true });
  await generate(component, 'something');

  assert.ok(component.aiError);
  assert.equal(component.aiVersions.length, 0);
  assert.deepStrictEqual(seen.revoked, ['blob:1']);
});

test('a cancelled edit leaves nothing behind and does not end the next one', async () => {
  const pending = [];
  const { component } = viewer({
    serve: (call) => new Promise((resolve, reject) => {
      pending.push(() => resolve(drawing(call)));
      call.signal.addEventListener('abort', () => reject(new Error('aborted')));
    }),
    refine: false,
  });
  component.aiPrompt = 'first';
  const first = component.aiGenerate();
  component.aiCancel();
  assert.equal(component.aiStage, null);
  component.aiPrompt = 'second';
  const second = component.aiGenerate();
  await first;

  assert.equal(component.aiStage, 'drawing');
  assert.equal(component.aiError, null);
  pending[1]();
  await second;
  assert.deepStrictEqual(Array.from(component.aiVersions, (v) => v.prompt), ['second']);
});

test('a copy is saved next to the original under a free name', async () => {
  const { component, calls, seen } = viewer({
    serve: (call) => (call.path === 'files'
      ? answer({ uuid: 'c', name: 'beach.day_edited.png', type: 'png' })
      : drawing(call)),
    refine: false,
  });
  await generate(component, 'one');
  await component.aiSave();

  const { fields } = calls.at(-1);
  assert.equal(fields.name, 'beach.day_edited.png');
  assert.equal(fields.parent, 'folder');
  assert.equal(fields.on_conflict, 'rename');
  assert.deepStrictEqual({ ...fields.file }, { picture: 'one' });
  assert.equal(component.aiShown().saved, true);
  assert.equal(seen.events[0].type, 'files-changed');

  seen.toasts[0].actions[0].onClick();
  assert.equal(seen.events[1].type, 'open-file-viewer');
  assert.equal(seen.events[1].detail.uuid, 'c');

  const before = calls.length;
  await component.aiSave();
  assert.equal(calls.length, before);
});

test('leaving asks while a version is not saved, and only then', async () => {
  const { component, seen } = viewer({
    serve: (call) => (call.path === 'files' ? answer({ name: 'x' }) : drawing(call)),
    refine: false,
    confirm: false,
  });
  const holds = () => { const list = []; component.aiHoldLeave(list); return list.length; };

  assert.equal(holds(), 0);
  await generate(component, 'one');
  assert.equal(holds(), 1);
  await component.closeAiEdit();
  assert.equal(component.aiOpen, true);

  await component.aiSave();
  assert.equal(holds(), 0);
  await generate(component, 'two');
  assert.equal(holds(), 1);
  await component.aiSave();
  await component.closeAiEdit();

  assert.equal(component.aiOpen, false);
  assert.equal(component.aiVersions.length, 0);
  assert.deepStrictEqual(seen.revoked, ['blob:1', 'blob:2']);
  assert.equal(seen.questions, 1);
});

test('a task still under way is read until it ends', async () => {
  let left = 2;
  const { component, reads } = viewer({
    refine: false,
    serve: (call) => {
      if (call.path !== 'task') return answer({ uuid: 't', status: 'pending' }, { status: 202 });
      left -= 1;
      return answer({ uuid: 't', status: left ? 'running' : 'failed', error: 'Refused.' });
    },
  });
  await generate(component, 'something');

  assert.deepStrictEqual(Array.from(reads), ['/api/v1/ai/tasks/t', '/api/v1/ai/tasks/t']);
  assert.equal(component.aiError, 'Refused.');
  assert.equal(component.aiStage, null);
});

// A server that keeps the task `running` for `reads` reads, then says `end`.
function slow(reads, end) {
  let left = reads;
  return (call) => {
    if (call.path !== 'task') return answer({ uuid: 't', status: 'pending' }, { status: 202 });
    left -= 1;
    return left >= 0 ? answer({ uuid: 't', status: 'running' }) : end();
  };
}

test('a task that completes after a while gives its picture', async () => {
  const pictured = () => answer({ uuid: 't', status: 'completed', content_url: 'content:late' });
  const { component, reads, pictures } = viewer({ refine: false, serve: slow(2, pictured) });
  pictures.set('content:late', { picture: 'late' });
  await generate(component, 'something');

  assert.equal(component.aiVersions.length, 1);
  assert.equal(reads.at(-1), 'content:late');
});

test('a read that gets no response is asked again, a few times', async () => {
  for (const [misses, error] of [[5, 'Refused.'], [6, 'The image could not be edited.']]) {
    let left = misses;
    const { component } = viewer({
      refine: false,
      serve: (call) => {
        if (call.path !== 'task') return answer({ uuid: 't', status: 'pending' }, { status: 202 });
        left -= 1;
        if (left >= 0) throw new TypeError('offline');
        return answer({ uuid: 't', status: 'failed', error: 'Refused.' });
      },
    });
    await generate(component, 'something');

    assert.equal(component.aiError, error);
  }
});

test('a task still running at the deadline is given up on', async () => {
  let left = 3;
  const { component, deadline, seen } = viewer({
    refine: false,
    serve: (call) => {
      if (call.path !== 'task') return answer({ uuid: 't', status: 'pending' }, { status: 202 });
      left -= 1;
      if (left === 0) deadline.abort();
      return answer({ uuid: 't', status: 'running' });
    },
  });
  await generate(component, 'something');

  assert.equal(seen.deadline, 10 * 60 * 1000);
  assert.equal(component.aiError, 'The image model took too long to answer.');
  assert.equal(component.aiStage, null);
});

test('the deadline cuts a read that never answers', async () => {
  const { component, deadline } = viewer({
    refine: false,
    serve: (call) => {
      if (call.path !== 'task') return answer({ uuid: 't', status: 'pending' }, { status: 202 });
      queueMicrotask(() => deadline.abort());
      return new Promise((_resolve, reject) => {
        call.signal.addEventListener('abort', () => reject(call.signal.reason));
      });
    },
  });
  await generate(component, 'something');

  assert.equal(component.aiError, 'The image model took too long to answer.');
});

test('the deadline cuts a picture that never comes down', async () => {
  const { component, deadline } = viewer({
    refine: false,
    serve: (call) => {
      if (call.path !== 'task') return answer({ uuid: 't', status: 'pending' }, { status: 202 });
      return answer({ uuid: 't', status: 'completed', content_url: 'stalled' });
    },
    picture: (signal) => new Promise((_resolve, reject) => {
      queueMicrotask(() => deadline.abort());
      signal.addEventListener('abort', () => reject(signal.reason));
    }),
  });
  await generate(component, 'something');

  assert.equal(component.aiError, 'The image model took too long to answer.');
  assert.equal(component.aiStage, null);
});

test('the deadline cuts a picture whose body stalls', async () => {
  const { component, deadline } = viewer({
    refine: false,
    serve: (call) => {
      if (call.path !== 'task') return answer({ uuid: 't', status: 'pending' }, { status: 202 });
      return answer({ uuid: 't', status: 'completed', content_url: 'stalled' });
    },
    picture: (signal) => ({
      ok: true,
      status: 200,
      blob: () => new Promise((_resolve, reject) => {
        queueMicrotask(() => deadline.abort());
        signal.addEventListener('abort', () => reject(signal.reason));
      }),
    }),
  });
  await generate(component, 'something');

  assert.equal(component.aiError, 'The image model took too long to answer.');
  assert.equal(component.aiStage, null);
});
