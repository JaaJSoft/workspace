'use strict';

// Asking an assistant from the command palette: a row under the results of a
// search, Ctrl/Cmd+Enter, and a query starting with `?` that searches nothing.
const { test, describe } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

const ADA = { id: 1, username: 'ada', first_name: 'Ada', last_name: '' };
const BOB = { id: 2, username: 'bob', first_name: '', last_name: '' };
const COMMANDS = [
  { name: 'Notes', keywords: [], url: '/notes', kind: 'navigate', module: { color: 'success' } },
];
const flush = () => new Promise((resolve) => setImmediate(resolve));

function boot({ assistants = [ADA, BOB], ask, enabled = true } = {}) {
  const searched = [];
  const asked = [];
  const started = [];
  const visited = [];
  const service = {
    list: async () => {
      if (assistants instanceof Error) throw assistants;
      return assistants;
    },
    ask: async (assistant, question) => {
      asked.push([assistant.username, question]);
      return ask ? ask() : { uuid: 'c1' };
    },
    start: async (assistant) => {
      started.push(assistant.username);
      return { uuid: 'c2' };
    },
  };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/text.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/users/ui/static/users/ui/js/user_name.js',
    'workspace/core/static/core/js/command_palette_dropdown.js',
  ], {
    chatAssistants: enabled ? service : undefined,
    document: {
      getElementById: (id) => (id === 'workspace-commands' ? { textContent: JSON.stringify(COMMANDS) } : null),
      addEventListener() {},
    },
    localStorage: { getItem: () => null, setItem() {} },
    location: { assign: (url) => visited.push(url) },
    addEventListener() {},
    fetch: async (url) => {
      searched.push(url);
      return { ok: true, json: async () => [{ type: 'files', uuid: 'f1' }] };
    },
  });
  const palette = ctx.commandPaletteDropdown();
  palette.$watch = () => {};
  palette.$nextTick = (fn) => fn();
  palette.$refs = {};
  palette.$dispatch = () => {};
  palette.init();
  palette.open = true;
  const type = async (query) => {
    palette.query = query;
    palette.search();
    await flush();
  };
  const enter = async (init = {}) => {
    palette.onEnter({ ctrlKey: false, metaKey: false, isComposing: false, ...init });
    await flush();
  };
  return { palette, type, enter, searched, asked, started, visited };
}

const shown = (palette) => Array.from(palette.shownAssistants(), (a) => a.username);

describe('next to a search', () => {
  test('the last used assistant is one more row, after every result', async () => {
    const { palette, type } = boot();
    await palette.loadAssistants();
    await type('notes');

    assert.deepEqual(shown(palette), ['ada']);
    assert.equal(palette.askLabel(ADA), 'Ask Ada');
    assert.equal(palette.getItemCount(), 3);
    palette.activeIndex = 2;
    assert.equal(palette.isAssistantActive(0), true);
    palette.activeIndex = 1;
    assert.equal(palette.isAssistantActive(0), false);
  });

  test('it is offered neither for a query too short to search nor among the actions', async () => {
    const { palette, type } = boot();
    await palette.loadAssistants();
    for (const query of ['', 'n', '>notes']) {
      await type(query);
      assert.deepEqual(shown(palette), [], JSON.stringify(query));
    }
  });

  test('Enter alone never asks; Ctrl+Enter and Cmd+Enter do', async () => {
    for (const modifier of ['ctrlKey', 'metaKey']) {
      const { palette, type, enter, asked, visited } = boot();
      await palette.loadAssistants();
      await type(' summarize my mail ');

      await enter();
      assert.deepEqual(asked, []);

      await enter({ [modifier]: true });
      assert.deepEqual(asked, [['ada', 'summarize my mail']]);
      assert.deepEqual(visited, ['/chat/c1']);
      assert.equal(palette.open, false);
      assert.equal(palette.query, '');
    }
  });

  test('Ctrl+Enter asks even before the assistants are known', async () => {
    const { type, enter, asked } = boot();
    await type('hello');
    await enter({ ctrlKey: true });
    assert.deepEqual(asked, [['ada', 'hello']]);
  });

  test('Ctrl+Enter asks nothing among the actions or without a question', async () => {
    const { palette, type, enter, asked, started } = boot();
    await palette.loadAssistants();
    for (const query of ['>notes', '', '?']) {
      await type(query);
      await enter({ ctrlKey: true });
    }
    assert.deepEqual(asked, []);
    assert.deepEqual(started, []);
  });
});

