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

function boot({ assistants = [ADA, BOB], ask, cancel, markRead, enabled = true } = {}) {
  const searched = [];
  const asked = [];
  const started = [];
  const visited = [];
  const followed = [];
  const read = [];
  const cancelled = [];
  const page = new EventTarget();
  const clock = { isRunning: false };
  const attention = { isAttended: () => true };
  const service = {
    list: async () => {
      if (assistants instanceof Error) throw assistants;
      return assistants;
    },
    ask: async (assistant, question, conversation) => {
      asked.push([assistant.username, question, ...(conversation ? [conversation.uuid] : [])]);
      if (ask) return ask();
      return { conversation: conversation || { uuid: 'c1' }, message: { uuid: `q${asked.length}` } };
    },
    follow: (asking, handlers) => {
      const following = { ...handlers, question: asking.message.uuid, stopped: false };
      followed.push(following);
      return () => { following.stopped = true; };
    },
    cancel: async (conversation) => { cancelled.push(conversation.uuid); await cancel?.(); },
    markRead: async (conversation) => { read.push(conversation.uuid); await markRead?.(); },
    start: async (assistant) => {
      started.push(assistant.username);
      return { uuid: 'c2' };
    },
  };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/text.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/users/ui/static/users/ui/js/user_name.js',
    'workspace/common/static/ui/js/ai_tool_call.js',
    'workspace/common/static/ui/js/ai_work.js',
    'workspace/core/static/core/js/command_palette_dropdown.js',
  ], {
    chatAssistants: enabled ? service : undefined,
    pageAttention: attention,
    document: {
      getElementById: (id) => (id === 'workspace-commands' ? { textContent: JSON.stringify(COMMANDS) } : null),
      addEventListener() {},
    },
    localStorage: { getItem: () => null, setItem() {} },
    CustomEvent,
    setInterval: () => { clock.isRunning = true; return 1; },
    clearInterval: () => { clock.isRunning = false; },
    location: { assign: (url) => visited.push(url) },
    addEventListener: page.addEventListener.bind(page),
    removeEventListener: page.removeEventListener.bind(page),
    fetch: async (url) => {
      searched.push(url);
      return { ok: true, json: async () => [{ type: 'files', uuid: 'f1' }] };
    },
  });
  const palette = ctx.commandPaletteDropdown();
  const watchers = {};
  palette.$watch = (name, fn) => { watchers[name] = fn; };
  palette.$nextTick = (fn) => fn();
  const screen = { isShown: true, previews: [] };
  palette.$root = {
    querySelector: () => null,
    dispatchEvent() {},
    querySelectorAll: (selector) => (selector.endsWith('file-preview')
      ? screen.previews.map((uuid) => ({ getAttribute: () => uuid }))
      : []),
    checkVisibility: () => screen.isShown,
  };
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
  const reopen = () => { palette.open = true; watchers.open(true); };
  const tell = (type, detail) => page.dispatchEvent(Object.assign(new Event(type), { detail }));
  return { palette, type, enter, reopen, tell, attention, screen, clock, searched, asked, started, visited, followed, read, cancelled };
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
      const { palette, type, enter, asked } = boot();
      await palette.loadAssistants();
      await type(' summarize my mail ');

      await enter();
      assert.deepEqual(asked, []);

      await enter({ [modifier]: true });
      assert.deepEqual(asked, [['ada', 'summarize my mail']]);
      assert.equal(palette.open, true);
      assert.equal(palette.inExchange, true);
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
    const { palette, type, enter, asked, followed } = boot();
    await palette.loadAssistants();
    await type('?hello');
    await enter();
    followed[0].onEnd();
    palette.leaveExchange();
    await type('?hello');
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

