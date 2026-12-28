'use strict';

// An edit made elsewhere is told without its text: the page reads the
// message again from the server, and only for one it shows.

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');

const JS = 'workspace/chat/ui/static/chat/ui/js/';

// A rendered bubble, as far as the edit path touches it.
function bubble(uuid, body) {
  const el = {
    dataset: { messageUuid: uuid, body },
    _children: { '.msg-body': { innerHTML: `<p>${body}</p>` } },
    querySelector: (selector) => el._children[selector] || null,
    appendChild(child) {
      el.appendCalls = (el.appendCalls || 0) + 1;
      el._children['.edited-indicator'] = child;
    },
  };
  return el;
}

// Each request waits until the test lets it land, in the order it chooses.
function buildApp(bubbles) {
  const requests = [];
  const landings = [];
  const waiting = [];
  const ctx = loadScripts([`${JS}messages.js`, `${JS}sse.js`], {
    clearTimeout: () => {},
    setTimeout: (run) => waiting.push(run),
    gettext: (text) => text,
    getCSRFToken: () => 'token',
    document: {
      querySelectorAll: (selector) => bubbles.filter((b) => selector.includes(b.dataset.messageUuid)),
      createElement: () => ({ className: '', textContent: '' }),
    },
    fetch: (url) => {
      requests.push(url);
      return new Promise((resolve) => {
        // What the message said, and since when, as the server read it.
        landings.push((body, editedAt = '2026-12-04T10:00:00Z') => resolve({
          ok: body !== null,
          json: async () => ({ uuid: 'm1', body, body_html: `<p>${body}</p>`, edited_at: editedAt }),
        }));
      });
    },
  });
  const app = { ...ctx.chatMessagesMixin(), ...ctx.chatSseMixin() };
  app.activeConversation = { uuid: 'c1' };
  return { app, requests, landings, waiting };
}

const edited = { uuid: 'm1', conversation: 'c1', edited_at: '2026-12-04T10:00:00Z' };

test('an edit told from elsewhere is read again and painted on every copy', async () => {
  const flow = bubble('m1', 'before');
  const panel = bubble('m1', 'before');
  const { app, requests, landings } = buildApp([flow, panel]);

  const painting = app.handleSSEMessageEdited(edited);
  landings[0]('after');
  await painting;

  assert.deepStrictEqual(requests, ['/api/v1/chat/messages/m1']);
  for (const copy of [flow, panel]) {
    assert.equal(copy._children['.msg-body'].innerHTML, '<p>after</p>');
    assert.equal(copy.dataset.body, 'after');
    assert.equal(copy.appendCalls, 1, 'marked as edited, once');
  }
});

test('an edit of a message the page does not show asks nothing', async () => {
  const { app, requests } = buildApp([bubble('other', 'text')]);

  await app.handleSSEMessageEdited(edited);

  assert.deepStrictEqual(requests, []);
});

test('a line that is no bubble is drawn again as the server words it', async () => {
  // "Call started" becomes "Call ended - 5 min".
  const { app, requests, waiting } = buildApp([]);
  const redrawn = [];
  app._rerenderPreservingScroll = (uuids) => redrawn.push(...uuids);

  await app.handleSSEMessageEdited(edited);
  waiting.forEach((run) => run());

  assert.deepStrictEqual(redrawn, ['m1']);
  assert.deepStrictEqual(requests, []);
});

test('an edit in another conversation asks nothing', async () => {
  const { app, requests } = buildApp([bubble('m1', 'before')]);
  app.activeConversation = { uuid: 'c2' };

  await app.handleSSEMessageEdited(edited);

  assert.deepStrictEqual(requests, []);
});

test('two edits read out of order leave the later one on screen', async () => {
  const shown = bubble('m1', 'before');
  const { app, landings } = buildApp([shown]);

  const first = app.handleSSEMessageEdited(edited);
  const second = app.handleSSEMessageEdited(edited);
  landings[1]('second edit', '2026-12-04T10:00:02Z');
  await second;
  landings[0]('first edit', '2026-12-04T10:00:01Z');
  await first;

  assert.equal(shown._children['.msg-body'].innerHTML, '<p>second edit</p>');
  assert.equal(shown.dataset.body, 'second edit');
});

test('two edits within one millisecond are still told apart', async () => {
  // A script edits twice in a row: the dates differ past the millisecond,
  // in the server's form and in the one a rendered copy carries.
  const shown = bubble('m1', 'before');
  const { app, landings } = buildApp([shown]);

  const first = app.handleSSEMessageEdited(edited);
  const second = app.handleSSEMessageEdited(edited);
  landings[1]('second edit', '2026-12-04T10:00:00.123900Z');
  await second;
  landings[0]('first edit', '2026-12-04T10:00:00.123100Z');
  await first;
  assert.equal(shown._children['.msg-body'].innerHTML, '<p>second edit</p>');

  shown.dataset.editedAt = '2026-12-04T11:00:00.123950+01:00';
  const third = app.handleSSEMessageEdited(edited);
  landings[2]('older than the copy', '2026-12-04T10:00:00.123900Z');
  await third;
  assert.equal(shown._children['.msg-body'].innerHTML, '<p>second edit</p>');
});

test('a slow read lands between two later ones without undoing them', async () => {
  // The first read is the slowest. It lands once the second was painted
  // and while a third is under way: nothing in flight tells it apart from
  // the latest any more, only what the message says it was edited at.
  const shown = bubble('m1', 'before');
  const { app, landings } = buildApp([shown]);

  const first = app.handleSSEMessageEdited(edited);
  const second = app.handleSSEMessageEdited(edited);
  landings[1]('second edit', '2026-12-04T10:00:02Z');
  await second;
  const third = app.handleSSEMessageEdited(edited);
  landings[0]('first edit', '2026-12-04T10:00:01Z');
  await first;
  assert.equal(shown._children['.msg-body'].innerHTML, '<p>second edit</p>');
  landings[2]('third edit', '2026-12-04T10:00:03Z');
  await third;

  assert.equal(shown._children['.msg-body'].innerHTML, '<p>third edit</p>');
});

test('a read answered after its conversation was opened again leaves the newer copy', async () => {
  const shown = bubble('m1', 'before');
  const { app, landings } = buildApp([shown]);

  const reading = app.handleSSEMessageEdited(edited);
  // Left and opened again meanwhile: the server rendered the copy afresh,
  // with an edit made while the conversation was closed.
  shown._children['.msg-body'].innerHTML = '<p>edited while away</p>';
  shown.dataset.body = 'edited while away';
  shown.dataset.editedAt = '2026-12-04T11:00:00+01:00';
  landings[0]('first edit', '2026-12-04T09:59:00Z');
  await reading;

  assert.equal(shown._children['.msg-body'].innerHTML, '<p>edited while away</p>');
  assert.equal(shown.dataset.body, 'edited while away');
});

test('a message that cannot be read again keeps what it shows', async () => {
  const shown = bubble('m1', 'before');
  const { app, landings } = buildApp([shown]);

  const painting = app.handleSSEMessageEdited(edited);
  landings[0](null);
  await painting;

  assert.equal(shown._children['.msg-body'].innerHTML, '<p>before</p>');
  assert.equal(shown.appendCalls, undefined);
});
