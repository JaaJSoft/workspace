'use strict';

// What a script placing a panel reads of the page: the viewport's size and,
// through safe_viewport.js, the safe-area insets the stylesheet copies onto
// the root. A test whose script places one loads SAFE_VIEWPORT first, as
// base.html does, and spreads these globals under its own.

const SAFE_VIEWPORT = 'workspace/common/static/ui/js/safe_viewport.js';

function viewportGlobals({ width = 1280, height = 800, insets = {} } = {}) {
  return {
    innerWidth: width,
    innerHeight: height,
    // safe_viewport.js checks the insets once the page has loaded.
    addEventListener() {},
    document: { documentElement: {} },
    getComputedStyle: () => ({
      getPropertyValue(name) {
        const side = name.replace('--safe-area-', '');
        return side in insets ? `${insets[side]}px` : '';
      },
    }),
  };
}

module.exports = { SAFE_VIEWPORT, viewportGlobals };