describe('the answer, in the palette', () => {
  const ANSWER = { uuid: 'a', body_html: '<p>Two things</p>', attachments: [] };

  async function asking(options) {
    const booted = boot(options);
    await booted.palette.loadAssistants();
    await booted.type('? what is due');
    await booted.enter();
    return booted;
  }

  test('takes the place of the search, and is read once shown', async () => {
    const { palette, followed, read, visited } = await asking();
    const [turn] = palette.exchange.turns;
    assert.equal(turn.question, 'what is due');
    assert.equal(palette.isAnswering(), true);
    assert.equal(palette.showQuickActions(), false);
    assert.equal(palette.getItemCount(), 0);

    followed[0].onRound({ round: 1, started: new Date().toISOString(), text: 'Reading the tasks', thinking: '' });
    followed[0].onToolStarted({ uuid: 't1', tool: 'list_tasks', arguments: '{}' });
    assert.equal(palette.botStatusText(), 'Reading the tasks');
    assert.equal(palette.botStepsRunning(), true);
    followed[0].onToolFinished({ uuid: 't1' });
    assert.equal(palette.botStepsRunning(), false);
    assert.equal(palette.botSteps.length, 1);
    assert.deepEqual(read, []);

    followed[0].onAnswer(ANSWER);
    assert.equal(turn.answer, ANSWER);
    assert.equal(palette.isAnswering(), false);
    assert.equal(palette.botSteps.length, 0);
    assert.equal(palette.botStatus, null);
    assert.deepEqual(read, ['c1']);
    assert.deepEqual(visited, []);
  });

  test('a palette that leaves the page under a reply stops following and counting', async () => {
    const { palette, followed, clock } = await asking();
    followed[0].onRound({ round: 1, started: new Date().toISOString(), text: '', thinking: '' });
    assert.equal(clock.isRunning, true);
    palette.destroy();
    assert.equal(followed[0].stopped, true);
    assert.equal(clock.isRunning, false);
  });

  test('one that came while the width of the page hid the palette is read once back', async () => {
    const { palette, followed, read, screen, tell } = await asking();
    screen.isShown = false;
    followed[0].onAnswer(ANSWER);
    tell('resize');
    await flush();
    assert.deepEqual(read, []);
    assert.equal(palette.exchange.isUnread, true);

    screen.isShown = true;
    tell('resize');
    await flush();
    assert.deepEqual(read, ['c1']);
  });

  test('its attachments open in Chat, not those another palette shows', async () => {
    const { palette, followed, screen, visited } = await asking();
    followed[0].onAnswer(ANSWER);
    screen.previews = ['file1'];
    palette.openAttachment('file2');
    assert.deepEqual(visited, []);
    palette.openAttachment('file1');
    assert.deepEqual(visited, ['/chat/c1']);
  });

  test('left for the search, it is the first row the arrows reach', async () => {
    const { palette, followed } = await asking();
    followed[0].onAnswer(ANSWER);
    palette.leaveExchange();
    const actions = palette.quickActions.length;
    assert.ok(actions > 0);
    assert.equal(palette.getItemCount(), actions + 1);

    palette.navigate(1);
    assert.equal(palette.isResumeActive(), true);
    assert.equal(palette.isQuickActionActive(0), false);
    palette.navigate(1);
    assert.equal(palette.isResumeActive(), false);
    assert.equal(palette.isQuickActionActive(0), true);
  });

  test('a follow-up goes on in the same conversation, once the answer is there', async () => {
    const { palette, type, enter, asked, followed, searched } = await asking();
    await type('? and mail');
    await enter();
    assert.equal(asked.length, 1);

    followed[0].onAnswer(ANSWER);
    await enter();
    // Whatever it starts with, it is a question here.
    assert.deepEqual(asked[1], ['ada', '? and mail', 'c1']);
    assert.equal(palette.exchange.turns.length, 2);
    assert.deepEqual(searched, []);
  });

  test('one that comes with the palette closed shows at the next opening', async () => {
    const { palette, followed, read, reopen } = await asking();
    palette.close();
    followed[0].onAnswer(ANSWER);
    assert.deepEqual(read, []);

    reopen();
    assert.equal(palette.inExchange, true);
    assert.deepEqual(read, ['c1']);

    palette.close();
    reopen();
    assert.equal(palette.inExchange, false);
    assert.equal(palette.lastQuestion(), 'what is due');
    palette.resumeExchange();
    assert.equal(palette.inExchange, true);
  });

  test('one that comes with nobody in front of the page stays unread', async () => {
    const { palette, followed, read, attention } = await asking();
    attention.isAttended = () => false;
    followed[0].onAnswer(ANSWER);
    assert.deepEqual(read, []);
    attention.isAttended = () => true;
    palette._onAttended();
    assert.deepEqual(read, ['c1']);
  });

  test('a new question leaves the exchange for a conversation of its own', async () => {
    const { palette, type, enter, asked, followed } = await asking();
    palette.enterAskMode();
    await type('? why');
    await enter();
    assert.deepEqual(asked[1], ['ada', 'why']);
    assert.equal(followed[0].stopped, true);
    assert.equal(palette.exchange.turns.length, 1);
  });

  test('a reply that ends without an answer lets the next question through', async () => {
    const { palette, type, enter, asked, followed } = await asking();
    followed[0].onEnd();
    assert.equal(palette.exchange.turns[0].isPending, false);
    await type('again');
    await enter();
    assert.equal(asked.length, 2);
  });

  test('one that is stopped lets the next question through', async () => {
    const { palette, type, enter, asked, followed, cancelled } = await asking();
    followed[0].onToolStarted({ uuid: 't1', tool: 'list_tasks', arguments: '{}' });
    await palette.cancelBotResponse();
    assert.deepEqual(cancelled, ['c1']);
    assert.equal(followed[0].stopped, true);
    assert.equal(palette.botSteps.length, 0);
    await type('again');
    await enter();
    assert.deepEqual(asked[1], ['ada', 'again', 'c1']);
  });

  test('nothing is asked before the server has stopped the reply', async () => {
    let stopped;
    const { palette, type, enter, asked, cancelled } = await asking({
      cancel: () => new Promise((resolve) => { stopped = resolve; }),
    });
    const cancelling = palette.cancelBotResponse();
    palette.cancelBotResponse();
    await type('again');
    await enter();
    assert.equal(asked.length, 1);
    assert.deepEqual(cancelled, ['c1']);

    stopped();
    await cancelling;
    await enter();
    assert.equal(asked.length, 2);
  });

  test('an answer that comes while it is being stopped does not let the next question go early', async () => {
    let stopped;
    const { palette, type, enter, asked, followed } = await asking({
      cancel: () => new Promise((resolve) => { stopped = resolve; }),
    });
    const cancelling = palette.cancelBotResponse();
    followed[0].onAnswer(ANSWER);
    await type('again');
    await enter();
    assert.equal(asked.length, 1);

    stopped();
    await cancelling;
    await enter();
    assert.equal(asked.length, 2);
    assert.equal(palette.exchange.turns[0].answer, ANSWER);
  });

  test('a reply that could not be stopped is still followed', async () => {
    for (const [status, reason] of [[500, 'The reply could not be stopped. Try again.'], [409, '']]) {
      const { palette, followed } = await asking({
        cancel: () => { throw Object.assign(new Error('no'), { response: { status, json: async () => ({}) } }); },
      });
      await palette.cancelBotResponse();
      assert.equal(palette.askError, reason);
      assert.equal(followed[0].stopped, false);
      assert.equal(palette.isAnswering(), true);
      followed[0].onAnswer(ANSWER);
      assert.equal(palette.exchange.turns[0].answer, ANSWER);
    }
  });

  test('a read the server did not take is said again', async () => {
    let failing = true;
    const { palette, followed, read, tell } = await asking({
      markRead: () => { if (failing) throw new Error('offline'); },
    });
    followed[0].onAnswer(ANSWER);
    tell('page:attended');
    assert.deepEqual(read, ['c1']); // One at a time.
    await flush();

    failing = false;
    tell('page:attended');
    await flush();
    tell('page:attended');
    assert.deepEqual(read, ['c1', 'c1']);
    assert.equal(palette.exchange.isUnread, false);
  });

  test('an option on its way holds the next question back', async () => {
    const { palette, type, enter, asked, followed, tell } = await asking();
    followed[0].onAnswer(ANSWER);
    tell('chat:interaction-answering', { question: 'elsewhere' });
    assert.equal(palette.asking, false);

    tell('chat:interaction-answering', { question: 'a' });
    await type('and mail');
    await enter();
    assert.equal(asked.length, 1);

    tell('chat:interaction-failed', { question: 'a' });
    await enter();
    assert.equal(asked.length, 2);
  });

  test('an option picked before going back to the search is followed all the same', async () => {
    const { palette, type, followed, tell } = await asking();
    followed[0].onAnswer(ANSWER);
    tell('chat:interaction-answering', { question: 'a' });
    palette.leaveExchange();
    await type('notes');
    tell('chat:interaction-answered', { question: 'a', answer: { uuid: 'r', body: 'The first', body_html: '<p>The first</p>' } });

    assert.equal(palette.query, 'notes');
    assert.equal(palette.inExchange, false);
    assert.equal(palette.asking, false);
    assert.equal(palette.lastQuestion(), 'The first');
    assert.equal(followed[1].question, 'r');
    palette.resumeExchange();
    assert.equal(palette.isAnswering(), true);
  });

  test('an option picked in it is a turn of its own', async () => {
    const { palette, followed } = await asking();
    const drawn = [];
    palette.$ajax = async (url) => { drawn.push(url); };
    followed[0].onAnswer(ANSWER);
    palette.onInteractionAnswered({ question: 'elsewhere', answer: { uuid: 'x', body: 'No' } });
    assert.equal(palette.exchange.turns.length, 1);

    palette.onInteractionAnswered({ question: 'a', answer: { uuid: 'r', body: 'The first', body_html: '<p>The first</p>' } });
    assert.deepEqual(drawn, ['/chat/c1/messages/a']);
    assert.equal(palette.lastQuestion(), 'The first');
    assert.equal(followed[1].question, 'r');
  });

  test('is drawn by the server as Chat draws it, and stays as text when that fails', async () => {
    const { palette, followed } = await asking();
    followed[0].onAnswer(ANSWER);
    const drawn = [];
    palette.$ajax = async (url, options) => { drawn.push([url, options.target]); };
    await palette.drawAnswer(ANSWER);
    assert.deepEqual(drawn, [['/chat/c1/messages/a', 'answer-a']]);

    palette.$ajax = async () => { throw new Error('offline'); };
    await palette.drawAnswer(ANSWER);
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
