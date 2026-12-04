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
  const ctx = loadScripts([`${JS}messages.js`, `${JS}sse.js`], {
    clearTimeout: () => {},
    setTimeout: () => 0,
    gettext: (text) => text,
    getCSRFToken: () => 'token',
    document: {
      querySelectorAll: (selector) => bubbles.filter((b) => selector.includes(b.dataset.messageUuid)),
      createElement: () => ({ className: '', textContent: '' }),
    },
    fetch: (url) => {
      requests.push(url);
      return new Promise((resolve) => {
        landings.push((body) => resolve({
          ok: body !== null,
          json: async () => ({ uuid: 'm1', body, body_html: `<p>${body}</p>` }),
        }));
      });
    },
  });
  const app = { ...ctx.chatMessagesMixin(), ...ctx.chatSseMixin() };
  app.activeConversation = { uuid: 'c1' };
  return { app, requests, landings };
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
  landings[1]('second edit');
  await second;
  landings[0]('first edit');
  await first;

  assert.equal(shown._children['.msg-body'].innerHTML, '<p>second edit</p>');
  assert.equal(shown.dataset.body, 'second edit');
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
