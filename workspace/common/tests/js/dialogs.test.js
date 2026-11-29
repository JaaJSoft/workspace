'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { loadScript } = require('./loader');

// As in a browser, writing the text of an element drops its markup, and
// writing its markup drops its text.
function element() {
  const classes = new Set();
  let text = '';
  let markup = '';
  return {
    get textContent() { return text; },
    set textContent(value) { text = value; markup = ''; },
    get innerHTML() { return markup; },
    set innerHTML(value) { markup = value; text = ''; },
    className: '',
    firstChild: null,
    classes,
    classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) },
    listeners: {},
    addEventListener(type, handler) { this.listeners[type] = handler; },
    removeEventListener(type) { delete this.listeners[type]; },
    showModal() { this.open = true; },
  };
}

function loadDialogs() {
  const elements = {};
  const ctx = loadScript('workspace/common/static/ui/js/dialogs.js', {
    document: {
      getElementById: (id) => (elements[id] ||= element()),
      createElement: () => element(),
    },
  });
  // A top-level const: read through the context's own scope.
  return { AppDialog: vm.runInContext('AppDialog', ctx), elements };
}

test('a message is shown as text', () => {
  const { AppDialog, elements } = loadDialogs();

  AppDialog.message({ title: 'Saved', message: '<b>All good</b>' });

  const body = elements['app-dialog-message-message'];
  assert.equal(body.textContent, '<b>All good</b>');
  assert.equal(body.innerHTML, '');
  assert.equal(body.classes.has('whitespace-pre-line'), true);
  assert.equal(elements['app-dialog-message'].open, true);
});

test('markup the server rendered is shown as markup, in place of the message', () => {
  const { AppDialog, elements } = loadDialogs();

  AppDialog.message({ title: 'Explanation', html: '<p>It retries <strong>n</strong> times.</p>' });

  const body = elements['app-dialog-message-message'];
  assert.equal(body.innerHTML, '<p>It retries <strong>n</strong> times.</p>');
  assert.equal(body.textContent, '');
  // Rendered blocks carry their own spacing: line breaks between tags add none.
  assert.equal(body.classes.has('whitespace-pre-line'), false);
});

test('closing a dialog of markup leaves nothing of it behind', () => {
  const { AppDialog, elements } = loadDialogs();
  AppDialog.message({ html: '<p>Once</p>' });

  elements['app-dialog-message'].listeners.close();

  assert.equal(elements['app-dialog-message-message'].innerHTML, '');
});
