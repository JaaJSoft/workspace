'use strict';

// What <ai-tool-call> reads of a call before it draws it. The drawing
// itself needs a real DOM: workspace/chat/tests/e2e/test_bot_steps.py.

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('./loader');

const BADGES = {
  get_weather: {
    icon: '🌤️', label: 'Checked the weather', running_label: 'Checking the weather', detail_key: 'location',
  },
  list_files: { icon: '📁', label: 'Listed files', running_label: 'Listing files', detail_key: null },
};

function load(embedded = JSON.stringify(BADGES), extraGlobals = {}) {
  const ctx = loadScript('workspace/common/static/ui/js/ai_tool_call.js', {
    document: {
      getElementById: (id) => (id === 'ai-tool-badges-data' && embedded !== null ? { textContent: embedded } : null),
    },
    ...extraGlobals,
  });
  return ctx.aiToolCall;
}

// JSON as a browser from before a reviver was handed the text of a value:
// it gets the key and the value alone, and there is no JSON.rawJSON.
const OLDER_JSON = {
  parse: (text, reviver) => JSON.parse(text, reviver ? (key, value) => reviver(key, value) : undefined),
  stringify: JSON.stringify,
};

test('a call is shown from the badge of its tool', () => {
  const shown = load().attributesFor('get_weather', '{"location":"Lyon"}');

  assert.deepStrictEqual({ ...shown }, {
    icon: '🌤️',
    label: 'Checked the weather',
    runningLabel: 'Checking the weather',
    askedLabel: 'Checked the weather',
    detailKey: 'location',
    arguments: '{"location":"Lyon"}',
  });
});

test('a tool with no argument to show has no detail key', () => {
  assert.equal(load().attributesFor('list_files', '{}').detailKey, '');
});

test('a tool the page does not know shows under its own name', () => {
  const shown = load().attributesFor('brand_new_tool', '');

  assert.equal(shown.label, 'brand_new_tool');
  assert.equal(shown.runningLabel, 'brand_new_tool');
  assert.equal(shown.icon, '⚡');
  assert.equal(shown.arguments, '');
});

test('a page that embeds no badge, or a broken one, still shows calls', () => {
  for (const embedded of [null, 'not json', 'null']) {
    assert.equal(load(embedded).attributesFor('get_weather', '').label, 'get_weather');
  }
});

test('arguments are read as the object they are the JSON of', () => {
  const { parseArguments } = load();

  assert.deepStrictEqual({ ...parseArguments('{"location":"Lyon","days":2}') }, { location: 'Lyon', days: 2 });
  assert.deepStrictEqual({ ...parseArguments('') }, {}, 'a call without arguments');
});

test('arguments that are not the JSON of an object are told apart', () => {
  const { parseArguments } = load();

  for (const text of ['{not json', '[1, 2]', '"text"', '3', 'null']) {
    assert.equal(parseArguments(text), null, text);
  }
});

test('a number too large for a double keeps the digits it was written with', () => {
  const { parseArguments, asText, detailOf } = load();
  const parsed = parseArguments('{"id":9007199254740993,"ids":[9007199254740993,7],"small":7}');

  assert.equal(asText(parsed.id), '9007199254740993');
  assert.equal(detailOf(parsed, 'id'), '9007199254740993');
  assert.equal(asText(parsed.ids), '[9007199254740993,7]');
  assert.equal(detailOf(parsed, 'ids'), '9007199254740993, 7');
  assert.equal(parsed.small, 7, 'a number a double holds stays a number');
});

test('a browser that would round a number shows the arguments as they stand', () => {
  const { parseArguments } = load(undefined, { JSON: OLDER_JSON });

  assert.equal(parseArguments('{"id":9007199254740993}'), null);
  assert.equal(parseArguments('{"ids":[1,-9007199254740993]}'), null);
  // However the number is written: with an exponent, or as a fraction.
  assert.equal(parseArguments('{"id":9007199254740993e0}'), null);
  assert.equal(parseArguments('{"id":9.007199254740993E15}'), null);
  assert.equal(parseArguments('{"ratio":0.12345678901234567890}'), null);
  // Or one too large or too small to be a double at all.
  assert.equal(parseArguments('{"id":1e400}'), null);
  assert.equal(parseArguments('{"id":-1E+400}'), null);
  assert.equal(parseArguments('{"id":1e-400}'), null);
});

test('a browser that cannot keep digits still reads what it does not round', () => {
  const { parseArguments } = load(undefined, { JSON: OLDER_JSON });

  assert.deepStrictEqual({ ...parseArguments('{"id":9007199254740991,"ratio":0.5,"speed":-1.5e3,"none":0.0}') }, {
    id: 9007199254740991,
    ratio: 0.5,
    speed: -1500,
    none: 0,
  });
  // Digits inside a text are no number.
  assert.deepStrictEqual({ ...parseArguments('{"phone":"9007199254740993","note":"say \\"12345678901234567890\\""}') }, {
    phone: '9007199254740993',
    note: 'say "12345678901234567890"',
  });
});

test('the detail of a row is the one argument its tool names', () => {
  const { detailOf } = load();

  assert.equal(detailOf({ location: 'Lyon', days: 2 }, 'location'), 'Lyon');
  assert.equal(detailOf({ days: 2 }, 'days'), '2');
  assert.equal(detailOf({ paths: ['a.txt', 'b.txt'] }, 'paths'), 'a.txt, b.txt', 'a list is read out');
});

test('a row has no detail when there is nothing to show', () => {
  const { detailOf } = load();

  assert.equal(detailOf({ location: 'Lyon' }, ''), '', 'the tool names no argument');
  assert.equal(detailOf({ days: 2 }, 'location'), '', 'the call did not pass it');
  assert.equal(detailOf({ location: null }, 'location'), '');
  assert.equal(detailOf(null, 'location'), '', 'the arguments could not be read');
});

test('an argument that is not text shows as the JSON it was written in', () => {
  const { asText } = load();

  assert.equal(asText('Lyon'), 'Lyon');
  assert.equal(asText(2), '2');
  assert.equal(asText(['a', 'b']), '["a","b"]');
  assert.equal(asText({ deep: true }), '{"deep":true}');
});