describe('ask mode', () => {
  test('a leading ? lists every assistant and searches nothing', async () => {
    const { palette, type, searched } = boot();
    await palette.loadAssistants();
    await type('? what is due');

    assert.equal(palette.isAskMode(), true);
    assert.equal(palette.question(), 'what is due');
    assert.deepEqual(shown(palette), ['ada', 'bob']);
    assert.equal(palette.getItemCount(), 2);
    assert.equal(palette.showResults(), false);
    assert.equal(palette.showMinLengthHint(), false);
    assert.deepEqual(searched, []);
  });

  test('results kept on screen until the next search do not shift the rows', async () => {
    const { palette, type } = boot();
    await palette.loadAssistants();
    await type('notes');
    palette.query = '?notes';
    palette.activeIndex = 1;
    assert.equal(palette.isAssistantActive(1), true);
  });

  test('Enter asks the first assistant, or the highlighted one with Ctrl', async () => {
    const { palette, type, enter, asked } = boot();
    await palette.loadAssistants();
    await type('?hello');
    await enter();
    await type('?hello');
    palette.open = true;
    palette.activeIndex = 1;
    await enter({ ctrlKey: true });
    assert.deepEqual(asked, [['ada', 'hello'], ['bob', 'hello']]);
  });

  test('the Enter that ends a composition sends nothing', async () => {
    const { palette, type, enter, asked } = boot();
    await palette.loadAssistants();
    await type('?nihon');
    await enter({ isComposing: true });
    assert.deepEqual(asked, []);
  });

  test('an assistant picked with nothing typed opens an empty conversation', async () => {
    const { palette, type, asked, started, visited } = boot();
    await palette.loadAssistants();
    await type('?');
    await palette.askAssistant(BOB);
    assert.deepEqual(asked, []);
    assert.deepEqual(started, ['bob']);
    assert.deepEqual(visited, ['/chat/c2']);
  });

  test('the footer switch keeps what is typed as the question', async () => {
    const { palette, type } = boot();
    await palette.loadAssistants();
    await type('what is due');
    palette.enterAskMode();
    assert.equal(palette.query, '? what is due');
    palette.enterAskMode();
    assert.equal(palette.query, '? what is due');
  });
});

describe('a question that does not go through', () => {
  test('stays typed, with what the server says of it', async () => {
    const response = { json: async () => ({ body: ['This message is too long.'] }) };
    const { palette, type, visited } = boot({
      ask: () => { throw Object.assign(new Error('refused'), { response }); },
    });
    await palette.loadAssistants();
    await type('? why');
    const asking = palette.askAssistant();
    assert.equal(palette.asking, true);
    palette.close(); // a click outside while it is on its way
    await asking;

    assert.equal(palette.askError, 'This message is too long.');
    assert.equal(palette.query, '? why');
    assert.equal(palette.open, true);
    assert.equal(palette.asking, false);
    assert.deepEqual(visited, []);
  });

  test('one question at a time is on its way', async () => {
    const { palette, type, asked } = boot();
    await palette.loadAssistants();
    await type('? why');
    await Promise.all([palette.askAssistant(), palette.askAssistant()]);
    assert.equal(asked.length, 1);
  });
});

describe('with nobody to ask', () => {
  for (const [name, options] of [
    ['AI is off', { enabled: false }],
    ['the user has no assistant', { assistants: [] }],
    ['the list cannot be read', { assistants: new Error('down') }],
  ]) {
    test(`${name}: a ? is searched for like any text`, async () => {
      const { palette, type, enter, searched, visited } = boot(options);
      await palette.loadAssistants();
      await type('?notes');
      await enter({ ctrlKey: true });
      assert.equal(palette.canAsk(), false);
      assert.deepEqual(shown(palette), []);
      assert.equal(searched.length, 1);
      assert.deepEqual(visited, []);
    });
  }
});
