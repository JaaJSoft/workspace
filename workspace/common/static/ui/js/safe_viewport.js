/**
 * The part of the viewport a floating panel may use, and the safe-area
 * insets it is measured against.
 *
 * A page spans the whole screen, and a phone draws its own bars over the
 * edges: window.innerHeight counts what the gesture bar covers. A panel placed
 * against it puts its last entry under that bar. A context menu keeps itself in
 * view (`.floating-panel`, ui/partials/context_menu_panel.html) and needs
 * nothing from here. This is for the panel a script has to place itself,
 * because it picks a side of its trigger: a hover card, the emoji picker.
 *
 * It is the one script that reads window.innerWidth and window.innerHeight.
 */
(function () {
  // Only a style can read the insets: the stylesheet copies them into custom
  // properties of the root (Safe areas, scripts/frontend/input.css).
  function inset(style, side) {
    return parseFloat(style.getPropertyValue('--safe-area-' + side)) || 0;
  }

  // Its edges, in the client coordinates a pointer event and
  // getBoundingClientRect() speak.
  window.safeViewport = function safeViewport() {
    const style = getComputedStyle(document.documentElement);
    return {
      top: inset(style, 'top'),
      left: inset(style, 'left'),
      right: window.innerWidth - inset(style, 'right'),
      bottom: window.innerHeight - inset(style, 'bottom'),
    };
  };

  // Chrome on Android draws an installed app (display: standalone) under the
  // system bars once the page asks for viewport-fit=cover, and tells it their
  // size through env(safe-area-inset-*). At launch it can tell the page before
  // it knows them, and tells it again only when the window's insets change: the
  // keyboard opening, a rotation. Until then the bottom of every page runs
  // under the navigation bar. Taking cover away for a frame and giving it back
  // has Chrome lay the window out again and send the insets it has by then.
  const COVER = /viewport-fit\s*=\s*cover/;
  const SETTLE_MS = 500;
  const FUTILE = 'safeAreaRefreshFutile';

  // Told apart by a contradiction: the page spans the whole screen, so it is
  // drawn under the bars, and yet no edge a navigation bar can sit on reports
  // one. It sits at the bottom, or on a side of a phone held sideways with
  // buttons. The top can report a camera cutout on its own.
  function insetsMissing() {
    if (navigator.userAgentData?.platform !== 'Android') return false;
    if (!matchMedia('(display-mode: standalone)').matches) return false;
    if (Math.abs(window.innerHeight - screen.height) > 1) return false;
    const style = getComputedStyle(document.documentElement);
    return ['bottom', 'left', 'right'].every((side) => inset(style, side) === 0);
  }

  function askForInsetsAgain() {
    const meta = document.querySelector('meta[name="viewport"]');
    if (!meta || !COVER.test(meta.content)) return;
    if (sessionStorage.getItem(FUTILE) || !insetsMissing()) return;
    const content = meta.content;
    meta.content = content.replace(COVER, 'viewport-fit=auto');
    // Two frames: Chrome hears of the change at the page's next update.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      meta.content = content;
      // Zeros that stay are the phone's own (a navigation bar hidden in its
      // settings), or a Chrome this does not reach: either way, not worth
      // laying the window out again at each page of the visit.
      setTimeout(() => {
        if (insetsMissing()) sessionStorage.setItem(FUTILE, '1');
      }, SETTLE_MS);
    }));
  }

  // After the load: Chrome sends what it knows once the page has loaded, and
  // a phone that had the insets all along must not see its layout redone.
  window.addEventListener('load', () => setTimeout(askForInsetsAgain, SETTLE_MS));
})();
