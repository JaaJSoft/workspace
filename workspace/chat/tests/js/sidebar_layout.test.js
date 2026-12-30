'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');
const { sidebarPreferenceStub } = require('../../../core/tests/js/sidebar_preference_stub');

// The chat sidebar is the conversation list. On a phone it is the whole
// screen until a conversation opens, whatever the desktop collapse preference
// says; on a desktop it is the rail or the 288px column that preference picks.
const MIXINS = [
  'chatUiHelpersMixin', 'chatConversationsMixin', 'chatMessagesMixin', 'chatSseMixin',
  'chatMembersMixin', 'chatPanelsMixin', 'chatThreadsMixin', 'aiWorkMixin', 'chatBotMixin', 'chatInputMixin',
  'chatCallMixin', 'chatCallDiagnosticMixin', 'chatRecorderMixin',
];

function load({ narrow = false, collapsed = false } = {}) {
  const saved = [];
  const viewport = { listeners: [] };
  const globals = {
    sidebarPreference: sidebarPreferenceStub({
      initial: collapsed,
      narrow,
      save: (module, value) => saved.push([module, value]),
    }),
    matchMedia: () => ({
      matches: narrow,
      addEventListener: (_type, listener) => viewport.listeners.push(listener),
    }),
    _chatPrefsCache: {},
  };
  for (const name of MIXINS) globals[name] = () => ({});
  const ctx = loadScripts(['workspace/chat/ui/static/chat/ui/js/chat.js'], globals);
  return { app: ctx.chatApp(1), saved, viewport };
}

test('the stored preference collapses the list on desktop only', () => {
  assert.equal(load({ collapsed: true }).app.sidebarCollapsed(), true);
  assert.equal(load({ collapsed: true, narrow: true }).app.sidebarCollapsed(), false);
  assert.equal(load({ collapsed: false }).app.sidebarCollapsed(), false);
});

test('a phone keeps the desktop preference it was handed', () => {
  // Forcing it on a phone would collapse the desktop list after a resize.
  const { app } = load({ collapsed: false, narrow: true });
  assert.equal(app.collapsed, false);
});

test('toggling on a desktop saves the preference under the chat module', () => {
  const { app, saved } = load();
  app.toggleCollapse();
  assert.equal(app.collapsed, true);
  assert.deepEqual(saved, [['chat', true]]);
});

test('toggling on a phone changes and saves nothing', () => {
  const { app, saved } = load({ narrow: true });
  app.toggleCollapse();
  assert.equal(app.collapsed, false);
  assert.deepEqual(saved, []);
});

test('a conversation, loaded or about to be, is what a phone shows', () => {
  const { app } = load({ narrow: true });
  assert.equal(app.conversationShown(), false);
  app.pendingInitialConvUuid = 'c1';
  assert.equal(app.conversationShown(), true);
  app.pendingInitialConvUuid = null;
  app.activeConversation = { uuid: 'c1' };
  assert.equal(app.conversationShown(), true);
});
