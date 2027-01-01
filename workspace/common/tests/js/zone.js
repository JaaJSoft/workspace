'use strict';

const { loadScripts } = require('./loader');

// The real getUserTimeZone() and userTzDayKey() of localtime.js, for a user
// whose timezone is *zone* and a script tested without the page that loads it.
function zoneGlobals(zone) {
  const ctx = loadScripts([
    'workspace/common/static/ui/js/zoned_formatter.js',
    'workspace/common/static/ui/js/localtime.js',
  ], {
    document: {
      documentElement: { getAttribute: (name) => (name === 'data-timezone' ? zone : null) },
      body: {},
      querySelectorAll: () => [],
    },
    MutationObserver: class { observe() {} },
  });
  return { getUserTimeZone: ctx.getUserTimeZone, userTzDayKey: ctx.userTzDayKey };
}

module.exports = { zoneGlobals };
