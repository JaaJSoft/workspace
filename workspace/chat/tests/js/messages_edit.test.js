'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

/**
 * A rendered message bubble, modelling only what the edit path touches:
 * the `.msg-body` child it repaints and the `data-body` the composer reads
 * back when the message is edited again.
 */
function bubble(uuid, body) {
  const el = {
    dataset: { messageUuid: uuid, body },
    _children: { '.msg-body': { innerHTML: `<p>${body}</p>` } },
    querySelector(sel) {
      return el._children[sel] || null;
    },
    appendChild(child) {
      // Counted, not just stored: a stub that silently overwrites the marker
      // cannot tell one insertion from two, and the "added once" test below
      // needs exactly that distinction.
      el.appendCalls = (el.appendCalls || 0) + 1;
      el._children['.edited-indicator'] = child;
    },
  };
  return el;
}

function buildApp(bubbles, { editedBody, fetch = null }) {
  const alerts = [];
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/chat/ui/static/chat/ui/js/messages.js',
  ], {
    getCSRFToken: () => 'csrf-token',
    AppAlert: { error: (message) => alerts.push(message) },
    document: {
      querySelectorAll: (sel) =>
        bubbles.filter((b) => sel.includes(b.dataset.messageUuid)),
      createElement: () => ({ className: '', textContent: '' }),
    },
    fetch: fetch || (async () => ({
      ok: true,
      json: async () => ({
        uuid: 'm1',
        body: editedBody,
        body_html: `<p>${editedBody}</p>`,
      }),
    })),
  });

  const app = ctx.chatMessagesMixin();
  Object.assign(app, {
    editingMessageUuid: 'm1',
    messageBody: editedBody,
    activeConversation: { uuid: 'c1' },
    getMessageInput: () => null,
    $nextTick(fn) {
      if (fn) fn();
    },
  });
  app.alerts = alerts;
  return app;
}

test('an edit repaints every rendered copy of the message', async () => {
  const copies = [bubble('m1', 'before'), bubble('m1', 'before')];
  const app = buildApp(copies, { editedBody: 'after' });

  await app.saveEdit();

  assert.deepStrictEqual(
    copies.map((c) => c.querySelector('.msg-body').innerHTML),
    ['<p>after</p>', '<p>after</p>'],
  );
  // data-body too, on every copy: it is what the next startEdit reads back,
  // and a copy left holding the pre-edit text would revert the message.
  assert.deepStrictEqual(
    copies.map((c) => c.dataset.body),
    ['after', 'after'],
  );
});

test('a second edit starts from the first edit, not the original text', async () => {
  // Regression: saveEdit repainted .msg-body but left data-body holding the
  // pre-edit text, so re-opening the composer prefilled the stale body and
  // silently reverted the first edit on save.
  const copies = [bubble('m1', 'before')];
  const app = buildApp(copies, { editedBody: 'after' });

  await app.saveEdit();
  app.startEdit('m1');

  assert.equal(app.messageBody, 'after');
});

test('the edited marker is added once, not on every edit', async () => {
  const copies = [bubble('m1', 'before')];
  const app = buildApp(copies, { editedBody: 'after' });

  await app.saveEdit();
  app.editingMessageUuid = 'm1';
  await app.saveEdit();

  assert.ok(copies[0].querySelector('.edited-indicator'), 'the marker is present');
  // The count, not just presence: appendChild overwrites the stored marker,
  // so without it a second insertion would be invisible to this test.
  assert.equal(copies[0].appendCalls, 1, 'the marker is inserted exactly once');
});

test('starting an edit puts the caret at the end of the prefilled body', () => {
  // Regression: startEdit only focused the textarea, so the caret landed
  // wherever the browser left it after the value swap - the start on
  // Firefox, and the start on every browser when ArrowUp triggered the edit.
  const copies = [bubble('m1', 'hello world')];
  const app = buildApp(copies, { editedBody: 'unused' });
  const textarea = {
    value: '',
    focused: false,
    selection: null,
    focus() { this.focused = true; },
    setSelectionRange(start, end) { this.selection = [start, end]; },
  };
  app.getMessageInput = () => textarea;
  app.$nextTick = (fn) => {
    // x-model has written the body into the textarea by the time the tick runs.
    textarea.value = app.messageBody;
    fn();
  };

  app.startEdit('m1');

  assert.equal(textarea.focused, true);
  assert.deepStrictEqual(textarea.selection, ['hello world'.length, 'hello world'.length]);
});

test('a refused edit says why and stays open with its text', async () => {
  // Regression: saveEdit closed the edit whatever the answer, so a refused
  // body (past the length limit, from a page loaded before it) vanished
  // without a word.
  const copies = [bubble('m1', 'before')];
  const app = buildApp(copies, {
    editedBody: 'too long',
    fetch: async () => ({
      ok: false,
      status: 400,
      headers: { get: () => 'application/json' },
      json: async () => ({ body: ['Ensure this field has no more than 20000 characters.'] }),
    }),
  });

  await app.saveEdit();

  assert.deepStrictEqual(app.alerts, ['Ensure this field has no more than 20000 characters.']);
  assert.equal(app.editingMessageUuid, 'm1');
  assert.equal(app.messageBody, 'too long');
  assert.equal(copies[0].dataset.body, 'before');
});

test('an edit lost to the network says so and stays open', async () => {
  const copies = [bubble('m1', 'before')];
  const app = buildApp(copies, {
    editedBody: 'after',
    fetch: async () => { throw new TypeError('Failed to fetch'); },
  });

  await app.saveEdit();

  assert.deepStrictEqual(app.alerts, ['Could not edit the message.']);
  assert.equal(app.editingMessageUuid, 'm1');
  assert.equal(app.messageBody, 'after');
});
