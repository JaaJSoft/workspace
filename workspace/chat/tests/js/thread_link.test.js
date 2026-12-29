'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

// /chat/<conversation>?thread=<root> opens the thread's panel once the
// conversation is there. Whatever follows ?thread= was written by whoever made
// the link, and the panel builds the paths it loads and posts to from it.
const CONVERSATION = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';
const ROOT = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c';
const MIXINS = [
  'chatUiHelpersMixin', 'chatConversationsMixin', 'chatMessagesMixin', 'chatSseMixin',
  'chatMembersMixin', 'chatPanelsMixin', 'chatThreadsMixin', 'aiWorkMixin', 'chatBotMixin', 'chatInputMixin',
  'chatCallMixin', 'chatCallDiagnosticMixin', 'chatRecorderMixin',
];

async function openedThreads(search) {
  const opened = [];
  const globals = {
    URL,
    URLSearchParams,
    sidebarPreference: sidebarPreferenceStub(),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {},
    document: { getElementById: () => null },
    location: { search, href: `https://ws.test/chat/${CONVERSATION}${search}` },
    navHistory: { replace() {} },
    markOwnChatGroups: (groups) => groups,
    _chatPrefsCache: {},
  };
  for (const name of MIXINS) globals[name] = () => ({});
  const ctx = loadScripts(
    ['workspace/common/static/ui/js/uuid.js', 'workspace/chat/ui/static/chat/ui/js/chat.js'],
    globals,
  );
  const app = ctx.chatApp(1);
  Object.assign(app, {
    $watch() {},
    initRecorder() {},
    listenToConversationPane() {},
    async loadConversations() {},
    fetchBots() {},
    pendingInitialConvUuid: CONVERSATION,
    async selectConversationById(uuid) { this.activeConversation = { uuid }; },
    openThread: (root) => opened.push(root),
  });
  await app.init();
  return opened;
}

test('a link to a thread opens it', async () => {
  assert.deepEqual(await openedThreads(`?thread=${ROOT}`), [ROOT]);
});

test('a thread that is not a uuid opens nothing', async () => {
  for (const thread of ['../../elsewhere?x=', `${ROOT}/../..`, 'abc']) {
    assert.deepEqual(await openedThreads(`?thread=${encodeURIComponent(thread)}`), [], thread);
  }
});