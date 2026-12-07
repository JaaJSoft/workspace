'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript } = require('./loader');

const { foldText } = loadScript('workspace/common/static/ui/js/text.js');
// The examples test_text.py holds fold_text to: the server and the page fold alike.
const EXAMPLES = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'fold_text_examples.json'), 'utf8'));

test('folds every shared example as fold_text does', () => {
  for (const [text, folded] of EXAMPLES) {
    assert.equal(foldText(text), folded, JSON.stringify(text));
  }
});

test('an accented and a plain spelling fold alike', () => {
  assert.equal(foldText('ÉVÉNEMENT'), foldText('evenement'));
});

test('null and undefined fold to an empty string', () => {
  assert.equal(foldText(null), '');
  assert.equal(foldText(undefined), '');
});

test('a query cut at a sigma still finds the word it starts', () => {
  assert.ok(foldText('Κώστας').includes(foldText('κωσ')));
});

test('a capital sharp s finds the name typed with a small one, and back', () => {
  assert.ok(foldText('WEIẞ').includes(foldText('weiß')));
  assert.ok(foldText('weiß').includes(foldText('WEIẞ')));
});
